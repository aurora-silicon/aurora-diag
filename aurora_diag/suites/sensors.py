# SPDX-License-Identifier: MIT
"""Sensors, hwmon, fans, battery, and AC verification suite (read-only)."""

import re

from .. import fans, suite, sysfs
from ..probe import timed

NAME = "sensors"
ORDER = 80
TITLE = "Sensors, Battery & AC"
DESCRIPTION = "hwmon temperatures/power rails, fans, AOP IIO sensors, AC adapter, and battery"
CELLS = ("smc", "battery", "sensors-aop")


def _hwmon_summary():
    devices = []
    temps = []
    out_of_range = []
    power_rails = []
    for dev in sysfs.listdir("/sys/class/hwmon"):
        d = "/sys/class/hwmon/" + dev
        name = sysfs.read(d + "/name") or dev
        devices.append(name)
        for attr in sysfs.listdir(d):
            mt = re.fullmatch(r"temp(\d+)_input", attr)
            if mt:
                v = sysfs.read_int(d + "/" + attr)
                if v is None or v <= 0:
                    continue
                c = round(v / 1000.0, 2)
                label = sysfs.read("%s/temp%s_label" % (d, mt.group(1))) or ("%s/%s" % (name, attr))
                if v >= 110000:
                    out_of_range.append({"sensor": label, "temp_C": c})
                else:
                    temps.append(c)
                continue
            mp = re.fullmatch(r"power(\d+)_input", attr)
            if mp:
                v = sysfs.read_int(d + "/" + attr)
                if v is not None:
                    label = sysfs.read("%s/power%s_label" % (d, mp.group(1))) or ("%s/%s" % (name, attr))
                    power_rails.append({"label": label, "W": round(v / 1e6, 3)})
    return {
        "devices": devices,
        "temp_count": len(temps),
        "min_C": min(temps, default=None),
        "peak_C": max(temps, default=None),
        "out_of_range": out_of_range,
        "power_rails": power_rails[:12],
        "power_rail_count": len(power_rails),
    }


def _iio_summary():
    devs = []
    unreadable = []
    for entry in sysfs.listdir("/sys/bus/iio/devices"):
        if not entry.startswith("iio:device"):
            continue
        d = "/sys/bus/iio/devices/" + entry
        name = sysfs.read(d + "/name") or entry
        chans = {}
        for f in sysfs.listdir(d):
            if f.startswith("in_") and (f.endswith("_input") or f.endswith("_raw")):
                val, why = sysfs.read_error(d + "/" + f)
                if val is not None:
                    chans[f] = val
                else:
                    unreadable.append("%s/%s (%s)" % (name, f, why))
        devs.append({"device": entry, "name": name, "channels": chans})
    return {"devices": devs, "unreadable": unreadable}


def _power_supplies():
    ac = []
    batteries = []
    for entry in sysfs.listdir("/sys/class/power_supply"):
        d = "/sys/class/power_supply/" + entry
        ptype = sysfs.read(d + "/type")
        scope = (sysfs.read(d + "/scope") or "").strip().lower()
        if ptype == "Battery":
            # Skip peripheral batteries (e.g. Bluetooth keyboards/mice with scope=Device or hid-*).
            if scope == "device" or entry.startswith("hid-"):
                continue
            power_now = sysfs.read_int(d + "/power_now")
            batteries.append({
                "name": entry,
                "status": sysfs.read(d + "/status"),
                "capacity": sysfs.read_int(d + "/capacity"),
                "cycle_count": sysfs.read_int(d + "/cycle_count"),
                "health": sysfs.read(d + "/health"),
                "power_now_W": round(power_now / 1e6, 3) if power_now is not None else None,
            })
        elif ptype in ("Mains", "USB") or "ac" in entry.lower():
            ac.append({
                "name": entry,
                "type": ptype,
                "online": sysfs.read_int(d + "/online"),
            })
    return {"ac": ac, "batteries": batteries}


