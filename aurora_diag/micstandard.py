# SPDX-License-Identifier: MIT
"""`aurora-diag mic-standard`: does this Mac follow the built-in microphone
standard (the kernel's Documentation/sound/soc/apple-microphones.rst and
speakerguardd's microphone graph)?

Kernel ALSA: one card, driver aop_audio, id Apple<chassis>Mic, short and
long name "<machine-kind> Microphones" (no board code: the desktop names
the device after it), PCM 0 "hpai" named "HQAI
(High Quality Array Interface)", PCM 1 "lpai" named "LPMic (Low-Power
Microphone)", and the components hqai:<n>ch@<rate> / lpmic:<n>ch@<rate>.

PipeWire (the desktop user's session): exactly one built-in microphone
source, the processed array sgv2.mic.<chassis> "<Mac model> Microphone" as
macOS names it, the default input unless an external one is chosen; no
other source on the microphone card (no generic "Built-in Audio
Multichannel") and no node of any kind on the low-power microphone (lpai):
it is a kernel ALSA device only, never a desktop input.

Read only by default: nothing opens a PCM (the card information comes from
the control device), so the check never asks for the capture indicator.
--gate also opens the lpai PCM for a moment. Where the audio node routes the
low-power microphone to a capture indicator (apple,lpai-indicator), it must
capture with the panel on (the orange indicator shows) and the kernel must
refuse it with the panel off (EPERM). Without that route (the camera-light
Macs, whose desktop shows the indicator for now) it must capture either way,
reported as INFO. The PCM's idle capture_privacy_indicator ("kernel" or
"none"), where the kernel has it, must agree with the node. Exit 0 when no
row fails, 1 when one fails, 2 when the Mac has no built-in microphones
(Mac mini, Mac Studio)."""

import errno
import fcntl
import json
import os
import re
import struct
import subprocess
import sys

PASS, FAIL, INFO = "PASS", "FAIL", "INFO"
HQAI = ("hpai", "HQAI (High Quality Array Interface)")
LPMIC = ("lpai", "LPMic (Low-Power Microphone)")
# The older kernels' microphone cards, to say what a Mac still runs.
OLD_CARD = re.compile(r"^Apple([A-Z][0-9]+[a-z]?)(HPAI|AOP)$")
CARD = re.compile(r"^Apple([A-Z][0-9]+[a-z]?)Mic$")
AOP_DRIVERS = ("aop_audio", "t8140-aop-audio")
# struct snd_ctl_card_info and SNDRV_CTL_IOCTL_CARD_INFO (uapi/sound/asound.h)
_CARD_INFO = struct.Struct("ii16s16s32s80s16s80s128s")
_CARD_INFO_IOCTL = (2 << 30) | (_CARD_INFO.size << 16) | (ord("U") << 8) | 0x01
_MODEL = re.compile(r"^(?:Apple )?(Mac[A-Za-z ]*?|iMac[A-Za-z ]*?)(?: \(.*\))?$")


def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _str(b):
    return b.split(b"\0", 1)[0].decode("utf-8", "replace").strip() if b else ""


def cards(proc="/proc/asound"):
    """[{number, id, driver, short, long}] from /proc/asound/cards."""
    out, lines = [], (_read(os.path.join(proc, "cards")) or b"").decode("utf-8", "replace").splitlines()
    for i, l in enumerate(lines):
        m = re.match(r"^\s*(\d+) \[(\S+)\s*\]: (\S+) - (.*)$", l)
        if m:
            long = lines[i + 1].strip() if i + 1 < len(lines) else ""
            out.append({"number": int(m.group(1)), "id": m.group(2), "driver": m.group(3), "short": m.group(4).strip(),
                        "long": long})
    return out


def capture_pcms(proc, card):
    """{device: (id, name)} of a card's capture PCMs."""
    found, d = {}, os.path.join(proc, card)
    try:
        names = os.listdir(d)
    except OSError:
        return found
    for n in names:
        m = re.fullmatch(r"pcm(\d+)c", n)
        if not m:
            continue
        info = dict(l.split(": ", 1) for l in (_read(os.path.join(d, n, "info")) or b"").decode().splitlines()
                    if ": " in l)
        found[int(m.group(1))] = (info.get("id", "").strip(), info.get("name", "").strip())
    return found


