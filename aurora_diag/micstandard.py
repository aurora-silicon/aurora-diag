# SPDX-License-Identifier: MIT
"""`aurora-diag mic-standard`: does this Mac follow the built-in microphone
standard (the kernel's Documentation/sound/soc/apple-microphones.rst and
speakerguardd's microphone graph)?

Kernel ALSA: one card, driver aop_audio, id Apple<chassis>Mic, short and
long name "<machine-kind> <chassis> Microphones", PCM 0 "hpai" named "HQAI
(High Quality Array Interface)", PCM 1 "lpai" named "LPMic (Low-Power
Microphone)", and the components hqai:<n>ch@<rate> / lpmic:<n>ch@<rate>.

PipeWire (the desktop user's session): exactly two built-in microphone
sources, sgv2.mic.hqai.<chassis> "<Mac> Microphone" and
sgv2.mic.lpmic.<chassis> "<Mac> Low-Power Microphone" with a lower priority,
no other source on the microphone card (no generic "Built-in Audio
Multichannel"), and the LPMic never the default.

Read only: nothing opens a PCM (the card information comes from the control
device), so the check never asks for the capture indicator. Exit 0 when
every row passes, 1 when one fails, 2 when the Mac has no built-in
microphones (Mac mini, Mac Studio)."""

import fcntl
import json
import os
import re
import struct
import subprocess
import sys

PASS, FAIL = "PASS", "FAIL"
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
                    "kind": _str(_read(os.path.join(d, "apple,machine-kind"))), "family": family}
    return None


def pw_sources(user=None):
    """(sources, default) of the desktop user's PipeWire: the Audio/Source
    nodes' properties and the configured default source, or (None, None)
    without a session."""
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
        if props.get("media.class") == "Audio/Source":
            sources.append(props)
        if (o.get("type") or "").endswith(":Metadata") and props.get("metadata.name") == "default":
            for e in o.get("metadata") or []:
                if e.get("key") in ("default.audio.source", "default.configured.audio.source"):
                    v = e.get("value")
                    name = v.get("name") if isinstance(v, dict) else None
                    if e.get("key") == "default.audio.source" or default is None:
                        default = name or default
    return sources, default


def check(proc="/proc/asound", dev="/dev/snd", dt="/proc/device-tree", pw=pw_sources, user=None):
    """(exit status, rows); a row is (PASS|FAIL, item, detail)."""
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
    want = "%s %s Microphones" % (kind, ch) if kind else None
    name_ok = card["short"] == card["long"] and (card["long"] == want if want else card["long"].endswith(" %s Microphones" % ch))
    row(name_ok, "card name \"%s\"" % (want or "<Mac> %s Microphones" % ch), "short %r, long %r" % (card["short"], card["long"]))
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

    # -- PipeWire
    sources, default = pw(user)
    if sources is None:
        row(False, "PipeWire session", "no PipeWire session to read (pass --user, or run in the desktop session)")
        return 1, rows
    k = ch.lower()
    by = {s.get("node.name"): s for s in sources}
    hq, lp = by.get("sgv2.mic.hqai.%s" % k), by.get("sgv2.mic.lpmic.%s" % k)
    fam = family or "<Mac>"
    row(hq is not None and hq.get("node.description") == "%s Microphone" % fam,
        "source sgv2.mic.hqai.%s \"%s Microphone\"" % (k, fam), repr(hq.get("node.description")) if hq else "missing")
    row(lp is not None and lp.get("node.description") == "%s Low-Power Microphone" % fam,
        "source sgv2.mic.lpmic.%s \"%s Low-Power Microphone\"" % (k, fam),
        repr(lp.get("node.description")) if lp else "missing")
    if hq is not None and lp is not None:
        hp, lpp = int(hq.get("priority.session") or 0), int(lp.get("priority.session") or 0)
        row(lpp < hp, "LPMic priority below HQAI", "%d < %d" % (lpp, hp))
    others = [s.get("node.name") for s in sources
              if s.get("node.name") not in ("sgv2.mic.hqai.%s" % k, "sgv2.mic.lpmic.%s" % k)
              and (s.get("alsa.id") == card["id"] or card["id"] in str(s.get("api.alsa.path", ""))
                   or str(s.get("alsa.card_name", "")) == card["short"]
                   or (str(s.get("node.name", "")).startswith("sgv2.mic.") and ".raw." not in str(s.get("node.name"))))]
    row(not others, "no other source on the microphone card", ", ".join(others) or "none")
    row(default != "sgv2.mic.lpmic.%s" % k, "LPMic is not the default source", "default %s" % default)
    return (0 if all(r[0] == PASS for r in rows) else 1), rows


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
    status, rows = check(user=user)
    if getattr(args, "json", False):
        print(json.dumps({"result": {0: "pass", 1: "fail", 2: "n/a"}[status],
                          "rows": [{"state": s, "item": i, "detail": d} for s, i, d in rows]}, indent=1))
    else:
        for s, i, d in rows:
            print("%-4s  %s%s" % (s, i, ("  (%s)" % d) if d else ""))
        print({0: "mic-standard: PASS", 1: "mic-standard: FAIL", 2: "mic-standard: N/A (no built-in microphones)"}[status])
    return status
