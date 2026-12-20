# SPDX-License-Identifier: MIT
"""Privacy demo: device discovery, the expected indicator, the kernel
indicator/device reports and error classification, against fake trees
shaped like real Macs (no GStreamer or GTK needed)."""

import errno
import io
import json
import os
import struct
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from aurora_diag import privacydemo as pd  # noqa: E402
from aurora_diag import privacydemo_gui as gui  # noqa: E402

# /proc/asound/pcm as the M4 Pro (J616s) reports it, 7.3 EDGE
J616S_PCM = """00-00: hpai : High-Quality Microphone : capture 1
00-01: lpai : Low-Power Microphone : capture 1
01-01: Secondary (*) :  : playback 1
01-02: Speaker Sense (*) :  : capture 1
02-00: Primary (*) :  : playback 1 : capture 1
08-00: Apple HDMI : Apple HDMI : playback 1
"""
# The Neo lists the low-power PCM first; the M5 Pro calls hpai "Microphone Array"
J700_PCM = """00-00: lpai : Low-Power Microphone : capture 1
00-01: hpai : High-Quality Microphone : capture 1
01-00: Primary (*) :  : playback 1 : capture 1
"""
K114S_PCM = """00-00: hpai : Microphone Array : capture 1
01-00: Primary (*) :  : playback 1 : capture 1
02-00: USB Audio : USB Audio : playback 1 : capture 1
"""
# The Mac mini: no built-in microphone, only the jack and speaker sense
J473_PCM = """00-00: Primary (*) :  : playback 1 : capture 1
00-02: Speaker Sense (*) :  : capture 1
"""

CAPTURE = pd.CAP_VIDEO_CAPTURE | pd.CAP_DEVICE_CAPS
M2M = pd.CAP_M2M_MPLANE | pd.CAP_DEVICE_CAPS


