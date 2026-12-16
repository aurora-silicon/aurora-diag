# SPDX-License-Identifier: MIT
"""Media & Neural Engine verification suite: ANE, AVD/AV1, AVE, JPEG, ProRes, Scaler (read-only)."""

import re

from .. import ane as ane_mod, suite, sysfs
from ..probe import timed

NAME = "media"
ORDER = 130
TITLE = "Media & Neural Engine"
DESCRIPTION = "Apple Neural Engine (ANE) and V4L2 media engines (AVD/AV1, AVE, JPEG, ProRes, Scaler)"
CELLS = ("ane", "video", "av1", "video-enc", "jpeg", "prores", "scaler")


def _v4l2_nodes():
    nodes = []
    for entry in sysfs.listdir("/sys/class/video4linux"):
        if not re.fullmatch(r"video\d+", entry):
            continue
        d = "/sys/class/video4linux/" + entry
        name = (sysfs.read(d + "/name") or "").strip()
        drv = sysfs.basename_of_link(d + "/device/driver")
        nodes.append({"node": "/dev/" + entry, "sysname": entry, "name": name, "driver": drv})
    nodes.sort(key=lambda n: int(n["sysname"][5:]))
    return nodes


def _platform_media():
    out = {}
    patterns = {
        "ane": re.compile(r"(?:^|\.)ane\d*$|\bane\b", re.I),
        "video": re.compile(r"(?:^|\.)avd\d*$|apple-avd", re.I),
        "video-enc": re.compile(r"(?:^|\.)ave\d*$|apple-ave", re.I),
        "jpeg": re.compile(r"(?:^|\.)jpeg\d*$|apple-jpeg", re.I),
        "prores": re.compile(r"(?:^|\.)prores\d*$|apple-prores", re.I),
        "scaler": re.compile(r"(?:^|\.)scaler\d*$|apple-scaler", re.I),
    }
    for dev in sysfs.listdir("/sys/bus/platform/devices"):
        d = "/sys/bus/platform/devices/" + dev
        drv = sysfs.basename_of_link(d + "/driver")
        for key, rx in patterns.items():
            if rx.search(dev) or (drv and rx.search(drv)):
                out.setdefault(key, []).append({"device": dev, "driver": drv})
    return out


def _dt_enabled(prefix_re):
    found = []
    for base in ("/sys/firmware/devicetree/base", "/proc/device-tree"):
        if not sysfs.isdir(base):
            continue
        subs = [""] + [e for e in sysfs.listdir(base) if e == "soc" or e.startswith("soc@") or e == "arm-io"]
        for sub in subs:
            p = (base + "/" + sub) if sub else base
            for name in sysfs.listdir(p):
                if prefix_re.match(name):
                    st = sysfs.dt_strings(p + "/" + name + "/status")
                    if not st or st[0] in ("okay", "ok"):
                        found.append((sub + "/" + name).lstrip("/"))
        if found:
            break
    return found


def _v4l2_formats(devnode, timeout):
    rc, out, _, err = suite.run_cmd(["v4l2-ctl", "-d", devnode, "--list-formats-out"], timeout=timeout)
    if err or rc != 0 or not out:
        return None
    fmts = []
    for m in re.finditer(r"^\s*\[\d+\]:\s*'([^']+)'", out, re.M):
        tok = m.group(1).strip()
        if tok and tok not in fmts:
            fmts.append(tok)
    return fmts


def _check_v4l2_block(block_id, label, v4l2_nodes, plat_devs, dt_nodes, optional_hw=False):
    bound = [p for p in plat_devs if p.get("driver")]
    unbound = [p for p in plat_devs if not p.get("driver")]
    if v4l2_nodes or bound:
        parts = []
        if v4l2_nodes:
            parts.append("%d V4L2 node(s) (%s)" % (len(v4l2_nodes), ", ".join(n["name"] for n in v4l2_nodes[:4])))
        if bound:
            drvs = sorted({p["driver"] for p in bound})
            parts.append("driver %s" % "/".join(drvs))
        desc = "; ".join(parts)
        return (
            suite.row("media." + block_id, "pass", desc + " (read-only)", cell=block_id),
            suite.cell("pass", "partial", desc + " (read-only, no workload)", passive=True),
        )
    if unbound or dt_nodes:
        why = "%s present in DT/platform but unbound" % label
        return (
            suite.row("media." + block_id, "fail", why, cell=block_id),
            suite.cell("fail", "broken", why, passive=True),
        )
    if optional_hw:
        why = "no %s hardware exposed in DT or V4L2" % label
        return (
            suite.row("media." + block_id, "skip", why, cell=block_id),
            suite.cell("na", "na", why, passive=True),
        )
    why = "no %s V4L2 node or platform device found" % label
    return (
        suite.row("media." + block_id, "skip", why, cell=block_id),
        suite.cell("skip", "untested", why, passive=True),
    )


