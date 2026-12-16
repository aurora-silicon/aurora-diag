# SPDX-License-Identifier: MIT
"""Display verification suite: connectors, modes, DCP state, backlight."""

import re

from .. import display as display_mod, edid, gates, suite, sysfs
from ..probe import timed

NAME = "display"
ORDER = 20
TITLE = "Display"
DESCRIPTION = "DRM connectors, active modes, DCP/DCPEXT driver state, and panel backlight"
CELLS = ("display", "ext-display")

DCP_NODE_RE = re.compile(r"\.(dcp|dcpext\d*)$")


def _dcp_devices():
    devs = []
    for name in sysfs.listdir("/sys/bus/platform/devices"):
        if not DCP_NODE_RE.search(name):
            continue
        base = "/sys/bus/platform/devices/" + name
        drv = sysfs.basename_of_link(base + "/driver")
        fw = sysfs.dt_value(base + "/of_node/apple,firmware-version")
        devs.append({"device": name, "driver": drv, "firmware": fw})
    drm_cards = []
    for entry in sysfs.listdir("/sys/class/drm"):
        if "-" in entry or not entry.startswith("card"):
            continue
        drv = sysfs.basename_of_link("/sys/class/drm/%s/device/driver" % entry)
        if drv:
            drm_cards.append({"card": entry, "driver": drv})
    return {"platform_dcp": devs, "drm_cards": drm_cards}


def _backlight_info():
    path = display_mod.brightness_path()
    if not path:
        return None
    return {
        "device": path.rsplit("/", 1)[-1],
        "path": path,
        "brightness": sysfs.read_int(path + "/brightness"),
        "actual_brightness": sysfs.read_int(path + "/actual_brightness"),
        "max_brightness": sysfs.read_int(path + "/max_brightness"),
        "bl_power": sysfs.read_int(path + "/bl_power"),
    }


def _has_internal_panel_dt():
    """Return True only when DT describes an internal panel/backlight (not desktop HDMI DCP)."""
    if sysfs.listdir("/sys/class/backlight"):
        return True
    for base in ("/sys/firmware/devicetree/base", "/proc/device-tree"):
        if not sysfs.isdir(base):
            continue
        for sub in ("soc", "arm-io", ""):
            p = (base + "/" + sub) if sub else base
            for name in sysfs.listdir(p):
                if name.startswith("dcp@") or name == "dcp":
                    dcp_path = p + "/" + name
                    st = sysfs.dt_strings(dcp_path + "/status")
                    if st and st[0] not in ("okay", "ok"):
                        continue
                    # Desktops (Mac mini/Studio/Pro) use dcp@ for HDMI with no panel/backlight child.
                    children = sysfs.listdir(dcp_path)
                    if any("panel" in c or "backlight" in c for c in children):
                        return True
                elif "backlight" in name and sysfs.exists(p + "/" + name + "/compatible"):
                    st = sysfs.dt_strings(p + "/" + name + "/status")
                    if not st or st[0] in ("okay", "ok"):
                        return True
    return False


