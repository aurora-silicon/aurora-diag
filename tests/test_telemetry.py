# SPDX-License-Identifier: MIT
"""Tests for opt-in device qualification telemetry upload in aurora-diag."""

import contextlib
import gzip
import http.server
import io
import json
import os
import sys
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

from aurora_diag import cli, privacy, status, telemetry  # noqa: E402


def _sample_status_doc():
    return {
        "schema": "aurora-diag/status",
        "version": 1,
        "generated": "2026-12-13T12:00:00Z",
        "machine": {
            "board": "apple,j714s",
            "model": "Apple MacBook Pro (14-inch, M5 Pro)",
            "soc": "t6050",
            "hostname": "alice-mbp",
        },
        "software": {
            "distro": "Fedora Linux 44 (Aurora)",
            "kernel": {
                "release": "7.3.0-aurora",
                "build": "#1 SMP PREEMPT",
                "package": "kernel-aurora-7.3.0",
                "fleet": "fleet70",
                "tainted": 0,
                "uptime_s": 420,
            },
            "boot_chain": {"aura": "1.0.0b20"},
            "chosen": {},
            "mesa": {"version": "26.1.0"},
            "aurora_diag": "0.1.0",
        },
        "hardware": [
            {
                "key": "ane",
                "block": "ANE (Neural Engine)",
                "state": "works",
                "reported": True,
                "working": True,
                "firmware": "17.1",
                "detail": "1/1 bound (ane)",
            },
            {
                "key": "Wi-Fi wld0",
                "block": "Wi-Fi",
                "state": "partial",
                "reported": True,
                "working": False,
                "detail": "connected to HomeNet 192.168.1.50 aa:bb:cc:dd:ee:ff /home/alice serial M24Q34P403",
            },
        ],
        "apis": {"vulkan": {"driver": "honeykrisp"}},
        "services": [
            {
                "unit": "fprintd.service",
                "level": "ok",
                "detail": "active/running 58d61ca5-eb6c-4c7c-aefe-e01e3339b333",
            }
        ],
        "counts": {"works": 1, "partial": 1},
        "euid": 1000,
        "elapsed_s": 0.42,
    }


