# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite camera`."""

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


def _symlink(root, rel, target):
    path = os.path.join(root, rel.lstrip("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    os.symlink(target, path)


class SuiteCameraTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        sysfs.ROOT = self.root

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_camera_isp_and_v4l2_enumerates_read_only(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j616s\x00apple,t6040\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (16-inch, M4 Pro)\x00")
        _write(self.root, "/sys/firmware/devicetree/base/soc/isp@22c000000/status", b"okay\x00")
        _symlink(self.root, "/sys/bus/platform/devices/22c000000.isp/driver", "/sys/bus/platform/drivers/apple-isp")
        _write(self.root, "/sys/class/video4linux/video0/name", "Apple ISP Capture\n")
        _symlink(self.root, "/sys/class/video4linux/video0/device/driver", "/sys/bus/platform/drivers/apple-isp")
        _write(self.root, "/dev/video0", "")

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["camera"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["camera"]["status"], "pass")
        self.assertTrue(doc["cells"]["camera"]["passive"])

    def test_desktop_without_isp_marks_camera_na(self):
        _write(self.root, "/proc/device-tree/compatible", b"apple,j473\x00apple,t8112\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple Mac mini (M2, 2023)\x00")

        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["camera"], redactor=red)
        self.assertEqual(doc["result"], "skip")
        self.assertEqual(doc["exit"], 0)
        self.assertEqual(doc["cells"]["camera"]["hv_state"], "na")


if __name__ == "__main__":
    unittest.main()
