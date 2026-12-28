# SPDX-License-Identifier: MIT
"""Regression tests for report.write, snapshot.load/diff, status._uptime_s, and edid.edid_file."""

import errno
import json
import os
import stat
import tempfile
import unittest
from unittest import mock

from aurora_diag import edid, report, snapshot, status, sysfs


class ReportWriteHardening(unittest.TestCase):
    def _rep(self, board="apple,j413", generated="2026-12-14T15:00:00Z"):
        return {
            "host": "<host>",
            "generated": generated,
            "machine": {"board": board},
            "version": "test",
            "redacted": True,
        }

    def test_write_refuses_symlink_clobber(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(report, "text", lambda r: "text\n"):
            victim = os.path.join(d, "victim.txt")
            with open(victim, "w") as f:
                f.write("DO_NOT_OVERWRITE")
            target = os.path.join(d, "aurora-diag-report-apple-j413-2026-12-14T150000Z.json")
            os.symlink(victim, target)
            with self.assertRaises(OSError) as ctx:
                report.write(self._rep(), d)
            self.assertEqual(ctx.exception.errno, errno.ELOOP)
            with open(victim) as f:
                self.assertEqual(f.read(), "DO_NOT_OVERWRITE")

    def test_write_tightens_preexisting_permissive_file_mode(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(report, "text", lambda r: "text\n"):
            target = os.path.join(d, "aurora-diag-report-apple-j413-2026-12-14T150000Z.json")
            with open(target, "w") as f:
                f.write("stale")
            os.chmod(target, 0o644)
            js, txt = report.write(self._rep(), d)
            for p in (js, txt):
                self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)

    def test_write_sanitizes_path_traversal_in_board_and_generated(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(report, "text", lambda r: "text\n"):
            outdir = os.path.join(root, "out")
            rep = self._rep(board="../../etc/shadow", generated="../../../escape/2026:12:14")
            js, txt = report.write(rep, outdir)
            for p in (js, txt):
                self.assertEqual(os.path.dirname(os.path.abspath(p)), os.path.abspath(outdir))
                self.assertNotIn("..", os.path.basename(p))
                self.assertTrue(os.path.isfile(p))


class SnapshotHardening(unittest.TestCase):
    def test_load_rejects_non_dict_and_bad_versions(self):
        bad_payloads = [
            "[]",
            "null",
            '"hello"',
            json.dumps({"schema": snapshot.SCHEMA, "version": "2"}),
            json.dumps({"schema": snapshot.SCHEMA, "version": True}),
            json.dumps({"schema": snapshot.SCHEMA, "version": 0}),
            json.dumps({"schema": snapshot.SCHEMA, "version": -1}),
            json.dumps({"schema": snapshot.SCHEMA}),
        ]
        with tempfile.TemporaryDirectory() as d:
            for idx, payload in enumerate(bad_payloads):
                p = os.path.join(d, "bad-%d.json" % idx)
                with open(p, "w") as f:
                    f.write(payload)
                with self.assertRaises(ValueError, msg="payload=%r" % (payload,)):
                    snapshot.load(p)

    def test_diff_handles_missing_or_none_gl_extension_count(self):
        a = {
            "kernel": {},
            "firmware": {},
            "subsystems": {},
            "gpu": {"gl": {"gl_core": {"extension_count": None, "path": "native"}}},
        }
        b = {
            "kernel": {},
            "firmware": {},
            "subsystems": {},
            "gpu": {"gl": {"gl_core": {"extension_count": 250, "path": "native"}}},
        }
        ch = snapshot.diff(a, b)
        self.assertTrue(any(c["section"] == "gl" and c["key"] == "gl_core extension_count" for c in ch))

        # Also tolerate missing extension_count key on one side and missing top-level sections
        ch2 = snapshot.diff(
            {"gpu": {"gl": {"gles": {"path": "native"}}}},
            {"gpu": {"gl": {"gles": {"extension_count": 120, "path": "native"}}}},
        )
        self.assertTrue(any(c["section"] == "gl" and c["key"] == "gles extension_count" for c in ch2))

    def test_diff_backwards_compatible_with_snapshots_lacking_dt_thermal_facts(self):
        old_snap = {
            "kernel": {},
            "firmware": {},
            "subsystems": {},
            "inventory": {"thermal": {"fans": 1, "zones": ["macsmc_soc_die"], "cooling": [], "temp_channels": 10}},
        }
        new_snap = {
            "kernel": {},
            "firmware": {},
            "subsystems": {},
            "inventory": {"thermal": {"fans": 1, "dt_fans": 1, "zones": ["macsmc_soc_die"],
                                      "dt_zones": [], "cooling": [], "temp_channels": 10}},
        }
        # Diffing old (no dt_fans/dt_zones) vs new produces no spurious inventory changes.
        self.assertEqual(snapshot.diff(old_snap, new_snap), [])
        # When both snapshots have dt_fans/dt_zones, real changes are reported.
        new_snap_changed = {
            "kernel": {},
            "firmware": {},
            "subsystems": {},
            "inventory": {"thermal": {"fans": 1, "dt_fans": 0, "zones": ["macsmc_soc_die"],
                                      "dt_zones": ["cpu-e0-thermal"], "cooling": [], "temp_channels": 10}},
        }
        ch = {c["key"]: c["severity"] for c in snapshot.diff(new_snap, new_snap_changed)}
        self.assertEqual(ch.get("thermal.dt_fans"), "change")
        self.assertEqual(ch.get("thermal.dt_zones"), "change")


class StatusAndEdidHardening(unittest.TestCase):
    def test_software_tolerates_malformed_proc_uptime(self):
        class FakeMachine:
            def firmware(self):
                return {}

        for bad in ("   \n", "not-a-number 1.0\n", "nan 0.0\n", "inf 0.0\n", "-5.0 0.0\n"):
            with mock.patch.object(sysfs, "read", side_effect=lambda p, v=bad: v if p == "/proc/uptime" else None), \
                 mock.patch.object(sysfs, "listdir", return_value=[]), \
                 mock.patch.object(sysfs, "read_int", return_value=0), \
                 mock.patch.object(status, "kernel_package", return_value=None):
                sw = status.software(FakeMachine())
                self.assertEqual(sw["kernel"]["uptime_s"], 0, msg="bad=%r" % (bad,))

    def test_edid_file_caps_read_size(self):
        cap = getattr(edid, "MAX_EDID_BYTES", 256 * 128)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "edid")
            with open(p, "wb") as f:
                f.write(b"\xaa" * (cap + 4096))
            with mock.patch.object(sysfs, "root", lambda path: path):
                data = edid.edid_file(p)
            self.assertEqual(len(data), cap)


if __name__ == "__main__":
    unittest.main()
