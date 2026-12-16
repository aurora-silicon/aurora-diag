# SPDX-License-Identifier: MIT
"""CPU verification suite: cpufreq, cpuidle, PMU counters, ISA features (SME/MTE), topology."""

import re
import shutil

from .. import suite, sysfs
from ..probe import timed

NAME = "cpu"
ORDER = 120
TITLE = "CPU & ISA"
DESCRIPTION = "CPU frequency scaling, idle residency, PMU counters, SME/MTE ISA features, and cluster topology"
CELLS = ("cpufreq", "cpuidle", "perf-pmu", "sme", "mte", "cpu-info")


def _cpufreq_policies():
    policies = []
    for name in sysfs.listdir("/sys/devices/system/cpu/cpufreq"):
        if not re.fullmatch(r"policy\d+", name):
            continue
        d = "/sys/devices/system/cpu/cpufreq/" + name
        min_khz = sysfs.read_int(d + "/cpuinfo_min_freq")
        max_khz = sysfs.read_int(d + "/cpuinfo_max_freq")
        cur_khz = sysfs.read_int(d + "/scaling_cur_freq")
        if cur_khz is None:
            cur_khz = sysfs.read_int(d + "/cpuinfo_cur_freq")
        cpus = (sysfs.read(d + "/related_cpus") or sysfs.read(d + "/affected_cpus") or "").strip()
        policies.append({
            "policy": name,
            "driver": sysfs.read(d + "/scaling_driver"),
            "governor": sysfs.read(d + "/scaling_governor"),
            "cpus": cpus,
            "min_MHz": round(min_khz / 1000.0, 1) if min_khz else None,
            "max_MHz": round(max_khz / 1000.0, 1) if max_khz else None,
            "cur_MHz": round(cur_khz / 1000.0, 1) if cur_khz else None,
        })
    policies.sort(key=lambda p: int(p["policy"][6:]))
    return policies


def _cpuidle_summary():
    drv = sysfs.read("/sys/devices/system/cpu/cpuidle/current_driver")
    gov = sysfs.read("/sys/devices/system/cpu/cpuidle/current_governor")
    states = {}
    cpu_count = 0
    for entry in sysfs.listdir("/sys/devices/system/cpu"):
        if not re.fullmatch(r"cpu\d+", entry):
            continue
        cpu_count += 1
        cdir = "/sys/devices/system/cpu/%s/cpuidle" % entry
        for st in sysfs.listdir(cdir):
            if not re.fullmatch(r"state\d+", st):
                continue
            sd = cdir + "/" + st
            sname = sysfs.read(sd + "/name") or st
            usage = sysfs.read_int(sd + "/usage") or 0
            time_us = sysfs.read_int(sd + "/time") or 0
            rec = states.setdefault(st, {"state": st, "name": sname, "usage": 0, "time_us": 0})
            rec["usage"] += usage
            rec["time_us"] += time_us
    ordered = sorted(states.values(), key=lambda s: int(s["state"][5:]))
    return {"driver": drv, "governor": gov, "cpus_scanned": cpu_count, "states": ordered}


def _pmu_devices():
    hw = []
    generic = []
    for name in sysfs.listdir("/sys/bus/event_source/devices"):
        if re.search(r"(pmu|armv8_pmu|apple_.*_pmu|cpu)", name, re.I):
            hw.append(name)
        else:
            generic.append(name)
    return {"hw_pmus": sorted(hw), "other_sources": sorted(generic)}


def _cpuinfo_features():
    raw = sysfs.read("/proc/cpuinfo") or ""
    feats = set()
    procs = 0
    for line in raw.splitlines():
        if line.startswith("processor"):
            procs += 1
        elif line.startswith("Features"):
            parts = line.split(":", 1)
            if len(parts) == 2:
                feats.update(parts[1].split())
    sme_vl = sysfs.read_int("/proc/sys/abi/sme_default_vector_length")
    return {"processors": procs, "features": sorted(feats), "sme_default_vl": sme_vl}


def _parse_cpu_list_count(spec):
    if not spec:
        return 0
    total = 0
    for tok in spec.split(","):
        tok = tok.strip()
        if not tok:
            continue
        if "-" in tok:
            a, b = tok.split("-", 1)
            if a.isdigit() and b.isdigit():
                total += int(b) - int(a) + 1
        elif tok.isdigit():
            total += 1
    return total


