# SPDX-License-Identifier: MIT
"""Platform peripherals verification suite: NVRAM, watchdog, power profiles, SDXC, Ethernet, NFC, MagSafe."""

import re
import shutil

from .. import suite, sysfs
from ..probe import timed

NAME = "platform"
ORDER = 160
TITLE = "Platform & Peripherals"
DESCRIPTION = "NVRAM MTD, watchdog, power profiles, SDXC card reader, wired Ethernet, NFC, and MagSafe"
CELLS = ("nvram", "reboot", "power-profiles", "sdcard", "ethernet", "nfc", "magsafe")


def _nvram_info():
    mtds = []
    for entry in sysfs.listdir("/sys/class/mtd"):
        if not re.fullmatch(r"mtd\d+", entry):
            continue
        name = (sysfs.read("/sys/class/mtd/%s/name" % entry) or "").strip()
        if name.lower() == "nvram":
            mtds.append({"mtd": entry, "name": name, "size": sysfs.read_int("/sys/class/mtd/%s/size" % entry)})
    tools = [t for t in ("asahi-nvram", "aurora-nvram") if shutil.which(t)]
    return {"mtd_nvram": mtds, "tools": tools}


def _watchdog_info():
    wdts = []
    for entry in sysfs.listdir("/sys/class/watchdog"):
        if not re.fullmatch(r"watchdog\d+", entry):
            continue
        d = "/sys/class/watchdog/" + entry
        wdts.append({
            "device": entry,
            "identity": sysfs.read(d + "/identity"),
            "state": sysfs.read(d + "/state"),
        })
    return wdts


def _power_profiles(timeout):
    rc, out, _, err = suite.run_cmd(["powerprofilesctl", "list"], timeout=timeout)
    if err is None and rc == 0 and out.strip():
        active = None
        profiles = []
        for line in out.splitlines():
            m = re.match(r"^\s*(\*?)\s*([a-z0-9-]+):\s*$", line, re.I)
            if m:
                profiles.append(m.group(2))
                if m.group(1) == "*":
                    active = m.group(2)
        return {"source": "powerprofilesctl", "active": active, "profiles": profiles}
    choices = (sysfs.read("/sys/firmware/acpi/platform_profile_choices") or "").split()
    cur = sysfs.read("/sys/firmware/acpi/platform_profile")
    if choices or cur:
        return {"source": "sysfs", "active": cur, "profiles": choices}
    return None


def _sdcard_info():
    hosts = sorted(e for e in sysfs.listdir("/sys/class/mmc_host") if re.fullmatch(r"mmc\d+", e))
    pci_sd = []
    for dev in sysfs.listdir("/sys/bus/pci/devices"):
        cls = (sysfs.read("/sys/bus/pci/devices/%s/class" % dev) or "").lower()
        if cls.startswith("0x0805"):
            drv = sysfs.basename_of_link("/sys/bus/pci/devices/%s/driver" % dev)
            pci_sd.append({"device": dev, "class": cls, "driver": drv})
    usb_sd = []
    for entry in sysfs.listdir("/sys/bus/usb/devices"):
        if ":" in entry:
            continue
        d = "/sys/bus/usb/devices/" + entry
        vid = (sysfs.read(d + "/idVendor") or "").strip().lower()
        pid = (sysfs.read(d + "/idProduct") or "").strip().lower()
        if vid == "05ac" and pid.startswith("840"):
            usb_sd.append({"port": entry, "id": "%s:%s" % (vid, pid)})
    return {"mmc_hosts": hosts, "pci_sd": pci_sd, "usb_sd": usb_sd}


def _ethernet_info():
    nics = []
    for name in sysfs.listdir("/sys/class/net"):
        d = "/sys/class/net/" + name
        if sysfs.exists(d + "/phy80211") or sysfs.basename_of_link(d + "/phy80211") or sysfs.isdir(d + "/wireless"):
            continue
        subsys = sysfs.basename_of_link(d + "/device/subsystem")
        if subsys != "pci":
            continue
        # Exclude external Thunderbolt/USB4 NICs so built-in Ethernet detection stays accurate.
        if sysfs.read(d + "/device/untrusted") == "1":
            continue
        cls = (sysfs.read(d + "/device/class") or "").lower()
        if cls and not cls.startswith("0x0200"):
            continue
        drv = sysfs.basename_of_link(d + "/device/driver")
        oper = sysfs.read(d + "/operstate")
        carrier = sysfs.read(d + "/carrier")
        speed = sysfs.read_int(d + "/speed")
        nics.append({
            "iface": name,
            "driver": drv,
            "operstate": oper,
            "linked": (oper == "up" and carrier == "1"),
            "speed_Mbps": speed if (speed is not None and speed > 0) else None,
        })
    pci_nics = []
    for dev in sysfs.listdir("/sys/bus/pci/devices"):
        d = "/sys/bus/pci/devices/" + dev
        if sysfs.read(d + "/untrusted") == "1":
            continue
        cls = (sysfs.read(d + "/class") or "").lower()
        if cls.startswith("0x0200"):
            pci_nics.append({
                "device": dev,
                "class": cls,
                "driver": sysfs.basename_of_link(d + "/driver"),
            })
    return {"nics": nics, "pci_nics": pci_nics}


