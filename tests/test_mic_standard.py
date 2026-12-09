# SPDX-License-Identifier: MIT
"""mic-standard against fake /proc/asound, device trees and PipeWire dumps
shaped like real Macs before and after the built-in microphone standard."""

import json
import os
import sys
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from aurora_diag import micstandard as ms  # noqa: E402


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())


class Fake:
    def __init__(self, t, card="AppleJ615Mic", short="MacBook Air Microphones", driver="aop_audio",
                 pcms=((0, "hpai", "HQAI (High Quality Array Interface)"), (1, "lpai", "LPMic (Low-Power Microphone)")),
                 chassis="J615", mic=True, indicators=True):
        self.proc, self.dt = os.path.join(t, "proc"), os.path.join(t, "dt")
        write(os.path.join(self.proc, "cards"),
              " 0 [%-15s]: %s - %s\n                      %s\n 1 [AppleJ615      ]: macaudio - MacBook Air J615\n"
              "                      MacBook Air J615\n" % (card, driver, short, short))
        for dev, pid, name in pcms:
            write(os.path.join(self.proc, card, "pcm%dc" % dev, "info"), "card: 0\ndevice: %d\nid: %s\nname: %s\n" % (dev, pid, name))
        write(os.path.join(self.dt, "model"), b"Apple MacBook Air (15-inch, M3, 2024)\0")
        if mic:
            a = os.path.join(self.dt, "soc", "aop@2a6400000", "audio")
            write(os.path.join(a, "apple,chassis-name"), chassis.encode() + b"\0")
            write(os.path.join(a, "apple,machine-kind"), b"MacBook Air\0")
            write(os.path.join(a, "dma-names"), b"dma\0")
            if indicators:
                for p in ("apple,hpai-indicator", "apple,lpai-indicator"):
                    write(os.path.join(a, p), b"\0\0\0\x4d")


def pw(sources, default=None):
    return lambda user: (sources, default)


GOOD = [
    {"node.name": "sgv2.mic.j615", "node.description": "MacBook Air Microphone", "media.class": "Audio/Source",
     "priority.session": "2005"},
    # the raw array, internal: allowed (not a user source, not the lpai)
    {"node.name": "sgv2.mic.raw.j615", "media.class": "Audio/Source/Internal",
     "api.alsa.path": "hw:CARD=AppleJ615Mic,DEV=0"},
    {"node.name": "alsa_input.usb-headset", "node.description": "USB Headset", "media.class": "Audio/Source"},
]
LPMIC_NODE = {"node.name": "alsa_input.platform-sound.lpai", "node.description": "LPMic (Low-Power Microphone)",
              "media.class": "Audio/Source", "api.alsa.pcm.id": "lpai", "alsa.id": "AppleJ615Mic",
              "api.alsa.path": "hw:AppleJ615Mic,1"}


