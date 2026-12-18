# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite sleep`."""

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


class SuiteSleepTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        sysfs.ROOT = self.root
        _write(self.root, "/proc/device-tree/compatible", b"apple,j616s\x00apple,t6040\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (16-inch, M4 Pro)\x00")
        _write(self.root, "/sys/power/state", "freeze mem\n")
        _write(self.root, "/sys/power/mem_sleep", "[s2idle] deep\n")
        _write(self.root, "/sys/power/suspend_stats/success", "2\n")
        _write(self.root, "/sys/power/suspend_stats/fail", "0\n")
        _write(self.root, "/sys/class/rtc/rtc0/name", "macsmc-rtc\n")
        _write(self.root, "/sys/class/rtc/rtc1/name", "apple-pmu-rtc\n")
        _write(self.root, "/sys/class/rtc/rtc1/wakealarm", "\n")
        _write(self.root, "/dev/rtc1", "")

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_sleep_read_only_finds_pmu_rtc_by_name_and_skips_transition(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        with mock.patch.object(suite, "run_cmd") as mcmd:
            doc = suite.run_suites(m, names=["sleep"], redactor=red)
        mcmd.assert_not_called()
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["mode"], "read-only")
        by = {c["name"]: c for c in doc["suites"]["sleep"]["checks"]}
        self.assertEqual(by["sleep.wake_rtc"]["level"], "pass")
        self.assertIn("rtc1", by["sleep.wake_rtc"]["reason"])
        self.assertEqual(by["sleep.transition"]["level"], "skip")
        self.assertEqual(doc["cells"]["s2idle"]["status"], "pass")
        self.assertEqual(doc["cells"]["deep-sleep"]["status"], "pass")
        self.assertTrue(doc["cells"]["s2idle"]["passive"])

    def test_sleep_missing_deep_marks_deep_untested(self):
        _write(self.root, "/sys/power/mem_sleep", "[s2idle]\n")
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        doc = suite.run_suites(m, names=["sleep"], redactor=red)
        self.assertEqual(doc["cells"]["s2idle"]["status"], "pass")
        self.assertEqual(doc["cells"]["deep-sleep"]["hv_state"], "untested")

    def test_sleep_timeout_budget_covers_rtcwake(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        seen_timeouts = []
        real_timed = suite.timed

        def capture_timed(fn, timeout, *args):
            seen_timeouts.append(timeout)
            return real_timed(fn, timeout, *args)

        def fake_rtcwake(cmd, timeout=5.0, env=None):
            _write(self.root, "/sys/power/suspend_stats/success", "3\n")
            return 0, "", "", None

        with mock.patch.object(suite, "timed", side_effect=capture_timed), \
             mock.patch.object(suite, "run_cmd", side_effect=fake_rtcwake), \
             mock.patch("os.geteuid", return_value=0):
            doc = suite.run_suites(
                m,
                names=["sleep"],
                options={"sleep": True, "sleep_mode": "s2idle", "sleep_seconds": 30},
                redactor=red,
            )

        self.assertEqual(len(seen_timeouts), 1)
        # rtcwake uses seconds + 45 (75s here); the suite wrapper must exceed it.
        self.assertGreater(seen_timeouts[0], 30 + 45)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["cells"]["s2idle"]["hv_state"], "working")

    def test_sleep_rejects_nonpositive_seconds(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        with mock.patch.object(suite, "run_cmd") as mcmd, \
             mock.patch("os.geteuid", return_value=0):
            doc = suite.run_suites(
                m,
                names=["sleep"],
                options={"sleep": True, "sleep_mode": "s2idle", "sleep_seconds": 0},
                redactor=red,
            )
        mcmd.assert_not_called()
        by = {c["name"]: c for c in doc["suites"]["sleep"]["checks"]}
        self.assertEqual(by["sleep.transition"]["level"], "fail")


if __name__ == "__main__":
    unittest.main()
