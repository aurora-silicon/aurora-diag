# SPDX-License-Identifier: MIT
"""Privacy indicator demo: turn the camera and each microphone on and off
and watch the indicator at the top of the screen.

Three sources, in any combination:

    camera   the built-in camera (a V4L2 capture node, not a codec), shown
             live in the window
    hq-mic   the main microphone, through PipeWire (the processed sgv2 mic
             source when there is one), with a level meter
    lp-mic   the low-power microphone. Desktops hide it, so it is opened
             as a raw ALSA PCM (found by its PCM id, never a card number)

Each microphone can be played back to the default output (loopback). It
starts muted: on a laptop the speakers sit next to the microphones, so use
headphones before turning it up. Playback only ever goes to the default
sink, which is where speaker protection sits.

Nothing is recorded: frames and samples stay in memory and are dropped.
Nothing is saved to disk or sent anywhere.

The window shows the colours the indicator should draw for what is
running now (red: main mic, orange: low-power mic, green: camera; split
when several run) and what the kernel reports (the panel's live
capture_indicator state and rectangle, capture_privacy module settings,
per-device capture_privacy_indicator ownership, ISP/mic capture_active
and the ALSA PCM state). A source the kernel refuses while the panel is
off or the indicator cannot be drawn (EPERM, ENODEV) shows "blocked by
the privacy gate", not a crash.

`aurora-diag privacy-demo --camera --hq-mic --lp-mic --seconds N` runs the
same states without a window, for indicator tests.
"""

import errno
import fcntl
import glob
import json
import math
import os
import re
import struct
import subprocess
import sys
import time

CAMERA, MIC_HQ, MIC_LP = "camera", "hq-mic", "lp-mic"
KINDS = (MIC_HQ, MIC_LP, CAMERA)  # the order the indicator draws them in

# Palette B, the colours the kernel indicator draws.
COLOURS = {MIC_HQ: ("red", "#CF5665"), MIC_LP: ("orange", "#D98847"), CAMERA: ("green", "#5FC481")}
TITLES = {CAMERA: "Camera", MIC_HQ: "Main microphone", MIC_LP: "Low-power microphone"}

HQ_PCM_IDS = ("hpai",)
LP_PCM_IDS = ("lpai",)
HQ_PCM_NAMES = ("HQAI (High Quality Array Interface)", "High-Quality Microphone", "Microphone Array")
LP_PCM_NAMES = ("LPMic (Low-Power Microphone)", "Low-Power Microphone")

POLICY_MODES = {0: "off", 1: "strict", 2: "strict+locked"}

# What a refused capture looks like: the indicator gate returns ENODEV
# while the panel is off and EPERM when capture is not allowed.
GATE_ERRNOS = (errno.EPERM, errno.ENODEV)
GATE_TEXT = ("operation not permitted", "no such device", "eperm", "enodev")
BUSY_TEXT = ("device or resource busy", "ebusy")
ACCESS_TEXT = ("permission denied", "eacces")


# -- discovery -------------------------------------------------------------------

class Mic:
    def __init__(self, kind, card, device, card_id, pcm_id, name, root="/"):
        self.kind, self.card, self.device, self.card_id = kind, card, device, card_id
        self.pcm_id, self.name, self.root = pcm_id, name, root

    @property
    def alsa_device(self):
        # By card id, not number: numbers move between boots.
        return "hw:CARD=%s,DEV=%d" % (self.card_id, self.device) if self.card_id else "hw:%d,%d" % (self.card, self.device)

    @property
    def status_path(self):
        return os.path.join(self.root, "proc/asound/card%d/pcm%dc/sub0/status" % (self.card, self.device))

    def as_dict(self):
        return {"kind": self.kind, "alsa": self.alsa_device, "pcm_id": self.pcm_id, "name": self.name,
                "card": self.card, "device": self.device}


class Camera:
    def __init__(self, node, name, devnode):
        self.node, self.name, self.devnode = node, name, devnode

    def as_dict(self):
        return {"kind": CAMERA, "node": self.node, "device": self.devnode, "name": self.name}


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def classify_pcm(pcm_id, name):
    pcm_id, name = (pcm_id or "").strip(), (name or "").strip()
    if pcm_id in LP_PCM_IDS or name in LP_PCM_NAMES:
        return MIC_LP
    if pcm_id in HQ_PCM_IDS or name in HQ_PCM_NAMES:
        return MIC_HQ
    return None


