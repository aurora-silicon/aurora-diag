# SPDX-License-Identifier: MIT
"""Sleep capability verification suite (read-only by default; --sleep opt-in)."""

import os
import re

from .. import suite, sysfs
from ..probe import timed

NAME = "sleep"
ORDER = 110
TITLE = "Sleep capability"
DESCRIPTION = "mem_sleep modes, PMU wake RTC discovery, suspend stats (actual sleep only with --sleep)"
CELLS = ("s2idle", "deep-sleep")


def _parse_mem_sleep(raw):
    modes = []
    active = None
    for tok in (raw or "").split():
        if tok.startswith("[") and tok.endswith("]"):
            m = tok[1:-1]
            modes.append(m)
            active = m
        else:
            modes.append(tok)
    return modes, active


def _find_pmu_rtc():
    """Find the Apple PMU wake RTC by name (apple-pmu*), never hardcoding rtc1."""
    rtcs = []
    pmu = None
    for entry in sysfs.listdir("/sys/class/rtc"):
        if not re.fullmatch(r"rtc\d+", entry):
            continue
        d = "/sys/class/rtc/" + entry
        name = sysfs.read(d + "/name") or ""
        wakealarm = sysfs.exists(d + "/wakealarm")
        rec = {
            "rtc": entry,
            "name": name,
            "devnode": "/dev/" + entry,
            "dev_exists": sysfs.exists("/dev/" + entry),
            "wakealarm": wakealarm,
        }
        rtcs.append(rec)
        if pmu is None and "apple-pmu" in name.lower():
            pmu = rec
    return {"rtcs": rtcs, "pmu_rtc": pmu}


def _suspend_stats():
    base = "/sys/power/suspend_stats"
    if not sysfs.isdir(base):
        return None
    return {
        "success": sysfs.read_int(base + "/success"),
        "fail": sysfs.read_int(base + "/fail"),
        "last_failed_dev": sysfs.read(base + "/last_failed_dev") or None,
    }


def _run_actual_sleep(pmu_rtc, mode, seconds):
    seconds = int(seconds)
    if seconds < 1:
        return "fail", "invalid --sleep-seconds %d (must be >= 1)" % seconds
    if os.geteuid() != 0:
        return "fail", "actual --sleep requires root"
    if not pmu_rtc or not pmu_rtc.get("dev_exists"):
        return "fail", "cannot run --sleep without an apple-pmu wake RTC"
    before = _suspend_stats() or {}
    mem_sleep_path = "/sys/power/mem_sleep"
    orig_modes, orig_active = _parse_mem_sleep(sysfs.read(mem_sleep_path))
    if mode not in orig_modes:
        return "fail", "requested --sleep-mode %s not supported (available: %s)" % (mode, " ".join(orig_modes))
    try:
        if orig_active != mode:
            sysfs.write(mem_sleep_path, mode)
        rc, _, err_out, cmd_err = suite.run_cmd(
            ["rtcwake", "-d", pmu_rtc["rtc"], "-m", "mem", "-s", str(seconds)],
            timeout=seconds + 45,
        )
    except OSError as e:
        return "fail", "failed to configure mem_sleep: %s" % e
    finally:
        if orig_active and orig_active != mode:
            try:
                sysfs.write(mem_sleep_path, orig_active)
            except OSError:
                pass
    if cmd_err:
        return "fail", "rtcwake " + cmd_err
    if rc != 0:
        tail = (err_out or "").strip().splitlines()[-1:] or ["exit %d" % rc]
        return "fail", "rtcwake failed: %s" % tail[0][:120]
    after = _suspend_stats() or {}
    b_ok, a_ok = before.get("success"), after.get("success")
    b_fail, a_fail = before.get("fail"), after.get("fail")
    if isinstance(b_ok, int) and isinstance(a_ok, int) and a_ok == b_ok + 1 and a_fail == b_fail:
        return "pass", "%s suspend+resume via %s (%ds wake) succeeded" % (mode, pmu_rtc["rtc"], int(seconds))
    return "warn", "rtcwake exited 0 but suspend_stats delta unexpected (success %s->%s, fail %s->%s)" % (b_ok, a_ok, b_fail, a_fail)