class MicStandard(unittest.TestCase):
    def run_check(self, fake, sources=GOOD, default="sgv2.mic.j615", comp="hqai:3ch@48000 lpmic:3ch@16000", gate=None,
                  owner=None):
        sysfs = os.path.join(fake.proc, "..", "sys-class-sound")
        if owner is not None:
            write(os.path.join(sysfs, "pcmC0D1c", "capture_privacy_indicator"), owner + "\n")
        orig = ms.components
        ms.components = lambda n, dev="/dev/snd": comp
        try:
            return ms.check(proc=fake.proc, dt=fake.dt, pw=pw(sources, default), gate=gate, sysfs=sysfs)
        finally:
            ms.components = orig

    def failed(self, rows):
        return [i for s, i, d in rows if s == ms.FAIL]

    def test_a_standard_mac_passes(self):
        with tempfile.TemporaryDirectory() as t:
            st, rows = self.run_check(Fake(t))
            self.assertEqual((st, self.failed(rows)), (0, []))

    def test_an_older_kernel_card_fails_on_its_name(self):
        with tempfile.TemporaryDirectory() as t:
            st, rows = self.run_check(Fake(t, card="AppleJ615HPAI", short="MacBook Air J615 HPAI",
                                           pcms=((0, "hpai", "High-Quality Microphone"),)))
            self.assertEqual(st, 1)
            self.assertIn("card id AppleJ615Mic", self.failed(rows))

    def test_a_missing_lpmic_and_a_generic_node_fail(self):
        with tempfile.TemporaryDirectory() as t:
            f = Fake(t, card="AppleK114Mic", short="MacBook Pro Microphones", chassis="K114",
                     pcms=((0, "hpai", "HQAI (High Quality Array Interface)"),))
            generic = [{"node.name": "alsa_input.platform-audio.6.auto.multichannel-input", "media.class": "Audio/Source",
                        "node.description": "Built-in Audio Multichannel", "alsa.id": "AppleK114Mic"}]
            st, rows = self.run_check(f, sources=generic, default=generic[0]["node.name"], comp="hqai:3ch@48000")
            failed = self.failed(rows)
            self.assertEqual(st, 1)
            self.assertTrue(any(i.startswith("device 1") for i in failed))
            self.assertTrue(any(i.startswith("source sgv2.mic.k114") for i in failed))
            self.assertIn("no other source on the microphone card", failed)

    def test_an_lpmic_node_in_pipewire_fails(self):
        with tempfile.TemporaryDirectory() as t:
            st, rows = self.run_check(Fake(t), sources=GOOD + [LPMIC_NODE])
            self.assertIn("no PipeWire node on the low-power microphone", self.failed(rows))
            # an internal one counts as well: no node of any kind
            st, rows = self.run_check(Fake(t), sources=GOOD + [dict(LPMIC_NODE, **{"media.class": "Audio/Source/Internal"})])
            self.assertEqual(self.failed(rows), ["no PipeWire node on the low-power microphone"])

    def test_a_second_sgv2_source_fails(self):
        with tempfile.TemporaryDirectory() as t:
            extra = {"node.name": "sgv2.mic.lpmic.j615", "node.description": "MacBook Air Low-Power Microphone",
                     "media.class": "Audio/Source", "api.alsa.pcm.id": "lpai"}
            st, rows = self.run_check(Fake(t), sources=GOOD + [extra])
            failed = self.failed(rows)
            self.assertIn("no other source on the microphone card", failed)
            self.assertIn("no PipeWire node on the low-power microphone", failed)

    def test_a_board_code_in_a_device_name_fails(self):
        with tempfile.TemporaryDirectory() as t:
            coded = [dict(n) for n in GOOD]
            for n in coded:
                if n.get("node.name") == "sgv2.mic.j615":
                    n["node.description"] = "MacBook Air J615 Microphone"
            st, rows = self.run_check(Fake(t), sources=coded)
            self.assertIn("no board code in the Mac's device names", self.failed(rows))
            spk = {"node.name": "sgv2.voicing.j615", "node.description": "MacBook Air J615 Speakers", "media.class": "Audio/Sink"}
            st, rows = self.run_check(Fake(t), sources=GOOD + [spk])
            self.assertEqual(self.failed(rows), ["no board code in the Mac's device names"])
            ok = {"node.name": "sgv2.voicing.j615", "node.description": "MacBook Air Speakers", "media.class": "Audio/Sink"}
            self.assertEqual(self.run_check(Fake(t), sources=GOOD + [ok])[0], 0)

    def test_a_board_code_in_the_card_name_fails(self):
        with tempfile.TemporaryDirectory() as t:
            st, rows = self.run_check(Fake(t, short="MacBook Air J615 Microphones"))
            self.assertEqual(self.failed(rows), ['card name "MacBook Air Microphones"'])
        with tempfile.TemporaryDirectory() as t:
            # no device-tree node to give the machine kind: still no board code
            st, rows = self.run_check(Fake(t, short="MacBook Air J615 Microphones", mic=False))
            self.assertIn('card name "<Mac> Microphones"', self.failed(rows))
        with tempfile.TemporaryDirectory() as t:
            self.assertNotIn('card name "<Mac> Microphones"', self.failed(self.run_check(Fake(t, mic=False))[1]))

    def test_the_default_is_the_built_in_or_an_external_choice(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(self.run_check(Fake(t), default="alsa_input.usb-headset")[0], 0)
            st, rows = self.run_check(Fake(t), default="sgv2.mic.raw.j615")
            self.assertEqual(self.failed(rows), ["default input is sgv2.mic.j615"])

    def test_the_gate_rows(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(self.run_check(Fake(t), gate=lambda c, comp: (True, ms.CAPTURED))[0], 0)
            self.assertEqual(self.run_check(Fake(t), gate=lambda c, comp: (False, ms.REFUSED))[0], 0)
            st, rows = self.run_check(Fake(t), gate=lambda c, comp: (False, ms.CAPTURED))
            self.assertEqual(self.failed(rows), ["lpai refused with the panel off (EPERM)"])
            st, rows = self.run_check(Fake(t), gate=lambda c, comp: (True, ms.REFUSED))
            self.assertEqual(self.failed(rows), ["lpai captures with the panel on (orange)"])
            for broken in ("arecord not installed", "arecord exit 1: Device or resource busy"):
                for panel in (True, False):
                    st, rows = self.run_check(Fake(t), gate=lambda c, comp: (panel, broken))
                    self.assertEqual(st, 1)

    def test_an_ungated_lpai_is_info(self):
        # camera-light Macs (no apple,lpai-indicator, linux#5246): capture either way, reported as INFO
        for panel in (True, False, None):
            with tempfile.TemporaryDirectory() as t:
                st, rows = self.run_check(Fake(t, indicators=False), gate=lambda c, comp: (panel, ms.CAPTURED))
                self.assertEqual(st, 0)
                self.assertIn((ms.INFO, "lpai ungated (interim, camera-light Mac)", "captured; the desktop shows the indicator"), rows)
                st, rows = self.run_check(Fake(t, indicators=False), gate=lambda c, comp: (panel, ms.REFUSED))
                self.assertEqual(self.failed(rows), ["lpai captures (ungated, camera-light Mac)"])

    def test_the_kernel_owner_matches_the_node(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(self.run_check(Fake(t), gate=lambda c, comp: (False, ms.REFUSED), owner="kernel")[0], 0)
            st, rows = self.run_check(Fake(t), gate=lambda c, comp: (False, ms.REFUSED), owner="none")
            self.assertEqual(self.failed(rows), ["lpai indicator owner matches the node"])
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(self.run_check(Fake(t, indicators=False), gate=lambda c, comp: (False, ms.CAPTURED), owner="none")[0], 0)
            st, rows = self.run_check(Fake(t, indicators=False), gate=lambda c, comp: (False, ms.CAPTURED), owner="kernel")
            self.assertEqual(self.failed(rows), ["lpai indicator owner matches the node"])

    def test_the_lpai_capture_outcomes(self):
        import errno
        comp = "hqai:2ch@48000 lpmic:2ch@16000"
        cap = lambda rc: (lambda name, fmt, ch, rate: rc)
        self.assertEqual(ms._lpai_capture("AppleJ700Mic", comp, capture=cap(0)), ms.CAPTURED)
        self.assertEqual(ms._lpai_capture("AppleJ700Mic", comp, capture=cap(-errno.EPERM)), ms.REFUSED)
        for rc in (-errno.EBUSY, -errno.ENODEV, None):
            self.assertNotIn(ms._lpai_capture("AppleJ700Mic", comp, capture=cap(rc)), (ms.CAPTURED, ms.REFUSED))
        self.assertNotIn(ms._lpai_capture("AppleJ700Mic", "hqai:2ch@48000", capture=cap(0)), (ms.CAPTURED, ms.REFUSED))
        seen = []

        def s16_only(name, fmt, ch, rate):
            seen.append((name, fmt, ch, rate))
            return 0 if fmt == ms.SND_PCM_FORMAT_S16_LE else -errno.EINVAL

        self.assertEqual(ms._lpai_capture("AppleJ700Mic", comp, capture=s16_only), ms.CAPTURED)
        self.assertEqual(seen, [("hw:CARD=AppleJ700Mic,DEV=1", ms.SND_PCM_FORMAT_S32_LE, 2, 16000),
                                ("hw:CARD=AppleJ700Mic,DEV=1", ms.SND_PCM_FORMAT_S16_LE, 2, 16000)])
        self.assertEqual(ms._lpai_capture("AppleJ700Mic", comp, capture=cap(-errno.EINVAL)),
                         "capture failed: %s" % os.strerror(errno.EINVAL))

    def test_pw_sources_reads_a_real_dump(self):
        # shapes as pw-dump prints them: node props in info, metadata props at the top level
        dump = [
            {"id": 36, "type": "PipeWire:Interface:Node",
             "info": {"props": {"node.name": "sgv2.mic.j700", "media.class": "Audio/Source"}}},
            {"id": 58, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"},
             "metadata": [{"subject": 0, "key": "default.configured.audio.source", "type": "Spa:String:JSON",
                           "value": {"name": "alsa_input.old"}},
                          {"subject": 0, "key": "default.audio.source", "type": "Spa:String:JSON",
                           "value": {"name": "sgv2.mic.j700"}}]},
            {"id": 37, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "settings"},
             "metadata": [{"subject": 0, "key": "default.audio.source", "value": {"name": "wrong"}}]},
        ]
        real = ms.subprocess.run
        ms.subprocess.run = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, json.dumps(dump), "")
        try:
            nodes, default = ms.pw_sources()
        finally:
            ms.subprocess.run = real
        self.assertEqual([n["node.name"] for n in nodes], ["sgv2.mic.j700"])
        self.assertEqual(default, "sgv2.mic.j700")

    def test_a_mac_without_microphones_is_not_applicable(self):
        with tempfile.TemporaryDirectory() as t:
            f = Fake(t, card="AppleJ473", short="Mac mini J473", driver="macaudio", pcms=(), mic=False)
            st, rows = self.run_check(f)
            self.assertEqual(st, 2)


if __name__ == "__main__":
    unittest.main()
