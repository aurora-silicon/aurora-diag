# SPDX-License-Identifier: MIT
"""USB-C and Thunderbolt verification suite: Type-C ports, PD roles, USB hubs, TB domains."""

import re

from .. import suite, sysfs
from ..probe import timed

NAME = "usb"
ORDER = 60
TITLE = "USB-C & Thunderbolt"
DESCRIPTION = "USB host controllers, Type-C ports, USB PD roles, and Thunderbolt/USB4 domains"
CELLS = ("usb", "usb-pd")


def _bracket(val):
    if not val:
        return None
    m = re.search(r"\[([^\]]+)\]", val)
    return m.group(1) if m else val.strip()


def _usb_inventory():
    hubs = []
    devices = []
    for entry in sysfs.listdir("/sys/bus/usb/devices"):
        if ":" in entry:
            continue
        d = "/sys/bus/usb/devices/" + entry
        vid = sysfs.read(d + "/idVendor")
        pid = sysfs.read(d + "/idProduct")
        if not vid or not pid:
            continue
        if re.fullmatch(r"usb\d+", entry):
            hubs.append({"bus": entry, "speed": sysfs.read(d + "/speed")})
        elif sysfs.read(d + "/authorized") == "1":
            devices.append({"port": entry, "id": "%s:%s" % (vid, pid), "speed": sysfs.read(d + "/speed")})
    controllers = []
    for dev in sysfs.listdir("/sys/bus/platform/devices"):
        drv = sysfs.basename_of_link("/sys/bus/platform/devices/%s/driver" % dev)
        if drv and re.search(r"(dwc3|xhci|atcphy|cdns3)", drv, re.I):
            controllers.append({"device": dev, "driver": drv})
    return {"root_hubs": hubs, "authorized_devices": len(devices), "controllers": controllers}


def _typec_ports():
    ports = []
    for p in sysfs.listdir("/sys/class/typec"):
        if not re.fullmatch(r"port\d+", p):
            continue
        d = "/sys/class/typec/" + p
        partner = sysfs.exists("/sys/class/typec/%s-partner" % p)
        ports.append({
            "port": p,
            "data_role": _bracket(sysfs.read(d + "/data_role")),
            "power_role": _bracket(sysfs.read(d + "/power_role")),
            "power_mode": sysfs.read(d + "/power_operation_mode"),
            "pd_rev": sysfs.read(d + "/usb_power_delivery_revision"),
            "partner": partner,
        })
    pd_devs = sysfs.listdir("/sys/class/usb_power_delivery")
    return {"ports": ports, "pd_class_count": len(pd_devs)}


def _thunderbolt():
    domains = []
    devices = []
    for entry in sysfs.listdir("/sys/bus/thunderbolt/devices"):
        d = "/sys/bus/thunderbolt/devices/" + entry
        if entry.startswith("domain"):
            domains.append({
                "domain": entry,
                "security": sysfs.read(d + "/security"),
            })
        elif re.fullmatch(r"\d+-\d+(?:\.\d+)*", entry):
            devices.append({
                "device": entry,
                "generation": sysfs.read(d + "/generation"),
                "authorized": sysfs.read(d + "/authorized"),
            })
    return {"domains": domains, "devices": devices}


def _has_thunderbolt_dt():
    for base in ("/sys/firmware/devicetree/base", "/proc/device-tree"):
        if not sysfs.isdir(base):
            continue
        for sub in ("soc", "arm-io", ""):
            p = (base + "/" + sub) if sub else base
            for name in sysfs.listdir(p):
                if re.match(r"^(thunderbolt|nhi|cio|usb4)", name):
                    st = sysfs.dt_strings(p + "/" + name + "/status")
                    if not st or st[0] in ("okay", "ok"):
                        return True
    return False