def run(machine, options):
    timeout = min(float((options or {}).get("timeout", 15.0)), 8.0)
    checks = []
    cells = {}
    details = {}

    # 1. cpufreq
    pols, perr = timed(_cpufreq_policies, timeout)
    if perr or pols is None:
        checks.append(suite.row("cpu.cpufreq", "fail", "cpufreq probe " + (perr or "failed"), cell="cpufreq"))
        cells["cpufreq"] = suite.cell("fail", "broken", "cpufreq probe failed", passive=True)
        pols = []
    else:
        details["cpufreq"] = pols
        if not pols:
            checks.append(suite.row("cpu.cpufreq", "fail", "no cpufreq policy* devices exposed", cell="cpufreq"))
            cells["cpufreq"] = suite.cell("fail", "broken", "no cpufreq policies", passive=True)
        else:
            bad = [p for p in pols if not p.get("max_MHz") or not p.get("min_MHz") or p["max_MHz"] <= p["min_MHz"]]
            drvs = sorted({p["driver"] for p in pols if p.get("driver")})
            spans = ", ".join(
                "%s:%g-%gMHz" % (p["policy"], p["min_MHz"] or 0, p["max_MHz"] or 0)
                for p in pols[:6]
            )
            if bad:
                checks.append(suite.row(
                    "cpu.cpufreq", "warn",
                    "%d/%d cpufreq policies have degenerate min/max (%s)" % (len(bad), len(pols), spans),
                    cell="cpufreq",
                ))
                cells["cpufreq"] = suite.cell("warn", "partial", spans, passive=True)
            else:
                checks.append(suite.row(
                    "cpu.cpufreq", "pass",
                    "%d cluster policy/policies (%s): %s" % (len(pols), "/".join(drvs) or "?", spans),
                    cell="cpufreq",
                ))
                cells["cpufreq"] = suite.cell("pass", "working", "%s (%s)" % ("/".join(drvs) or "cpufreq", spans), passive=True)

    # 2. cpuidle
    idle, ierr = timed(_cpuidle_summary, timeout)
    if ierr or idle is None:
        checks.append(suite.row("cpu.cpuidle", "fail", "cpuidle probe " + (ierr or "failed"), cell="cpuidle"))
        cells["cpuidle"] = suite.cell("fail", "broken", "cpuidle probe failed", passive=True)
    else:
        details["cpuidle"] = idle
        drv = idle.get("driver")
        states = idle.get("states") or []
        deep = [s for s in states[1:] if s.get("usage", 0) > 0 or s.get("time_us", 0) > 0]
        if not drv or drv == "none" or not states:
            checks.append(suite.row("cpu.cpuidle", "fail", "no cpuidle driver or idle states active", cell="cpuidle"))
            cells["cpuidle"] = suite.cell("fail", "broken", "no cpuidle driver/states", passive=True)
        elif len(states) < 2:
            checks.append(suite.row("cpu.cpuidle", "warn", "%s exposes only %d idle state" % (drv, len(states)), cell="cpuidle"))
            cells["cpuidle"] = suite.cell("warn", "partial", "%s (%d state)" % (drv, len(states)), passive=True)
        elif not deep:
            checks.append(suite.row(
                "cpu.cpuidle", "warn",
                "%s (%d states) has 0 residency in deep idle state(s)" % (drv, len(states)),
                cell="cpuidle",
            ))
            cells["cpuidle"] = suite.cell("warn", "partial", "%s (%d states, 0 deep residency)" % (drv, len(states)), passive=True)
        else:
            deep_uses = sum(s["usage"] for s in deep)
            checks.append(suite.row(
                "cpu.cpuidle", "pass",
                "%s (%d states, %d deep entries)" % (drv, len(states), deep_uses),
                cell="cpuidle",
            ))
            cells["cpuidle"] = suite.cell("pass", "working", "%s (%d states, deep residency active)" % (drv, len(states)), passive=True)

    # 3. perf-pmu
    pmu, pmerr = timed(_pmu_devices, timeout)
    if pmerr or pmu is None:
        checks.append(suite.row("cpu.pmu", "fail", "PMU probe " + (pmerr or "failed"), cell="perf-pmu"))
        cells["perf-pmu"] = suite.cell("fail", "broken", "PMU probe failed", passive=True)
    else:
        details["pmu"] = pmu
        hw = pmu.get("hw_pmus") or []
        if hw:
            checks.append(suite.row("cpu.pmu", "pass", "%d hardware PMU source(s): %s" % (len(hw), ", ".join(hw[:6])), cell="perf-pmu"))
            cells["perf-pmu"] = suite.cell("pass", "working", ", ".join(hw[:4]), passive=True)
        else:
            checks.append(suite.row("cpu.pmu", "fail", "no hardware CPU PMU under /sys/bus/event_source/devices", cell="perf-pmu"))
            cells["perf-pmu"] = suite.cell("fail", "broken", "no hardware CPU PMU exposed", passive=True)

    # 4 & 5. SME and MTE ISA features (probed purely from /proc/cpuinfo; zero board gating)
    cinfo, cerr = timed(_cpuinfo_features, timeout)
    if cerr or cinfo is None:
        checks.append(suite.row("cpu.sme", "skip", "/proc/cpuinfo unreadable", cell="sme"))
        checks.append(suite.row("cpu.mte", "skip", "/proc/cpuinfo unreadable", cell="mte"))
        cells["sme"] = suite.cell("skip", "untested", "/proc/cpuinfo unreadable", passive=True)
        cells["mte"] = suite.cell("skip", "untested", "/proc/cpuinfo unreadable", passive=True)
        cinfo = {"processors": 0, "features": [], "sme_default_vl": None}
    else:
        feat_set = set(cinfo["features"])
        sme_flags = sorted(f for f in feat_set if f == "sme" or f.startswith("sme"))
        mte_flags = sorted(f for f in feat_set if f == "mte" or f.startswith("mte"))
        details["isa"] = {
            "processors": cinfo["processors"],
            "sme_flags": sme_flags,
            "sme_default_vl": cinfo["sme_default_vl"],
            "mte_flags": mte_flags,
        }
        if sme_flags:
            vl = (", default_vl=%d" % cinfo["sme_default_vl"]) if cinfo["sme_default_vl"] is not None else ""
            checks.append(suite.row("cpu.sme", "pass", "SME advertised (%s%s)" % (", ".join(sme_flags[:6]), vl), cell="sme"))
            cells["sme"] = suite.cell("pass", "working", ", ".join(sme_flags[:4]) + vl, passive=True)
        else:
            checks.append(suite.row("cpu.sme", "skip", "SME not advertised in /proc/cpuinfo", cell="sme"))
            cells["sme"] = suite.cell("skip", "untested", "SME not advertised in /proc/cpuinfo", passive=True)

        if mte_flags:
            checks.append(suite.row("cpu.mte", "pass", "MTE advertised (%s)" % ", ".join(mte_flags[:6]), cell="mte"))
            cells["mte"] = suite.cell("pass", "working", ", ".join(mte_flags[:4]), passive=True)
        else:
            checks.append(suite.row("cpu.mte", "skip", "MTE not advertised in /proc/cpuinfo", cell="mte"))
            cells["mte"] = suite.cell("skip", "untested", "MTE not advertised in /proc/cpuinfo", passive=True)

    # 6. cpu-info (topology + cluster max clocks)
    online_str = (sysfs.read("/sys/devices/system/cpu/online") or "").strip()
    online_n = _parse_cpu_list_count(online_str) or cinfo.get("processors") or 0
    has_cpux = bool(shutil.which("cpu-x"))
    has_lscpu = bool(shutil.which("lscpu"))
    details["cpu_info"] = {
        "online": online_str or None,
        "online_count": online_n,
        "clusters": len(pols),
        "max_MHz": max((p["max_MHz"] for p in pols if p.get("max_MHz")), default=None),
        "cpu_x_installed": has_cpux,
        "lscpu_installed": has_lscpu,
    }
    if online_n > 0 and pols:
        max_mhz = details["cpu_info"]["max_MHz"]
        checks.append(suite.row(
            "cpu.info", "pass",
            "%d online CPU(s), %d cluster(s), max %g MHz" % (online_n, len(pols), max_mhz or 0),
            cell="cpu-info",
        ))
        cells["cpu-info"] = suite.cell(
            "pass", "working",
            "%d CPUs, %d cluster(s), max %g MHz" % (online_n, len(pols), max_mhz or 0),
            passive=True,
        )
    elif online_n > 0:
        checks.append(suite.row("cpu.info", "warn", "%d online CPU(s) but no cpufreq clusters" % online_n, cell="cpu-info"))
        cells["cpu-info"] = suite.cell("warn", "partial", "%d CPUs, no cpufreq clusters" % online_n, passive=True)
    else:
        checks.append(suite.row("cpu.info", "fail", "unable to enumerate online CPUs", cell="cpu-info"))
        cells["cpu-info"] = suite.cell("fail", "broken", "no online CPUs enumerated", passive=True)

    return {"checks": checks, "cells": cells, "details": details}