def run(machine, options):
    opts = options or {}
    timeout = min(float(opts.get("timeout", 15.0)), 8.0)
    do_sleep = bool(opts.get("sleep", False))
    sleep_mode = opts.get("sleep_mode", "s2idle")
    sleep_seconds = int(opts.get("sleep_seconds", 15))

    checks = []
    cells = {}
    details = {}

    states = (sysfs.read("/sys/power/state") or "").split()
    modes, active_mode = _parse_mem_sleep(sysfs.read("/sys/power/mem_sleep"))
    details["power_state"] = states
    details["mem_sleep"] = {"modes": modes, "active": active_mode}

    has_mem = "mem" in states
    has_s2idle = "s2idle" in modes
    has_deep = "deep" in modes

    if has_mem and modes:
        checks.append(suite.row(
            "sleep.mem_sleep", "pass",
            "state=mem supported; mem_sleep=%s (active=%s)" % (" ".join(modes), active_mode or "-"),
            cell="s2idle",
        ))
    else:
        checks.append(suite.row(
            "sleep.mem_sleep", "fail",
            "suspend states missing (state=%r, mem_sleep=%r)" % (" ".join(states), " ".join(modes)),
            cell="s2idle",
        ))

    rtc_info, rerr = timed(_find_pmu_rtc, timeout)
    if rerr or rtc_info is None:
        checks.append(suite.row("sleep.wake_rtc", "fail", "RTC probe " + (rerr or "failed"), cell="deep-sleep"))
        pmu = None
    else:
        details["rtc"] = rtc_info
        pmu = rtc_info.get("pmu_rtc")
        if pmu and pmu.get("dev_exists") and pmu.get("wakealarm"):
            checks.append(suite.row(
                "sleep.wake_rtc", "pass",
                "PMU wake RTC %s (%s) present with wakealarm" % (pmu["rtc"], pmu["name"]),
                cell="deep-sleep",
            ))
        elif pmu:
            checks.append(suite.row(
                "sleep.wake_rtc", "warn",
                "PMU RTC %s (%s) found but wakealarm/devnode incomplete" % (pmu["rtc"], pmu["name"]),
                cell="deep-sleep",
            ))
        else:
            names = ", ".join("%s=%s" % (r["rtc"], r["name"]) for r in rtc_info.get("rtcs") or [])
            checks.append(suite.row(
                "sleep.wake_rtc", "warn",
                "no apple-pmu wake RTC found (rtcs: %s)" % (names or "none"),
                cell="deep-sleep",
            ))

    stats = _suspend_stats()
    details["suspend_stats"] = stats
    if stats is None:
        checks.append(suite.row("sleep.stats", "skip", "/sys/power/suspend_stats unavailable", cell="s2idle"))
    elif (stats.get("fail") or 0) > 0:
        checks.append(suite.row(
            "sleep.stats", "warn",
            "suspend_stats: %s success, %s fail (last=%s)" % (
                stats.get("success"), stats.get("fail"), stats.get("last_failed_dev") or "-"),
            cell="s2idle",
        ))
    else:
        checks.append(suite.row(
            "sleep.stats", "pass",
            "suspend_stats: %s success, 0 fail" % stats.get("success"),
            cell="s2idle",
        ))

    ran_mode = None
    ran_lvl = None
    if not do_sleep:
        checks.append(suite.row(
            "sleep.transition", "skip",
            "read-only mode; actual sleep disabled (pass --sleep to test suspend/resume)",
            cell="s2idle",
        ))
    else:
        lvl, msg = _run_actual_sleep(pmu, sleep_mode, sleep_seconds)
        ran_mode = sleep_mode
        ran_lvl = lvl
        checks.append(suite.row(
            "sleep.transition", lvl, msg,
            cell="deep-sleep" if sleep_mode == "deep" else "s2idle",
        ))

    rtc_ok = bool(pmu and pmu.get("dev_exists") and pmu.get("wakealarm"))
    if ran_mode == "s2idle":
        s2_hv = {"pass": "working", "warn": "partial", "fail": "broken"}.get(ran_lvl, "partial")
        cells["s2idle"] = suite.cell(ran_lvl, s2_hv, "s2idle tested via %s" % (pmu["rtc"] if pmu else "rtc"), passive=False)
    elif has_mem and has_s2idle:
        cells["s2idle"] = suite.cell(
            "pass" if rtc_ok else "warn", "partial",
            "s2idle advertised; wake RTC %s (read-only, no sleep)" % (pmu["rtc"] if pmu else "missing"),
            passive=True,
        )
    else:
        cells["s2idle"] = suite.cell("fail", "broken", "s2idle not advertised in /sys/power/mem_sleep", passive=True)

    if ran_mode == "deep":
        dp_hv = {"pass": "working", "warn": "partial", "fail": "broken"}.get(ran_lvl, "partial")
        cells["deep-sleep"] = suite.cell(ran_lvl, dp_hv, "deep sleep tested via %s" % (pmu["rtc"] if pmu else "rtc"), passive=False)
    elif has_mem and has_deep:
        cells["deep-sleep"] = suite.cell(
            "pass" if rtc_ok else "warn", "partial",
            "deep advertised; wake RTC %s (read-only, no sleep)" % (pmu["rtc"] if pmu else "missing"),
            passive=True,
        )
    else:
        cells["deep-sleep"] = suite.cell(
            "skip", "untested",
            "deep not in mem_sleep (%s)" % (" ".join(modes) or "none"),
            passive=True,
        )

    return {"checks": checks, "cells": cells, "details": details}
