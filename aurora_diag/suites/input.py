# SPDX-License-Identifier: MIT
"""Input verification suite: keyboard, trackpad, Force Touch, kbd backlight, touchscreen, Touch Bar."""

import re

from .. import suite, sysfs
from ..probe import timed

NAME = "input"
ORDER = 140
TITLE = "Input & Touch"
DESCRIPTION = "Keyboard, trackpad, Force Touch, keyboard backlight, touchscreen, Touch Bar, external Touch ID"
CELLS = ("input", "kbd-backlight", "touchscreen", "touchbar", "touchid-external")

EXTERNAL_TOUCHID_PIDS = frozenset(("029a", "029c", "0320"))


def _input_events():
    events = []
    for entry in sysfs.listdir("/sys/class/input"):
        if not re.fullmatch(r"event\d+", entry):
            continue
        d = "/sys/class/input/" + entry
        name = (sysfs.read(d + "/device/name") or "").strip()
        if not name:
            continue
        events.append({"event": entry, "name": name})
    events.sort(key=lambda e: int(e["event"][5:]))
    return events


def _kbd_backlights():
    leds = []
    for entry in sysfs.listdir("/sys/class/leds"):
        if "kbd_backlight" not in entry.lower():
            continue
        d = "/sys/class/leds/" + entry
        leds.append({
            "led": entry,
            "brightness": sysfs.read_int(d + "/brightness"),
            "max_brightness": sysfs.read_int(d + "/max_brightness"),
        })
    return leds


def _dt_has(pattern_re):
    for base in ("/sys/firmware/devicetree/base", "/proc/device-tree"):
        if not sysfs.isdir(base):
            continue
        subs = [""] + [e for e in sysfs.listdir(base) if e == "soc" or e.startswith("soc@") or e == "arm-io"]
        for sub in subs:
            p = (base + "/" + sub) if sub else base
            for name in sysfs.listdir(p):
                subp = p + "/" + name
                if pattern_re.search(name):
                    st = sysfs.dt_strings(subp + "/status")
                    if not st or st[0] in ("okay", "ok"):
                        return True
                # Check direct children of input/fifo/spi/i2c nodes (e.g. fifo@.../input@.../kiwi)
                if name.startswith(("fifo@", "spi@", "i2c@", "mtp")):
                    for child in sysfs.listdir(subp):
                        cp = subp + "/" + child
                        if pattern_re.search(child):
                            st = sysfs.dt_strings(cp + "/status")
                            if not st or st[0] in ("okay", "ok"):
                                return True
                        if child.startswith("input@"):
                            for gchild in sysfs.listdir(cp):
                                if pattern_re.search(gchild):
                                    st = sysfs.dt_strings(cp + "/" + gchild + "/status")
                                    if not st or st[0] in ("okay", "ok"):
                                        return True
    return False


def _external_touchid_usb():
    found = []
    for entry in sysfs.listdir("/sys/bus/usb/devices"):
        if ":" in entry:
            continue
        d = "/sys/bus/usb/devices/" + entry
        vid = (sysfs.read(d + "/idVendor") or "").strip().lower()
        pid = (sysfs.read(d + "/idProduct") or "").strip().lower()
        prod = (sysfs.read(d + "/product") or "").strip()
        if vid == "05ac" and (pid in EXTERNAL_TOUCHID_PIDS or ("touch id" in prod.lower() and "keyboard" in prod.lower())):
            found.append({"port": entry, "id": "%s:%s" % (vid, pid), "product": prod or "Apple Magic Keyboard with Touch ID"})
    return found


