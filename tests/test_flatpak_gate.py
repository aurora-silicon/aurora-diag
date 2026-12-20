# SPDX-License-Identifier: MIT
import json
import subprocess
import unittest
from unittest import mock

from aurora_diag import flatpak_gate as gate, privacy


@mock.patch.object(gate.os, "geteuid", return_value=1000)
class FlatpakTests(unittest.TestCase):
    def run_probe(self, ref="org.example.Game", **updates):
        doc = dict(aurora_egl=True, aurora_gallium=True, aurora_glx=True, aurora_gbm=True,
                   gl_core={"renderer": "Apple GPU"}, gles={"renderer": "Apple GPU"})
        doc.update(updates)
        with mock.patch.object(gate.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, json.dumps(doc).encode())
            result = gate.gate_flatpak(None, ref, redactor=privacy.Redactor())
        return result, run

    def test_checks_sandbox_without_granting_app_permissions(self, uid):
        doc, run = self.run_probe()
        self.assertEqual(doc["exit"], 0)
        args = run.call_args.args[0]
        self.assertNotIn("--device=dri", args)
        self.assertNotIn("env", run.call_args.kwargs)
        self.assertIn(b"eglInitialize", run.call_args.kwargs["input"])
        doc, run = self.run_probe("org.freedesktop.Platform//25.08")
        self.assertEqual(doc["exit"], 0)
        self.assertIn("--device=dri", run.call_args.args[0])

    def test_aurora_agx_renderer(self, uid):
        for renderer, expected in (("aurora-agx", 0), ("aurora-agx (llvmpipe)", 2)):
            self.assertEqual(self.run_probe(gles={"renderer": renderer})[0]["exit"], expected)

    def test_software_or_stock_mesa_fails(self, uid):
        for update in (dict(gl_core={"renderer": "llvmpipe"}), dict(gles=None),
                       dict(aurora_gallium=False), dict(aurora_egl=False),
                       dict(aurora_gbm=False), dict(aurora_glx=False)):
            with self.subTest(update=update):
                self.assertEqual(self.run_probe(**update)[0]["exit"], 2)

    def test_invalid_ref_and_root_never_run(self, uid):
        for ref in ("--env=x.y.z", "../app", "org.test.App --device=dri"):
            self.run_probe(ref)[1].assert_not_called()
        uid.return_value = 0
        self.run_probe()[1].assert_not_called()

    def test_timeout_or_broken_sandbox_fails_closed(self, uid):
        for error in (subprocess.TimeoutExpired("flatpak", 30), ValueError(), FileNotFoundError()):
            with mock.patch.object(gate, "_probe", side_effect=error):
                self.assertEqual(gate.gate_flatpak(None, "org.example.Game")["exit"], 2)