def run(machine, options):
    timeout = min(float((options or {}).get("timeout", 15.0)), 8.0)
    checks = []
    cells = {}
    details = {}

    # 1. ANE
    ane_data, aerr = timed(ane_mod.collect, timeout)
    if aerr or not isinstance(ane_data, dict):
        checks.append(suite.row("media.ane", "warn", "ANE probe " + (aerr or "failed"), cell="ane"))
        cells["ane"] = suite.cell("warn", "partial", "ANE probe failed", passive=True)
    else:
        ane_devs = ane_data.get("devices") or []
        accel_nodes = [n for n in sysfs.listdir("/sys/class/accel") if re.fullmatch(r"accel\d+", n)]
        details["ane"] = {
            "device_count": len(ane_devs),
            "accel_nodes": accel_nodes,
            "drivers": sorted({d.get("driver") for d in ane_devs if d.get("driver")}),
        }
        bound_ane = [d for d in ane_devs if d.get("driver")]
        if bound_ane:
            drvs = ", ".join(sorted({d["driver"] for d in bound_ane}))
            nodes = ", ".join(d.get("node") or "/dev/" + a for d, a in zip(bound_ane, accel_nodes)) if accel_nodes else ""
            extra = (", " + nodes) if nodes else ""
            checks.append(suite.row("media.ane", "pass", "%d ANE device(s) bound (%s%s; read-only)" % (len(bound_ane), drvs, extra), cell="ane"))
            cells["ane"] = suite.cell("pass", "partial", "%s bound%s (read-only)" % (drvs, extra), passive=True)
        elif ane_data.get("dt_nodes") or _dt_enabled(re.compile(r"^ane(?:@|$)")):
            checks.append(suite.row("media.ane", "fail", "ANE enabled in DT but no driver bound", cell="ane"))
            cells["ane"] = suite.cell("fail", "broken", "ANE enabled in DT, unbound", passive=True)
        else:
            checks.append(suite.row("media.ane", "skip", "no ANE device exposed", cell="ane"))
            cells["ane"] = suite.cell("skip", "untested", "no ANE device exposed", passive=True)

    vnodes, verr = timed(_v4l2_nodes, timeout)
    if verr or vnodes is None:
        vnodes = []
    plat, perr = timed(_platform_media, timeout)
    if perr or plat is None:
        plat = {}
    details["v4l2_nodes"] = vnodes
    details["platform"] = plat

    # 2. AVD video decode + 3. AV1 hardware decode
    avd_v4l = [n for n in vnodes if n["name"].lower() in ("avd", "apple-avd") or (n.get("driver") or "").lower() in ("avd", "apple-avd")]
    avd_dt = _dt_enabled(re.compile(r"^avd(?:@|$)"))
    avd_fmts = None
    if avd_v4l:
        avd_fmts, _ = timed(_v4l2_formats, min(timeout, 4.0), avd_v4l[0]["node"], min(timeout, 3.0))
    details["avd_formats"] = avd_fmts
    row_v, cell_v = _check_v4l2_block("video", "AVD", avd_v4l, plat.get("video") or [], avd_dt)
    if avd_fmts and row_v["level"] == "pass":
        row_v["reason"] += " [formats: %s]" % ", ".join(avd_fmts[:8])
        cell_v["summary"] += " [%s]" % ", ".join(avd_fmts[:8])
    checks.append(row_v)
    cells["video"] = cell_v

    if avd_fmts is not None:
        av1_hits = [f for f in avd_fmts if "AV1" in f.upper()]
        if av1_hits:
            checks.append(suite.row("media.av1", "pass", "AVD exposes AV1 decode format (%s; read-only)" % ", ".join(av1_hits), cell="av1"))
            cells["av1"] = suite.cell("pass", "partial", "AVD format %s (read-only)" % ", ".join(av1_hits), passive=True)
        else:
            checks.append(suite.row("media.av1", "skip", "AVD formats (%s) do not include AV1" % (", ".join(avd_fmts) or "none"), cell="av1"))
            cells["av1"] = suite.cell("skip", "untested", "AV1 format not advertised by AVD", passive=True)
    else:
        why = "v4l2-ctl unavailable or no AVD node to query AV1 format"
        checks.append(suite.row("media.av1", "skip", why, cell="av1"))
        cells["av1"] = suite.cell("skip", "untested", why, passive=True)

    # 4. AVE video encode
    ave_v4l = [n for n in vnodes if "ave" in n["name"].lower() or "ave" in (n.get("driver") or "").lower()]
    r, c = _check_v4l2_block("video-enc", "AVE", ave_v4l, plat.get("video-enc") or [], _dt_enabled(re.compile(r"^ave(?:@|$)")))
    checks.append(r)
    cells["video-enc"] = c

    # 5. JPEG
    jpeg_v4l = [n for n in vnodes if "jpeg" in n["name"].lower() or "jpeg" in (n.get("driver") or "").lower()]
    r, c = _check_v4l2_block("jpeg", "JPEG", jpeg_v4l, plat.get("jpeg") or [], _dt_enabled(re.compile(r"^jpeg(?:@|$)")))
    checks.append(r)
    cells["jpeg"] = c

    # 6. ProRes (optional on base M1/M3/etc.; na only when absent in V4L2, platform, and DT)
    prores_v4l = [n for n in vnodes if "prores" in n["name"].lower() or "prores" in (n.get("driver") or "").lower()]
    r, c = _check_v4l2_block("prores", "ProRes", prores_v4l, plat.get("prores") or [], _dt_enabled(re.compile(r"^prores(?:@|$)")), optional_hw=True)
    checks.append(r)
    cells["prores"] = c

    # 7. Scaler
    scaler_v4l = [n for n in vnodes if "scaler" in n["name"].lower() or "scaler" in (n.get("driver") or "").lower()]
    r, c = _check_v4l2_block("scaler", "Scaler", scaler_v4l, plat.get("scaler") or [], _dt_enabled(re.compile(r"^scaler(?:@|$)")))
    checks.append(r)
    cells["scaler"] = c

    return {"checks": checks, "cells": cells, "details": details}
