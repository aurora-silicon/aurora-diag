# SPDX-License-Identifier: MIT
"""Wi-Fi and Bluetooth verification suite: rfkill, Wi-Fi link, BT controller."""

import re

from .. import suite, sysfs
from ..probe import timed

NAME = "radio"
ORDER = 50
TITLE = "Wi-Fi & Bluetooth"
DESCRIPTION = "rfkill state, Wi-Fi interface/driver/link, and Bluetooth HCI controller state"
CELLS = ("wifi", "bluetooth")


def _rfkill():
    rows = []
    for entry in sysfs.listdir("/sys/class/rfkill"):
        d = "/sys/class/rfkill/" + entry
        rows.append({
            "node": entry,
            "name": sysfs.read(d + "/name"),
            "type": sysfs.read(d + "/type"),
            "soft": sysfs.read_int(d + "/soft"),
            "hard": sysfs.read_int(d + "/hard"),
            "state": sysfs.read_int(d + "/state"),
        })
    return rows


def _wifi(timeout):
    ifaces = []
    for name in sysfs.listdir("/sys/class/net"):
        d = "/sys/class/net/" + name
        if not (sysfs.exists(d + "/phy80211") or sysfs.basename_of_link(d + "/phy80211") or sysfs.isdir(d + "/wireless")):
            continue
        drv = sysfs.basename_of_link(d + "/device/driver")
        oper = sysfs.read(d + "/operstate")
        carrier = sysfs.read(d + "/carrier")
        linked = (oper == "up" and carrier == "1")
        freq = None
        signal = None
        rc, out, _, err = suite.run_cmd(["iw", "dev", name, "link"], timeout=timeout)
        if err is None and rc == 0 and out:
            mf = re.search(r"^\s*freq:\s*([\d.]+)", out, re.M)
            ms = re.search(r"^\s*signal:\s*(-?\d+\s*dBm)", out, re.M)
            if mf:
                freq = mf.group(1)
            if ms:
                signal = ms.group(1)
            if "Connected to " in out:
                linked = True
        ifaces.append({
            "iface": name,
            "driver": drv,
            "operstate": oper,
            "carrier": carrier,
            "linked": linked,
            "freq_MHz": freq,
            "signal": signal,
        })
    return ifaces


def _bluetooth(timeout):
    hcis = []
    for name in sysfs.listdir("/sys/class/bluetooth"):
        if not re.fullmatch(r"hci\d+", name):
            continue
        d = "/sys/class/bluetooth/" + name
        drv = sysfs.basename_of_link(d + "/device/driver")
        hcis.append({"hci": name, "driver": drv, "powered": None})
    if not hcis:
        return hcis

    rc, out, _, err = suite.run_cmd(["btmgmt", "info"], timeout=timeout)
    if err is None and rc == 0 and out:
        cur = None
        by_hci = {h["hci"]: h for h in hcis}
        for line in out.splitlines():
            m = re.match(r"(hci\d+):\s+Primary controller", line)
            if m:
                cur = by_hci.get(m.group(1))
                continue
            if cur is not None:
                ms = re.match(r"\s*current settings:\s*(.*)", line)
                if ms:
                    cur["powered"] = "powered" in ms.group(1).split()
    else:
        rc2, out2, _, err2 = suite.run_cmd(["bluetoothctl", "show"], timeout=timeout)
        if err2 is None and rc2 == 0 and out2:
            powered = bool(re.search(r"^\s*Powered:\s+yes\s*$", out2, re.M))
            for h in hcis:
                h["powered"] = powered
    return hcis


