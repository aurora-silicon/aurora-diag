# SPDX-License-Identifier: MIT
"""Audio verification suite: ALSA cards, speakerguardd v2, jacks/mics (silent by default)."""

import re

from .. import privacydemo, services, suite, sysfs
from ..probe import timed

NAME = "audio"
ORDER = 40
TITLE = "Audio"
DESCRIPTION = "ALSA cards, speakerguardd v2 readiness, headphone/mic presence (no playback by default)"
CELLS = ("speakers", "headphones", "mics")


def _alsa_cards():
    cards = []
    for entry in sysfs.listdir("/proc/asound"):
        if not re.fullmatch(r"card\d+", entry):
            continue
        num = int(entry[4:])
        cid = (sysfs.read("/proc/asound/%s/id" % entry) or entry).strip()
        cards.append({"card": num, "id": cid})
    cards.sort(key=lambda c: c["card"])
    pcms = [ln.strip() for ln in (sysfs.read("/proc/asound/pcm") or "").splitlines() if ln.strip()]
    return cards, pcms


def _has_speaker_dt():
    for base in ("/sys/firmware/devicetree/base", "/proc/device-tree"):
        if not sysfs.isdir(base):
            continue
        for entry in sysfs.listdir(base):
            if entry == "sound" or entry.startswith("sound@"):
                compat = " ".join(sysfs.dt_strings(base + "/" + entry + "/compatible"))
                if "apple,macaudio" in compat:
                    return True
    return False


def _has_jack_pcm(cards, pcms):
    for p in pcms:
        if re.search(r"\b(jack|headphone|headphones|cs42l8[34]|analog)\b", p, re.I):
            return p
    for c in cards:
        if re.search(r"jack|headphone", c["id"], re.I):
            return c["id"]
    for ev in sysfs.listdir("/sys/class/input"):
        if not re.fullmatch(r"event\d+", ev):
            continue
        name = sysfs.read("/sys/class/input/%s/device/name" % ev) or ""
        if re.search(r"\b(headphone|headset)\b.*\bjack\b|\bjack\b.*\bheadphone", name, re.I):
            return name
    return None


def _has_internal_speaker_pcm(cards, pcms):
    for p in pcms:
        if re.search(r"\b(speakers?|tas\d+|sn012776|ssm\d+|macaudio)\b", p, re.I) and "playback" in p.lower():
            return p
    return None


def _find_unit(units, name):
    for u in units or []:
        if u.get("unit") == name:
            return u
    return None