def components(number, dev="/dev/snd"):
    """The card's components, from its control device (no PCM opened)."""
    try:
        fd = os.open(os.path.join(dev, "controlC%d" % number), os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        return _str(_CARD_INFO.unpack(fcntl.ioctl(fd, _CARD_INFO_IOCTL, bytes(_CARD_INFO.size)))[8])
    except OSError:
        return None
    finally:
        os.close(fd)


def dt_mic(dt="/proc/device-tree"):
    """{chassis, kind, family} of the running Mac's AOP audio node with a
    microphone array, or None (the speakerguardd rule: an "audio" node whose
    dma-names lists the array's stream)."""
    family = None
    m = _MODEL.match(_str(_read(os.path.join(dt, "model"))))
    if m:
        family = m.group(1).strip()
    for d, dirs, files in os.walk(dt):
        dirs.sort()
        if os.path.basename(d) != "audio" or "apple,chassis-name" not in files:
            continue
        status = _str(_read(os.path.join(d, "status")))
        names = [x.decode("utf-8", "replace") for x in (_read(os.path.join(d, "dma-names")) or b"").split(b"\0") if x]
        if status in ("", "okay", "ok") and ("dma" in names or "hpai" in names):
            return {"chassis": _str(_read(os.path.join(d, "apple,chassis-name"))),
                    "kind": _str(_read(os.path.join(d, "apple,machine-kind"))), "family": family,
                    "lpai_indicator": "apple,lpai-indicator" in files,
                    "hpai_indicator": "apple,hpai-indicator" in files}
    return None


def pw_sources(user=None):
    """(nodes, default) of the desktop user's PipeWire: every node's
    properties and the configured default source, or (None, None) without a
    session."""
    cmd = ["pw-dump"]
    if user is not None:
        cmd = ["runuser", "-u", user[0], "--", "env", "XDG_RUNTIME_DIR=/run/user/%d" % user[1]] + cmd
    try:
        dump = json.loads(subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout or "null")
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, None
    if not isinstance(dump, list):
        return None, None
    sources, default = [], None
    for o in dump:
        info = o.get("info") or {}
        props = info.get("props") or {}
        if (o.get("type") or "").endswith(":Node"):
            sources.append(props)
        # pw-dump puts a metadata object's props at the top level, not in info
        meta = o.get("props") or props
        if (o.get("type") or "").endswith(":Metadata") and meta.get("metadata.name") == "default":
            for e in o.get("metadata") or []:
                if e.get("key") in ("default.audio.source", "default.configured.audio.source"):
                    v = e.get("value")
                    name = v.get("name") if isinstance(v, dict) else None
                    if e.get("key") == "default.audio.source" or default is None:
                        default = name or default
    return sources, default


def lpai_owner(number, sysfs="/sys/class/sound"):
    """The lpai PCM's capture_privacy_indicator ("kernel" or "none"), or None
    on a kernel without the attribute. Read while idle: an active capture can
    read "none" for a while on a kernel-owned PCM."""
    return _str(_read(os.path.join(sysfs, "pcmC%dD1c" % number, "capture_privacy_indicator"))) or None


def check(proc="/proc/asound", dev="/dev/snd", dt="/proc/device-tree", pw=pw_sources, user=None, gate=None,
          sysfs="/sys/class/sound"):
    """(exit status, rows); a row is (PASS|FAIL|INFO, item, detail)."""
    rows = []

    def row(ok, item, detail=""):
        rows.append((PASS if ok else FAIL, item, detail))

    mic = dt_mic(dt)
    all_cards = cards(proc)
    mics = [c for c in all_cards if CARD.match(c["id"]) or OLD_CARD.match(c["id"])]
    if mic is None and not mics:
        return 2, [("N/A", "built-in microphones", "this Mac has none (no AOP audio node with a microphone array)")]
    ch = mic["chassis"] if mic else (CARD.match(mics[0]["id"]) or OLD_CARD.match(mics[0]["id"])).group(1)
    kind = mic["kind"] if mic else None
    family = (mic or {}).get("family") or kind

    # -- kernel ALSA
    row(len(mics) == 1, "one microphone card", ", ".join(c["id"] for c in mics) or "none")
    card = next((c for c in mics if c["id"] == "Apple%sMic" % ch), None)
    if card is None:
        old = mics[0]["id"] if mics else "no card"
        row(False, "card id Apple%sMic" % ch, "%s (a kernel without the standard)" % old)
        return 1, rows
    row(True, "card id Apple%sMic" % ch, card["id"])
    row(card["driver"] == "aop_audio", "card driver aop_audio", card["driver"])
    want = "%s Microphones" % kind if kind else None
    name_ok = card["short"] == card["long"] and (card["long"] == want if want else (
        card["long"].endswith(" Microphones") and not BOARD_CODE.search(card["long"])))
    row(name_ok, "card name \"%s\"" % (want or "<Mac> Microphones"), "short %r, long %r" % (card["short"], card["long"]))
    pcms = capture_pcms(proc, card["id"])
    row(pcms.get(0) == HQAI, "device 0 = %s %r" % HQAI, repr(pcms.get(0)))
    row(pcms.get(1) == LPMIC, "device 1 = %s %r" % LPMIC,
        repr(pcms.get(1)) if 1 in pcms else "no device 1 (the driver has no LPMic yet)")
    extra = sorted(set(pcms) - {0, 1})
    row(not extra, "no other capture PCMs", ", ".join("%d %r" % (d, pcms[d]) for d in extra) or "none")
    comp = components(card["number"], dev)
    if comp is None:
        row(False, "card components", "control device unreadable (run as root or the seat user)")
    else:
        row(re.search(r"(?:^| )hqai:\d+ch@\d+(?: |$)", comp) is not None, "component hqai:<n>ch@<rate>", comp)
        if 1 in pcms:
            row(re.search(r"(?:^| )lpmic:\d+ch@\d+(?: |$)", comp) is not None, "component lpmic:<n>ch@<rate>", comp)

    # -- the gate (opt-in: opens the lpai PCM for a moment)
    if gate is not None and 1 in pcms:
        gated = mic is None or mic["lpai_indicator"]
        owner = lpai_owner(card["number"], sysfs)
        if owner is not None:
            row(owner == ("kernel" if gated else "none"), "lpai indicator owner matches the node",
                "%s, node %s apple,lpai-indicator" % (owner, "has" if gated else "has no"))
        panel, outcome = gate(card["id"], comp)
        if not gated:
            if outcome == CAPTURED:
                rows.append((INFO, "lpai ungated (interim, camera-light Mac)", "captured; the desktop shows the indicator"))
            else:
                row(False, "lpai captures (ungated, camera-light Mac)", outcome)
        elif panel is None:
            row(False, "lpai gate", "no internal panel state to read")
        elif panel:
            row(outcome == CAPTURED, "lpai captures with the panel on (orange)", outcome)
        else:
            row(outcome == REFUSED, "lpai refused with the panel off (EPERM)", outcome)

    # -- PipeWire
    nodes, default = pw(user)
    if nodes is None:
        row(False, "PipeWire session", "no PipeWire session to read (pass --user, or run in the desktop session)")
        return 1, rows
    k = ch.lower()
    name = "sgv2.mic.%s" % k
    fam = family or "<Mac>"
    sources = [n for n in nodes if n.get("media.class") == "Audio/Source"]
    hq = next((s for s in sources if s.get("node.name") == name), None)
    row(hq is not None and hq.get("node.description") == "%s Microphone" % fam,
        "source %s \"%s Microphone\"" % (name, fam), repr(hq.get("node.description")) if hq else "missing")

    def on_card(n):
        path = str(n.get("api.alsa.path", ""))
        return (n.get("alsa.id") == card["id"] or ("%s," % card["id"]) in path or ("CARD=%s," % card["id"]) in path
                or str(n.get("alsa.card_name", "")) == card["short"])

    others = [s.get("node.name") for s in sources if s.get("node.name") != name
              and (on_card(s) or str(s.get("node.name", "")).startswith("sgv2.mic."))]
    row(not others, "no other source on the microphone card", ", ".join(others) or "none")

    # macOS never puts the board code in a device name ("MacBook Neo
    # Microphone", not "MacBook Neo J700 Microphone"): no input or output
    # the desktop lists for this Mac's own audio may carry one.
    own = [n for n in nodes if n.get("media.class") in ("Audio/Source", "Audio/Sink")
           and (str(n.get("node.name", "")).startswith("sgv2.") or str(n.get("alsa.id", "")).startswith("Apple"))]
    coded = ["%s %r" % (n.get("node.name"), n.get("node.description")) for n in own
             if BOARD_CODE.search(str(n.get("node.description", "")))]
    row(not coded, "no board code in the Mac's device names", ", ".join(coded) or "none")

    def lpai(n):
        path = str(n.get("api.alsa.path", ""))
        return (n.get("api.alsa.pcm.id") == LPMIC[0]
                or (on_card(n) and (path.endswith(",1") or path.endswith("DEV=1") or str(n.get("alsa.device")) == "1")))

    lp = [n.get("node.name") for n in nodes if lpai(n)]
    row(not lp, "no PipeWire node on the low-power microphone", ", ".join(map(str, lp)) or "none")
    external = default is not None and default != name and not any(
        s.get("node.name") == default and on_card(s) for s in sources) and not str(default).startswith("sgv2.mic.")
    row(default == name or external, "default input is %s" % name,
        "default %s%s" % (default, " (an external input the user chose)" if external else ""))
    return (0 if all(r[0] != FAIL for r in rows) else 1), rows


BOARD_CODE = re.compile(r"\b[JK]\d{3}[a-z]{0,2}\b")
CAPTURED = "captured"
REFUSED = "refused"


def _alsa_capture(name, fmt, channels, rate):
    """Capture one second from an ALSA PCM through libasound: 0 when all of
    it was read, else the negative errno of the step that failed (open,
    hw params or read). The errno matters: the kernel refuses the lpai PCM
    with EPERM at hw params, which arecord prints without naming it."""
    import ctypes
    import ctypes.util
    try:
        lib = ctypes.CDLL(ctypes.util.find_library("asound") or "libasound.so.2")
    except OSError:
        return None
    pcm = ctypes.c_void_p()
    rc = lib.snd_pcm_open(ctypes.byref(pcm), name.encode(), 1, 0)   # SND_PCM_STREAM_CAPTURE
    if rc < 0:
        return rc
    try:
        rc = lib.snd_pcm_set_params(pcm, fmt, 3, channels, rate, 0, 500000)   # RW_INTERLEAVED, 0.5 s
        if rc < 0:
            return rc
        buf = ctypes.create_string_buffer(rate * channels * 4)
        lib.snd_pcm_readi.restype = ctypes.c_long
        got = 0
        while got < rate:
            n = lib.snd_pcm_readi(pcm, buf, ctypes.c_ulong(rate - got))
            if n < 0:
                return n
            got += n
        return 0
    finally:
        lib.snd_pcm_close(pcm)


SND_PCM_FORMAT_S16_LE = 2
SND_PCM_FORMAT_S32_LE = 10


def _lpai_capture(card_id, comp, capture=_alsa_capture):
    """CAPTURED when a one-second capture on the card's lpai PCM ran to the
    end, REFUSED when the kernel refused it with EPERM, otherwise a short
    reason (no libasound, busy, a layout the PCM does not offer): only the
    first two answer the question the gate row asks."""
    m = re.search(r"(?:^| )lpmic:(\d+)ch@(\d+)(?: |$)", comp or "")
    if m is None:
        return "no lpmic:<n>ch@<rate> component to open the PCM with"
    name = "hw:CARD=%s,DEV=1" % card_id
    rc = None
    for fmt in (SND_PCM_FORMAT_S32_LE, SND_PCM_FORMAT_S16_LE):
        rc = capture(name, fmt, int(m.group(1)), int(m.group(2)))
        if rc is None:
            return "libasound not found"
        if rc == 0:
            return CAPTURED
        if rc == -errno.EPERM:
            return REFUSED
        if rc != -errno.EINVAL:   # EINVAL = this sample format is not offered: try the next
            break
    return "capture failed: %s" % os.strerror(-rc)


def panel_gate(card_id, comp, drm="/sys/class/drm", capture=_lpai_capture):
    """(panel on, capture outcome): the internal panel's state from DRM (an
    eDP connector's dpms) and what a one-second capture on the card's lpai
    PCM did. (None, None) without an internal panel."""
    panel = None
    try:
        for c in sorted(os.listdir(drm)):
            if "-eDP-" in c:
                status = _str(_read(os.path.join(drm, c, "status")))
                dpms = _str(_read(os.path.join(drm, c, "dpms")))
                panel = status == "connected" and dpms == "On"
                break
    except OSError:
        pass
    if panel is None:
        return None, None
    return panel, capture(card_id, comp)


def main(args):
    user = None
    name = getattr(args, "user", None) or os.environ.get("SUDO_USER")
    if os.geteuid() == 0 and name:
        import pwd
        try:
            u = pwd.getpwnam(name)
            user = (u.pw_name, u.pw_uid)
        except KeyError:
            print("no such user: %s" % name, file=sys.stderr)
            return 1
    status, rows = check(user=user, gate=panel_gate if getattr(args, "gate", False) else None)
    if getattr(args, "json", False):
        print(json.dumps({"result": {0: "pass", 1: "fail", 2: "n/a"}[status],
                          "rows": [{"state": s, "item": i, "detail": d} for s, i, d in rows]}, indent=1))
    else:
        for s, i, d in rows:
            print("%-4s  %s%s" % (s, i, ("  (%s)" % d) if d else ""))
        print({0: "mic-standard: PASS", 1: "mic-standard: FAIL", 2: "mic-standard: N/A (no built-in microphones)"}[status])
    return status