def _has_aop_dt():
    for base in ("/sys/firmware/devicetree/base", "/proc/device-tree"):
        if not sysfs.isdir(base):
            continue
        for sub in ("soc", "arm-io", ""):
            p = (base + "/" + sub) if sub else base
            for name in sysfs.listdir(p):
                if name == "aop" or name.startswith("aop@"):
                    st = sysfs.dt_strings(p + "/" + name + "/status")
                    if not st or st[0] in ("okay", "ok"):
                        return True
    return False


def run(machine, options):
    timeout = min(float((options or {}).get("timeout", 15.0)), 8.0)
    checks = []
    cells = {}
    details = {}

    hw, herr = timed(_hwmon_summary, timeout)
    if herr or hw is None:
        checks.append(suite.row("sensors.hwmon", "fail", "hwmon probe " + (herr or "failed"), cell="smc"))
        hw = {"devices": [], "temp_count": 0, "out_of_range": [], "power_rail_count": 0}
    else:
        details["hwmon"] = hw
        if hw["out_of_range"]:
            bad = ", ".join("%s=%.1f C" % (o["sensor"], o["temp_C"]) for o in hw["out_of_range"][:4])
            checks.append(suite.row("sensors.hwmon", "fail", "out-of-range temperature (>=110 C): " + bad, cell="smc"))
        elif hw["temp_count"] > 0:
            checks.append(suite.row(
                "sensors.hwmon", "pass",
                "%d hwmon device(s), %d temp channels (%.1f-%.1f C), %d power rail(s)" % (
                    len(hw["devices"]), hw["temp_count"], hw["min_C"], hw["peak_C"], hw["power_rail_count"]),
                cell="smc",
            ))
        else:
            checks.append(suite.row("sensors.hwmon", "fail", "no active positive temperature sensors in hwmon", cell="smc"))

    dt_fl, dt_ferr = timed(fans.dt_fans, timeout)
    fl, ferr = timed(fans.fans, timeout)
    if dt_ferr:
        details["dt_fans_error"] = dt_ferr
    if ferr:
        checks.append(suite.row("sensors.fans", "warn", "fan probe " + ferr, cell="smc"))
    else:
        fl = fl or []
        details["fans"] = [{"label": f["label"], "rpm": f["rpm"], "min": f["min"], "max": f["max"]} for f in fl]
        if dt_fl is not None:
            details["dt_fans"] = [{"node": f["node"], "label": f["label"]} for f in dt_fl]
        if not fl:
            if dt_ferr:
                checks.append(suite.row(
                    "sensors.fans", "warn",
                    "0 hwmon fan channels; device-tree fan probe " + dt_ferr,
                    cell="smc",
                ))
            elif dt_fl:
                checks.append(suite.row(
                    "sensors.fans", "fail",
                    "device tree declares %d fan(s) (%s), but hwmon exposes 0" % (
                        len(dt_fl), ", ".join(f["label"] for f in dt_fl)),
                    cell="smc",
                ))
            elif dt_fl is not None:
                checks.append(suite.row("sensors.fans", "pass", "fanless (confirmed by device tree; 0 fan channels)", cell="smc"))
            else:
                checks.append(suite.row("sensors.fans", "pass", "fanless (no fan hwmon channels)", cell="smc"))
        else:
            bad_fans = [f for f in fl if f.get("rpm") is None or f["rpm"] < 0]
            if bad_fans:
                checks.append(suite.row("sensors.fans", "fail", "unreadable/negative fan RPM", cell="smc"))
            elif dt_ferr:
                checks.append(suite.row(
                    "sensors.fans", "warn",
                    "%d fan(s): %s (device-tree fan probe %s)" % (
                        len(fl), ", ".join("%s=%d rpm" % (f["label"], f["rpm"]) for f in fl), dt_ferr),
                    cell="smc",
                ))
            elif dt_fl is not None and len(fl) < len(dt_fl):
                checks.append(suite.row(
                    "sensors.fans", "fail",
                    "device tree declares %d fan(s), hwmon exposes %d (%s)" % (
                        len(dt_fl), len(fl), ", ".join("%s=%d rpm" % (f["label"], f["rpm"]) for f in fl)),
                    cell="smc",
                ))
            else:
                checks.append(suite.row(
                    "sensors.fans", "pass",
                    "%d fan(s): %s" % (len(fl), ", ".join("%s=%d rpm" % (f["label"], f["rpm"]) for f in fl)),
                    cell="smc",
                ))

    dt_tz, dt_tz_err = timed(fans.dt_thermal_zones, timeout)
    sysfs_tz, sysfs_tz_err = timed(fans.sysfs_thermal_zones, timeout)
    if sysfs_tz_err or sysfs_tz is None:
        checks.append(suite.row(
            "sensors.thermal_zones", "warn",
            "thermal zone probe " + (sysfs_tz_err or "failed"),
            cell="smc",
        ))
    elif dt_tz_err:
        details["thermal_zones"] = {
            "exposed": len(sysfs_tz),
            "exposed_types": sorted(sysfs_tz),
            "dt_declared": None,
            "dt_error": dt_tz_err,
        }
        checks.append(suite.row(
            "sensors.thermal_zones", "warn",
            "%d thermal zone(s) exposed; device-tree thermal-zones probe %s" % (len(sysfs_tz), dt_tz_err),
            cell="smc",
        ))
    elif dt_tz:
        matched_tz, missing_tz = fans.match_dt_thermal_zones(dt_tz, sysfs_tz)
        details["thermal_zones"] = {
            "exposed": len(sysfs_tz),
            "exposed_types": sorted(sysfs_tz),
            "dt_declared": len(dt_tz),
            "matched": matched_tz,
            "missing": missing_tz,
        }
        if not matched_tz:
            checks.append(suite.row(
                "sensors.thermal_zones", "fail",
                "device tree declares %d thermal zone(s), but 0 bound in /sys/class/thermal (missing: %s)" % (
                    len(dt_tz), fans.fmt_names(missing_tz)),
                cell="smc",
            ))
        elif missing_tz:
            checks.append(suite.row(
                "sensors.thermal_zones", "warn",
                "%d of %d device-tree thermal zone(s) bound in /sys/class/thermal (missing: %s)" % (
                    len(matched_tz), len(dt_tz), fans.fmt_names(missing_tz)),
                cell="smc",
            ))
        else:
            checks.append(suite.row(
                "sensors.thermal_zones", "pass",
                "%d thermal zone(s) exposed (all %d device-tree zones bound)" % (len(sysfs_tz), len(dt_tz)),
                cell="smc",
            ))
    else:
        details["thermal_zones"] = {
            "exposed": len(sysfs_tz),
            "exposed_types": sorted(sysfs_tz),
            "dt_declared": len(dt_tz) if dt_tz is not None else None,
        }
        if sysfs_tz:
            checks.append(suite.row(
                "sensors.thermal_zones", "pass",
                "%d thermal zone(s) exposed" % len(sysfs_tz),
                cell="smc",
            ))

    ps, perr = timed(_power_supplies, timeout)
    if perr or ps is None:
        checks.append(suite.row("sensors.ac", "warn", "power_supply probe " + (perr or "failed"), cell="smc"))
        checks.append(suite.row("sensors.battery", "warn", "battery probe " + (perr or "failed"), cell="battery"))
        ps = {"ac": [], "batteries": []}
    else:
        details["power_supply"] = ps
        ac_list = ps["ac"]
        if ac_list:
            online = [a for a in ac_list if a.get("online") == 1]
            checks.append(suite.row(
                "sensors.ac", "pass",
                "%d AC/USB supply(s) (%s)" % (
                    len(ac_list), ", ".join("%s=%s" % (a["name"], "online" if a.get("online") == 1 else "offline") for a in ac_list[:4])),
                cell="smc",
            ))
        else:
            checks.append(suite.row("sensors.ac", "skip", "no Mains/AC power_supply exposed", cell="smc"))

        bats = ps["batteries"]
        if bats:
            b0 = bats[0]
            if b0.get("capacity") is None:
                checks.append(suite.row("sensors.battery", "fail", "%s capacity unreadable" % b0["name"], cell="battery"))
                cells["battery"] = suite.cell("fail", "broken", "%s capacity unreadable" % b0["name"], passive=True)
            else:
                desc = "%s %s%% (%s%s)" % (
                    b0["name"], b0["capacity"], b0.get("status") or "?",
                    (", %d cycles" % b0["cycle_count"]) if b0.get("cycle_count") is not None else "")
                checks.append(suite.row("sensors.battery", "pass", desc, cell="battery"))
                cells["battery"] = suite.cell("pass", "working", desc, passive=True)
        else:
            if "MacBook" in (getattr(machine, "model", None) or ""):
                checks.append(suite.row("sensors.battery", "fail", "no battery power_supply on laptop", cell="battery"))
                cells["battery"] = suite.cell("fail", "broken", "no battery exposed on laptop", passive=True)
            else:
                checks.append(suite.row("sensors.battery", "skip", "no battery hardware (desktop Mac)", cell="battery"))
                cells["battery"] = suite.cell("na", "na", "no battery hardware", passive=True)

    iio, ierr = timed(_iio_summary, timeout)
    if ierr or iio is None:
        checks.append(suite.row("sensors.iio", "warn", "IIO probe " + (ierr or "failed"), cell="sensors-aop"))
        cells["sensors-aop"] = suite.cell("warn", "partial", "IIO probe failed", passive=True)
    else:
        details["iio"] = iio
        devs = iio["devices"]
        if devs:
            names = ", ".join(d["name"] for d in devs[:6])
            if iio["unreadable"]:
                checks.append(suite.row(
                    "sensors.iio", "warn",
                    "%d IIO sensor(s) (%s), %d unreadable channel(s)" % (len(devs), names, len(iio["unreadable"])),
                    cell="sensors-aop",
                ))
                cells["sensors-aop"] = suite.cell("warn", "partial", "%d IIO sensors (%s), some unreadable" % (len(devs), names), passive=True)
            else:
                checks.append(suite.row("sensors.iio", "pass", "%d IIO sensor(s): %s" % (len(devs), names), cell="sensors-aop"))
                cells["sensors-aop"] = suite.cell("pass", "working", "%d IIO sensors (%s)" % (len(devs), names), passive=True)
        elif _has_aop_dt() and ("MacBook" in (getattr(machine, "model", None) or "") or "iMac" in (getattr(machine, "model", None) or "")):
            checks.append(suite.row("sensors.iio", "warn", "AOP node in DT but 0 IIO sensor devices exposed", cell="sensors-aop"))
            cells["sensors-aop"] = suite.cell("warn", "partial", "0 IIO sensors exposed", passive=True)
        else:
            checks.append(suite.row("sensors.iio", "skip", "no AOP IIO sensors on this Mac", cell="sensors-aop"))
            cells["sensors-aop"] = suite.cell("na", "na", "no AOP sensor hardware", passive=True)

    smc_checks = [c for c in checks if c.get("cell") == "smc"]
    sres, _, _ = suite.summarize(smc_checks)
    shv = {"pass": "working", "warn": "partial", "fail": "broken", "skip": "untested"}[sres]
    smc_sum = "%d temp channels (peak %s C), %d fans" % (
        hw.get("temp_count", 0), hw.get("peak_C"), len(details.get("fans") or []))
    cells["smc"] = suite.cell(sres, shv, smc_sum, passive=True)

    return {"checks": checks, "cells": cells, "details": details}
