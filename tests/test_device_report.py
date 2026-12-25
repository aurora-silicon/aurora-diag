# SPDX-License-Identifier: MIT
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aurora_diag import cli, device_report, sysfs
from aurora_diag.machine import Machine


class DeviceReportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(sysfs, "ROOT", tmp.name))
        self.put("proc/device-tree/compatible", "apple,j293\0apple,t8103\0apple,arm-platform\0")
        self.put("proc/sys/kernel/osrelease", "7.3.0-private")

    def put(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)

    def test_scope_and_privacy(self):
        for name in ("possible", "present", "online"):
            self.put("sys/devices/system/cpu/" + name, "0-7")
        self.put("sys/class/drm/card1-eDP-1/status", "connected")
        self.put("sys/class/drm/card1-eDP-1/enabled", "enabled")
        self.put("sys/block/nvme0n1/stat", "4 0 7 0 4 0 8")
        self.put("sys/class/net/private/operstate", "up")
        self.put("sys/class/net/private/phy80211/index", "1")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["device-report", "--json", "--log", "/dev/null"]), 0)
        doc = json.loads(out.getvalue())
        self.assertNotIn("private", out.getvalue())
        self.assertEqual(set(doc["results"]["j293"]), {"Boot", "All CPU cores", "Internal display"})
        self.assertIn("Secure Enclave", doc["unverified"])
        self.assertNotIn("Ray tracing", doc["unverified"])
        self.assertNotIn("ProRes encoding", doc["unverified"])
        self.assertIn("Sleep / resume", doc["unverified"])
        self.put("sys/devices/system/cpu/online", "0-6")
        self.assertIsNone(device_report.cores())

    def test_reject_missing_board_and_do_not_leak_errors(self):
        with patch("aurora_diag.device_report.timed", return_value=(None, "private")):
            self.assertNotIn("private", json.dumps(device_report.live(Machine())))
        self.put("proc/device-tree/compatible", "apple,j000\0apple,arm-platform\0")
        with self.assertRaises(ValueError):
            device_report.live(Machine())

    def test_offline(self):
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("PyYAML unavailable")
        row = {"state": "working", "date": "2026-12-08", "note": "Three cycles",
               "evidence": "https://example.org/receipt"}
        self.put("status/j293.yml", json.dumps({"features": {
            "deep-sleep": row, "gpu": dict(row, evidence=None),
            "wifi": dict(row, state="untested"), "hdmi-out": row,
            "nvme": dict(row, state="broken", evidence=None, issue="https://example.org/bug"),
        }}))
        self.put("site.json", '{"results":{"j293":{"Internal storage":{"state":"works"}}}}')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["--log", "/dev/null", "device-report", "--device", "j293",
                                       "--validation", str(self.root), "--compare", str(self.root / "site.json")]), 0)
        doc = json.loads(out.getvalue())
        self.assertEqual(set(doc["results"]["j293"]), {"Sleep / resume", "Internal storage"})
        self.assertEqual(doc["differences"]["Internal storage"], {"site": "works", "observed": "none"})
        self.assertIn("Wi-Fi", doc["unverified"])
        self.assertNotIn("Boot", doc["results"]["j293"])
        with self.assertRaises(ValueError):
            device_report.recorded("../j293", self.root)