def run(machine, options):
    timeout = min(float((options or {}).get("timeout", 15.0)), 10.0)
    checks = []
    cells = {}
    details = {}

    dcp_info, derr = timed(_dcp_devices, timeout)
    if derr or dcp_info is None:
        checks.append(suite.row("display.dcp", "fail", "DCP probe " + (derr or "failed"), cell="display"))
        dcp_info = {"platform_dcp": [], "drm_cards": []}
    else:
        details["dcp"] = dcp_info
        bound = [d for d in dcp_info["platform_dcp"] if d.get("driver")]
        unbound = [d for d in dcp_info["platform_dcp"] if not d.get("driver")]
        apple_drm = [c for c in dcp_info["drm_cards"] if c.get("driver") in ("apple-drm", "appledrm", "apple-dcp")]
        if bound:
            fws = sorted({d["firmware"] for d in bound if d.get("firmware")})
            fw_str = (", fw " + "/".join(fws)) if fws else ""
            lvl = "warn" if unbound else "pass"
            why = "%d DCP device(s) bound (%s%s)" % (
                len(bound), ", ".join(sorted({d["driver"] for d in bound})), fw_str)
            if unbound:
                why += "; %d unbound" % len(unbound)
            checks.append(suite.row("display.dcp", lvl, why, cell="display"))
        elif apple_drm:
            checks.append(suite.row(
                "display.dcp", "pass",
                "DRM card(s) bound: %s" % ", ".join("%s=%s" % (c["card"], c["driver"]) for c in apple_drm),
                cell="display",
            ))
        else:
            checks.append(suite.row("display.dcp", "fail", "no bound DCP or apple-drm display device", cell="display"))

    conns, cerr = timed(display_mod.connectors, timeout)
    kmap, _ = timed(gates._kms_connectors, timeout)
    kmap = kmap or {}
    if cerr or conns is None:
        checks.append(suite.row("display.connectors", "fail", "connector probe " + (cerr or "failed"), cell="display"))
        conns = []
    else:
        real_conns = [c for c in conns if not c["name"].split("-", 1)[-1].startswith(("Virtual-", "Writeback-"))]
        details["connectors"] = [
            {
                "name": c["name"],
                "status": c.get("status"),
                "enabled": c.get("enabled"),
                "dpms": c.get("dpms"),
                "mode_count": len(c.get("modes") or []),
            }
            for c in real_conns
        ]
        connected = [c for c in real_conns if c.get("status") == "connected"]
        if not real_conns:
            checks.append(suite.row("display.connectors", "fail", "no DRM connectors found", cell="display"))
        else:
            checks.append(suite.row(
                "display.connectors", "pass",
                "%d connector(s), %d connected (%s)" % (
                    len(real_conns), len(connected),
                    ", ".join(c["name"] for c in connected) or "none connected"),
                cell="display",
            ))

    panel, ierr = timed(display_mod.internal, timeout)
    bl, blerr = timed(_backlight_info, timeout)
    details["backlight"] = bl

    if ierr:
        checks.append(suite.row("display.internal", "fail", "internal panel probe " + ierr, cell="display"))
        cells["display"] = suite.cell("fail", "broken", "internal panel probe " + ierr, passive=True)
    elif panel is not None:
        pblob = edid.edid_file("/sys/class/drm/%s/edid" % panel["name"])
        ped = display_mod._edid_summary(edid.edid(pblob)) if pblob else None
        kinfo = gates._kms_props_summary(kmap.get(panel["name"]))
        details["internal"] = dict(panel, edid=ped, kms=kinfo)
        panel_disconnected = (panel.get("status") == "disconnected")
        if panel_disconnected:
            checks.append(suite.row(
                "display.internal", "skip",
                "%s no panel connected (status=disconnected)" % panel["name"],
                cell="display",
            ))
            cells["display"] = suite.cell(
                "skip", "untested",
                "%s no panel connected (status=disconnected)" % panel["name"],
                passive=True,
            )
        elif panel.get("status") != "connected":
            checks.append(suite.row("display.internal", "fail", "%s status is %s" % (panel["name"], panel.get("status")), cell="display"))
            cells["display"] = suite.cell("fail", "broken", "%s status %s" % (panel["name"], panel.get("status")), passive=True)
        elif not panel.get("modes") and not kinfo.get("active_mode"):
            checks.append(suite.row("display.internal", "fail", "%s exposes no modes" % panel["name"], cell="display"))
            cells["display"] = suite.cell("fail", "broken", "%s has no modes" % panel["name"], passive=True)
        elif kinfo.get("link_status") == "Bad":
            checks.append(suite.row("display.internal", "fail", "%s DRM link-status is Bad" % panel["name"], cell="display"))
            cells["display"] = suite.cell("fail", "broken", "%s link-status Bad" % panel["name"], passive=True)
        else:
            mode_str = gates._mode_label(panel, kinfo)
            tags = []
            if kinfo.get("promotion"):
                tags.append("ProMotion")
            elif kinfo.get("vrr_capable"):
                tags.append("VRR")
            if kinfo.get("hdr_metadata"):
                tags.append("HDR")
            extra = (" [%s]" % ", ".join(tags)) if tags else ""
            checks.append(suite.row(
                "display.internal", "pass",
                "%s connected (%s, %d modes%s)" % (panel["name"], mode_str, len(panel.get("modes") or []), extra),
                cell="display",
            ))
            bl_ok = bl is not None and (bl.get("max_brightness") or 0) > 0
            cells["display"] = suite.cell(
                "pass" if bl_ok else "warn",
                "working" if bl_ok else "partial",
                "%s %s%s; backlight %s" % (
                    panel["name"], mode_str, extra,
                    ("%s/%s" % (bl.get("brightness"), bl.get("max_brightness"))) if bl_ok else "missing"),
                passive=True,
            )

        if blerr:
            checks.append(suite.row("display.backlight", "warn", "backlight probe " + blerr, cell="display"))
        elif bl and (bl.get("max_brightness") or 0) > 0:
            checks.append(suite.row(
                "display.backlight", "pass",
                "%s brightness=%s/%s bl_power=%s" % (
                    bl["device"], bl.get("brightness"), bl.get("max_brightness"), bl.get("bl_power")),
                cell="display",
            ))
        elif panel_disconnected:
            checks.append(suite.row(
                "display.backlight", "skip",
                "no panel connected (%s disconnected)" % panel["name"],
                cell="display",
            ))
        else:
            checks.append(suite.row("display.backlight", "warn", "no backlight device for internal panel", cell="display"))
    else:
        if _has_internal_panel_dt():
            checks.append(suite.row("display.internal", "warn", "DCP node present in DT but no eDP connector exposed", cell="display"))
            checks.append(suite.row("display.backlight", "skip", "no eDP connector exposed", cell="display"))
            cells["display"] = suite.cell("warn", "partial", "DCP in DT but no eDP connector", passive=True)
        else:
            checks.append(suite.row("display.internal", "skip", "no internal panel hardware (desktop/headless)", cell="display"))
            checks.append(suite.row("display.backlight", "skip", "no internal panel backlight", cell="display"))
            cells["display"] = suite.cell("na", "na", "no internal panel hardware", passive=True)

    ext, eerr = timed(display_mod.external_connectors, timeout)
    details["external"] = []
    if eerr or ext is None:
        checks.append(suite.row("display.external", "fail", "external connector probe " + (eerr or "failed"), cell="ext-display"))
        cells["ext-display"] = suite.cell("fail", "broken", "external display probe failed", passive=True)
    else:
        connected_ext = [
            c for c in ext
            if c.get("status") == "connected" and not c["connector"].startswith(("Virtual-", "Writeback-"))
        ]
        if not connected_ext:
            checks.append(suite.row("display.external", "skip", "no external display connected", cell="ext-display"))
            cells["ext-display"] = suite.cell("skip", "untested", "no external display connected", passive=True)
        else:
            ext_levels = []
            ext_summaries = []
            for c in connected_ext:
                kinfo = gates._kms_props_summary(kmap.get(c["name"]))
                details["external"].append(dict(c, kms=kinfo))
                ced = c.get("edid")
                cname = "display.external.%s" % c["connector"]
                if not ced or "error" in ced:
                    why = ced["error"] if isinstance(ced, dict) and "error" in ced else "no EDID"
                    checks.append(suite.row(cname, "fail", "%s EDID error (%s)" % (c["name"], why), cell="ext-display"))
                    ext_levels.append("fail")
                    ext_summaries.append("%s EDID error" % c["connector"])
                elif not c.get("modes") and not kinfo.get("active_mode"):
                    checks.append(suite.row(cname, "fail", "%s has no modes" % c["name"], cell="ext-display"))
                    ext_levels.append("fail")
                    ext_summaries.append("%s no modes" % c["connector"])
                elif kinfo.get("link_status") == "Bad":
                    checks.append(suite.row(cname, "fail", "%s DRM link-status is Bad" % c["name"], cell="ext-display"))
                    ext_levels.append("fail")
                    ext_summaries.append("%s link Bad" % c["connector"])
                elif c.get("enabled") != "enabled":
                    checks.append(suite.row(
                        cname, "warn",
                        "%s connected (%d modes) but not enabled" % (c["name"], len(c.get("modes") or [])),
                        cell="ext-display",
                    ))
                    ext_levels.append("warn")
                    ext_summaries.append("%s connected/disabled" % c["connector"])
                else:
                    mode_str = gates._mode_label(c, kinfo)
                    checks.append(suite.row(cname, "pass", "%s (%s)" % (c["name"], mode_str), cell="ext-display"))
                    ext_levels.append("pass")
                    ext_summaries.append("%s %s" % (c["connector"], mode_str))
            if "fail" in ext_levels:
                cells["ext-display"] = suite.cell("fail", "broken", "; ".join(ext_summaries), passive=True)
            elif "warn" in ext_levels:
                cells["ext-display"] = suite.cell("warn", "partial", "; ".join(ext_summaries), passive=True)
            else:
                cells["ext-display"] = suite.cell("pass", "working", "; ".join(ext_summaries), passive=True)

    return {"checks": checks, "cells": cells, "details": details}