def find_mics(root="/"):
    """The built-in microphones by kind, from /proc/asound/pcm. Headset and
    line inputs (jack cards) are not built-in microphones and are skipped."""
    out = {}
    text = _read(os.path.join(root, "proc/asound/pcm")) or ""
    for line in text.splitlines():
        m = re.match(r"(\d+)-(\d+):\s*(.*)$", line)
        if not m or "capture" not in line:
            continue
        fields = [f.strip() for f in m.group(3).split(" : ")]
        pcm_id, name = fields[0], fields[1] if len(fields) > 1 else ""
        kind = classify_pcm(pcm_id, name)
        if not kind or kind in out:
            continue
        card, dev = int(m.group(1)), int(m.group(2))
        card_id = (_read(os.path.join(root, "proc/asound/card%d/id" % card)) or "").strip()
        out[kind] = Mic(kind, card, dev, card_id, pcm_id, name, root)
    return out


# V4L2: VIDIOC_QUERYCAP = _IOR('V', 0, struct v4l2_capability) (104 bytes)
VIDIOC_QUERYCAP = 0x80685600
CAP_VIDEO_CAPTURE, CAP_VIDEO_CAPTURE_MPLANE = 0x1, 0x1000
CAP_M2M_MPLANE, CAP_M2M, CAP_DEVICE_CAPS = 0x4000, 0x8000, 0x80000000