def _nfc_info():
    nfc_cls = sorted(sysfs.listdir("/sys/class/nfc"))
    spmi_bound = []
    for dev in sysfs.listdir("/sys/bus/spmi/devices"):
        d = "/sys/bus/spmi/devices/" + dev
        of_name = (sysfs.read(d + "/of_node/name") or "").lower()
        drv = sysfs.basename_of_link(d + "/driver")
        if "nfc" in of_name or "stockholm" in of_name or (drv and re.search(r"nfc|stockholm", drv, re.I)):
            spmi_bound.append({"device": dev, "driver": drv})
    dt_nodes = []
    for base in ("/sys/firmware/devicetree/base", "/proc/device-tree"):
        if not sysfs.isdir(base):
            continue
        subs = [""] + [e for e in sysfs.listdir(base) if e == "soc" or e.startswith("soc@") or e == "arm-io"]
        for sub in subs:
            p = (base + "/" + sub) if sub else base
            for name in sysfs.listdir(p):
                if name.startswith("spmi@"):
                    sp = p + "/" + name
                    for child in sysfs.listdir(sp):
                        if re.match(r"^(nfc|stockholm)(?:@|$)", child, re.I):
                            st = sysfs.dt_strings(sp + "/" + child + "/status")
                            if not st or st[0] in ("okay", "ok"):
                                dt_nodes.append("%s/%s/%s" % (sub, name, child))
                elif re.match(r"^(nfc|stockholm)(?:@|$)", name, re.I):
                    st = sysfs.dt_strings(p + "/" + name + "/status")
                    if not st or st[0] in ("okay", "ok"):
                        dt_nodes.append((sub + "/" + name).lstrip("/"))
        if dt_nodes:
            break
    return {"nfc_class": nfc_cls, "spmi": spmi_bound, "dt_nodes": dt_nodes}


def _magsafe_info():
    leds = [e for e in sysfs.listdir("/sys/class/leds") if "magsafe" in e.lower()]
    has_battery = False
    ac_online = None
    magsafe_psy = []
    for entry in sysfs.listdir("/sys/class/power_supply"):
        d = "/sys/class/power_supply/" + entry
        ptype = (sysfs.read(d + "/type") or "").strip()
        if ptype == "Battery" and not entry.lower().startswith("hid-"):
            has_battery = True
        if "magsafe" in entry.lower():
            magsafe_psy.append({"name": entry, "online": sysfs.read_int(d + "/online")})
        elif entry == "macsmc-ac" or ptype == "Mains":
            ac_online = sysfs.read_int(d + "/online")
    sink_only_pd = []
    for p in sysfs.listdir("/sys/class/typec"):
        if not re.fullmatch(r"port\d+", p):
            continue
        d = "/sys/class/typec/" + p
        pr = (sysfs.read(d + "/power_role") or "").strip()
        dr = (sysfs.read(d + "/data_role") or "").strip()
        # Dedicated MagSafe 3 PD port exposes sink-only power role without dual data roles.
        if pr in ("sink", "[sink]") and not dr:
            sink_only_pd.append(p)
    return {
        "has_battery": has_battery,
        "ac_online": ac_online,
        "magsafe_leds": leds,
        "magsafe_psy": magsafe_psy,
        "sink_only_pd_ports": sink_only_pd,
    }