def run(machine, options):
    timeout = min(float((options or {}).get("timeout", 15.0)), 8.0)
    checks = []
    cells = {}
    details = {}

    events, eerr = timed(_input_events, timeout)
    if eerr or events is None:
        checks.append(suite.row("input.hid", "fail", "input event probe " + (eerr or "failed"), cell="input"))
        cells["input"] = suite.cell("fail", "broken", "input probe failed", passive=True)
        events = []
    else:
        details["events"] = events
        kbds = [e["name"] for e in events if re.search(r"\bkeyboard\b", e["name"], re.I)]
        trackpads = [e["name"] for e in events if re.search(r"(trackpad|multi-touch|touchpad|magic trackpad)", e["name"], re.I) and "force click" not in e["name"].lower() and "touch screen" not in e["name"].lower()]
        force = [e["name"] for e in events if re.search(r"(force click|actuator|haptic)", e["name"], re.I)]
        mice = [e["name"] for e in events if re.search(r"\bmouse\b", e["name"], re.I)]
        details["summary"] = {
            "keyboards": kbds,
            "trackpads": trackpads,
            "force_touch": force,
            "mice": mice,
        }
        is_laptop = "MacBook" in (getattr(machine, "model", None) or "")
        parts = []
        if kbds:
            parts.append("kbd=%s" % kbds[0])
        if trackpads:
            parts.append("trackpad=%s" % trackpads[0])
        if force:
            parts.append("haptics=%s" % force[0])
        if mice and not trackpads:
            parts.append("mouse=%s" % mice[0])

        if kbds and (trackpads or not is_laptop):
            checks.append(suite.row("input.hid", "pass", "; ".join(parts), cell="input"))
            cells["input"] = suite.cell("pass", "working", "; ".join(parts), passive=True)
        elif is_laptop and (kbds or trackpads):
            checks.append(suite.row("input.hid", "warn", "partial laptop input (%s)" % ("; ".join(parts)), cell="input"))
            cells["input"] = suite.cell("warn", "partial", "; ".join(parts), passive=True)
        elif is_laptop:
            checks.append(suite.row("input.hid", "fail", "no keyboard or trackpad event device bound", cell="input"))
            cells["input"] = suite.cell("fail", "broken", "no laptop keyboard/trackpad bound", passive=True)
        elif parts:
            checks.append(suite.row("input.hid", "pass", "; ".join(parts), cell="input"))
            cells["input"] = suite.cell("pass", "working", "; ".join(parts), passive=True)
        else:
            checks.append(suite.row("input.hid", "skip", "no external keyboard/pointer attached (headless desktop)", cell="input"))
            cells["input"] = suite.cell("skip", "untested", "no external input attached", passive=True)

    # 2. Keyboard backlight (read-only)
    leds, lerr = timed(_kbd_backlights, timeout)
    if lerr or leds is None:
        checks.append(suite.row("input.kbd_backlight", "warn", "LED probe " + (lerr or "failed"), cell="kbd-backlight"))
        cells["kbd-backlight"] = suite.cell("warn", "partial", "LED probe failed", passive=True)
    else:
        details["kbd_backlight"] = leds
        good = [x for x in leds if (x.get("max_brightness") or 0) > 0]
        if good:
            b = good[0]
            checks.append(suite.row(
                "input.kbd_backlight", "pass",
                "%s brightness=%s/%s (read-only)" % (b["led"], b.get("brightness"), b.get("max_brightness")),
                cell="kbd-backlight",
            ))
            cells["kbd-backlight"] = suite.cell("pass", "working", "%s (%s/%s)" % (b["led"], b.get("brightness"), b.get("max_brightness")), passive=True)
        elif leds:
            checks.append(suite.row("input.kbd_backlight", "warn", "kbd_backlight LED has max_brightness=0", cell="kbd-backlight"))
            cells["kbd-backlight"] = suite.cell("warn", "partial", "kbd_backlight max_brightness=0", passive=True)
        else:
            checks.append(suite.row("input.kbd_backlight", "skip", "no keyboard backlight LED hardware", cell="kbd-backlight"))
            cells["kbd-backlight"] = suite.cell("na", "na", "no keyboard backlight hardware", passive=True)

    # 3. Touchscreen (Kiwi / Z2 / MTP touch screen)
    ts_events = [e["name"] for e in events if re.search(r"(touch\s*screen|kiwi|z2.*touch)", e["name"], re.I)]
    ts_dt = _dt_has(re.compile(r"^(kiwi|touchscreen|apple,z2)", re.I))
    details["touchscreen"] = {"events": ts_events, "dt_present": ts_dt}
    if ts_events:
        checks.append(suite.row("input.touchscreen", "pass", "touchscreen event device bound (%s)" % ", ".join(ts_events[:3]), cell="touchscreen"))
        cells["touchscreen"] = suite.cell("pass", "working", ", ".join(ts_events[:2]), passive=True)
    elif ts_dt:
        checks.append(suite.row("input.touchscreen", "fail", "touchscreen node in DT but no input event device bound", cell="touchscreen"))
        cells["touchscreen"] = suite.cell("fail", "broken", "touchscreen in DT, unbound", passive=True)
    else:
        checks.append(suite.row("input.touchscreen", "skip", "no touchscreen hardware in DT or input", cell="touchscreen"))
        cells["touchscreen"] = suite.cell("na", "na", "no touchscreen hardware", passive=True)

    # 4. Touch Bar
    tb_events = [e["name"] for e in events if re.search(r"touch\s*bar|appletb", e["name"], re.I)]
    tb_drm = [c for c in sysfs.listdir("/sys/class/drm") if "appletb" in (sysfs.basename_of_link("/sys/class/drm/%s/device/driver" % c) or "").lower()]
    tb_dt = _dt_has(re.compile(r"touchbar|dfr", re.I))
    details["touchbar"] = {"events": tb_events, "drm": tb_drm, "dt_present": tb_dt}
    if tb_events or tb_drm:
        parts = tb_events[:2] + tb_drm[:2]
        checks.append(suite.row("input.touchbar", "pass", "Touch Bar bound (%s)" % ", ".join(parts), cell="touchbar"))
        cells["touchbar"] = suite.cell("pass", "working", ", ".join(parts), passive=True)
    elif tb_dt:
        checks.append(suite.row("input.touchbar", "warn", "Touch Bar node in DT but no input/DRM device bound", cell="touchbar"))
        cells["touchbar"] = suite.cell("warn", "partial", "Touch Bar in DT, unbound", passive=True)
    else:
        checks.append(suite.row("input.touchbar", "skip", "no Touch Bar hardware", cell="touchbar"))
        cells["touchbar"] = suite.cell("na", "na", "no Touch Bar hardware", passive=True)

    # 5. External Magic Keyboard with Touch ID
    ext_usb, _ = timed(_external_touchid_usb, timeout)
    ext_usb = ext_usb or []
    ext_ev = [e["name"] for e in events if re.search(r"magic keyboard.*touch\s*id", e["name"], re.I)]
    details["touchid_external"] = {"usb": ext_usb, "events": ext_ev}
    if ext_usb or ext_ev:
        desc = ", ".join([u["product"] for u in ext_usb] + ext_ev)
        checks.append(suite.row("input.touchid_external", "pass", "external Touch ID keyboard attached (%s; read-only)" % desc[:100], cell="touchid-external"))
        cells["touchid-external"] = suite.cell("pass", "partial", desc[:100] + " (read-only)", passive=True)
    else:
        checks.append(suite.row("input.touchid_external", "skip", "no external Magic Keyboard with Touch ID attached", cell="touchid-external"))
        cells["touchid-external"] = suite.cell("skip", "untested", "no external Magic Keyboard with Touch ID attached", passive=True)

    return {"checks": checks, "cells": cells, "details": details}
