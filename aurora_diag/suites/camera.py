# SPDX-License-Identifier: MIT
"""Camera verification suite: ISP driver & V4L2 device enumeration (read-only, no capture/upload)."""

import re

from .. import suite, sysfs
from ..probe import timed

NAME = "camera"
ORDER = 90
TITLE = "Camera"
DESCRIPTION = "Apple ISP driver binding and V4L2 camera device enumeration (no capture or upload)"
CELLS = ("camera",)


def _isp_devices():
    dt_nodes = []
    for base in ("/sys/firmware/devicetree/base", "/proc/device-tree"):
        if not sysfs.isdir(base):
            continue
        for sub in ("soc", "arm-io", ""):
            p = (base + "/" + sub) if sub else base
            for name in sysfs.listdir(p):
                if name == "isp" or name.startswith("isp@") or name.startswith("isp-"):
                    st = sysfs.dt_strings(p + "/" + name + "/status")
                    status = st[0] if st else "okay"
                    if status in ("okay", "ok"):
                        dt_nodes.append((sub + "/" + name).lstrip("/"))
        if dt_nodes:
            break

    plat = []
    for dev in sysfs.listdir("/sys/bus/platform/devices"):
        if re.search(r"\.isp\b", dev):
            d = "/sys/bus/platform/devices/" + dev
            drv = sysfs.basename_of_link(d + "/driver")
            cap_active = sysfs.read(d + "/capture_active")
            ind = sysfs.read(d + "/capture_privacy_indicator")
            plat.append({
                "device": dev,
                "driver": drv,
                "capture_active": cap_active,
                "privacy_indicator": ind,
            })
    return {"dt_nodes": dt_nodes, "platform_devices": plat}


def _v4l2_cameras():
    cams = []
    for entry in sysfs.listdir("/sys/class/video4linux"):
        if not entry.startswith("video"):
            continue
        d = "/sys/class/video4linux/" + entry
        name = sysfs.read(d + "/name") or ""
        drv = sysfs.basename_of_link(d + "/device/driver") or ""
        # Match Apple ISP camera capture nodes (skip AVD/AVE/scaler/prores/jpeg codecs).
        is_isp = ("isp" in drv.lower()) or (re.search(r"\b(apple\s+isp|facetime|isp)\b", name, re.I) and "display" not in name.lower())
        if not is_isp:
            continue
        devnode = "/dev/" + entry
        cams.append({
            "node": entry,
            "devnode": devnode,
            "exists": sysfs.exists(devnode),
            "name": name,
            "driver": drv,
        })
    return cams


def run(machine, options):
    timeout = min(float((options or {}).get("timeout", 15.0)), 8.0)
    checks = []
    details = {}

    isp, ierr = timed(_isp_devices, timeout)
    if ierr or isp is None:
        checks.append(suite.row("camera.isp", "fail", "ISP probe " + (ierr or "failed"), cell="camera"))
        cells = {"camera": suite.cell("fail", "broken", "ISP probe failed", passive=True)}
        return {"checks": checks, "cells": cells, "details": details}

    details["isp"] = isp
    has_hw = bool(isp["dt_nodes"] or isp["platform_devices"])
    if not has_hw:
        checks.append(suite.row("camera.isp", "skip", "no camera/ISP node in DT (desktop Mac)", cell="camera"))
        checks.append(suite.row("camera.v4l2", "skip", "no camera hardware", cell="camera"))
        cells = {"camera": suite.cell("na", "na", "no camera hardware in DT", passive=True)}
        return {"checks": checks, "cells": cells, "details": details}

    bound = [p for p in isp["platform_devices"] if p.get("driver")]
    if bound:
        checks.append(suite.row(
            "camera.isp", "pass",
            "%d ISP device(s) bound (%s)" % (len(bound), ", ".join(sorted({p["driver"] for p in bound}))),
            cell="camera",
        ))
    else:
        checks.append(suite.row("camera.isp", "fail", "ISP node enabled in DT but no driver bound", cell="camera"))

    cams, cerr = timed(_v4l2_cameras, timeout)
    if cerr or cams is None:
        checks.append(suite.row("camera.v4l2", "fail", "V4L2 probe " + (cerr or "failed"), cell="camera"))
        cams = []
    else:
        details["v4l2"] = cams
        if cams:
            present_nodes = [c for c in cams if c["exists"]]
            if present_nodes:
                checks.append(suite.row(
                    "camera.v4l2", "pass",
                    "%d V4L2 camera node(s): %s (enumeration only, no capture)" % (
                        len(present_nodes), ", ".join("%s (%s)" % (c["devnode"], c["name"] or c["driver"]) for c in present_nodes[:3])),
                    cell="camera",
                ))
            else:
                checks.append(suite.row("camera.v4l2", "warn", "V4L2 sysfs camera present but /dev/video* missing", cell="camera"))
        else:
            checks.append(suite.row("camera.v4l2", "fail", "ISP present but no V4L2 camera device enumerated", cell="camera"))

    res, _, _ = suite.summarize(checks)
    hv = {"pass": "partial", "warn": "partial", "fail": "broken", "skip": "untested"}[res]
    summary = (
        "%s, %d V4L2 node(s) enumerated (read-only, no capture)" % (
            bound[0]["driver"] if bound else "unbound", len(cams))
    )
    cells = {"camera": suite.cell(res, hv, summary, passive=True)}
    return {"checks": checks, "cells": cells, "details": details}