def run(machine, options):
    timeout = min(float((options or {}).get("timeout", 15.0)), 8.0)
    checks = []
    cells = {}
    details = {}

    # 1. NVRAM
    nv, nerr = timed(_nvram_info, timeout)
    if nerr or nv is None:
        checks.append(suite.row("platform.nvram", "warn", "NVRAM probe " + (nerr or "failed"), cell="nvram"))
        cells["nvram"] = suite.cell("warn", "partial", "NVRAM probe failed", passive=True)
    else:
        details["nvram"] = nv
        if nv["mtd_nvram"]:
            m0 = nv["mtd_nvram"][0]
            tools = (", tools=%s" % "/".join(nv["tools"])) if nv["tools"] else ""
            checks.append(suite.row("platform.nvram", "pass", "%s (%s B%s; read-only)" % (m0["mtd"], m0.get("size") or "?", tools), cell="nvram"))
            cells["nvram"] = suite.cell("pass", "partial", "%s exposed%s (read-only)" % (m0["mtd"], tools), passive=True)
        else:
            checks.append(suite.row("platform.nvram", "warn", "no MTD nvram partition exposed", cell="nvram"))
            cells["nvram"] = suite.cell("warn", "partial", "no MTD nvram partition exposed", passive=True)

    # 2. Watchdog / Reboot capability (read-only)
    wdts, werr = timed(_watchdog_info, timeout)
    if werr or wdts is None:
        checks.append(suite.row("platform.watchdog", "warn", "watchdog probe " + (werr or "failed"), cell="reboot"))
        cells["reboot"] = suite.cell("warn", "partial", "watchdog probe failed", passive=True)
    else:
        details["watchdogs"] = wdts
        if wdts:
            w0 = wdts[0]
            checks.append(suite.row(
                "platform.watchdog", "pass",
                "%s (%s, state=%s; read-only, no reboot)" % (w0["device"], w0.get("identity") or "wdt", w0.get("state") or "?"),
                cell="reboot",
            ))
            cells["reboot"] = suite.cell("pass", "partial", "%s present (read-only)" % w0["device"], passive=True)
        else:
            checks.append(suite.row("platform.watchdog", "warn", "no /sys/class/watchdog/watchdog* device exposed", cell="reboot"))
            cells["reboot"] = suite.cell("warn", "partial", "no watchdog device exposed", passive=True)

    # 3. Power profiles
    pp, pperr = timed(_power_profiles, min(timeout, 5.0), min(timeout, 4.0))
    details["power_profiles"] = pp
    if pperr or pp is None:
        why = "power-profiles-daemon / platform_profile not available"
        checks.append(suite.row("platform.power_profiles", "skip", why, cell="power-profiles"))
        cells["power-profiles"] = suite.cell("skip", "untested", why, passive=True)
    else:
        desc = "%s active=%s (%s; read-only)" % (pp["source"], pp.get("active") or "?", ", ".join(pp.get("profiles") or []))
        checks.append(suite.row("platform.power_profiles", "pass", desc, cell="power-profiles"))
        cells["power-profiles"] = suite.cell("pass", "partial", desc, passive=True)

    # 4. SDXC card reader
    sd, sderr = timed(_sdcard_info, timeout)
    if sderr or sd is None:
        checks.append(suite.row("platform.sdcard", "warn", "SDXC probe " + (sderr or "failed"), cell="sdcard"))
        cells["sdcard"] = suite.cell("warn", "partial", "SDXC probe failed", passive=True)
    else:
        details["sdcard"] = sd
        if sd["mmc_hosts"]:
            desc = "%d MMC/SDXC host(s) (%s; read-only)" % (len(sd["mmc_hosts"]), ", ".join(sd["mmc_hosts"]))
            checks.append(suite.row("platform.sdcard", "pass", desc, cell="sdcard"))
            cells["sdcard"] = suite.cell("pass", "partial", desc, passive=True)
        elif sd["pci_sd"] or sd["usb_sd"]:
            checks.append(suite.row("platform.sdcard", "warn", "SDXC PCI/USB controller present but no mmc_host bound", cell="sdcard"))
            cells["sdcard"] = suite.cell("warn", "partial", "SDXC controller unbound", passive=True)
        else:
            checks.append(suite.row("platform.sdcard", "skip", "no SDXC card reader hardware", cell="sdcard"))
            cells["sdcard"] = suite.cell("na", "na", "no SDXC card reader hardware", passive=True)

    # 5. Built-in wired Ethernet
    eth, etherr = timed(_ethernet_info, timeout)
    if etherr or eth is None:
        checks.append(suite.row("platform.ethernet", "warn", "Ethernet probe " + (etherr or "failed"), cell="ethernet"))
        cells["ethernet"] = suite.cell("warn", "partial", "Ethernet probe failed", passive=True)
    else:
        details["ethernet"] = eth
        nics = eth["nics"]
        pci_nics = eth["pci_nics"]
        unbound_pci = [p for p in pci_nics if not p.get("driver")]
        if nics and not unbound_pci:
            linked = [n for n in nics if n.get("linked")]
            n0 = linked[0] if linked else nics[0]
            spd = (", %d Mb/s" % n0["speed_Mbps"]) if n0.get("speed_Mbps") else ""
            if linked:
                desc = "%s linked (%s%s)" % (n0["iface"], n0.get("driver") or "?", spd)
                checks.append(suite.row("platform.ethernet", "pass", desc, cell="ethernet"))
                cells["ethernet"] = suite.cell("pass", "working", desc, passive=True)
            else:
                desc = "%s present (%s), no carrier" % (n0["iface"], n0.get("driver") or "?")
                checks.append(suite.row("platform.ethernet", "pass", desc, cell="ethernet"))
                cells["ethernet"] = suite.cell("pass", "partial", desc, passive=True)
        elif unbound_pci or pci_nics:
            devs = ", ".join(p["device"] for p in (unbound_pci or pci_nics)[:4])
            why = "built-in PCI Ethernet device(s) present (%s) but driver/netdev not bound" % devs
            checks.append(suite.row("platform.ethernet", "fail", why, cell="ethernet"))
            cells["ethernet"] = suite.cell("fail", "broken", why, passive=True)
        else:
            checks.append(suite.row("platform.ethernet", "skip", "no built-in PCI wired Ethernet hardware", cell="ethernet"))
            cells["ethernet"] = suite.cell("na", "na", "no built-in wired Ethernet hardware", passive=True)

    # 6. NFC (Stockholm on SPMI)
    nfc, nfcerr = timed(_nfc_info, timeout)
    if nfcerr or nfc is None:
        checks.append(suite.row("platform.nfc", "skip", "NFC probe " + (nfcerr or "failed"), cell="nfc"))
        cells["nfc"] = suite.cell("skip", "untested", "NFC probe failed", passive=True)
    else:
        details["nfc"] = nfc
        bound = [s for s in nfc["spmi"] if s.get("driver")]
        if nfc["nfc_class"] or bound:
            desc = "NFC bound (%s)" % ", ".join(
                nfc["nfc_class"] + ["%s:%s" % (s["device"], s["driver"]) for s in bound]
            )
            checks.append(suite.row("platform.nfc", "pass", desc + " (read-only)", cell="nfc"))
            cells["nfc"] = suite.cell("pass", "partial", desc + " (read-only)", passive=True)
        elif nfc["dt_nodes"] or nfc["spmi"]:
            checks.append(suite.row("platform.nfc", "skip", "NFC node in DT/SPMI (%d), driver not bound" % max(len(nfc["dt_nodes"]), len(nfc["spmi"])), cell="nfc"))
            cells["nfc"] = suite.cell("skip", "untested", "NFC node in DT, driver unbound", passive=True)
        else:
            checks.append(suite.row("platform.nfc", "skip", "no NFC hardware in DT", cell="nfc"))
            cells["nfc"] = suite.cell("na", "na", "no NFC hardware in DT", passive=True)

    # 7. MagSafe 3
    ms, mserr = timed(_magsafe_info, timeout)
    if mserr or ms is None:
        checks.append(suite.row("platform.magsafe", "skip", "MagSafe probe " + (mserr or "failed"), cell="magsafe"))
        cells["magsafe"] = suite.cell("skip", "untested", "MagSafe probe failed", passive=True)
    else:
        details["magsafe"] = ms
        if not ms["has_battery"]:
            checks.append(suite.row("platform.magsafe", "skip", "no battery/MagSafe hardware (desktop)", cell="magsafe"))
            cells["magsafe"] = suite.cell("na", "na", "desktop Mac (no MagSafe)", passive=True)
        elif ms["magsafe_leds"] or ms["magsafe_psy"] or ms["sink_only_pd_ports"]:
            parts = []
            if ms["magsafe_leds"]:
                parts.append("LED=%s" % "/".join(ms["magsafe_leds"]))
            if ms["magsafe_psy"]:
                parts.append("psy=%s" % "/".join(p["name"] for p in ms["magsafe_psy"]))
            if ms["sink_only_pd_ports"]:
                parts.append("pd=%s" % "/".join(ms["sink_only_pd_ports"]))
            if ms["ac_online"] is not None:
                parts.append("ac=%d" % ms["ac_online"])
            desc = "; ".join(parts)
            checks.append(suite.row("platform.magsafe", "pass", "MagSafe present (%s; read-only)" % desc, cell="magsafe"))
            cells["magsafe"] = suite.cell("pass", "partial", desc + " (read-only)", passive=True)
        else:
            checks.append(suite.row("platform.magsafe", "skip", "no dedicated MagSafe LED/power_supply exposed", cell="magsafe"))
            cells["magsafe"] = suite.cell("skip", "untested", "no dedicated MagSafe LED/power_supply exposed", passive=True)

    return {"checks": checks, "cells": cells, "details": details}