def run(machine, options):
    timeout = min(float((options or {}).get("timeout", 15.0)), 8.0)
    checks = []
    cells = {}
    details = {}

    uinv, uerr = timed(_usb_inventory, timeout)
    tc, terr = timed(_typec_ports, timeout)
    if uerr or uinv is None:
        checks.append(suite.row("usb.controllers", "fail", "USB probe " + (uerr or "failed"), cell="usb"))
        uinv = {"root_hubs": [], "authorized_devices": 0, "controllers": []}
    else:
        details["usb"] = uinv
        nh = len(uinv["root_hubs"])
        nctrl = len(uinv.get("controllers") or [])
        ports_preview = (tc or {}).get("ports") or []
        all_device_role = bool(ports_preview) and all(p.get("data_role") == "device" for p in ports_preview)
        if nh > 0:
            checks.append(suite.row(
                "usb.controllers", "pass",
                "%d USB root hub(s), %d authorized device(s)" % (nh, uinv["authorized_devices"]),
                cell="usb",
            ))
        elif all_device_role and (nctrl > 0 or ports_preview):
            checks.append(suite.row(
                "usb.controllers", "pass",
                "0 active host hubs (all %d Type-C port(s) in device role; %d USB controller/PHY driver(s) bound)" % (
                    len(ports_preview), nctrl),
                cell="usb",
            ))
        elif nctrl > 0:
            checks.append(suite.row(
                "usb.controllers", "pass",
                "0 active host hubs (%d USB controller/PHY driver(s) bound)" % nctrl,
                cell="usb",
            ))
        else:
            checks.append(suite.row("usb.controllers", "fail", "no USB host controllers (usb*) or bound USB/PHY drivers found", cell="usb"))

    if terr or tc is None:
        checks.append(suite.row("usb.typec", "fail", "Type-C probe " + (terr or "failed"), cell="usb"))
        checks.append(suite.row("usb.pd", "fail", "PD probe " + (terr or "failed"), cell="usb-pd"))
        tc = {"ports": [], "pd_class_count": 0}
    else:
        details["typec"] = tc
        ports = tc["ports"]
        if not ports:
            checks.append(suite.row("usb.typec", "fail", "no /sys/class/typec/port* devices exposed", cell="usb"))
            checks.append(suite.row("usb.pd", "fail", "no Type-C ports for USB PD", cell="usb-pd"))
            cells["usb-pd"] = suite.cell("fail", "broken", "no Type-C ports exposed", passive=True)
        else:
            partners = sum(1 for p in ports if p.get("partner"))
            roles_str = ", ".join(
                "%s:%s/%s" % (p["port"], p.get("power_role") or "?", p.get("data_role") or "?")
                for p in ports[:6]
            )
            checks.append(suite.row(
                "usb.typec", "pass",
                "%d Type-C port(s), %d partner(s) (%s)" % (len(ports), partners, roles_str),
                cell="usb",
            ))
            pd_ports = [p for p in ports if p.get("power_role") or p.get("pd_rev")]
            if pd_ports:
                revs = sorted({p["pd_rev"] for p in pd_ports if p.get("pd_rev")})
                rev_str = (", PD rev " + "/".join(revs)) if revs else ""
                checks.append(suite.row(
                    "usb.pd", "pass",
                    "%d/%d port(s) report PD roles%s" % (len(pd_ports), len(ports), rev_str),
                    cell="usb-pd",
                ))
                cells["usb-pd"] = suite.cell(
                    "pass", "partial",
                    "%d port(s) PD roles (%s%s; read-only)" % (len(pd_ports), roles_str, rev_str),
                    passive=True,
                )
            else:
                checks.append(suite.row("usb.pd", "warn", "Type-C ports expose no PD role/revision attributes", cell="usb-pd"))
                cells["usb-pd"] = suite.cell("warn", "partial", "Type-C ports missing PD roles", passive=True)

    tb, tberr = timed(_thunderbolt, timeout)
    if tberr or tb is None:
        checks.append(suite.row("usb.thunderbolt", "warn", "Thunderbolt probe " + (tberr or "failed"), cell="usb"))
        tb = {"domains": [], "devices": []}
    else:
        details["thunderbolt"] = tb
        nd = len(tb["domains"])
        if nd:
            checks.append(suite.row(
                "usb.thunderbolt", "pass",
                "%d Thunderbolt/USB4 domain(s), %d device(s)" % (nd, len(tb["devices"])),
                cell="usb",
            ))
        elif _has_thunderbolt_dt():
            checks.append(suite.row(
                "usb.thunderbolt", "warn",
                "Thunderbolt/USB4 node enabled in DT but 0 domains exposed",
                cell="usb",
            ))
        else:
            checks.append(suite.row(
                "usb.thunderbolt", "skip",
                "no Thunderbolt/USB4 domains (USB-C only or TB not in DT)",
                cell="usb",
            ))

    usb_checks = [c for c in checks if c.get("cell") == "usb"]
    ures, _, _ = suite.summarize(usb_checks)
    uhv = {"pass": "working", "warn": "partial", "fail": "broken", "skip": "untested"}[ures]
    cells["usb"] = suite.cell(
        ures, uhv,
        "%d root hubs, %d Type-C ports, %d TB domains" % (
            len(uinv["root_hubs"]), len(tc["ports"]), len(tb["domains"])),
        passive=True,
    )

    return {"checks": checks, "cells": cells, "details": details}
