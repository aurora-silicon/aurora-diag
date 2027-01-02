# SPDX-License-Identifier: MIT
"""Tests for the `aurora-help` user-facing redacted support report command."""

import io
import json
import os
import pwd
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

from aurora_diag import cli, privacy, report  # noqa: E402


def _fake_report(dmesg=None):
    return {
        "tool": "aurora-diag",
        "version": "0.6.0",
        "generated": "2026-12-30T06:00:00Z",
        "host": "alice-macbook",
        "euid": 1000,
        "machine": {
            "board": "apple,j413",
            "model": "Apple MacBook Air (M2, 2022)",
            "compatible": ["apple,j413", "apple,t8112"],
            "firmware": {"iboot": "iBoot-10151"},
        },
        "kernel": {
            "release": "7.4.0-aurora27",
            "version": "#1 SMP PREEMPT",
            "machine": "aarch64",
            "cmdline": "root=UUID=12345678-1234-5678-9abc-def012345678 quiet",
            "tainted": 0,
            "os_release": {"PRETTY_NAME": "Aurora Linux Test"},
        },
        "ane": {"devices": [], "dt_nodes": []},
        "gpu": {"devices": [], "processes": [], "temps": {}, "ready": {"level": "ok", "reason": "ready"}},
        "mesa": {"vulkan_icds": [], "aurora_libraries": {}, "packages": {}},
        "vulkan": {"instance_version": "1.4.363", "devices": []},
        "gl": {"egl": {"version": "1.5"}, "platform": "surfaceless"},
        "summary": {
            "machine": {"board": "apple,j413"},
            "temperatures": {},
        },
        "clocks": {"cpu": [], "dt_ladders": {}, "memory": {"size_bytes": 16 * 2**30, "speed": None}},
        "fans": [],
        "haptics": {"supported": False, "reason": "none"},
        "drivers": {
            "wifi": "connected to MyHomeWiFi 192.168.1.42 aa:bb:cc:dd:ee:ff",
            "userpath": "/home/alice/secret-dir serial C02TESTSERIAL99",
        },
        "dmesg": dmesg if dmesg is not None else {"count": 1, "last": ["wlan0: alice-macbook fe80:0:0:0:1234:5678:9abc:def0"], "firewall_lines": 0},
        "compliance": {},
        "elapsed_s": 0.4,
    }


def _redactor():
    return privacy.Redactor(
        names=["alice"],
        hosts=["alice-macbook"],
        secrets=["C02TESTSERIAL99"],
        ssids=["MyHomeWiFi"],
        uuids=True,
    )


