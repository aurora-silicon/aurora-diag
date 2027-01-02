# SPDX-License-Identifier: MIT
"""Storage / NVMe health verification suite (read-only, serial-free)."""

import json
import os
import re

from .. import suite, sysfs
from ..probe import timed

NAME = "storage"
ORDER = 70
TITLE = "Storage & NVMe"
DESCRIPTION = "NVMe controller state, namespaces, temperature, SMART health, and filesystem space"
CELLS = ("nvme",)


def _nvme_smart(dev, timeout):
    if os.geteuid() != 0:
        return None, "needs root (smartctl)"
    rc, out, _, err = suite.run_cmd(["smartctl", "-j", "-a", dev], timeout=timeout)
    if err:
        return None, err
    try:
        data = json.loads(out)
    except ValueError:
        return None, "smartctl returned non-JSON output"
    data.pop("serial_number", None)
    health = data.get("nvme_smart_health_information_log")
    if not isinstance(health, dict):
        return None, "no NVMe SMART health log"
    return {
        "passed": (data.get("smart_status") or {}).get("passed"),
        "critical_warning": health.get("critical_warning"),
        "temperature_C": health.get("temperature"),
        "available_spare": health.get("available_spare"),
        "available_spare_threshold": health.get("available_spare_threshold"),
        "percentage_used": health.get("percentage_used"),
        "media_errors": health.get("media_errors"),
        "unsafe_shutdowns": health.get("unsafe_shutdowns"),
    }, None


def _nvme_inventory(timeout):
    controllers = []
    for name in sysfs.listdir("/sys/class/nvme"):
        d = "/sys/class/nvme/" + name
        model = (sysfs.read(d + "/model") or "").strip()
        fw = (sysfs.read(d + "/firmware_rev") or "").strip()
        state = sysfs.read(d + "/state")
        transport = sysfs.read(d + "/transport")
        queues = sysfs.read_int(d + "/queue_count")
        ns_list = []
        for entry in sysfs.listdir(d):
            if re.fullmatch(r"nvme\d+(?:c\d+)?n\d+", entry):
                sectors = sysfs.read_int("/sys/block/%s/size" % entry)
                ns_list.append({
                    "name": entry,
                    "size_gib": round(sectors * 512 / (1024 ** 3), 2) if sectors is not None else None,
                })
        temp_c = None
        for hw in sysfs.listdir(d):
            if hw.startswith("hwmon"):
                t = sysfs.read_int("%s/%s/temp1_input" % (d, hw))
                if t is not None:
                    temp_c = round(t / 1000.0, 1)
                    break
        smart, smart_why = _nvme_smart("/dev/" + name, timeout)
        controllers.append({
            "name": name,
            "model": model,
            "firmware": fw,
            "state": state,
            "transport": transport,
            "queues": queues,
            "namespaces": ns_list,
            "temp_C": temp_c,
            "smart": smart,
            "smart_note": smart_why,
        })
    return controllers


def _fs_space():
    out = []
    seen = set()
    for mnt in ("/", "/boot", "/boot/efi"):
        path = sysfs.root(mnt)
        if not os.path.isdir(path):
            continue
        try:
            st = os.statvfs(path)
            dev_id = os.stat(path).st_dev
        except OSError:
            continue
        if mnt != "/" and dev_id in seen:
            continue
        seen.add(dev_id)
        tot = st.f_blocks * st.f_frsize
        avail = st.f_bavail * st.f_frsize
        if tot <= 0:
            continue
        out.append({
            "mount": mnt,
            "total_mib": round(tot / (1024 * 1024), 1),
            "avail_mib": round(avail / (1024 * 1024), 1),
            "used_pct": round(100.0 * (tot - avail) / tot, 1),
        })
    return out