def querycap(devnode):
    """The node's device_caps, or None when it cannot be opened. Opening and
    QUERYCAP do not start capture (no indicator)."""
    try:
        fd = os.open(devnode, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        buf = bytearray(104)
        fcntl.ioctl(fd, VIDIOC_QUERYCAP, buf)
        return parse_cap(buf)
    except OSError:
        return None
    finally:
        os.close(fd)


def parse_cap(buf):
    """device_caps (or capabilities, for drivers without per-node caps)
    from a struct v4l2_capability: driver[16] card[32] bus_info[32]
    version capabilities device_caps reserved[3]."""
    caps, dcaps = struct.unpack_from("<II", buf, 84)
    return dcaps if caps & CAP_DEVICE_CAPS else caps


def is_capture(caps):
    return bool(caps & (CAP_VIDEO_CAPTURE | CAP_VIDEO_CAPTURE_MPLANE)) and not caps & (CAP_M2M | CAP_M2M_MPLANE)


def find_cameras(root="/", query=querycap):
    """Camera capture nodes (codecs and scalers are memory-to-memory and are
    skipped). The main camera (apple-isp) comes first."""
    cams = []
    for d in sorted(glob.glob(os.path.join(root, "sys/class/video4linux/video*")),
                    key=lambda p: int(re.sub(r"\D", "", os.path.basename(p)) or 0)):
        node = os.path.basename(d)
        name = (_read(os.path.join(d, "name")) or "").strip()
        devnode = os.path.join("/dev", node)
        caps = query(devnode)
        if caps is None:
            # Unreadable node: fall back on the name.
            if not re.search(r"(^|-)isp\b|camera", name, re.I):
                continue
        elif not is_capture(caps):
            continue
        cams.append(Camera(node, name, devnode))
    cams.sort(key=lambda c: 0 if c.name == "apple-isp" else 1)
    return cams


def model(root="/"):
    return ((_read(os.path.join(root, "proc/device-tree/model")) or "").rstrip("\0").strip()) or os.uname().nodename


def inventory(root="/", query=querycap):
    """What this Mac has, and the reason for anything it lacks."""
    mics, cams = find_mics(root), find_cameras(root, query)
    inv = {}
    inv[CAMERA] = ({"available": True, "devices": [c.as_dict() for c in cams]} if cams else
                   {"available": False, "why": "no camera: no V4L2 capture device (this Mac has no built-in camera, or apple-isp is not bound)"})
    for kind in (MIC_HQ, MIC_LP):
        m = mics.get(kind)
        if m:
            inv[kind] = dict(m.as_dict(), available=True)
        elif kind == MIC_HQ:
            inv[kind] = {"available": False, "why": "no built-in microphone PCM (hpai): this Mac has no built-in microphone or the AOP audio driver is not bound"}
        elif MIC_HQ in mics:
            # The main microphone is there but the kernel has no low-power
            # PCM next to it: a gap in this kernel, not a fault in the Mac.
            inv[kind] = {"available": False, "known_gap": True,
                         "why": "known gap, not a failure: this kernel does not expose the low-power microphone "
                                "(no lpai PCM) on this Mac yet"}
        else:
            inv[kind] = {"available": False, "why": "no low-power microphone PCM (lpai) on this Mac/kernel"}
    return inv


# -- what should be drawn, what is reported ---------------------------------------

def expected(active):
    """The indicator colours for the running sources, in drawing order."""
    return [(k,) + COLOURS[k] for k in KINDS if k in active]


def describe(active):
    cols = expected(active)
    if not cols:
        return "no indicator"
    names = " + ".join("%s (%s)" % (c[1], TITLES[c[0]].lower()) for c in cols)
    return ("split: " if len(cols) > 1 else "") + names


def pcm_state(path):
    """(state, owner_pid) of an ALSA substream, from its proc status."""
    text = _read(path)
    if text is None:
        return None, None
    if text.strip() == "closed":
        return "closed", None
    st = re.search(r"state:\s*(\S+)", text)
    pid = re.search(r"owner_pid\s*:\s*(\d+)", text)
    return (st.group(1) if st else "open"), (int(pid.group(1)) if pid else None)


def capture_active(root="/"):
    """True/False from the ISP's capture_active attribute; None when this
    kernel does not have it."""
    vals = [(_read(p) or "").strip() for p in glob.glob(os.path.join(root, "sys/bus/platform/drivers/apple-isp/*/capture_active"))]
    if not vals:
        return None
    return any(v == "1" for v in vals)


def _indicator_owner(path):
    v = (_read(path) or "").strip()
    return v if v in ("kernel", "none") else None


def _active_flag(path):
    v = (_read(path) or "").strip()
    if v == "1":
        return True
    if v == "0":
        return False
    return None


def capture_privacy_policy(root="/"):
    """Kernel capture_privacy module parameters, or None when absent."""
    base = os.path.join(root, "sys/module/capture_privacy/parameters")
    out = {}
    for key in ("mode", "style", "camera", "panel_off"):
        raw = _read(os.path.join(base, key))
        if raw is None:
            continue
        val = raw.strip()
        if not val:
            continue
        if key == "mode":
            m = _int(val)
            out[key] = m if m is not None else val
        else:
            out[key] = val
    return out or None


def panel_indicator(root="/"):
    """Live kernel indicator state, bounding rect and style from the built-in
    panel's DRM connector (/sys/class/drm/card*-eDP-*/capture_indicator), or
    None when not exposed."""
    drm = os.path.join(root, "sys/class/drm")
    try:
        entries = sorted(os.listdir(drm))
    except OSError:
        return None
    for conn in entries:
        if "-eDP-" not in conn:
            continue
        cdir = os.path.join(drm, conn)
        raw = _read(os.path.join(cdir, "capture_indicator"))
        if raw is None:
            continue
        parts = raw.strip().split()
        if len(parts) != 6:
            continue
        state, sx, sy, sw, sh, style = parts
        nums = [_int(v) for v in (sx, sy, sw, sh)]
        if any(n is None or n < 0 for n in nums):
            continue
        return {
            "connector": conn,
            "state": state,
            "rect": nums,
            "style": style,
            "owner": _indicator_owner(os.path.join(cdir, "capture_privacy_indicator")),
        }
    return None


def camera_indicator_owner(root="/", cam_node=None):
    """The primary camera V4L2 node's capture_privacy_indicator ('kernel' or
    'none'), or None when absent."""
    if cam_node:
        return _indicator_owner(os.path.join(root, "sys/class/video4linux", cam_node, "capture_privacy_indicator"))
    for p in sorted(glob.glob(os.path.join(root, "sys/class/video4linux/video*/capture_privacy_indicator")),
                    key=lambda s: int(re.sub(r"\D", "", os.path.basename(os.path.dirname(s))) or 0)):
        owner = _indicator_owner(p)
        if owner is not None:
            return owner
    return None


def kernel_report(mics, root="/", cam_node=None):
    rep = {
        CAMERA: capture_active(root),
        "camera_indicator": camera_indicator_owner(root, cam_node),
        "indicator": panel_indicator(root),
        "policy": capture_privacy_policy(root),
    }
    for kind in (MIC_HQ, MIC_LP):
        m = mics.get(kind)
        if not m:
            rep[kind] = None
            continue
        st, pid = pcm_state(m.status_path)
        sdir = os.path.join(root, "sys/class/sound/pcmC%dD%dc" % (m.card, m.device))
        rep[kind] = {
            "state": st,
            "pid": pid,
            "active": _active_flag(os.path.join(sdir, "capture_active")),
            "indicator": _indicator_owner(os.path.join(sdir, "capture_privacy_indicator")),
        }
    return rep


def indicator_text(rep):
    """Human-readable summary of the kernel panel indicator state and policy."""
    ind = rep.get("indicator")
    pol = rep.get("policy") or {}
    pol_bits = []
    if "mode" in pol:
        mode = pol["mode"]
        label = POLICY_MODES.get(mode)
        pol_bits.append("mode %s (%s)" % (mode, label) if label else "mode %s" % mode)
    if "style" in pol:
        pol_bits.append("style %s" % pol["style"])
    if "camera" in pol:
        pol_bits.append("camera %s" % pol["camera"])
    suffix = " [%s]" % ", ".join(pol_bits) if pol_bits else ""
    if ind is not None:
        st = ind["state"]
        if st == "off":
            return "off" + suffix
        x, y, w, h = ind["rect"]
        style = ind["style"]
        return "%s (%s at %d,%d %dx%d)%s" % (st, style, x, y, w, h, suffix)
    if pol.get("mode") == 0:
        return "off" + suffix
    return "not exposed by this kernel: check the top of the screen" + suffix


def kernel_text(rep):
    parts = []
    cam = rep.get(CAMERA)
    cam_s = "streaming" if cam else "idle" if cam is False else "not exposed by this kernel (no capture_active)"
    cam_ind = rep.get("camera_indicator")
    if cam_ind is not None:
        cam_s += " [indicator: %s]" % cam_ind
    parts.append("camera: %s" % cam_s)
    for kind in (MIC_HQ, MIC_LP):
        r = rep.get(kind)
        if r is None:
            continue
        st = r["state"] or "?"
        mic_s = "%s PCM: %s%s" % ("main mic" if kind == MIC_HQ else "LP mic", st.lower(),
                                  " (pid %d)" % r["pid"] if r.get("pid") else "")
        if r.get("active") is not None:
            mic_s += ", active=%d" % (1 if r["active"] else 0)
        if r.get("indicator") is not None:
            mic_s += " [indicator: %s]" % r["indicator"]
        parts.append(mic_s)
    return "; ".join(parts)


# -- errors ------------------------------------------------------------------------

def classify_error(message, debug=""):
    """(state, text) for a GStreamer/OS error: 'blocked' for the privacy
    gate (EPERM/ENODEV), 'busy', 'denied' or 'error'."""
    t = ("%s %s" % (message or "", debug or "")).lower()
    if any(s in t for s in GATE_TEXT):
        return "blocked", "blocked by the privacy gate: the kernel refused capture (is the panel off or the lid closed?)"
    if any(s in t for s in BUSY_TEXT):
        return "busy", "in use by another program"
    if any(s in t for s in ACCESS_TEXT):
        return "denied", "no permission: run it from the logged-in desktop session"
    return "error", (message or "failed").strip()


# -- GStreamer sources ---------------------------------------------------------------

_GST = None


def gst():
    """(Gst, GLib), or raises ImportError with the packages to install."""
    global _GST
    if _GST is None:
        try:
            import gi
            gi.require_version("Gst", "1.0")
            from gi.repository import GLib, Gst
        except (ImportError, ValueError) as e:
            raise ImportError("needs PyGObject and GStreamer (python3-gobject + gstreamer1-plugins-good / "
                              "python-gobject + gst-plugins-good): %s" % e)
        Gst.init(None)
        _GST = (Gst, GLib)
    return _GST


def pw_nodes(timeout=3.0):
    """The PipeWire graph as pw-dump objects, or None when PipeWire cannot be
    reached (no session, no pw-dump)."""
    try:
        out = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=max(0.1, timeout)).stdout
        return json.loads(out or "[]")
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


