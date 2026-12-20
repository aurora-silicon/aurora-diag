# SPDX-License-Identifier: MIT
"""Touch ID and Secure Enclave (SEP) presence verification suite (read-only)."""

import re

from .. import services, suite, sysfs
from ..probe import timed

NAME = "touchid"
ORDER = 100
TITLE = "Touch ID & SEP"
DESCRIPTION = "Secure Enclave (SEP) driver binding, /dev/sep-bio presence, and fprintd readiness"
CELLS = ("sep", "touchid-internal")


def _sep_devices():
    dt_nodes = []
    for base in ("/sys/firmware/devicetree/base", "/proc/device-tree"):
        if not sysfs.isdir(base):
            continue
        for sub in ("soc", "arm-io", ""):
            p = (base + "/" + sub) if sub else base
            for name in sysfs.listdir(p):
                if name == "sep" or name.startswith("sep@"):
                    st = sysfs.dt_strings(p + "/" + name + "/status")
                    status = st[0] if st else "okay"
                    if status in ("okay", "ok"):
                        dt_nodes.append((sub + "/" + name).lstrip("/"))
        if dt_nodes:
            break

    plat = []
    for dev in sysfs.listdir("/sys/bus/platform/devices"):
        if re.search(r"\.sep\b", dev):
            d = "/sys/bus/platform/devices/" + dev
            plat.append({"device": dev, "driver": sysfs.basename_of_link(d + "/driver")})
    return {"dt_nodes": dt_nodes, "platform_devices": plat}


def _find_unit(units, name):
    for u in units or []:
        if u.get("unit") == name:
            return u
    return None


def run(machine, options):
    timeout = min(float((options or {}).get("timeout", 15.0)), 8.0)
    checks = []
    cells = {}
    details = {}

    sep, serr = timed(_sep_devices, timeout)
    tid, terr = timed(services.touchid, timeout)
    units, _ = timed(services.system_units, timeout)

    if serr or sep is None:
        checks.append(suite.row("touchid.sep", "fail", "SEP probe " + (serr or "failed"), cell="sep"))
        cells["sep"] = suite.cell("fail", "broken", "SEP probe failed", passive=True)
        sep = {"dt_nodes": [], "platform_devices": []}
    else:
        details["sep"] = sep
        bound = [p for p in sep["platform_devices"] if p.get("driver")]
        if bound:
            state_files = len((tid or {}).get("sep_state_files") or [])
            checks.append(suite.row(
                "touchid.sep", "pass",
                "SEP bound (%s), %d host state file(s)" % (", ".join(sorted({p["driver"] for p in bound})), state_files),
                cell="sep",
            ))
            cells["sep"] = suite.cell(
                "pass", "working",
                "%s bound (%d state file(s))" % (bound[0]["driver"], state_files),
                passive=True,
            )
        elif sep["dt_nodes"] or sep["platform_devices"]:
            checks.append(suite.row("touchid.sep", "fail", "SEP present in DT/platform but no driver bound", cell="sep"))
            cells["sep"] = suite.cell("fail", "broken", "SEP driver not bound", passive=True)
        else:
            checks.append(suite.row("touchid.sep", "warn", "no SEP node exposed in DT", cell="sep"))
            cells["sep"] = suite.cell("warn", "partial", "no SEP node in DT", passive=True)

    is_laptop = "MacBook" in (getattr(machine, "model", None) or "")
    if terr or tid is None:
        checks.append(suite.row("touchid.sensor", "fail", "Touch ID probe " + (terr or "failed"), cell="touchid-internal"))
        cells["touchid-internal"] = suite.cell("fail", "broken", "Touch ID probe failed", passive=True)
        return {"checks": checks, "cells": cells, "details": details}

    # Summarize without exposing local usernames.
    fu = tid.get("fprint_users")
    enrolled_users = len(fu) if isinstance(fu, dict) else None
    enrolled_prints = sum(fu.values()) if isinstance(fu, dict) else None
    details["touchid"] = {
        "sep_bio_node": bool(tid.get("sep_bio_node")),
        "enrolled_users": enrolled_users,
        "enrolled_prints": enrolled_prints,
        "fprint_readable": not isinstance(fu, str),
        "pam_fprintd_in": tid.get("pam_fprintd_in") or [],
        "sep_state_file_count": len(tid.get("sep_state_files") or []),
    }

    has_bio = bool(tid.get("sep_bio_node"))
    if not has_bio and not is_laptop:
        checks.append(suite.row("touchid.sensor", "skip", "no built-in Touch ID sensor (desktop Mac)", cell="touchid-internal"))
        checks.append(suite.row("touchid.fprintd", "skip", "no built-in Touch ID sensor", cell="touchid-internal"))
        cells["touchid-internal"] = suite.cell("na", "na", "no built-in Touch ID hardware", passive=True)
        return {"checks": checks, "cells": cells, "details": details}

    if has_bio:
        checks.append(suite.row("touchid.sensor", "pass", "/dev/sep-bio present", cell="touchid-internal"))
    else:
        checks.append(suite.row("touchid.sensor", "fail", "/dev/sep-bio missing on laptop", cell="touchid-internal"))

    fp_unit = _find_unit(units, "fprintd.service")
    details["fprintd"] = {
        "active": fp_unit.get("active") if fp_unit else None,
        "activatable": services.idle_activatable(fp_unit) if fp_unit else False,
    }
    if fp_unit is None:
        checks.append(suite.row("touchid.fprintd", "warn", "fprintd.service not installed", cell="touchid-internal"))
    elif fp_unit.get("active") == "active" or services.idle_activatable(fp_unit):
        pam = tid.get("pam_fprintd_in") or []
        enr = ("%d print(s)" % enrolled_prints) if enrolled_prints is not None else "needs root"
        checks.append(suite.row(
            "touchid.fprintd", "pass",
            "fprintd %s, %s, PAM=%s" % (
                "active" if fp_unit.get("active") == "active" else "D-Bus activatable",
                enr,
                ",".join(pam) if pam else "none"),
            cell="touchid-internal",
        ))
    elif fp_unit.get("active") == "failed":
        checks.append(suite.row("touchid.fprintd", "fail", "fprintd.service failed", cell="touchid-internal"))
    else:
        checks.append(suite.row("touchid.fprintd", "warn", "fprintd.service %s (not activatable)" % fp_unit.get("active"), cell="touchid-internal"))

    tid_checks = [c for c in checks if c.get("cell") == "touchid-internal"]
    tres, _, _ = suite.summarize(tid_checks)
    thv = {"pass": "partial", "warn": "partial", "fail": "broken", "skip": "untested"}[tres]
    cells["touchid-internal"] = suite.cell(
        tres, thv,
        "%s; fprintd %s (read-only presence)" % (
            "/dev/sep-bio present" if has_bio else "/dev/sep-bio missing",
            details["fprintd"]["active"] or "not installed"),
        passive=True,
    )
    return {"checks": checks, "cells": cells, "details": details}