def run(machine, options):
    opts = options or {}
    timeout = min(float(opts.get("timeout", 15.0)), 10.0)
    audible = bool(opts.get("audible", False))
    owner_allow = bool(opts.get("owner_allow_audible", False))

    checks = []
    cells = {}
    details = {}

    cards_error = None
    cards_res, cerr = timed(_alsa_cards, timeout)
    if cerr or cards_res is None:
        cards_error = "ALSA probe " + (cerr or "failed")
        cards, pcms = [], []
    else:
        cards, pcms = cards_res
        details["cards"] = cards
        details["pcm_count"] = len(pcms)
        if not cards:
            cards_error = "no ALSA sound cards exposed"
        else:
            checks.append(suite.row(
                "audio.cards", "pass",
                "%d ALSA card(s) (%s), %d PCM(s)" % (
                    len(cards), ", ".join(c["id"] for c in cards), len(pcms)),
                cell="speakers",
            ))

    if cards_error:
        checks.append(suite.row("audio.cards", "fail", cards_error, cell="speakers"))

    sg, sgerr = timed(services.speakerguardd, timeout)
    units, _ = timed(services.system_units, timeout)
    if sgerr or sg is None:
        checks.append(suite.row("audio.speakerguardd_v2", "fail", "speakerguardd probe " + (sgerr or "failed"), cell="speakers"))
        sg = {}
        cells["speakers"] = suite.cell("fail", "broken", "speakerguardd probe failed", passive=True)
    else:
        details["speakerguardd"] = {
            "v2": sg.get("v2"),
            "v2_graph": sg.get("v2_graph"),
            "v2_amps": sg.get("v2_amps"),
            "speakersafetyd": sg.get("speakersafetyd"),
        }
        v2 = sg.get("v2")
        v2_graph = sg.get("v2_graph")
        legacy = sg.get("speakersafetyd")
        v2_unit = _find_unit(units, "speakerguardd-v2.service")
        has_spk = bool(_has_internal_speaker_pcm(cards, pcms) or _has_speaker_dt())

        if legacy == "active":
            checks.append(suite.row(
                "audio.speakerguardd_v2", "fail",
                "legacy speakersafetyd is active; speakerguardd v2 is required",
                cell="speakers",
            ))
            cells["speakers"] = suite.cell("fail", "broken", "legacy speakersafetyd active", passive=True)
        elif v2 == "active":
            if v2_graph in (None, "pass"):
                graph_desc = v2_graph or "state unreadable (non-root)"
                checks.append(suite.row(
                    "audio.speakerguardd_v2", "pass",
                    "speakerguardd-v2 active (graph=%s, amps=%s)" % (graph_desc, sg.get("v2_amps") or "-"),
                    cell="speakers",
                ))
                cells["speakers"] = suite.cell(
                    "pass", "partial",
                    "speakerguardd-v2 active (graph=%s; read-only, no playback)" % graph_desc,
                    passive=True,
                )
            else:
                checks.append(suite.row(
                    "audio.speakerguardd_v2", "warn",
                    "speakerguardd-v2 active but graph=%s" % v2_graph,
                    cell="speakers",
                ))
                cells["speakers"] = suite.cell("warn", "partial", "speakerguardd-v2 graph=%s" % v2_graph, passive=True)
        elif v2 == "failed":
            checks.append(suite.row("audio.speakerguardd_v2", "fail", "speakerguardd-v2.service failed", cell="speakers"))
            cells["speakers"] = suite.cell("fail", "broken", "speakerguardd-v2 failed", passive=True)
        elif v2_unit and v2_unit.get("result") == "exec-condition":
            checks.append(suite.row(
                "audio.speakerguardd_v2", "pass",
                "speakerguardd-v2 skipped by ExecCondition (no protected speaker amps)",
                cell="speakers",
            ))
            cells["speakers"] = suite.cell("pass", "partial", "no protected speaker amps (ExecCondition)", passive=True)
        elif not has_spk:
            checks.append(suite.row(
                "audio.speakerguardd_v2", "skip",
                "speakerguardd-v2 %s (no internal speaker PCM detected)" % (v2 or "absent"),
                cell="speakers",
            ))
            cells["speakers"] = suite.cell("skip", "untested", "no internal speaker PCM detected", passive=True)
        else:
            checks.append(suite.row(
                "audio.speakerguardd_v2", "fail",
                "speakerguardd-v2 is %s while internal speaker hardware is present" % (v2 or "absent"),
                cell="speakers",
            ))
            cells["speakers"] = suite.cell("fail", "broken", "speakerguardd-v2 %s" % (v2 or "absent"), passive=True)

    # A healthy guard cannot establish speaker readiness without an ALSA card.
    if cards_error and cells["speakers"]["status"] != "fail":
        cells["speakers"] = suite.cell("fail", "broken", cards_error, passive=True)

    # Headphone jack presence (read-only)
    jack = _has_jack_pcm(cards, pcms)
    details["headphone_pcm"] = jack
    if jack:
        checks.append(suite.row("audio.headphones", "pass", "headphone jack endpoint present (%s)" % jack[:80], cell="headphones"))
        cells["headphones"] = suite.cell("pass", "partial", "jack endpoint present (read-only)", passive=True)
    else:
        checks.append(suite.row("audio.headphones", "skip", "no dedicated headphone jack PCM detected", cell="headphones"))
        cells["headphones"] = suite.cell("skip", "untested", "no headphone jack PCM detected", passive=True)

    # Built-in microphones presence (read-only; never opens capture PCM)
    mics, merr = timed(privacydemo.find_mics, timeout, sysfs.ROOT)
    if merr or mics is None:
        checks.append(suite.row("audio.mics", "warn", "mic discovery " + (merr or "failed"), cell="mics"))
        cells["mics"] = suite.cell("warn", "partial", "mic discovery failed", passive=True)
    else:
        details["mics"] = {k: v.as_dict() for k, v in mics.items()}
        if mics:
            parts = ["%s=%s" % (k, v.pcm_id or v.name) for k, v in sorted(mics.items())]
            checks.append(suite.row("audio.mics", "pass", "built-in mic PCM(s): %s (read-only)" % ", ".join(parts), cell="mics"))
            cells["mics"] = suite.cell("pass", "partial", ", ".join(parts) + " present (read-only)", passive=True)
        elif "MacBook" in (getattr(machine, "model", None) or "") or "iMac" in (getattr(machine, "model", None) or ""):
            checks.append(suite.row("audio.mics", "warn", "no built-in microphone PCM (hpai/lpai) found", cell="mics"))
            cells["mics"] = suite.cell("warn", "partial", "no built-in mic PCM found", passive=True)
        else:
            checks.append(suite.row("audio.mics", "skip", "no built-in microphone hardware (desktop Mac)", cell="mics"))
            cells["mics"] = suite.cell("na", "na", "no built-in microphone hardware", passive=True)

    # Playback guard: strictly silent unless BOTH --audible and --owner-allow-audible
    if not audible:
        checks.append(suite.row(
            "audio.playback", "skip",
            "read-only mode; no playback (pass --audible --owner-allow-audible to opt in)",
            cell="speakers",
        ))
    elif not owner_allow:
        checks.append(suite.row(
            "audio.playback", "warn",
            "--audible refused without --owner-allow-audible (no sound played)",
            cell="speakers",
        ))
    elif sg.get("speakersafetyd") == "active" or sg.get("v2") != "active" or sg.get("v2_graph") != "pass":
        checks.append(suite.row(
            "audio.playback", "fail",
            "audible playback refused: requires active speakerguardd-v2 with a passing graph and no active speakersafetyd",
            cell="speakers",
        ))
    else:
        checks.append(suite.row(
            "audio.playback", "skip",
            "speakerguardd-v2 active and owner allowed; use dedicated audio test tool for controlled playback",
            cell="speakers",
        ))

    return {"checks": checks, "cells": cells, "details": details}
