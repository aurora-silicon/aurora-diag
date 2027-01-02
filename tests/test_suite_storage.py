# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite storage`."""

import json
import os
import tempfile
import unittest
from unittest import mock

from aurora_diag import privacy, suite, sysfs
from aurora_diag.machine import Machine


def _write(root, rel, content):
    path = os.path.join(root, rel.lstrip("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(content, bytes) else "w") as f:
        f.write(content)


class SuiteStorageTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        sysfs.ROOT = self.root
        _write(self.root, "/proc/device-tree/compatible", b"apple,j616s\x00apple,t6040\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (16-inch, M4 Pro)\x00")
        _write(self.root, "/sys/class/nvme/nvme0/model", "APPLE SSD AP1024Z\n")
        _write(self.root, "/sys/class/nvme/nvme0/firmware_rev", "3870.100\n")
        _write(self.root, "/sys/class/nvme/nvme0/state", "live\n")
        _write(self.root, "/sys/class/nvme/nvme0/transport", "apple-ans\n")
        _write(self.root, "/sys/class/nvme/nvme0/queue_count", "2\n")
        _write(self.root, "/sys/class/nvme/nvme0/nvme0n1/nsid", "1\n")
        _write(self.root, "/sys/block/nvme0n1/size", "2000000000\n")
        _write(self.root, "/sys/class/nvme/nvme0/hwmon0/temp1_input", "38000\n")

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def storage(self):
        with mock.patch("aurora_diag.suites.storage._fs_space", return_value=[]), \
             mock.patch("aurora_diag.suites.storage._nvme_smart", return_value=(None, "unavailable")):
            return suite.run_suites(Machine(), names=["storage"], redactor=privacy.Redactor([], [], [], [], uuids=True))

    def test_nvme_cell_uses_only_apple_controller(self):
        base = "/sys/class/nvme/nvme"
        _write(self.root, base + "1/hwmon0/temp1_input", "38000")
        for apple, pcie in (("1", "0"), ("0", "1")):
            for index, transport in ((apple, "apple-nvme"), (pcie, "pcie")):
                _write(self.root, base + index + "/transport", transport)
                _write(self.root, base + index + "/model", transport + "-model")
                _write(self.root, base + index + "/state", "live")
            for has_ns, state in ((False, "live"), (True, "live"), (True, "dead")):
                with self.subTest(apple=apple, has_ns=has_ns, pcie_state=state):
                    ns = base + apple + "/nvme" + apple + "n1"
                    if has_ns:
                        _write(self.root, ns + "/nsid", "1")
                    elif os.path.isdir(sysfs.root(ns)):
                        os.remove(sysfs.root(ns + "/nsid"))
                        os.rmdir(sysfs.root(ns))
                    _write(self.root, base + pcie + "/nvme" + pcie + "n1/nsid", "1")
                    _write(self.root, base + pcie + "/state", state)
                    doc = self.storage()
                    cell = doc["cells"]["nvme"]
                    self.assertEqual(cell["hv_state"], "working" if has_ns else "broken")
                    self.assertIn("apple-nvme-model", cell["summary"])
                    self.assertIn("(%d ns," % int(has_ns), cell["summary"])
                    storage = doc["suites"]["storage"]
                    self.assertEqual(len(storage["details"]["nvme"]), 2)
                    other = next(r for r in storage["checks"] if r["name"] == "storage.nvme" + pcie)
                    self.assertNotIn("cell", other)
                    self.assertEqual(other["level"], "fail" if state == "dead" else "pass")

    def test_multipath_namespace_belongs_to_the_second_controller(self):
        pcie = "/sys/class/nvme/nvme1/"
        _write(self.root, pcie + "transport", "pcie")
        _write(self.root, pcie + "state", "live")
        _write(self.root, pcie + "hwmon1/temp1_input", "38000")
        _write(self.root, pcie + "nvme2c1n7/nsid", "7")
        _write(self.root, "/sys/block/nvme2c1n7/size", "2097152")
        _write(self.root, pcie + "nvme2c1n7p1/partition", "1")
        doc = self.storage()
        self.assertEqual(doc["cells"]["nvme"]["hv_state"], "working")
        storage = doc["suites"]["storage"]
        other = next(c for c in storage["details"]["nvme"] if c["name"] == "nvme1")
        self.assertEqual(other["namespaces"], [{"name": "nvme2c1n7", "size_gib": 1.0}])
        row = next(r for r in storage["checks"] if r["name"] == "storage.nvme1")
        self.assertEqual(row["level"], "pass")
        self.assertNotIn("cell", row)

    def test_unidentified_internal_nvme_is_untested(self):
        for transport in ("pcie", ""):
            with self.subTest(transport=transport):
                _write(self.root, "/sys/class/nvme/nvme0/transport", transport)
                self.assertEqual(self.storage()["cells"]["nvme"]["hv_state"], "untested")

    def test_nvme_live_and_smart_passed_strips_serial(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        smart_doc = {
            "serial_number": "NVME-SECRET-SERIAL-1234",
            "smart_status": {"passed": True},
            "nvme_smart_health_information_log": {
                "critical_warning": 0,
                "temperature": 38,
                "available_spare": 100,
                "available_spare_threshold": 99,
                "percentage_used": 2,
                "media_errors": 0,
                "unsafe_shutdowns": 1,
            },
        }
        # The suite also warns when "/" is nearly full. Here that would be the disk of the test machine.
        disk = mock.Mock(f_frsize=4096, f_blocks=100_000_000, f_bavail=50_000_000)
        with mock.patch("os.geteuid", return_value=0), \
             mock.patch("os.statvfs", return_value=disk), \
             mock.patch.object(suite, "run_cmd", return_value=(0, json.dumps(smart_doc), "", None)):
            doc = suite.run_suites(m, names=["storage"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["nvme"]["hv_state"], "working")
        self.assertNotIn("NVME-SECRET-SERIAL-1234", json.dumps(doc))

    def test_nvme_critical_warning_fails(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        smart_doc = {
            "smart_status": {"passed": False},
            "nvme_smart_health_information_log": {"critical_warning": 1, "media_errors": 3},
        }
        with mock.patch("os.geteuid", return_value=0), \
             mock.patch.object(suite, "run_cmd", return_value=(0, json.dumps(smart_doc), "", None)):
            doc = suite.run_suites(m, names=["storage"], redactor=red)
        self.assertEqual(doc["result"], "fail")
        self.assertEqual(doc["cells"]["nvme"]["hv_state"], "broken")


if __name__ == "__main__":
    unittest.main()
