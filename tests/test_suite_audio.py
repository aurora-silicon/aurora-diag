# SPDX-License-Identifier: MIT
"""Fixture tests for `aurora-diag suite audio`."""

import os
import tempfile
import unittest
from unittest import mock

from aurora_diag import privacy, services, suite, sysfs
from aurora_diag.machine import Machine


# What services.speakerguardd() says when the gate skipped v2 and nothing else is installed.
STOPPED = {"v2": "inactive", "speakersafetyd": "inactive", "service": "inactive", "k114": "inactive",
           "start": {"v2": "skipped by its condition", "speakersafetyd": "not installed", "service": "not installed",
                     "k114": "not installed"}}


def _write(root, rel, content):
    path = os.path.join(root, rel.lstrip("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(content, bytes) else "w") as f:
        f.write(content)


class SuiteAudioTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._old_root = sysfs.ROOT
        sysfs.ROOT = self.root
        _write(self.root, "/proc/device-tree/compatible", b"apple,j616s\x00apple,t6040\x00apple,arm-platform\x00")
        _write(self.root, "/proc/device-tree/model", b"Apple MacBook Pro (16-inch, M4 Pro)\x00")
        _write(self.root, "/proc/asound/card0/id", "AppleJ616\n")
        _write(self.root, "/proc/asound/pcm",
               "00-00: hpai : HQAI (High Quality Array Interface) : capture 1\n"
               "00-01: Jack : Headphone Jack : playback 1\n"
               "00-02: Speakers : Apple Speakers : playback 1\n")

    def tearDown(self):
        sysfs.ROOT = self._old_root
        self._tmp.cleanup()

    def test_audio_read_only_with_sgv2_active(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        sg = dict(STOPPED, v2="active", v2_graph="pass", v2_amps="6")
        with mock.patch.object(services, "speakerguardd", return_value=sg):
            doc = suite.run_suites(m, names=["audio"], redactor=red)
        self.assertEqual(doc["result"], "pass")
        self.assertEqual(doc["mode"], "read-only")
        by = {c["name"]: c for c in doc["suites"]["audio"]["checks"]}
        self.assertEqual(by["audio.speakerguardd_v2"]["level"], "pass")
        self.assertEqual(by["audio.playback"]["level"], "skip")
        self.assertEqual(by["audio.mics"]["level"], "pass")
        self.assertEqual(by["audio.headphones"]["level"], "pass")

    def test_missing_alsa_cards_fail_speaker_cell_even_when_guard_passes(self):
        os.rename(os.path.join(self.root, "proc/asound"), os.path.join(self.root, "proc/asound.old"))
        for state, level in (("active", "pass"), ("inactive", "warn")):
            with self.subTest(state=state), \
                 mock.patch.object(services, "speakerguardd", return_value=dict(STOPPED, v2=state)):
                red = privacy.Redactor([], [], [], [], uuids=True)
                doc = suite.run_suites(Machine(), names=["audio"], redactor=red)
                audio = doc["suites"]["audio"]
                by = {c["name"]: c for c in audio["checks"]}
                self.assertEqual(by["audio.cards"]["level"], "fail")
                self.assertEqual(by["audio.speakerguardd_v2"]["level"], level)
                self.assertEqual(doc["exit"], 2)
                for cell in (audio["cells"]["speakers"], doc["cells"]["speakers"]):
                    self.assertEqual(cell["status"], "fail")
                    self.assertEqual(cell["hv_state"], "broken")
                    self.assertEqual(cell["summary"], by["audio.cards"]["reason"])

    def test_audio_detects_headphone_jack_via_input_event(self):
        _write(self.root, "/proc/asound/pcm",
               "00-00: hpai : HQAI : capture 1\n"
               "00-01: Speakers : Apple Speakers : playback 1\n")
        _write(self.root, "/sys/class/input/event4/device/name", "AppleJ413 Headphone Jack\n")
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        sg = dict(STOPPED, v2="active", v2_graph="pass", v2_amps="4")
        with mock.patch.object(services, "speakerguardd", return_value=sg):
            doc = suite.run_suites(m, names=["audio"], redactor=red)
        by = {c["name"]: c for c in doc["suites"]["audio"]["checks"]}
        self.assertEqual(by["audio.headphones"]["level"], "pass")
        self.assertIn("Headphone Jack", by["audio.headphones"]["reason"])

    def test_audio_refuses_audible_without_owner_allow(self):
        m = Machine()
        red = privacy.Redactor([], [], [], [], uuids=True)
        sg = dict(STOPPED, v2="active", v2_graph="pass", v2_amps="6")
        with mock.patch.object(services, "speakerguardd", return_value=sg):
            doc = suite.run_suites(m, names=["audio"], options={"audible": True, "owner_allow_audible": False}, redactor=red)
        by = {c["name"]: c for c in doc["suites"]["audio"]["checks"]}
        self.assertEqual(by["audio.playback"]["level"], "warn")
        self.assertIn("refused", by["audio.playback"]["reason"])
        self.assertEqual(doc["cells"]["speakers"]["hv_state"], "partial")

    def test_audible_opt_in_is_not_playback_evidence(self):
        opts = {"audible": True, "owner_allow_audible": True}
        for sg, level, state in (
            (dict(v2="active", v2_graph="pass"), "skip", "partial"),
            (dict(v2="active", v2_graph=None), "fail", "partial"),
            (dict(v2="active", v2_graph="fail"), "fail", "partial"),
            (dict(v2="active", v2_graph="pass", speakersafetyd="active"), "fail", "broken"),
            # v2 leaves its graph file behind when it stops, so "pass" alone proves nothing.
            (dict(v2_graph="pass"), "fail", "partial"),
            (dict(v2="activating", v2_graph="pass"), "fail", "partial"),
            (dict(v2="failed", v2_graph="pass"), "fail", "broken"),
            (dict(v2=None, v2_graph="pass"), "fail", "partial"),
            (dict(speakersafetyd="active", v2_graph="pass"), "fail", "partial"),
            (dict(service="active", v2_graph="pass"), "fail", "partial"),
            (dict(k114="active", v2_graph="pass"), "fail", "partial"),
        ):
            with self.subTest(sg=sg), \
                 mock.patch.object(services, "speakerguardd", return_value=dict(STOPPED, **sg)):
                red = privacy.Redactor([], [], [], [], uuids=True)
                doc = suite.run_suites(Machine(), names=["audio"], options=opts, redactor=red)
                by = {c["name"]: c for c in doc["suites"]["audio"]["checks"]}
                self.assertEqual(by["audio.playback"]["level"], level)
                self.assertEqual(doc["cells"]["speakers"]["hv_state"], state)
                self.assertTrue(doc["cells"]["speakers"]["passive"])

    def test_unit_re_matches_speakerguardd_v2(self):
        self.assertIsNotNone(services.UNIT_RE.match("speakerguardd-v2.service"))
        self.assertIsNotNone(services.UNIT_RE.match("speakerguardd-v2-sleep.service"))


if __name__ == "__main__":
    unittest.main()