def _nvme_checks(ctrls):
    checks = []
    bad_state = [c for c in ctrls if c.get("state") not in ("live", None)]
    ns_total = sum(len(c["namespaces"]) for c in ctrls)
    c0 = ctrls[0]
    if bad_state:
        checks.append(suite.row(
            "storage.nvme.controller", "fail",
            "NVMe controller not live: %s" % ", ".join("%s=%s" % (c["name"], c["state"]) for c in bad_state),
            cell="nvme",
        ))
    else:
        checks.append(suite.row(
            "storage.nvme.controller", "pass",
            "%d controller(s) live (%s fw %s, %d namespace(s))" % (
                len(ctrls), c0.get("model") or c0["name"], c0.get("firmware") or "-", ns_total),
            cell="nvme",
        ))

    if ns_total == 0:
        checks.append(suite.row("storage.nvme.namespaces", "fail", "0 NVMe namespaces exposed", cell="nvme"))
    else:
        ns_desc = ", ".join(
            "%s (%s GiB)" % (n["name"], n["size_gib"])
            for c in ctrls for n in c["namespaces"][:4]
        )
        checks.append(suite.row("storage.nvme.namespaces", "pass", ns_desc, cell="nvme"))

    # Health: temperature + SMART
    health_issues = []
    health_warns = []
    smart_checked = 0
    for c in ctrls:
        t = c.get("temp_C")
        if t is not None and t >= 85.0:
            health_warns.append("%s temp %.1f C" % (c["name"], t))
        sm = c.get("smart")
        if sm:
            smart_checked += 1
            if sm.get("passed") is False:
                health_issues.append("%s SMART overall FAILED" % c["name"])
            if sm.get("critical_warning"):
                health_issues.append("%s critical_warning=%s" % (c["name"], sm["critical_warning"]))
            if (sm.get("media_errors") or 0) > 0:
                health_warns.append("%s media_errors=%s" % (c["name"], sm["media_errors"]))
            spare = sm.get("available_spare")
            thresh = sm.get("available_spare_threshold")
            if spare is not None and thresh is not None and spare < thresh:
                health_warns.append("%s spare %s%% < %s%%" % (c["name"], spare, thresh))

    if health_issues:
        checks.append(suite.row("storage.nvme.health", "fail", "; ".join(health_issues), cell="nvme"))
    elif health_warns:
        checks.append(suite.row("storage.nvme.health", "warn", "; ".join(health_warns), cell="nvme"))
    elif smart_checked:
        sm0 = next(c["smart"] for c in ctrls if c.get("smart"))
        checks.append(suite.row(
            "storage.nvme.health", "pass",
            "SMART passed (%s%% used, spare %s%%, media_errors=%s%s)" % (
                sm0.get("percentage_used"), sm0.get("available_spare"), sm0.get("media_errors"),
                (", %.1f C" % c0["temp_C"]) if c0.get("temp_C") is not None else ""),
            cell="nvme",
        ))
    elif c0.get("temp_C") is not None:
        checks.append(suite.row(
            "storage.nvme.health", "pass",
            "NVMe hwmon %.1f C (SMART %s)" % (c0["temp_C"], c0.get("smart_note") or "unavailable"),
            cell="nvme",
        ))
    else:
        checks.append(suite.row(
            "storage.nvme.health", "skip",
            "SMART %s" % (c0.get("smart_note") or "unavailable"),
            cell="nvme",
        ))

    summary = "%s fw %s (%d ns, state=%s)" % (
        c0.get("model") or c0["name"], c0.get("firmware") or "-", ns_total, c0.get("state") or "?")
    return checks, summary


def run(machine, options):
    timeout = min(float((options or {}).get("timeout", 15.0)), 10.0)
    checks = []
    details = {}

    ctrls, cerr = timed(_nvme_inventory, timeout + 2.0, timeout)
    if cerr or ctrls is None:
        checks.append(suite.row("storage.nvme", "fail", "NVMe probe " + (cerr or "failed"), cell="nvme"))
        cells = {"nvme": suite.cell("fail", "broken", "NVMe probe failed", passive=True)}
        return {"checks": checks, "cells": cells, "details": details}

    details["nvme"] = ctrls
    if not ctrls:
        checks.append(suite.row("storage.nvme", "fail", "no NVMe controller found in /sys/class/nvme", cell="nvme"))
        cells = {"nvme": suite.cell("fail", "broken", "no NVMe controller", passive=True)}
        return {"checks": checks, "cells": cells, "details": details}

    # The nvme cell describes the internal disk. Keep other drives in the
    # inventory and report their health without attributing it to that cell.
    internal = [c for c in ctrls if c.get("transport") in ("apple-nvme", "apple-ans")]
    if internal:
        checks, summary = _nvme_checks(internal)
    else:
        summary = "No Apple NVMe controller identified"
        checks.append(suite.row("storage.nvme", "skip", summary, cell="nvme"))

    fs, ferr = timed(_fs_space, timeout)
    if not ferr and fs:
        details["filesystems"] = fs
        low = [f for f in fs if (f["mount"] == "/boot" and f["avail_mib"] < 100) or f["used_pct"] >= 95.0]
        if low:
            checks.append(suite.row(
                "storage.filesystems", "warn",
                "low space: " + ", ".join("%s %.0f MiB free (%.0f%% used)" % (f["mount"], f["avail_mib"], f["used_pct"]) for f in low),
                cell="nvme",
            ))
        else:
            checks.append(suite.row(
                "storage.filesystems", "pass",
                ", ".join("%s %.0f%% used (%.0f MiB free)" % (f["mount"], f["used_pct"], f["avail_mib"]) for f in fs),
                cell="nvme",
            ))

    res = suite.summarize(checks)[0] if internal else "skip"
    hv = {"pass": "working", "warn": "partial", "fail": "broken", "skip": "untested"}[res]
    cells = {"nvme": suite.cell(res, hv, summary, passive=True)}

    for ctrl in ctrls:
        if ctrl not in internal:
            rows, _ = _nvme_checks([ctrl])
            checks.append(suite.row("storage." + ctrl["name"], suite.summarize(rows)[0],
                                    "; ".join(row["reason"] for row in rows)))
    return {"checks": checks, "cells": cells, "details": details}
