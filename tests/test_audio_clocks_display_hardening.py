# SPDX-License-Identifier: MIT
"""Regression tests for display, audio, and clocks collector/control hardening."""

import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from aurora_diag import audio, clocks, control, display, log, sysfs  # noqa: E402
from aurora_diag.machine import Machine  # noqa: E402


def _write(root, path, text, mode=0o644):
    p = os.path.join(root, path.lstrip("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)
    os.chmod(p, mode)


def _write_bytes(root, path, data, mode=0o644):
    p = os.path.join(root, path.lstrip("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)
    os.chmod(p, mode)


def _seed_machine(root):
    _write_bytes(root, "/proc/device-tree/compatible", b"apple,j316s\0apple,t6000\0apple,arm-platform\0")
    _write_bytes(root, "/proc/device-tree/model", b"Apple Test\0")
    m = Machine()
    assert m.known
    return m


class HardeningTestBase(unittest.TestCase):
    def setUp(self):
        self._old_root = sysfs.ROOT
        self._old_env = {k: os.environ.get(k) for k in ("AURORA_DIAG_RUN", "AURORA_DIAG_LOG", "DBUS_SESSION_BUS_ADDRESS")}
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        sysfs.ROOT = self.root
        os.environ["AURORA_DIAG_RUN"] = os.path.join(self.root, "run")
        os.environ["AURORA_DIAG_LOG"] = os.path.join(self.root, "log")
        log._SESSION = None

    def tearDown(self):
        sysfs.ROOT = self._old_root
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        log._SESSION = None
        self.tmp.cleanup()


class DisplayHardeningTests(HardeningTestBase):
    def test_reprobe_rejects_path_traversal_and_non_connector(self):
        _write(self.root, "/sys/class/drm/card0-eDP-1/status", "connected\n")
        _write(self.root, "/sys/class/drm/card0/status", "untouched\n")
        _write(self.root, "/sys/class/target/status", "untouched\n")

        for bad in ("../target", "../../sys/class/target", "card0-eDP-1/../../target",
                    "/sys/class/target", "card0", "", None, "card0-eDP-1\0x"):
            with self.assertRaises(control.Refused, msg=f"should refuse {bad!r}"):
                display.reprobe(bad)

        self.assertEqual(sysfs.read("/sys/class/target/status"), "untouched")
        self.assertEqual(sysfs.read("/sys/class/drm/card0/status"), "untouched")

        display.reprobe("card0-eDP-1")
        self.assertEqual(sysfs.read("/sys/class/drm/card0-eDP-1/status"), "detect")

    def test_set_brightness_rejects_malformed_and_nonfinite_inputs(self):
        m = _seed_machine(self.root)
        _write(self.root, "/sys/class/backlight/apple-panel-bl/brightness", "100\n")
        _write(self.root, "/sys/class/backlight/apple-panel-bl/max_brightness", "500\n", 0o444)

        for bad in ("nan%", "inf%", "-inf%", "abc%", "%", "abc", "50.5", "", True, False, "-5%", "101%", -1, 501):
            with self.assertRaises(control.Refused, msg=f"should refuse {bad!r}"):
                display.set_brightness(m, bad)

        res = display.set_brightness(m, "50%")
        self.assertEqual(res["new"], "250")
        self.assertEqual(sysfs.read("/sys/class/backlight/apple-panel-bl/brightness"), "250")

    def test_set_brightness_rejects_invalid_max_brightness(self):
        m = _seed_machine(self.root)
        _write(self.root, "/sys/class/backlight/apple-panel-bl/brightness", "0\n")
        _write(self.root, "/sys/class/backlight/apple-panel-bl/max_brightness", "0\n", 0o444)
        with self.assertRaises(control.Refused):
            display.set_brightness(m, "50%")

    def test_gdbus_catches_timeout_and_uses_errors_replace(self):
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/tmp/fake"
        with mock.patch("shutil.which", return_value="/usr/bin/gdbus"):
            with mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired(["gdbus"], 5)):
                with self.assertRaises(control.Refused):
                    display._gdbus("--method", "org.freedesktop.DBus.Properties.Get")

            seen = {}

            def fake_run(cmd, **kw):
                seen.update(kw)
                return subprocess.CompletedProcess(cmd, 0, stdout="(<int32 0>,)\n", stderr="")

            with mock.patch("subprocess.run", side_effect=fake_run):
                self.assertEqual(display.power_save_get(), 0)
            self.assertEqual(seen.get("errors"), "replace")

            with mock.patch("subprocess.run",
                            return_value=subprocess.CompletedProcess(["gdbus"], 0, stdout="(<2>,)\n", stderr="")):
                self.assertEqual(display.power_save_get(), 2)

    def test_power_save_set_rejects_bool_and_unreadable_original(self):
        for bad in (True, False, 1.0, -1, 4, "1"):
            with self.assertRaises(control.Refused, msg=f"should refuse {bad!r}"):
                display.power_save_set(bad)

        calls = []

        def fake_gdbus(*args):
            calls.append(args)
            if "Properties.Get" in args:
                return "unexpected"
            return ""

        with mock.patch.object(display, "_gdbus", side_effect=fake_gdbus):
            with self.assertRaises(control.Refused):
                display.power_save_set(1)
        # Must refuse before issuing Set or writing a broken "None" journal entry
        self.assertFalse(any("Properties.Set" in c for c in calls))
        self.assertEqual(control.journal_entries(), [])

    def test_restore_mutter_validates_restore_value(self):
        calls = []
        with mock.patch.object(display, "_gdbus", side_effect=lambda *a: calls.append(a) or ""):
            for bad in ("None", "0>, <int32 1", "-1", "4", None, True):
                with self.assertRaises(control.Refused, msg=f"should refuse {bad!r}"):
                    display._restore_mutter({"restore": bad})
            self.assertEqual(calls, [])

            display._restore_mutter({"restore": "2"})
            self.assertEqual(len(calls), 1)
            self.assertIn("<int32 2>", calls[0])


class AudioHardeningTests(HardeningTestBase):
    def test_tail_jsonl_returns_only_dict_and_drops_truncated_head(self):
        # Non-dict JSON values at the end must be skipped until the last dict object.
        _write(self.root, "/run/speakerguardd/shadow.jsonl",
               '{"t": 1, "gov": "ok"}\n[1, 2, 3]\n123\n"str"\nnull\n')
        self.assertEqual(audio.tail_jsonl("/run/speakerguardd/shadow.jsonl"), {"t": 1, "gov": "ok"})

        # Only non-dict lines -> None.
        _write(self.root, "/run/speakerguardd/only_list.jsonl", '[1, 2]\nnull\n')
        self.assertIsNone(audio.tail_jsonl("/run/speakerguardd/only_list.jsonl"))

        # Seeking into the middle of a line whose suffix happens to be a valid JSON object
        # must NOT parse that truncated fragment.
        prefix = '{"pad": "' + ("a" * 80) + '", "nested": '
        # Omit the trailing closing brace so the full line is invalid JSON,
        # while the tail slice '{"inner": 99}\n' IS a valid JSON object on its own.
        broken_line = prefix + '{"inner": 99}\n'
        _write(self.root, "/run/speakerguardd/trunc.jsonl", broken_line)
        self.assertIsNone(audio.tail_jsonl("/run/speakerguardd/trunc.jsonl", nbytes=20))

        # When nbytes lands cleanly on a line boundary (preceded by \n), the complete line is kept.
        two = '{"a": 1}\n{"b": 2}\n'
        _write(self.root, "/run/speakerguardd/exact.jsonl", two)
        self.assertEqual(audio.tail_jsonl("/run/speakerguardd/exact.jsonl", nbytes=len('{"b": 2}\n')),
                         {"b": 2})

        # Non-UTF-8 garbage at EOF is ignored cleanly.
        _write_bytes(self.root, "/run/speakerguardd/badutf8.jsonl", b'{"t": 7}\n\xff\xfe\n')
        self.assertEqual(audio.tail_jsonl("/run/speakerguardd/badutf8.jsonl"), {"t": 7})

    def test_speaker_protection_handles_malformed_shadow_spk(self):
        _write(self.root, "/run/speakerguardd/shadow.jsonl",
               json.dumps({"t": 42, "gov": "normal", "spk": "not-a-list"}) + "\n")
        with mock.patch.object(audio, "_systemctl_active", return_value="active"):
            rs = {r["id"]: r["value"] for r in audio.speaker_protection()}
        self.assertEqual(rs["speaker.speakerguardd.shadow.t"], 42)

        _write(self.root, "/run/speakerguardd/shadow.jsonl",
               json.dumps({"t": 43, "spk": [None, "bad", {"n": "left", "temp": 31.5}]}) + "\n")
        with mock.patch.object(audio, "_systemctl_active", return_value="active"):
            rs = {r["id"]: r["value"] for r in audio.speaker_protection()}
        self.assertEqual(rs["speaker.speakerguardd.shadow.left.temp"], 31.5)

    def test_parse_speakerguardd_state_rejects_nonfinite_floats(self):
        text = "sgv1\n# spk name temp_C gain_dB\nspk left nan -inf\nspk right 32.5 inf\nend\n"
        parsed = audio.parse_speakerguardd_state(text)
        recs = parsed["blocks"]["spk"]
        self.assertEqual(recs[0]["temp_C"], "nan")
        self.assertEqual(recs[0]["gain_dB"], "-inf")
        self.assertEqual(recs[1]["temp_C"], 32.5)
        self.assertEqual(recs[1]["gain_dB"], "inf")
        # Must serialise cleanly with allow_nan=False
        json.dumps(parsed, allow_nan=False)

    def test_alsa_controls_card_fallback_numeric_sort_and_amixer_errors(self):
        _write(self.root, "/proc/asound/card2/id", "J316\n")
        _write(self.root, "/proc/asound/card10/id", "USB\n")
        # card0 has directory without readable id file -> falls back to "card0"
        os.makedirs(os.path.join(self.root, "proc/asound/card0"), exist_ok=True)

        seen_kw = {}

        def fake_run(cmd, **kw):
            seen_kw.update(kw)
            card = cmd[2]
            if card == "2":
                return subprocess.CompletedProcess(
                    cmd, 0,
                    stdout="numid=1,iface=MIXER,name='Master'\n  : values=42\n",
                    stderr="",
                )
            # Non-zero exit for card10 should NOT emit parsed stdout controls
            return subprocess.CompletedProcess(
                cmd, 1,
                stdout="numid=9,iface=MIXER,name='Ghost'\n  : values=1\n",
                stderr="error",
            )

        with mock.patch("shutil.which", return_value="/usr/bin/amixer"), \
             mock.patch("subprocess.run", side_effect=fake_run):
            rs = audio.alsa_controls()

        card_rows = [r for r in rs if r["attr"] == "card"]
        self.assertEqual([r["value"] for r in card_rows], ["0", "2", "10"])
        self.assertEqual(card_rows[0]["dev"], "card0")
        self.assertEqual(card_rows[0]["id"], "alsa.card0.card")
        self.assertEqual(seen_kw.get("errors"), "replace")
        ctrl_ids = [r["id"] for r in rs if r["attr"] != "card"]
        self.assertIn("alsa.J316.Master", ctrl_ids)
        self.assertNotIn("alsa.USB.Ghost", ctrl_ids)

    def test_systemctl_active_uses_errors_replace(self):
        seen_kw = {}

        def fake_run(cmd, **kw):
            seen_kw.update(kw)
            return subprocess.CompletedProcess(cmd, 0, stdout="active\n", stderr="")

        with mock.patch("shutil.which", return_value="/usr/bin/systemctl"), \
             mock.patch("subprocess.run", side_effect=fake_run):
            self.assertEqual(audio._systemctl_active("speakerguardd.service"), "active")
        self.assertEqual(seen_kw.get("errors"), "replace")


class ClocksHardeningTests(HardeningTestBase):
    def test_cpu_policies_tolerates_malformed_time_in_state_and_unicode_digits(self):
        d = "/sys/devices/system/cpu/cpufreq/policy0"
        _write(self.root, d + "/related_cpus", "0 1\n")
        _write(self.root, d + "/scaling_driver", "apple-soc-cpufreq\n")
        _write(self.root, d + "/scaling_governor", "schedutil\n")
        _write(self.root, d + "/scaling_available_frequencies", "600000 ² 1200000\n")
        _write(self.root, d + "/scaling_boost_frequencies", "³ 2400000\n")
        _write(self.root, d + "/stats/time_in_state", "freq ticks\n600000 10\nbad 20\n1200000 30\n")
        _write(self.root, d + "/stats/total_trans", "5\n")

        pols = clocks.cpu_policies()
        self.assertEqual(len(pols), 1)
        self.assertEqual(pols[0]["ladder_MHz"], [600.0, 1200.0, 2400.0])
        self.assertEqual(pols[0]["boost_MHz"], [2400.0])
        self.assertEqual(pols[0]["time_in_state_10ms"], {600.0: 10, 1200.0: 30})

    def test_devfreq_tolerates_unicode_digits(self):
        d = "/sys/class/devfreq/gpu0"
        _write(self.root, d + "/governor", "simple_ondemand\n")
        _write(self.root, d + "/cur_freq", "444000000\n")
        _write(self.root, d + "/available_frequencies", "444000000 ² 1000000000\n")

        dfs = clocks.devfreq()
        self.assertEqual(len(dfs), 1)
        self.assertEqual(dfs[0]["ladder_MHz"], [444.0, 1000.0])

    def test_memory_tolerates_truncated_or_malformed_meminfo(self):
        for bad in ("MemTotal:\n", "MemTotal: N/A kB\n", ""):
            _write(self.root, "/proc/meminfo", bad)
            mem = clocks.memory()
            self.assertIsNone(mem["size_bytes"])

        _write(self.root, "/proc/meminfo", "MemTotal:       16777216 kB\n")
        self.assertEqual(clocks.memory()["size_bytes"], 16777216 * 1024)

    def test_be_validates_width_and_bounds_read(self):
        _write_bytes(self.root, "/proc/device-tree/test-prop", struct.pack(">II", 1, 2))
        self.assertEqual(clocks._be("/proc/device-tree/test-prop", 4), [1, 2])
        for bad_w in (0, 2, 3, -4):
            with self.assertRaises(ValueError):
                clocks._be("/proc/device-tree/test-prop", bad_w)

        # Oversized binary property is bounded by limit
        _write_bytes(self.root, "/proc/device-tree/big-prop", b"\x00\x00\x00\x01" * 20000)
        vals = clocks._be("/proc/device-tree/big-prop", 4)
        self.assertEqual(len(vals), 65536 // 4)


if __name__ == "__main__":
    unittest.main()