def w(root, path, text):
    p = os.path.join(root, path.lstrip("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)


class Tree(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def mac(self, pcm, card_ids=("AppleJ616HPAI", "AppleJ616", "AppleJack"), videos=()):
        w(self.root, "/proc/asound/pcm", pcm)
        for i, cid in enumerate(card_ids):
            w(self.root, "/proc/asound/card%d/id" % i, cid + "\n")
        caps = {}
        for i, (name, c) in enumerate(videos):
            node = "video%d" % (i * 10)
            w(self.root, "/sys/class/video4linux/%s/name" % node, name + "\n")
            caps["/dev/" + node] = c
        self.caps = caps
        return lambda dev: self.caps.get(dev)


class TestGuiMicLookup(unittest.TestCase):
    def test_worker_failure_completes_and_same_switch_can_retry(self):
        row = gui.Row.__new__(gui.Row)
        row.kind, row.src, row.looking = pd.MIC_HQ, None, False
        row.lookup_error = None
        row.switch = mock.Mock()
        row.switch.get_active.return_value = True
        row.win = mock.Mock()
        row.win.inv = {pd.MIC_HQ: {}}
        row._begin = mock.Mock()

        with mock.patch.object(gui.threading, "Thread") as thread, \
             mock.patch.object(pd, "hq_target", side_effect=[KeyError("node.name"), "recovered-source"]):
            for request in range(2):
                row._toggle()
                self.assertTrue(row.looking)
                thread.call_args.kwargs["target"]()
                callback, *arguments = row.win.GLib.idle_add.call_args.args
                self.assertFalse(callback(*arguments))
                self.assertFalse(row.looking)
                if request == 0:
                    row.switch.set_active.assert_called_once_with(False)
                    row._begin.assert_not_called()
                    self.assertIsNotNone(row.lookup_error)
            row._begin.assert_called_once_with("recovered-source")
            self.assertIsNone(row.lookup_error)


class TestDiscovery(Tree):
    def test_j616s_finds_both_mics_by_pcm_id(self):
        self.mac(J616S_PCM)
        mics = pd.find_mics(self.root)
        self.assertEqual(set(mics), {pd.MIC_HQ, pd.MIC_LP})
        self.assertEqual(mics[pd.MIC_HQ].alsa_device, "hw:CARD=AppleJ616HPAI,DEV=0")
        self.assertEqual(mics[pd.MIC_LP].alsa_device, "hw:CARD=AppleJ616HPAI,DEV=1")
        # the jack's Primary capture is not a built-in microphone
        self.assertNotIn("Primary", [m.pcm_id for m in mics.values()])

    def test_device_order_does_not_matter(self):
        self.mac(J700_PCM, card_ids=("AppleJ700HPAI", "AppleJ700"))
        mics = pd.find_mics(self.root)
        self.assertEqual(mics[pd.MIC_LP].device, 0)
        self.assertEqual(mics[pd.MIC_HQ].device, 1)

    def test_microphone_array_name_is_the_main_mic(self):
        self.mac(K114S_PCM, card_ids=("AppleK114HPAI", "AppleK114", "Audio"))
        mics = pd.find_mics(self.root)
        self.assertEqual(list(mics), [pd.MIC_HQ])
        inv = pd.inventory(self.root, query=lambda d: None)
        self.assertFalse(inv[pd.MIC_LP]["available"])
        self.assertIn("lpai", inv[pd.MIC_LP]["why"])
        # A Mac with the main mic but no LP PCM: a kernel gap, not a failure.
        self.assertTrue(inv[pd.MIC_LP]["known_gap"])
        self.assertIn("known gap, not a failure", inv[pd.MIC_LP]["why"])

    def test_mac_mini_has_nothing_and_says_why(self):
        q = self.mac(J473_PCM, card_ids=("AppleJ473",))
        inv = pd.inventory(self.root, query=q)
        for kind in (pd.CAMERA, pd.MIC_HQ, pd.MIC_LP):
            self.assertFalse(inv[kind]["available"], kind)
            self.assertTrue(inv[kind]["why"])
        self.assertIn("no built-in microphone", inv[pd.MIC_HQ]["why"])
        self.assertNotIn("known_gap", inv[pd.MIC_LP])

    def test_standard_pcm_names_match_without_pcm_id(self):
        pcm = """00-00: other0 : HQAI (High Quality Array Interface) : capture 1
00-01: other1 : LPMic (Low-Power Microphone) : capture 1
"""
        self.mac(pcm, card_ids=("AppleJ616Mic",))
        mics = pd.find_mics(self.root)
        self.assertEqual(set(mics), {pd.MIC_HQ, pd.MIC_LP})
        self.assertEqual(mics[pd.MIC_HQ].alsa_device, "hw:CARD=AppleJ616Mic,DEV=0")
        self.assertEqual(mics[pd.MIC_LP].alsa_device, "hw:CARD=AppleJ616Mic,DEV=1")

    def test_no_card_id_falls_back_to_numbers(self):
        w(self.root, "/proc/asound/pcm", J616S_PCM)
        self.assertEqual(pd.find_mics(self.root)[pd.MIC_LP].alsa_device, "hw:0,1")

    def test_cameras_skip_codecs_and_put_isp_first(self):
        q = self.mac(J616S_PCM, videos=[("apple-jpeg", M2M), ("Desk View Camera", CAPTURE),
                                         ("apple-isp", CAPTURE), ("apple-ave", M2M)])
        cams = pd.find_cameras(self.root, query=q)
        self.assertEqual([c.name for c in cams], ["apple-isp", "Desk View Camera"])
        self.assertEqual(cams[0].devnode, "/dev/video20")

    def test_unreadable_node_falls_back_on_the_name(self):
        q = self.mac(J616S_PCM, videos=[("apple-isp", None), ("apple-scaler", None)])
        self.assertEqual([c.name for c in pd.find_cameras(self.root, query=q)], ["apple-isp"])

    def test_capture_bits(self):
        self.assertTrue(pd.is_capture(pd.CAP_VIDEO_CAPTURE_MPLANE))
        self.assertFalse(pd.is_capture(pd.CAP_VIDEO_CAPTURE | pd.CAP_M2M))
        self.assertFalse(pd.is_capture(0))


class TestIndicator(unittest.TestCase):
    def test_palette_b_and_draw_order(self):
        cols = pd.expected([pd.CAMERA, pd.MIC_LP, pd.MIC_HQ])
        self.assertEqual([(c[1], c[2]) for c in cols],
                         [("red", "#CF5665"), ("orange", "#D98847"), ("green", "#5FC481")])

    def test_describe(self):
        self.assertEqual(pd.describe([]), "no indicator")
        self.assertEqual(pd.describe([pd.CAMERA]), "green (camera)")
        self.assertTrue(pd.describe([pd.CAMERA, pd.MIC_HQ]).startswith("split: red"))

    def test_no_gnome_shell_watcher_path(self):
        self.assertFalse(hasattr(pd, "ShellWatch"))
        self.assertFalse(hasattr(pd, "SHELL_WATCHER"))


class TestKernelReport(Tree):
    def test_pcm_states(self):
        self.mac(J616S_PCM)
        w(self.root, "/proc/asound/card0/pcm0c/sub0/status", "closed\n")
        w(self.root, "/proc/asound/card0/pcm1c/sub0/status",
          "state: RUNNING\nowner_pid   : 18469\ntrigger_time: 1.0\n")
        rep = pd.kernel_report(pd.find_mics(self.root), self.root)
        self.assertEqual(rep[pd.MIC_HQ], {"state": "closed", "pid": None, "active": None, "indicator": None})
        self.assertEqual(rep[pd.MIC_LP], {"state": "RUNNING", "pid": 18469, "active": None, "indicator": None})
        self.assertIsNone(rep[pd.CAMERA])
        self.assertIsNone(rep["indicator"])
        self.assertIsNone(rep["policy"])
        text = pd.kernel_text(rep)
        self.assertIn("not exposed", text)
        self.assertIn("LP mic PCM: running (pid 18469)", text)
        self.assertIn("check the top of the screen", pd.indicator_text(rep))

    def test_v2_sysfs_panel_indicator_policy_and_device_owners(self):
        self.mac(J616S_PCM, card_ids=("AppleK114Mic",), videos=[("apple-isp", CAPTURE)])
        w(self.root, "/proc/asound/card0/pcm0c/sub0/status", "state: RUNNING\nowner_pid : 42\n")
        w(self.root, "/proc/asound/card0/pcm1c/sub0/status", "closed\n")
        w(self.root, "/sys/bus/platform/drivers/apple-isp/580000000.isp/capture_active", "1\n")
        w(self.root, "/sys/class/video4linux/video0/capture_privacy_indicator", "kernel\n")
        w(self.root, "/sys/class/sound/pcmC0D0c/capture_privacy_indicator", "kernel\n")
        w(self.root, "/sys/class/sound/pcmC0D0c/capture_active", "1\n")
        w(self.root, "/sys/class/sound/pcmC0D1c/capture_privacy_indicator", "kernel\n")
        w(self.root, "/sys/class/sound/pcmC0D1c/capture_active", "0\n")
        w(self.root, "/sys/class/drm/card0-eDP-1/capture_indicator", "both 1440 12 140 72 outline\n")
        w(self.root, "/sys/class/drm/card0-eDP-1/capture_privacy_indicator", "kernel\n")
        w(self.root, "/sys/module/capture_privacy/parameters/mode", "1\n")
        w(self.root, "/sys/module/capture_privacy/parameters/style", "auto\n")
        w(self.root, "/sys/module/capture_privacy/parameters/camera", "auto\n")
        w(self.root, "/sys/module/capture_privacy/parameters/panel_off", "revoke\n")
        rep = pd.kernel_report(pd.find_mics(self.root), self.root, cam_node="video0")
        self.assertIs(rep[pd.CAMERA], True)
        self.assertEqual(rep["camera_indicator"], "kernel")
        self.assertEqual(rep[pd.MIC_HQ], {"state": "RUNNING", "pid": 42, "active": True, "indicator": "kernel"})
        self.assertEqual(rep[pd.MIC_LP], {"state": "closed", "pid": None, "active": False, "indicator": "kernel"})
        self.assertEqual(rep["indicator"], {
            "connector": "card0-eDP-1",
            "state": "both",
            "rect": [1440, 12, 140, 72],
            "style": "outline",
            "owner": "kernel",
        })
        self.assertEqual(rep["policy"], {"mode": 1, "style": "auto", "camera": "auto", "panel_off": "revoke"})
        itxt = pd.indicator_text(rep)
        self.assertIn("both (outline at 1440,12 140x72)", itxt)
        self.assertIn("mode 1 (strict)", itxt)
        ktxt = pd.kernel_text(rep)
        self.assertIn("camera: streaming [indicator: kernel]", ktxt)
        self.assertIn("main mic PCM: running (pid 42), active=1 [indicator: kernel]", ktxt)

    def test_panel_indicator_off_and_malformed(self):
        w(self.root, "/sys/class/drm/card0-eDP-1/capture_indicator", "off 0 0 0 0 none\n")
        w(self.root, "/sys/module/capture_privacy/parameters/mode", "1\n")
        ind = pd.panel_indicator(self.root)
        self.assertEqual(ind["state"], "off")
        self.assertEqual(ind["rect"], [0, 0, 0, 0])
        self.assertEqual(pd.indicator_text({"indicator": ind, "policy": {"mode": 1}}), "off [mode 1 (strict)]")
        w(self.root, "/sys/class/drm/card0-eDP-1/capture_indicator", "broken line\n")
        self.assertIsNone(pd.panel_indicator(self.root))
        w(self.root, "/sys/class/drm/card0-eDP-1/capture_indicator", "mic -1 0 10 10 dot\n")
        self.assertIsNone(pd.panel_indicator(self.root))

    def test_isp_capture_active(self):
        w(self.root, "/sys/bus/platform/drivers/apple-isp/22a000000.isp/capture_active", "0\n")
        self.assertIs(pd.capture_active(self.root), False)
        w(self.root, "/sys/bus/platform/drivers/apple-isp/22a000000.isp/capture_active", "1\n")
        self.assertIs(pd.capture_active(self.root), True)


class TestErrors(unittest.TestCase):
    def test_gate_errnos_read_as_blocked(self):
        for e in pd.GATE_ERRNOS:
            st, text = pd.classify_error("Could not read from audio device", os.strerror(e))
            self.assertEqual(st, "blocked", os.strerror(e))
            self.assertIn("privacy gate", text)

    def test_v4l2_streamon_refused(self):
        st, _ = pd.classify_error("Failed to allocate required memory.",
                                  "gstv4l2src.c(976): error in STREAMON: Operation not permitted (1)")
        self.assertEqual(st, "blocked")

    def test_other_errors(self):
        self.assertEqual(pd.classify_error("x", os.strerror(errno.EBUSY))[0], "busy")
        self.assertEqual(pd.classify_error("x", os.strerror(errno.EACCES))[0], "denied")
        self.assertEqual(pd.classify_error("Internal data stream error.", "")[0], "error")


class TestPipelines(unittest.TestCase):
    def test_nothing_goes_to_a_file(self):
        for kind, dev in ((pd.CAMERA, "/dev/video0"), (pd.MIC_LP, "hw:CARD=X,DEV=1"), (pd.MIC_HQ, None)):
            for loop in (False, True):
                for prev in (False, True):
                    t = pd.pipeline_text(kind, dev, loop, prev, target="sgv2.mic.j616")
                    self.assertNotIn("filesink", t)
                    self.assertNotIn("location=", t)

    def test_loopback_starts_muted_on_the_default_output(self):
        t = pd.pipeline_text(pd.MIC_LP, "hw:CARD=X,DEV=1", True, False)
        self.assertIn("volume name=vol mute=true", t)
        self.assertIn("autoaudiosink", t)
        self.assertNotIn("device=", t.split("autoaudiosink")[1])

    def test_hq_falls_back_to_pulsesrc(self):
        t = pd.pipeline_text(pd.MIC_HQ, None, False, False, target="sgv2.mic.j616", has=lambda e: False)
        self.assertTrue(t.startswith("pulsesrc name=src device=sgv2.mic.j616"))

    def test_hq_target_prefers_sgv2_mic(self):
        nodes = [{"info": {"props": {"media.class": "Audio/Source", "node.name": "alsa_input.platform-sound.RawMics",
                                     "api.alsa.pcm.id": "hpai"}}},
                 {"info": {"props": {"media.class": "Audio/Source", "node.name": "sgv2.mic.j616"}}},
                 {"info": {"props": {"media.class": "Audio/Sink", "node.name": "sgv2.voicing.j616"}}}]
        self.assertEqual(pd.pick_hq_target(nodes), "sgv2.mic.j616")
        self.assertEqual(pd.pick_hq_target(nodes[:1]), "alsa_input.platform-sound.RawMics")
        self.assertIsNone(pd.pick_hq_target(nodes[2:]))

    def test_hq_target_matches_the_pcm_by_card_and_device(self):
        # K114s: PipeWire's node for the hpai PCM has no api.alsa.pcm.id, and
        # alsa.id is the card id. It is the main mic by card + device number.
        k114 = {"info": {"props": {"media.class": "Audio/Source", "alsa.card": 0, "alsa.device": 0,
                                   "alsa.id": "AppleK114HPAI", "alsa.name": "Microphone Array",
                                   "api.alsa.pcm.card": 0, "api.alsa.pcm.stream": "capture",
                                   "node.name": "alsa_input.platform-audio.6.auto.multichannel-input"}}}
        usb = {"info": {"props": {"media.class": "Audio/Source", "alsa.card": 2, "alsa.device": 0,
                                  "node.name": "alsa_input.usb-mic"}}}
        mic = {"card": 0, "device": 0}
        self.assertEqual(pd.pick_hq_target([usb, k114], mic), "alsa_input.platform-audio.6.auto.multichannel-input")
        self.assertIsNone(pd.pick_hq_target([usb], mic))
        self.assertIsNone(pd.pick_hq_target([k114], {"card": 0, "device": 1}))
        # The raw sgv2 array is never the target, the processed one is.
        raw = {"info": {"props": {"media.class": "Audio/Source", "node.name": "sgv2.mic.raw.j616"}}}
        self.assertIsNone(pd.pick_hq_target([raw]))
        # An incomplete PipeWire node lacking node.name must not raise KeyError.
        unnamed = {"info": {"props": {"media.class": "Audio/Source", "alsa.card": 0, "alsa.device": 0,
                                      "api.alsa.pcm.id": "hpai", "api.alsa.pcm.stream": "capture"}}}
        self.assertIsNone(pd.pick_hq_target([unnamed], mic))
        self.assertEqual(pd.pick_hq_target([unnamed, k114], mic),
                         "alsa_input.platform-audio.6.auto.multichannel-input")

    def test_hq_target_waits_for_the_node(self):
        graphs = [None, [], [{"info": {"props": {"media.class": "Audio/Source", "node.name": "sgv2.mic.j615"}}}]]
        t = [0.0]

        def sleep(d):
            t[0] += d
        got = pd.hq_target(wait=4, nodes=lambda: graphs.pop(0), sleep=sleep, clock=lambda: t[0])
        self.assertEqual(got, "sgv2.mic.j615")
        self.assertEqual(t[0], 1.0)

    def test_hq_target_gives_up_after_the_wait(self):
        t = [0.0]

        def sleep(d):
            t[0] += d
        self.assertIsNone(pd.hq_target(wait=2, nodes=lambda: [], sleep=sleep, clock=lambda: t[0]))
        self.assertEqual(t[0], 2.0)

    def test_hq_target_bounds_pw_nodes_timeout_to_remaining_budget(self):
        t = [0.0]
        seen = []

        def fake_pw_nodes(timeout=3.0):
            seen.append(round(timeout, 2))
            t[0] += timeout
            return None

        def sleep(d):
            t[0] += d

        with mock.patch.object(pd, "pw_nodes", side_effect=fake_pw_nodes):
            self.assertIsNone(pd.hq_target(wait=4.0, nodes=pd.pw_nodes, sleep=sleep, clock=lambda: t[0]))
        self.assertEqual(seen, [3.0, 0.5])
        self.assertAlmostEqual(t[0], 4.0)

    def test_level_peak(self):
        s = ("level, endtime=(guint64)100000000, rms=(GValueArray)< -50.1, -49 >, "
             "peak=(GValueArray)< -40.5, -38.25, -60 >, decay=(GValueArray)< -1 >;")
        self.assertEqual(pd.level_peak(s), -38.25)
        self.assertIsNone(pd.level_peak("level, endtime=(guint64)1;"))


class TestHeadless(Tree):
    def test_absent_devices_exit_2_without_gstreamer(self):
        self.mac(J473_PCM, card_ids=("AppleJ473",))
        out = io.StringIO()
        with mock.patch.object(pd, "querycap", lambda d: None), \
                mock.patch.object(pd, "gst", side_effect=ImportError("no gi")):
            rc = pd.run_headless([pd.MIC_HQ], 1, as_json=True, out=out, root=self.root)
        recs = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(recs[0]["event"], "absent")
        self.assertEqual(rc, pd.EXIT_ABSENT)
        self.assertEqual(recs[-1], {"event": "done", "exit": 2, "sources": [], "absent": [pd.MIC_HQ]})

    def test_missing_gstreamer_is_an_error(self):
        self.mac(J616S_PCM)
        out = io.StringIO()
        with mock.patch.object(pd, "gst", side_effect=ImportError("no gi")):
            rc = pd.run_headless([pd.MIC_LP], 1, out=out, root=self.root)
        self.assertEqual(rc, pd.EXIT_ERROR)
        self.assertIn("no gi", out.getvalue())

    def test_inventory_json_shape(self):
        q = self.mac(J616S_PCM, videos=[("apple-isp", CAPTURE)])
        inv = pd.inventory(self.root, query=q)
        self.assertEqual(inv[pd.CAMERA]["devices"][0]["device"], "/dev/video0")
        self.assertEqual(inv[pd.MIC_LP]["pcm_id"], "lpai")
        json.dumps(inv)


class FakeGLib:
    """Runs timeouts inline: the tick runs until it returns False."""
    class MainLoop:
        def run(self):
            pass

        def quit(self):
            pass

    calls = []

    @staticmethod
    def timeout_add(ms, fn, *a):
        FakeGLib.calls.append(ms)
        for _ in range(100):
            if not fn(*a):
                break
        return 1

    @staticmethod
    def idle_add(fn, *a):
        fn(*a)


class FakeSource:
    def __init__(self, kind, end_state, buffers):
        self.kind, self.end_state, self.n = kind, end_state, buffers
        self.state, self.detail, self.buffers, self.peak_db, self.max_peak_db = "off", "", 0, None, None
        self.stopped = False

    def start(self):
        self.state, self.buffers = self.end_state, self.n
        self.detail = "blocked by the privacy gate" if self.end_state == "blocked" else ""
        return self.end_state == "live"

    def set_loopback(self, *a):
        pass

    def stop(self):
        self.stopped = True
        if self.state == "live":
            self.state = "off"

    def as_dict(self):
        return {"kind": self.kind, "state": self.state, "detail": self.detail, "buffers": self.buffers,
                "peak_db": None, "max_peak_db": None}


class TestHeadlessExit(Tree):
    def run_with(self, plan, kinds, pcm=J616S_PCM, videos=(("apple-isp", CAPTURE),)):
        q = self.mac(pcm, videos=videos)
        made = []

        def fake_for(kind, inv, loopback=False, root="/", **kw):
            st, n = plan[kind]
            made.append(FakeSource(kind, st, n))
            return made[-1]

        out = io.StringIO()
        real_inventory = pd.inventory
        with mock.patch.object(pd, "gst", return_value=(None, FakeGLib)), \
                mock.patch.object(pd, "source_for", fake_for), \
                mock.patch.object(pd, "querycap", q), \
                mock.patch.object(pd, "inventory", lambda root="/": real_inventory(root, q)):
            rc = pd.run_headless(kinds, 2, as_json=True, out=out, root=self.root)
        recs = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertTrue(all(src.stopped for src in made), "every source is released")
        return rc, recs

    def test_all_live_is_0(self):
        rc, recs = self.run_with({pd.CAMERA: ("live", 30), pd.MIC_HQ: ("live", 50), pd.MIC_LP: ("live", 9)},
                                 [pd.CAMERA, pd.MIC_HQ, pd.MIC_LP])
        self.assertEqual(rc, pd.EXIT_OK)
        self.assertEqual(recs[0]["expected"], ["#CF5665", "#D98847", "#5FC481"])
        self.assertNotIn("shell", recs[0])
        self.assertIn("indicator", recs[0]["kernel"])
        self.assertEqual(recs[-1]["event"], "done")

    def test_gate_refusal_is_3(self):
        rc, _ = self.run_with({pd.MIC_LP: ("blocked", 0), pd.CAMERA: ("live", 5)}, [pd.CAMERA, pd.MIC_LP])
        self.assertEqual(rc, pd.EXIT_BLOCKED)

    def test_no_buffers_is_1(self):
        rc, _ = self.run_with({pd.CAMERA: ("live", 0)}, [pd.CAMERA])
        self.assertEqual(rc, pd.EXIT_ERROR)

    def test_absent_plus_live_is_2(self):
        rc, recs = self.run_with({pd.MIC_HQ: ("live", 5)}, [pd.MIC_HQ, pd.MIC_LP], pcm=K114S_PCM)
        self.assertEqual(rc, pd.EXIT_ABSENT)
        self.assertEqual(recs[0], {"event": "absent", "kind": pd.MIC_LP, "why": recs[0]["why"]})


class TestDetails(Tree):
    def test_querycap_offsets(self):
        buf = bytearray(104)
        struct.pack_into("<II", buf, 84, pd.CAP_DEVICE_CAPS | pd.CAP_VIDEO_CAPTURE | pd.CAP_M2M, pd.CAP_VIDEO_CAPTURE)
        self.assertEqual(pd.parse_cap(buf), pd.CAP_VIDEO_CAPTURE)
        struct.pack_into("<II", buf, 84, pd.CAP_M2M, 0)  # no per-node caps: use capabilities
        self.assertEqual(pd.parse_cap(buf), pd.CAP_M2M)

    def test_silence_is_finite(self):
        p = pd.level_peak("level, peak=(GValueArray)< -inf, -inf >;")
        self.assertEqual(p, pd.SILENCE_DB)
        json.dumps({"p": p}, allow_nan=False)

    def test_display_is_not_a_camera(self):
        q = self.mac(J616S_PCM, videos=[("apple-display-scaler", None), ("apple-isp", None)])
        self.assertEqual([c.name for c in pd.find_cameras(self.root, query=q)], ["apple-isp"])

    def test_hq_without_pipewire_node_opens_the_hpai_pcm_not_the_default_source(self):
        q = self.mac(J616S_PCM)
        inv = pd.inventory(self.root, query=q)
        with mock.patch.object(pd, "hq_target", return_value=None):
            s = pd.source_for(pd.MIC_HQ, inv, root=self.root)
        self.assertEqual(s.state, "off")
        self.assertEqual(s.route, "alsa")
        self.assertEqual(s.dev, "hw:CARD=AppleJ616HPAI,DEV=0")
        self.assertIsNone(s.target)
        self.assertIn("/dev/snd/pcmC0D0c", s.nodes)
        t = pd.pipeline_text(pd.MIC_HQ, s.dev, False, False, s.target)
        self.assertTrue(t.startswith("alsasrc name=src device=hw:CARD=AppleJ616HPAI,DEV=0"))
        self.assertNotIn("pipewiresrc", t)

    def test_hq_target_looked_up_by_the_caller_is_used_as_is(self):
        # The window looks the node up in a thread and hands it over.
        q = self.mac(J616S_PCM)
        inv = pd.inventory(self.root, query=q)
        with mock.patch.object(pd, "hq_target", side_effect=AssertionError("looked up twice")):
            s = pd.source_for(pd.MIC_HQ, inv, root=self.root, target="sgv2.mic.j616")
            self.assertEqual((s.route, s.target), ("pipewire", "sgv2.mic.j616"))
            s = pd.source_for(pd.MIC_HQ, inv, root=self.root, target=None)
            self.assertEqual((s.route, s.dev), ("alsa", "hw:CARD=AppleJ616HPAI,DEV=0"))

    def test_hq_with_pipewire_node_records_from_it(self):
        q = self.mac(J616S_PCM)
        inv = pd.inventory(self.root, query=q)
        with mock.patch.object(pd, "hq_target", return_value="sgv2.mic.j616"):
            s = pd.source_for(pd.MIC_HQ, inv, root=self.root)
        self.assertEqual((s.route, s.target, s.dev), ("pipewire", "sgv2.mic.j616", None))

    def test_hq_stall_with_closed_pcm_reads_as_gate(self):
        self.mac(J616S_PCM)
        w(self.root, "/proc/asound/card0/pcm0c/sub0/status", "closed\n")
        s = pd.Source(pd.MIC_HQ, None, pcm_status=os.path.join(self.root, "proc/asound/card0/pcm0c/sub0/status"))
        s.pipe, s.state = object(), "starting"
        with mock.patch.object(s, "_teardown", lambda: None):
            self.assertFalse(s._stall_check(s.pipe))
        self.assertEqual(s.state, "blocked")

    def test_device_without_access_is_denied_not_gate(self):
        node = os.path.join(self.root, "pcmC0D1c")
        w(self.root, "/pcmC0D1c", "")
        os.chmod(node, 0)
        s = pd.Source(pd.MIC_LP, "hw:CARD=X,DEV=1", nodes=(node,))
        if os.access(node, os.R_OK | os.W_OK):
            self.skipTest("running as root")
        with mock.patch.object(pd, "gst", side_effect=AssertionError("must not get this far")):
            self.assertFalse(s.start())
        self.assertEqual(s.state, "denied")
        self.assertIn("no permission", s.detail)

    def test_lp_source_checks_its_alsa_nodes(self):
        q = self.mac(J616S_PCM)
        s = pd.source_for(pd.MIC_LP, pd.inventory(self.root, query=q), root=self.root)
        self.assertEqual(s.nodes, ("/dev/snd/controlC0", "/dev/snd/pcmC0D1c"))

    def test_stall_check_ignores_a_live_or_replaced_pipeline(self):
        s = pd.Source(pd.MIC_LP, "hw:0,1")
        s.pipe, s.state, s.buffers = object(), "live", 3
        s._stall_check(s.pipe)
        self.assertEqual(s.state, "live")
        s._stall_check(object())
        self.assertEqual(s.state, "live")


if __name__ == "__main__":
    unittest.main()
