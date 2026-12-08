# SPDX-License-Identifier: MIT
"""mic-standard against fake /proc/asound, device trees and PipeWire dumps
shaped like real Macs before and after the built-in microphone standard."""

import os
import sys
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
    def __init__(self, t, card="AppleJ615Mic", short="MacBook Air J615 Microphones", driver="aop_audio",
                 pcms=((0, "hpai", "HQAI (High Quality Array Interface)"), (1, "lpai", "LPMic (Low-Power Microphone)")),
                 chassis="J615", mic=True):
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


def pw(sources, default=None):
    return lambda user: (sources, default)


GOOD = [
    {"node.name": "sgv2.mic.hqai.j615", "node.description": "MacBook Air Microphone", "media.class": "Audio/Source",
     "priority.session": "2005"},
    {"node.name": "sgv2.mic.lpmic.j615", "node.description": "MacBook Air Low-Power Microphone",
     "media.class": "Audio/Source", "priority.session": "50", "api.alsa.pcm.id": "lpai"},
]


class MicStandard(unittest.TestCase):
    def run_check(self, fake, sources=GOOD, default="sgv2.mic.hqai.j615", comp="hqai:3ch@48000 lpmic:3ch@16000"):
        orig = ms.components
        ms.components = lambda n, dev="/dev/snd": comp
        try:
            return ms.check(proc=fake.proc, dt=fake.dt, pw=pw(sources, default))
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
            f = Fake(t, card="AppleK114Mic", short="MacBook Pro K114 Microphones", chassis="K114",
                     pcms=((0, "hpai", "HQAI (High Quality Array Interface)"),))
            generic = [{"node.name": "alsa_input.platform-audio.6.auto.multichannel-input", "media.class": "Audio/Source",
                        "node.description": "Built-in Audio Multichannel", "alsa.id": "AppleK114Mic"}]
            st, rows = self.run_check(f, sources=generic, default=generic[0]["node.name"], comp="hqai:3ch@48000")
            failed = self.failed(rows)
            self.assertEqual(st, 1)
            self.assertTrue(any(i.startswith("device 1") for i in failed))
            self.assertTrue(any(i.startswith("source sgv2.mic.hqai.k114") for i in failed))
            self.assertIn("no other source on the microphone card", failed)

    def test_the_lpmic_as_default_fails(self):
        with tempfile.TemporaryDirectory() as t:
            st, rows = self.run_check(Fake(t), default="sgv2.mic.lpmic.j615")
            self.assertEqual(self.failed(rows), ["LPMic is not the default source"])

    def test_a_mac_without_microphones_is_not_applicable(self):
        with tempfile.TemporaryDirectory() as t:
            f = Fake(t, card="AppleJ473", short="Mac mini J473", driver="macaudio", pcms=(), mic=False)
            st, rows = self.run_check(f)
            self.assertEqual(st, 2)


if __name__ == "__main__":
    unittest.main()