HQ_WAIT_S = 4.0


def hq_target(mic=None, wait=HQ_WAIT_S, nodes=None, sleep=time.sleep, clock=time.monotonic):
    """The PipeWire node to record the main microphone from: the processed
    sgv2 mic source when there is one, else the node PipeWire made for the
    built-in microphone PCM (mic, a Mic or inventory entry). A session that
    has only just started may not have published the node yet, so look again
    for up to `wait` seconds. None when there is none."""
    deadline = clock() + wait
    while True:
        remaining = deadline - clock()
        if nodes is None or nodes is pw_nodes:
            graph = pw_nodes(timeout=max(0.1, min(3.0, remaining)))
        else:
            graph = nodes()
        target = pick_hq_target(graph or [], mic)
        if target is not None:
            return target
        remaining = deadline - clock()
        if remaining <= 0:
            return None
        sleep(min(0.5, remaining))


def _mic_card_dev(mic):
    if mic is None:
        return None
    if isinstance(mic, dict):
        card, dev = mic.get("card"), mic.get("device")
    else:
        card, dev = mic.card, mic.device
    return None if card is None or dev is None else (int(card), int(dev))


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def pick_hq_target(nodes, mic=None):
    sources = []
    for n in nodes:
        props = ((n.get("info") or {}).get("props") or {})
        if props.get("media.class") == "Audio/Source":
            sources.append(props)
    for p in sources:
        name = str(p.get("node.name", ""))
        if name.startswith("sgv2.mic.") and not name.startswith("sgv2.mic.raw."):
            return name
    # PipeWire's own node for the PCM. Its props carry the card and device
    # numbers (alsa.card, alsa.device); alsa.id is the CARD id, and the PCM
    # id (hpai) is not always there, so match the PCM we found in
    # /proc/asound by number first, then by PCM id or name.
    want = _mic_card_dev(mic)
    if want is not None:
        for p in sources:
            card = _int(p.get("alsa.card", p.get("api.alsa.pcm.card")))
            if (card, _int(p.get("alsa.device"))) == want and p.get("api.alsa.pcm.stream", "capture") == "capture":
                name = p.get("node.name")
                if name:
                    return name
    for p in sources:
        if p.get("api.alsa.pcm.id") in HQ_PCM_IDS or p.get("alsa.id") in HQ_PCM_IDS:
            name = p.get("node.name")
            if name:
                return name
    return None


