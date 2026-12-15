# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite touchid`."""

import json
import os
import tempfile
import unittest
from unittest import mock

from aurora_diag import privacy, services, suite, sysfs
from aurora_diag.machine import Machine


def _write(root, rel, content):
    path = os.path.join(root, rel.lstrip("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(content, bytes) else "w") as f:
        f.write(content)


def _symlink(root, rel, target):
    path = os.path.join(root, rel.lstrip("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    os.symlink(target, path)


class SuiteTouchIdTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        sysfs.ROOT = self.root

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_laptop_sep_and_touchid_present_no_username_leak(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j616s\x00apple,t6040\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (16-inch, M4 Pro)\x00")
        _write(self.root, "/sys/firmware/devicetree/base/soc/sep@240000000/status", b"okay\x00")
        _symlink(self.root, "/sys/bus/platform/devices/240000000.sep/driver", "/sys/bus/platform/drivers/apple_sep")
        _write(self.root, "/dev/sep-bio", "")
        _write(self.root, "/var/lib/fprint/alice/0/print1", "x")
        _write(self.root, "/var/lib/aurora-sep.state", "ok")
        _write(self.root, "/etc/pam.d/sudo", "auth sufficient pam_fprintd.so\n")

        m = Machine()
        red = privacy.Redactor(["alice"], [], [], [], uuids=True)
        fake_units = [{
            "unit": "fprintd.service", "active": "inactive", "load": "loaded",
            "enabled": "static", "result": "success", "bus_activatable": True, "active_sockets": [],
        }]
        with mock.patch.object(services, "system_units", return_value=fake_units):
            doc = suite.run_suites(m, names=["touchid"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["sep"]["hv_state"], "working")
        self.assertEqual(doc["cells"]["touchid-internal"]["status"], "pass")
        self.assertNotIn("alice", json.dumps(doc))

    def test_desktop_has_sep_but_touchid_internal_na(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j473\x00apple,t8112\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple Mac mini (M2, 2023)\x00")
        _symlink(self.root, "/sys/bus/platform/devices/240000000.sep/driver", "/sys/bus/platform/drivers/apple_sep")

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        with mock.patch.object(services, "system_units", return_value=[]):
            doc = suite.run_suites(m, names=["touchid"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["sep"]["hv_state"], "working")
        self.assertEqual(doc["cells"]["touchid-internal"]["hv_state"], "na")


if __name__ == "__main__":
    unittest.main()