def run(machine, options):
    timeout = min(float((options or {}).get("timeout", 15.0)), 8.0)
    checks = []
    cells = {}
    details = {}

    rf, rerr = timed(_rfkill, timeout)
    if rerr or rf is None:
        checks.append(suite.row("radio.rfkill", "warn", "rfkill probe " + (rerr or "failed"), cell="wifi"))
        rf = []
    else:
        details["rfkill"] = rf
        hard = [r for r in rf if r.get("hard") == 1]
        soft = [r for r in rf if r.get("soft") == 1]
        if hard:
            checks.append(suite.row(
                "radio.rfkill", "fail",
                "hard-blocked: %s" % ", ".join("%s(%s)" % (r["name"], r["type"]) for r in hard),
                cell="wifi",
            ))
        elif soft:
            checks.append(suite.row(
                "radio.rfkill", "warn",
                "soft-blocked: %s" % ", ".join("%s(%s)" % (r["name"], r["type"]) for r in soft),
                cell="wifi",
            ))
        elif rf:
            checks.append(suite.row(
                "radio.rfkill", "pass",
                "%d rfkill device(s), all unblocked (%s)" % (len(rf), ", ".join(sorted({r["type"] or "?" for r in rf}))),
                cell="wifi",
            ))
        else:
            checks.append(suite.row("radio.rfkill", "warn", "no /sys/class/rfkill entries exposed", cell="wifi"))

    wl, werr = timed(_wifi, timeout, timeout)
    if werr or wl is None:
        checks.append(suite.row("radio.wifi", "fail", "Wi-Fi probe " + (werr or "failed"), cell="wifi"))
        cells["wifi"] = suite.cell("fail", "broken", "Wi-Fi probe failed", passive=True)
    else:
        details["wifi"] = wl
        if not wl:
            checks.append(suite.row("radio.wifi", "fail", "no wireless network interface found", cell="wifi"))
            cells["wifi"] = suite.cell("fail", "broken", "no Wi-Fi interface", passive=True)
        else:
            linked = [w for w in wl if w.get("linked")]
            w0 = linked[0] if linked else wl[0]
            meta = []
            if w0.get("driver"):
                meta.append(w0["driver"])
            if w0.get("freq_MHz"):
                meta.append("%s MHz" % w0["freq_MHz"])
            if w0.get("signal"):
                meta.append(w0["signal"])
            if linked:
                checks.append(suite.row(
                    "radio.wifi", "pass",
                    "%s linked (%s)" % (w0["iface"], ", ".join(meta) or "up"),
                    cell="wifi",
                ))
                cells["wifi"] = suite.cell("pass", "working", "%s linked (%s)" % (w0["iface"], ", ".join(meta) or "up"), passive=True)
            else:
                checks.append(suite.row(
                    "radio.wifi", "warn",
                    "%s present (%s) but not linked (operstate=%s)" % (
                        w0["iface"], w0.get("driver") or "?", w0.get("operstate")),
                    cell="wifi",
                ))
                cells["wifi"] = suite.cell("warn", "partial", "%s present, not linked" % w0["iface"], passive=True)

    bt, berr = timed(_bluetooth, timeout, timeout)
    if berr or bt is None:
        checks.append(suite.row("radio.bluetooth", "fail", "Bluetooth probe " + (berr or "failed"), cell="bluetooth"))
        cells["bluetooth"] = suite.cell("fail", "broken", "Bluetooth probe failed", passive=True)
    else:
        details["bluetooth"] = bt
        if not bt:
            checks.append(suite.row("radio.bluetooth", "fail", "no Bluetooth HCI controller (hci*) bound", cell="bluetooth"))
            cells["bluetooth"] = suite.cell("fail", "broken", "no Bluetooth HCI controller", passive=True)
        else:
            powered = [h for h in bt if h.get("powered") is True]
            unpowered = [h for h in bt if h.get("powered") is False]
            h0 = powered[0] if powered else bt[0]
            if powered:
                checks.append(suite.row(
                    "radio.bluetooth", "pass",
                    "%s bound (%s) and powered" % (h0["hci"], h0.get("driver") or "?"),
                    cell="bluetooth",
                ))
                cells["bluetooth"] = suite.cell("pass", "working", "%s (%s) powered" % (h0["hci"], h0.get("driver") or "?"), passive=True)
            elif unpowered:
                checks.append(suite.row(
                    "radio.bluetooth", "warn",
                    "%s bound (%s) but powered off" % (h0["hci"], h0.get("driver") or "?"),
                    cell="bluetooth",
                ))
                cells["bluetooth"] = suite.cell("warn", "partial", "%s bound, powered off" % h0["hci"], passive=True)
            else:
                checks.append(suite.row(
                    "radio.bluetooth", "warn",
                    "%s bound (%s), power state unknown (btmgmt/bluetoothctl unavailable)" % (h0["hci"], h0.get("driver") or "?"),
                    cell="bluetooth",
                ))
                cells["bluetooth"] = suite.cell("warn", "partial", "%s bound, power state unknown" % h0["hci"], passive=True)

    return {"checks": checks, "cells": cells, "details": details}