def pipeline_text(kind, dev, loopback, preview, target=None, has=lambda e: True):
    """The gst-launch description for one source. Frames and samples end in
    a fakesink, the preview or the default audio output; never a file."""
    if kind == CAMERA:
        src = "v4l2src name=src device=%s ! video/x-raw,format=NV12,width=1280,height=720;video/x-raw,width=1280,height=720;video/x-raw" % dev
        if preview:
            return src + " ! videoconvert ! gtk4paintablesink name=sink"
        return src + " ! fakesink name=sink signal-handoffs=true sync=false"
    if kind == MIC_LP or (kind == MIC_HQ and dev):
        # The low-power mic is never in PipeWire; the main one only goes
        # direct when PipeWire has no node for it.
        src = "alsasrc name=src device=%s" % dev
    elif has("pipewiresrc"):
        src = "pipewiresrc name=src" + (" target-object=%s" % target if target else "")
    else:
        src = "pulsesrc name=src" + (" device=%s" % target if target else "")
    tail = " ! audioconvert ! level name=level interval=100000000 post-messages=true"
    if loopback:
        tail += " ! audioconvert ! audioresample ! volume name=vol mute=true volume=0.3 ! autoaudiosink name=sink sync=false"
    else:
        tail += " ! fakesink name=sink signal-handoffs=true sync=false"
    return src + tail


SILENCE_DB = -100.0
_LEVEL = re.compile(r"peak=\([^)]*\)\s*[{<]\s*([^}>]*)[}>]")


def level_peak(structure_text):
    """The loudest channel's peak in dB from a level message, or None."""
    m = _LEVEL.search(structure_text)
    if not m:
        return None
    vals = []
    for v in m.group(1).split(","):
        try:
            x = float(v.strip().strip('"'))
        except ValueError:
            continue
        # Digital silence is -inf; keep JSON finite.
        vals.append(x if math.isfinite(x) else SILENCE_DB)
    return max(vals) if vals else None


def unreachable(nodes):
    """The first device node this process cannot open read-write, or None."""
    for n in nodes:
        if os.path.exists(n) and not os.access(n, os.R_OK | os.W_OK):
            return n
    return None