class AuroraHelpCliTests(unittest.TestCase):
    def _run_help(self, argv, dmesg=None):
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(report, "build", return_value=_fake_report(dmesg=dmesg)), \
             mock.patch.object(privacy, "for_report", return_value=_redactor()), \
             redirect_stdout(out), redirect_stderr(err):
            rc = cli.main_help(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_default_writes_redacted_files_and_prints_paths(self):
        with tempfile.TemporaryDirectory() as d:
            log_file = os.path.join(d, "log.jsonl")
            rc, out, err = self._run_help(["--log", log_file, "-o", d])
            self.assertEqual(rc, 0, msg=err)
            self.assertEqual(err, "")
            self.assertIn("Aurora support report written (personal data removed):", out)
            self.assertIn("Text (attach this):", out)
            self.assertNotIn("Kernel errors and warnings", out)

            txt_path = os.path.join(d, "aurora-diag-report-apple-j413-2026-12-30T060000Z.txt")
            json_path = os.path.join(d, "aurora-diag-report-apple-j413-2026-12-30T060000Z.json")
            self.assertIn(txt_path, out)
            self.assertIn(json_path, out)

            for p in (txt_path, json_path):
                self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
                with open(p) as f:
                    content = f.read()
                for secret in (
                    "alice-macbook",
                    "/home/alice",
                    "C02TESTSERIAL99",
                    "MyHomeWiFi",
                    "192.168.1.42",
                    "aa:bb:cc:dd:ee:ff",
                    "fe80:0:0:0:1234:5678:9abc:def0",
                    "12345678-1234-5678-9abc-def012345678",
                ):
                    self.assertNotIn(secret, content, msg="%s leaked in %s" % (secret, p))

            with open(json_path) as f:
                doc = json.load(f)
            self.assertTrue(doc["redacted"])
            self.assertEqual(doc["host"], "<host>")
            self.assertEqual(doc["machine"]["board"], "apple,j413")
            self.assertEqual(doc["kernel"]["release"], "7.4.0-aurora27")

    def test_stdout_and_json_modes_skip_writing_without_output_flag(self):
        with tempfile.TemporaryDirectory() as d:
            log_file = os.path.join(d, "log.jsonl")
            prev = os.getcwd()
            try:
                os.chdir(d)
                rc, out, err = self._run_help(["--log", log_file, "--stdout"])
                self.assertEqual(rc, 0, msg=err)
                self.assertIn("aurora-diag report", out)
                self.assertNotIn("alice-macbook", out)
                self.assertEqual([f for f in os.listdir(d) if f.startswith("aurora-diag-report-")], [])

                rc, out, err = self._run_help(["--log", log_file, "--json"])
                self.assertEqual(rc, 0, msg=err)
                doc = json.loads(out)
                self.assertTrue(doc["redacted"])
                self.assertEqual(doc["host"], "<host>")
                self.assertEqual([f for f in os.listdir(d) if f.startswith("aurora-diag-report-")], [])

                outdir = os.path.join(d, "sub")
                rc, out, err = self._run_help(["--log", log_file, "--json", "-o", outdir])
                self.assertEqual(rc, 0)
                self.assertTrue(json.loads(out)["redacted"])
                self.assertIn("written:", err)
                self.assertEqual(len(os.listdir(outdir)), 2)
            finally:
                os.chdir(prev)

    def test_dmesg_permission_error_prints_sudo_hint_for_non_root(self):
        with tempfile.TemporaryDirectory() as d:
            log_file = os.path.join(d, "log.jsonl")
            with mock.patch("os.geteuid", return_value=1000):
                rc, out, _ = self._run_help(
                    ["--log", log_file, "-o", d],
                    dmesg={"error": "dmesg: read kernel buffer failed: Operation not permitted"},
                )
            self.assertEqual(rc, 0)
            self.assertIn("sudo aurora-help", out)

            with mock.patch("os.geteuid", return_value=0):
                rc, out, _ = self._run_help(
                    ["--log", log_file, "-o", d],
                    dmesg={"error": "dmesg failed"},
                )
            self.assertEqual(rc, 0)
            self.assertNotIn("sudo aurora-help", out)

    def test_unwritable_output_path_exits_2(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = os.path.join(d, "not-a-dir")
            with open(blocker, "w") as f:
                f.write("x")
            log_file = os.path.join(d, "log.jsonl")
            rc, _, err = self._run_help(["--log", log_file, "-o", blocker])
            self.assertEqual(rc, 2)
            self.assertIn("aurora-help:", err)

    def test_help_output_target_falls_back_to_home_when_cwd_readonly(self):
        with tempfile.TemporaryDirectory() as home:
            with mock.patch("os.geteuid", return_value=1000), \
                 mock.patch("os.getcwd", return_value="/"), \
                 mock.patch("os.access", side_effect=lambda p, m: p == home), \
                 mock.patch("os.path.expanduser", return_value=home):
                outdir, owner = report.help_output_target()
            self.assertEqual(outdir, home)
            self.assertIsNone(owner)

    def test_sudo_owner_and_fchown_guard(self):
        fake_pw = pwd.struct_passwd(("alice", "x", 1000, 1000, "Alice", "/home/alice", "/bin/bash"))
        with tempfile.TemporaryDirectory() as d:
            st_alice = mock.Mock(st_uid=1000, st_mode=stat.S_IFDIR | 0o700)
            st_root = mock.Mock(st_uid=0, st_mode=stat.S_IFDIR | 0o755)
            with mock.patch.dict(os.environ, {"SUDO_USER": "alice"}, clear=False), \
                 mock.patch("os.geteuid", return_value=0), \
                 mock.patch("pwd.getpwnam", return_value=fake_pw), \
                 mock.patch("pwd.getpwuid", return_value=fake_pw):
                self.assertEqual(report.sudo_owner(), (1000, 1000))

                with mock.patch("os.getcwd", return_value="/etc"), \
                     mock.patch("os.path.isdir", return_value=True), \
                     mock.patch("os.stat", side_effect=lambda p: st_alice if p == "/home/alice" else st_root):
                    outdir, owner = report.help_output_target()
                self.assertEqual((outdir, owner), ("/home/alice", (1000, 1000)))

            # report.write only calls fchown when outdir is owned by uid
            rep = _fake_report()
            with mock.patch("os.geteuid", return_value=0), \
                 mock.patch("os.stat", return_value=st_alice), \
                 mock.patch("os.fchown") as fchown:
                report.write(rep, d, owner=(1000, 1000))
                self.assertEqual(fchown.call_count, 2)
                for call in fchown.call_args_list:
                    self.assertEqual(call.args[1:], (1000, 1000))

            with mock.patch("os.geteuid", return_value=0), \
                 mock.patch("os.stat", return_value=st_root), \
                 mock.patch("os.fchown") as fchown:
                report.write(rep, d, owner=(1000, 1000))
                fchown.assert_not_called()

    def test_bin_aurora_help_and_make_install(self):
        bin_path = os.path.join(REPO, "bin", "aurora-help")
        r = subprocess.run([bin_path, "--help"], capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0, msg=r.stderr)
        self.assertIn("usage: aurora-help", r.stdout)

        r = subprocess.run([bin_path, "--version"], capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0, msg=r.stderr)
        self.assertIn("aurora-diag ", r.stdout)

        with tempfile.TemporaryDirectory() as dest:
            r = subprocess.run(["make", "install", "DESTDIR=" + dest, "PREFIX=/usr"],
                               cwd=REPO, capture_output=True, text=True, timeout=15)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            installed = os.path.join(dest, "usr", "bin", "aurora-help")
            self.assertTrue(os.path.isfile(installed))
            self.assertTrue(os.access(installed, os.X_OK))
            r = subprocess.run([installed, "--help"], capture_output=True, text=True, timeout=10)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertIn("usage: aurora-help", r.stdout)


if __name__ == "__main__":
    unittest.main()