class TelemetryUploadTest(unittest.TestCase):
    def test_build_status_event_redacts_personal_data_and_drops_euid(self):
        red = privacy.Redactor(
            names=["alice"],
            hosts=["alice-mbp"],
            secrets=["M24Q34P403"],
            ssids=["HomeNet"],
            uuids=True,
        )
        event, encoded = telemetry.build_status_event(_sample_status_doc(), redactor=red)
        text = encoded.decode("utf-8")
        for secret in ("alice-mbp", "/home/alice", "M24Q34P403", "HomeNet", "192.168.1.50", "aa:bb:cc:dd:ee:ff", "58d61ca5"):
            self.assertNotIn(secret, text)
        self.assertNotIn('"euid"', text)
        self.assertEqual(event["type"], "device-qualification")
        self.assertEqual(event["schema_version"], 1)
        self.assertEqual(event["source"], "aurora-diag")
        data = event["data"]
        self.assertEqual(data["device"], "j714s")
        self.assertTrue(data["redacted"])
        self.assertEqual(data["results"]["j714s"]["ANE (Neural Engine)"]["state"], "works")
        self.assertEqual(data["results"]["j714s"]["Wi-Fi"]["state"], "partial")

    def test_aurora_hostname_not_redacted_in_kernel_or_distro(self):
        red = privacy.Redactor(hosts=["aurora", "Aurora"])
        self.assertEqual(red("7.3.0-58.fc44.aurora.aarch64"), "7.3.0-58.fc44.aurora.aarch64")
        self.assertEqual(red("Fedora Linux 44 (Aurora)"), "Fedora Linux 44 (Aurora)")

    def test_benign_dcp_afk_unmatched_service_ignored(self):
        from aurora_diag import subsystems
        lines = [
            "apple-dcp 286e00000.dcp: AFK[ep:27]: unable to match service DCPDPDevice on channel 1",
            "apple-dcp 302e00000.dcp: AFK[ep:31]: unable to match service md-manager on channel 1",
        ]
        self.assertIsNone(subsystems._last(lines, ["286e00000.dcp"], ignore_benign=True))
        self.assertIsNone(subsystems._last(lines, ["302e00000.dcp"], ignore_benign=True))
        real = ["apple-dcp 286e00000.dcp: RTKit crashed"]
        self.assertEqual(
            subsystems._last(real, ["286e00000.dcp"], ignore_benign=True),
            "apple-dcp 286e00000.dcp: RTKit crashed",
        )

    def test_rejects_non_https_remote_url(self):
        for bad in (
            "http://example.com/v1/events",
            "https://:443/v1/events",
            "https://user:pass@telemetry.aurorasilicon.org/v1/events",
            "https://telemetry.aurorasilicon.org/v1/events\r\nX-Test: 1",
            "https://telemetry.aurorasilicon.org:99999/v1/events",
            "https://telemetry.aurorasilicon.org:abc/v1/events",
            "",
        ):
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    telemetry.validate_url(bad)
        telemetry.validate_url("https://telemetry.aurorasilicon.org/v1/events")
        telemetry.validate_url("http://127.0.0.1:8787/v1/events")
        telemetry.validate_url("http://[::1]:8787/v1/events")

    def test_post_event_enforces_payload_and_response_bounds(self):
        mode = {"kind": "oversized"}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                kind = mode["kind"]
                if kind == "oversized":
                    body = b'{"ok":true,"pad":"' + (b"x" * (128 * 1024)) + b'"}'
                elif kind == "invalid_json":
                    body = b"not json"
                elif kind == "non_object":
                    body = b"[1,2,3]"
                elif kind == "timeout":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", "64")
                    self.end_headers()
                    import time
                    time.sleep(0.4)
                    return
                else:
                    body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{port}/v1/events"

        with self.assertRaises(ValueError):
            telemetry.post_event(url, b"x" * (telemetry.MAX_PAYLOAD_BYTES + 1))

        for kind in ("oversized", "invalid_json", "non_object"):
            mode["kind"] = kind
            with self.subTest(kind=kind):
                with self.assertRaises(RuntimeError):
                    telemetry.post_event(url, b"{}", timeout=2.0)

        mode["kind"] = "timeout"
        with self.assertRaises(RuntimeError):
            telemetry.post_event(url, b"{}", timeout=0.05)

    def test_cli_status_dry_run_refusal_and_mock_upload(self):
        received = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                if self.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                received.append(json.loads(raw.decode("utf-8")))
                body = json.dumps({"ok": True, "id": "diag-evt-42"}).encode("utf-8")
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        url = f"http://127.0.0.1:{port}/v1/events"
        doc = _sample_status_doc()
        red = privacy.Redactor(["alice"], ["alice-mbp"], ["M24Q34P403"], ["HomeNet"], uuids=True)

        with mock.patch.object(status, "build", return_value=doc), \
                mock.patch.object(privacy, "for_report", return_value=red):
            # Dry run prints envelope JSON and sends nothing.
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = cli.main(["--log", os.devnull, "status", "--upload-dry-run", "--upload-url", url])
            self.assertEqual(rc, 0)
            self.assertEqual(len(received), 0)
            envelope = json.loads(out.getvalue())
            self.assertEqual(envelope["type"], "device-qualification")
            self.assertEqual(envelope["data"]["device"], "j714s")

            # Non-TTY --upload without --yes refuses cleanly and sends nothing.
            out, err = io.StringIO(), io.StringIO()
            with mock.patch("sys.stdin.isatty", return_value=False), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = cli.main(["--log", os.devnull, "status", "--upload", "--upload-url", url])
            self.assertEqual(rc, 2)
            self.assertIn("refusing to upload", err.getvalue())
            self.assertEqual(len(received), 0)

            # Explicit --upload --yes submits gzipped event while preserving status output.
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = cli.main(["--log", os.devnull, "status", "--json", "--upload", "--yes", "--upload-url", url])
            # Sample doc has one partial row -> status exit code is 1.
            self.assertEqual(rc, 1)
            self.assertIn("id=diag-evt-42", err.getvalue())
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0]["type"], "device-qualification")
            self.assertEqual(received[0]["source"], "aurora-diag")
            self.assertEqual(received[0]["data"]["device"], "j714s")


if __name__ == "__main__":
    unittest.main()