class Source:
    """One capture source running in its own pipeline."""

    STALL_MS = 4000

    def __init__(self, kind, dev, loopback=False, preview=False, target=None, on_change=None, pcm_status=None,
                 nodes=()):
        self.kind, self.dev, self.loopback, self.preview, self.target = kind, dev, loopback, preview, target
        self.pcm_status, self.nodes = pcm_status, tuple(nodes)
        self.on_change = on_change
        self.pipe = None
        self.state, self.detail = "off", ""
        self.peak_db, self.buffers, self.max_peak_db = None, 0, None
        self.started = None
        self.paintable = None
        self.route = "alsa" if kind == MIC_LP else "pipewire" if kind == MIC_HQ else "v4l2"

    def start(self):
        # Without access to the device nodes (not the user on the seat),
        # alsa-lib cannot even resolve the card name and says ENODEV, which
        # would read as the privacy gate. Say what it is instead.
        bad = unreachable(self.nodes)
        if bad:
            self._set("denied", "no permission for %s: run it in the session logged in on this Mac's screen" % bad)
            return False
        Gst, GLib = gst()
        has = lambda e: Gst.ElementFactory.find(e) is not None
        desc = pipeline_text(self.kind, self.dev, self.loopback, self.preview, self.target, has)
        try:
            self.pipe = Gst.parse_launch(desc)
        except GLib.Error as e:
            self._set("error", "cannot build the pipeline: %s" % e.message)
            return False
        sink = self.pipe.get_by_name("sink")
        if sink is not None and sink.find_property("signal-handoffs"):
            sink.connect("handoff", self._handoff)
        elif sink is not None and self.preview:
            self.paintable = sink.props.paintable
            pad = sink.get_static_pad("sink")
            pad.add_probe(Gst.PadProbeType.BUFFER, self._probe)
        if self.loopback:
            pad = self.pipe.get_by_name("level").get_static_pad("sink")
            pad.add_probe(Gst.PadProbeType.BUFFER, self._probe)
        bus = self.pipe.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._message)
        self.started = time.monotonic()
        self._set("starting", "")
        GLib.timeout_add(self.STALL_MS, self._stall_check, self.pipe)
        if self.pipe.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            # The error message on the bus says why; poll it now.
            msg = bus.pop_filtered(Gst.MessageType.ERROR)
            if msg:
                self._message(bus, msg)
            elif self.state == "starting":
                self._set("error", "could not start")
            return self.state not in ("blocked", "busy", "denied", "error")
        return True

    def _stall_check(self, pipe):
        """Nothing arrived. For the main microphone a kernel refusal lands
        in PipeWire, not here: if its PCM never started, call it the gate."""
        if pipe is not self.pipe or self.state != "starting" or self.buffers:
            return False
        st = pcm_state(self.pcm_status)[0] if self.pcm_status else None
        self._teardown()
        if self.kind == MIC_HQ and st != "RUNNING":
            how = "PipeWire could not open it" if self.route == "pipewire" else "the ALSA PCM did not start"
            self._set("blocked", "blocked: the microphone never started (the privacy gate refused it, "
                                 "or %s)" % how)
        else:
            self._set("error", "no data arrived in %d s" % (self.STALL_MS // 1000))
        return False

    def _probe(self, pad, info):
        self._handoff()
        from gi.repository import Gst
        return Gst.PadProbeReturn.OK

    def _handoff(self, *a):
        self.buffers += 1
        if self.state == "starting":
            self.state, self.detail = "live", ""
            if self.on_change:
                gst()[1].idle_add(self.on_change, self)

    def _set(self, state, detail):
        self.state, self.detail = state, detail
        if self.on_change:
            self.on_change(self)

    def _message(self, bus, msg):
        Gst, _ = gst()
        t = msg.type
        if t == Gst.MessageType.ERROR:
            err, debug = msg.parse_error()
            st, text = classify_error(err.message, debug)
            if st == "blocked" and self.kind == CAMERA and not os.path.exists(self.dev):
                st, text = "error", "%s went away" % self.dev
            self._teardown()
            self._set(st, text)
        elif t == Gst.MessageType.ELEMENT and msg.get_structure() is not None \
                and msg.get_structure().get_name() == "level":
            p = level_peak(msg.get_structure().to_string())
            if p is not None:
                self.peak_db = p
                self.max_peak_db = p if self.max_peak_db is None else max(self.max_peak_db, p)
        elif t == Gst.MessageType.EOS:
            self._teardown()
            self._set("error", "the device stopped sending data")

    def set_loopback(self, on, volume=None):
        vol = self.pipe.get_by_name("vol") if self.pipe else None
        if vol is None:
            return False
        vol.set_property("mute", not on)
        if volume is not None:
            vol.set_property("volume", max(0.0, min(1.0, volume)))
        return True

    def _teardown(self):
        if self.pipe is not None:
            Gst, _ = gst()
            self.pipe.get_bus().remove_signal_watch()
            self.pipe.set_state(Gst.State.NULL)
            self.pipe = None

    def stop(self):
        self._teardown()
        self.peak_db = None
        if self.state in ("live", "starting"):
            self._set("off", "")

    def as_dict(self):
        return {"kind": self.kind, "state": self.state, "detail": self.detail, "buffers": self.buffers,
                "route": self.route,
                "peak_db": None if self.peak_db is None else round(self.peak_db, 1),
                "max_peak_db": None if self.max_peak_db is None else round(self.max_peak_db, 1)}


LOOKUP = object()


def source_for(kind, inv, loopback=False, preview=False, on_change=None, root="/", target=LOOKUP):
    """A Source for kind on this Mac, or None when it lacks the device. For
    the main microphone, target is the PipeWire node when the caller has
    already looked it up (None: PipeWire has none)."""
    entry = inv.get(kind) or {}
    if not entry.get("available"):
        return None
    if kind == CAMERA:
        dev = entry["devices"][0]["device"]
        return Source(kind, dev, preview=preview, on_change=on_change, nodes=(dev,))
    status = os.path.join(root, "proc/asound/card%d/pcm%dc/sub0/status" % (entry["card"], entry["device"]))
    if kind == MIC_LP:
        nodes = ("/dev/snd/controlC%d" % entry["card"], "/dev/snd/pcmC%dD%dc" % (entry["card"], entry["device"]))
        return Source(kind, entry["alsa"], loopback=loopback, on_change=on_change, pcm_status=status, nodes=nodes)
    if target is LOOKUP:
        target = hq_target(entry)
    if target is None:
        # PipeWire has no node for it (no session, or the device is not
        # published): open the built-in microphone PCM directly, by its ALSA
        # card id. Never fall back on the default source: it may be a
        # headset or a USB microphone.
        nodes = ("/dev/snd/controlC%d" % entry["card"], "/dev/snd/pcmC%dD%dc" % (entry["card"], entry["device"]))
        s = Source(kind, entry["alsa"], loopback=loopback, on_change=on_change, pcm_status=status, nodes=nodes)
        s.route = "alsa"
        return s
    s = Source(kind, None, loopback=loopback, target=target, on_change=on_change, pcm_status=status)
    s.route = "pipewire"
    return s


# -- running as the desktop user ---------------------------------------------------

def reexec_as_desktop_user(argv):
    """Root has no PipeWire session or display: run the demo as the logged-in
    desktop user (whose seat owns the camera and microphones). Returns the
    exit code, or None when there is nobody to run it as."""
    from . import demos
    u = demos.desktop_user()
    if u is None or u.pw_uid == 0:
        return None
    env = demos._user_env(u)
    if "WAYLAND_DISPLAY" in env:
        env.pop("DISPLAY", None)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cmd = ["runuser", "-u", u.pw_name, "--", "env"] + ["%s=%s" % kv for kv in env.items()] + \
        [sys.executable, "-I", "-c",
         "import sys; sys.path.insert(0, %r); from aurora_diag.cli import main; sys.exit(main())" % here] + argv
    try:
        return subprocess.call(cmd, cwd=u.pw_dir)
    except KeyboardInterrupt:
        return 130


# -- headless ----------------------------------------------------------------------

EXIT_OK, EXIT_ERROR, EXIT_ABSENT, EXIT_BLOCKED = 0, 1, 2, 3


def run_headless(kinds, seconds, loopback=False, as_json=False, out=sys.stdout, root="/"):
    """Run the requested sources for `seconds` and report once a second.
    Exit 0: all ran; 2: a requested device is absent; 3: the privacy gate
    refused one; 1: any other failure."""
    inv = inventory(root)
    mics = find_mics(root)
    cam_node = inv[CAMERA]["devices"][0].get("node") if inv[CAMERA]["available"] else None
    missing = [k for k in kinds if not inv[k]["available"]]
    for k in missing:
        _emit(out, as_json, {"event": "absent", "kind": k, "why": inv[k]["why"]},
              "%s: not on this Mac: %s" % (TITLES[k], inv[k]["why"]))
    if not [k for k in kinds if k not in missing]:
        _emit(out, as_json, {"event": "done", "exit": EXIT_ABSENT, "sources": [], "absent": missing}, "done (exit 2): nothing to run here")
        return EXIT_ABSENT
    try:
        Gst, GLib = gst()
    except ImportError as e:
        _emit(out, as_json, {"event": "error", "why": str(e)}, str(e))
        return EXIT_ERROR
    loop = GLib.MainLoop()
    sources = [s for s in (source_for(k, inv, loopback=loopback, root=root) for k in kinds if k not in missing) if s]
    for s in sources:
        if s.state != "off":
            continue  # could not even be set up; its detail says why
        s.start()
        if loopback:
            s.set_loopback(True)
    deadline = time.monotonic() + seconds

    def tick():
        active = [s.kind for s in sources if s.state == "live"]
        rep = kernel_report(mics, root, cam_node=cam_node)
        rec = {"event": "status", "t": round(seconds - max(0.0, deadline - time.monotonic()), 1),
               "expected": [c[2] for c in expected(active)], "expected_text": describe(active),
               "kernel": rep, "sources": [s.as_dict() for s in sources]}
        _emit(out, as_json, rec, "%5.1fs  should show: %s | indicator: %s | kernel: %s | %s" % (
            rec["t"], rec["expected_text"], indicator_text(rep), kernel_text(rep),
            ", ".join("%s %s%s" % (s.kind, s.state, "" if s.peak_db is None else " %.0f dB" % s.peak_db) for s in sources)))
        if time.monotonic() >= deadline or all(s.state not in ("live", "starting") for s in sources):
            loop.quit()
            return False
        return True

    GLib.timeout_add(1000, tick)
    try:
        if sources:
            loop.run()
    except KeyboardInterrupt:
        pass
    finally:
        for s in sources:
            s.stop()
    res = [s.as_dict() for s in sources]
    states = [s["state"] for s in res]
    rc = EXIT_BLOCKED if "blocked" in states else EXIT_ERROR if any(
        st not in ("off", "live") or r["buffers"] == 0 for st, r in zip(states, res)) else EXIT_ABSENT if missing else EXIT_OK
    _emit(out, as_json, {"event": "done", "exit": rc, "sources": res, "absent": missing},
          "done (exit %d): %s" % (rc, "; ".join("%s %s, %d buffers%s%s" % (
              r["kind"], "ran" if r["state"] == "off" and r["buffers"] else r["state"], r["buffers"],
              "" if r["max_peak_db"] is None else ", peak %.0f dB" % r["max_peak_db"],
              ": " + r["detail"] if r["detail"] else "") for r in res) or "nothing ran"))
    return rc


def _emit(out, as_json, rec, text):
    print(json.dumps(rec, default=str, allow_nan=False) if as_json else text, file=out, flush=True)


# -- entry -------------------------------------------------------------------------

def has_display():
    return bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))


