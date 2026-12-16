# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite usb`."""

import os
import tempfile
import unittest

from aurora_diag import privacy, suite, sysfs
from aurora_diag.machine import Machine


def _write(root, rel, content):
    path = os.path.join(root, rel.lstrip("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(content, bytes) else "w") as f:
        f.write(content)


class SuiteUsbTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        sysfs.ROOT = self.root
        _write(self.root, "/proc/device-tree/compatible", b"apple,j616s\x00apple,t6040\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (16-inch, M4 Pro)\x00")
        _write(self.root, "/sys/bus/usb/devices/usb1/idVendor", "1d6b\n")
        _write(self.root, "/sys/bus/usb/devices/usb1/idProduct", "0003\n")
        _write(self.root, "/sys/bus/usb/devices/usb1/speed", "10000\n")
        _write(self.root, "/sys/class/typec/port0/data_role", "[host] device\n")
        _write(self.root, "/sys/class/typec/port0/power_role", "source [sink]\n")
        _write(self.root, "/sys/class/typec/port0/power_operation_mode", "usb_power_delivery\n")
        _write(self.root, "/sys/class/typec/port0/usb_power_delivery_revision", "3.1\n")
        _write(self.root, "/sys/bus/thunderbolt/devices/domain0/security", "none\n")

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_usb_typec_pd_and_tb_pass(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["usb"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["usb"]["hv_state"], "working")
        self.assertEqual(doc["cells"]["usb-pd"]["status"], "pass")
        by = {c["name"]: c for c in doc["suites"]["usb"]["checks"]}
        self.assertEqual(by["usb.thunderbolt"]["level"], "pass")

    def test_all_device_role_dual_role_ports_pass_without_root_hub(self):
        for f in ("idVendor", "idProduct", "speed"):
            os.unlink(os.path.join(self.root, "sys/bus/usb/devices/usb1", f))
        os.rmdir(os.path.join(self.root, "sys/bus/usb/devices/usb1"))
        _write(self.root, "/sys/class/typec/port0/data_role", "host [device]\n")
        drv_link = os.path.join(self.root, "sys/bus/platform/devices/382280000.usb/driver")
        os.makedirs(os.path.dirname(drv_link), exist_ok=True)
        os.symlink("/sys/bus/platform/drivers/dwc3", drv_link)
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["usb"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        by = {c["name"]: c for c in doc["suites"]["usb"]["checks"]}
        self.assertEqual(by["usb.controllers"]["level"], "pass")
        self.assertIn("device role", by["usb.controllers"]["reason"])

    def test_non_tb_mac_skips_thunderbolt_cleanly(self):
        os.unlink(os.path.join(self.root, "sys/bus/thunderbolt/devices/domain0/security"))
        os.rmdir(os.path.join(self.root, "sys/bus/thunderbolt/devices/domain0"))
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["usb"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        by = {c["name"]: c for c in doc["suites"]["usb"]["checks"]}
        self.assertEqual(by["usb.thunderbolt"]["level"], "skip")


if __name__ == "__main__":
    unittest.main()
