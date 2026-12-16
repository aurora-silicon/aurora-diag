# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite media`."""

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


def _symlink_in_root(root, rel_link, rel_target):
    link = os.path.join(root, rel_link.lstrip("/"))
    target = os.path.join(root, rel_target.lstrip("/"))
    os.makedirs(os.path.dirname(link), exist_ok=True)
    os.makedirs(target, exist_ok=True)
    os.symlink(target, link)


class SuiteMediaTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        sysfs.ROOT = self.root
        _write(self.root, "/proc/device-tree/compatible", b"apple,j713\x00apple,t8132\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Air (13-inch, M4)\x00")
        for idx, name, drv in (
            (10, "apple-jpeg", "apple-jpeg"),
            (12, "apple-prores", "apple-prores"),
            (14, "avd", "avd"),
            (17, "apple-ave", "apple-ave"),
            (19, "apple-scaler", "apple-scaler"),
        ):
            _write(self.root, "/sys/class/video4linux/video%d/name" % idx, name + "\n")
            _symlink_in_root(
                self.root,
                "/sys/class/video4linux/video%d/device/driver" % idx,
                "/sys/bus/platform/drivers/" + drv,
            )
        _symlink_in_root(self.root, "/sys/bus/platform/devices/500000000.ane/driver", "/sys/bus/platform/drivers/ane_t6021")
        _write(self.root, "/sys/class/accel/accel0/dev", "261:0\n")

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_all_media_blocks_and_av1_pass(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        v4l_out = (
            "\t[0]: 'S265' (HEVC Parsed Slice Data, compressed)\n"
            "\t[1]: 'S264' (H.264 Parsed Slice Data, compressed)\n"
            "\t[2]: 'VP9F' (VP9 Frame, compressed)\n"
            "\t[3]: 'AV1F' (AV1 Frame, compressed)\n"
        )
        ane_fake = {"devices": [{"driver": "ane_t6021", "node": "/dev/accel/accel0"}], "dt_nodes": []}
        with mock.patch("aurora_diag.ane.collect", return_value=ane_fake), \
             mock.patch.object(suite, "run_cmd", return_value=(0, v4l_out, "", None)):
            doc = suite.run_suites(m, names=["media"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        for cid in ("ane", "video", "av1", "video-enc", "jpeg", "prores", "scaler"):
            self.assertEqual(doc["cells"][cid]["status"], "pass", cid)

    def test_no_av1_and_no_prores_handled_cleanly(self):
        os.unlink(os.path.join(self.root, "sys/class/video4linux/video12/device/driver"))
        os.unlink(os.path.join(self.root, "sys/class/video4linux/video12/name"))
        os.rmdir(os.path.join(self.root, "sys/class/video4linux/video12/device"))
        os.rmdir(os.path.join(self.root, "sys/class/video4linux/video12"))
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        v4l_out = "\t[0]: 'S264' (H.264)\n\t[1]: 'S265' (HEVC)\n"
        ane_fake = {"devices": [{"driver": "ane_t6021", "node": "/dev/accel/accel0"}], "dt_nodes": []}
        with mock.patch("aurora_diag.ane.collect", return_value=ane_fake), \
             mock.patch.object(suite, "run_cmd", return_value=(0, v4l_out, "", None)):
            doc = suite.run_suites(m, names=["media"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["av1"]["hv_state"], "untested")
        self.assertEqual(doc["cells"]["prores"]["hv_state"], "na")


if __name__ == "__main__":
    unittest.main()