def main(args):
    kinds = [k for k, on in ((CAMERA, args.camera), (MIC_HQ, args.hq_mic), (MIC_LP, args.lp_mic)) if on]
    if os.geteuid() == 0 and not args.list:
        rc = reexec_as_desktop_user(sys.argv[1:])
        if rc is not None:
            return rc
    if args.list:
        inv = inventory()
        if args.json:
            print(json.dumps({"schema": "aurora-diag/privacy-demo", "version": 1, "model": model(), "sources": inv}))
        else:
            print(model())
            for k in (CAMERA, MIC_HQ, MIC_LP):
                e = inv[k]
                print("  %-22s %s" % (TITLES[k], (e.get("alsa") or e.get("devices", [{}])[0].get("device")) + "  " +
                                       (e.get("name") or e.get("devices", [{}])[0].get("name") or "") if e["available"] else "not available: " + e["why"]))
        return 0
    if (kinds or args.seconds is not None) and not args.window:
        if not kinds:
            inv = inventory()
            kinds = [k for k in (CAMERA, MIC_HQ, MIC_LP) if inv[k]["available"]]
        return run_headless(kinds, args.seconds or 10, loopback=args.loopback, as_json=args.json)
    if not has_display():
        print("privacy-demo: no display here. Run it in the desktop session, or headless with "
              "--camera/--hq-mic/--lp-mic --seconds N.", file=sys.stderr)
        return EXIT_ERROR
    from . import privacydemo_gui
    return privacydemo_gui.run(start=kinds, seconds=args.seconds, show_picture=not args.hide_picture)
