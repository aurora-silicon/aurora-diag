# SPDX-License-Identifier: MIT
"""Camera verification suite: ISP driver, V4L2 enumeration, and Center Stage readiness (read-only, no capture/upload)."""

import re
import shutil
import subprocess

from .. import suite, sysfs
from ..probe import timed

NAME = "camera"
ORDER = 90
TITLE = "Camera"
DESCRIPTION = "Apple ISP driver binding, V4L2 camera device enumeration, and Center Stage framing readiness (no capture or upload)"
CELLS = ("camera", "center-stage")

_FRAMING_PLUGIN_PATHS = (
    "/usr/lib64/aurora-camera-denoise/libaurora-camera-framing.so",
    "/usr/lib/aurora-camera-denoise/libaurora-camera-framing.so",
    "/usr/lib/aarch64-linux-gnu/aurora-camera-denoise/libaurora-camera-framing.so",
    "/run/current-system/sw/lib/aurora-camera-denoise/libaurora-camera-framing.so",
)

_BOARDS_CONF_PATHS = (
    "/usr/share/aurora-camera-denoise/boards.conf",
    "/run/current-system/sw/share/aurora-camera-denoise/boards.conf",
)


def _isp_devices():
    dt_nodes = []
    center_stage_nodes = []
    for base in ("/sys/firmware/devicetree/base", "/proc/device-tree"):
        if not sysfs.isdir(base):
            continue
        for sub in ("soc", "arm-io", ""):
            p = (base + "/" + sub) if sub else base
            for name in sysfs.listdir(p):
                if name == "isp" or name.startswith("isp@") or name.startswith("isp-"):
                    node_dir = p + "/" + name
                    st = sysfs.dt_strings(node_dir + "/status")
                    status = st[0] if st else "okay"
                    if status in ("okay", "ok"):
                        rel = (sub + "/" + name).lstrip("/")
                        dt_nodes.append(rel)
                        if sysfs.exists(node_dir + "/apple,center-stage"):
                            center_stage_nodes.append(rel)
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
    return {
        "dt_nodes": dt_nodes,
        "center_stage_nodes": center_stage_nodes,
        "platform_devices": plat,
    }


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


def _probe_ctl_status():
    """Read-only PipeWire node check via `aurora-camera-denoise --ctl status` (no capture)."""
    if sysfs.ROOT != "/":
        return None
    exe = shutil.which("aurora-camera-denoise")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, "--ctl", "status"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    supported_nodes = 0
    total_nodes = 0
    for line in proc.stdout.splitlines():
        if "framing.supported=" not in line:
            continue
        total_nodes += 1
        if "framing.supported=true" in line:
            supported_nodes += 1
    return {
        "total_nodes": total_nodes,
        "supported_nodes": supported_nodes,
    }


def _center_stage_userspace():
    plugin = next((p for p in _FRAMING_PLUGIN_PATHS if sysfs.exists(p)), None)
    boards_path = None
    of_profile = False
    for p in _BOARDS_CONF_PATHS:
        text = sysfs.read(p)
        if text is not None:
            boards_path = p
            of_profile = bool(re.search(r"(?m)^\s*\[of:apple,center-stage\]\s*$", text))
            break
    ctl = _probe_ctl_status()
    return {
        "framing_plugin": plugin,
        "boards_conf": boards_path,
        "of_center_stage_profile": of_profile,
        "ctl_status": ctl,
    }


def run(machine, options):
    timeout = min(float((options or {}).get("timeout", 15.0)), 8.0)
    checks = []
    details = {}

    isp, ierr = timed(_isp_devices, timeout)
    if ierr or isp is None:
        checks.append(suite.row("camera.isp", "fail", "ISP probe " + (ierr or "failed"), cell="camera"))
        cells = {
            "camera": suite.cell("fail", "broken", "ISP probe failed", passive=True),
            "center-stage": suite.cell("fail", "broken", "ISP probe failed", passive=True),
        }
        return {"checks": checks, "cells": cells, "details": details}

    details["isp"] = isp
    has_hw = bool(isp["dt_nodes"] or isp["platform_devices"])
    if not has_hw:
        checks.append(suite.row("camera.isp", "skip", "no camera/ISP node in DT (desktop Mac)", cell="camera"))
        checks.append(suite.row("camera.v4l2", "skip", "no camera hardware", cell="camera"))
        checks.append(suite.row("camera.center-stage", "skip", "no camera hardware", cell="center-stage"))
        cells = {
            "camera": suite.cell("na", "na", "no camera hardware in DT", passive=True),
            "center-stage": suite.cell("na", "na", "no camera hardware in DT", passive=True),
        }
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

    cam_res, _, _ = suite.summarize([c for c in checks if c.get("cell") == "camera"])
    cam_hv = {"pass": "partial", "warn": "partial", "fail": "broken", "skip": "untested"}[cam_res]
    cam_summary = (
        "%s, %d V4L2 node(s) enumerated (read-only, no capture)" % (
            bound[0]["driver"] if bound else "unbound", len(cams))
    )
    cells = {"camera": suite.cell(cam_res, cam_hv, cam_summary, passive=True)}

    cs_nodes = isp.get("center_stage_nodes") or []
    if not cs_nodes:
        checks.append(suite.row("camera.center-stage", "skip", "no apple,center-stage property in DT", cell="center-stage"))
        cells["center-stage"] = suite.cell("na", "na", "no Center Stage camera hardware in DT", passive=True)
    else:
        cs_us, cserr = timed(_center_stage_userspace, timeout)
        if cserr or cs_us is None:
            cs_us = {"framing_plugin": None, "boards_conf": None, "of_center_stage_profile": False, "ctl_status": None}
        details["center_stage"] = {
            "dt_nodes": cs_nodes,
            **cs_us,
        }
        ctl = cs_us.get("ctl_status")
        ctl_ok = bool(ctl and ctl.get("supported_nodes", 0) > 0)
        if not bound:
            checks.append(suite.row("camera.center-stage", "fail", "DT apple,center-stage present but ISP driver unbound", cell="center-stage"))
            cells["center-stage"] = suite.cell("fail", "broken", "ISP driver unbound for Center Stage camera", passive=True)
        elif cs_us.get("framing_plugin") and (cs_us.get("of_center_stage_profile") or ctl_ok):
            parts = [
                "DT apple,center-stage (%s)" % ", ".join(cs_nodes),
                "framing plugin present",
            ]
            if cs_us.get("of_center_stage_profile"):
                parts.append("boards.conf [of:apple,center-stage]")
            if ctl_ok:
                parts.append("PipeWire framing.supported=true (%d/%d node(s))" % (ctl["supported_nodes"], ctl["total_nodes"]))
            summary = "; ".join(parts) + " (read-only, no capture)"
            checks.append(suite.row("camera.center-stage", "pass", summary, cell="center-stage"))
            cells["center-stage"] = suite.cell("pass", "partial", summary, passive=True)
        else:
            missing = []
            if not cs_us.get("framing_plugin"):
                missing.append("libaurora-camera-framing.so (aurora-camera-denoise-framing)")
            if not cs_us.get("of_center_stage_profile") and not ctl_ok:
                missing.append("boards.conf [of:apple,center-stage]")
            summary = "DT apple,center-stage present; missing userspace: " + ", ".join(missing)
            checks.append(suite.row("camera.center-stage", "warn", summary, cell="center-stage"))
            cells["center-stage"] = suite.cell("warn", "partial", summary, passive=True)

    return {"checks": checks, "cells": cells, "details": details}
