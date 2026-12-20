# SPDX-License-Identifier: MIT
"""Board-agnostic read-only integration verification suites (`aurora-diag suite`).

Each suite lives in `aurora_diag/suites/<name>.py`, is read-only and safe by
default on any Mac, wraps probes in `probe.timed`, never reads unsafe sysfs
files such as IOMMU `reserved_regions`, redacts all output through
`privacy.for_report()`, and reports both check rows and `hardware-validation`
cell summaries so results can be posted per board.
"""

import json
import os
import re
import shutil
import subprocess
import time

from . import __version__, privacy, report as report_mod
from .probe import timed

SCHEMA = "aurora-diag/suite"
SCHEMA_VERSION = 1

LEVELS = ("pass", "warn", "skip", "fail")
HV_STATES = ("working", "partial", "broken", "untested", "na")


def board_id(machine):
    """Short board identifier matching hardware-validation/boards.yml (e.g. j616s)."""
    raw = getattr(machine, "board", None) or ""
    if "," in raw:
        raw = raw.split(",", 1)[1]
    cleaned = re.sub(r"[^a-z0-9_-]+", "", raw.strip().lower())
    return cleaned or None


def row(name, level, reason, cell=None, **extra):
    """Build one suite check row."""
    if level not in LEVELS:
        raise ValueError("invalid check level: %r" % (level,))
    rec = {"name": name, "level": level, "reason": reason}
    if cell is not None:
        rec["cell"] = cell
    rec.update(extra)
    return rec


def cell(status, hv_state, summary, passive=True, **extra):
    """Build one hardware-validation cell summary entry."""
    if status not in ("pass", "warn", "fail", "skip", "na"):
        raise ValueError("invalid cell status: %r" % (status,))
    if hv_state not in HV_STATES:
        raise ValueError("invalid hardware-validation state: %r" % (hv_state,))
    rec = {
        "status": status,
        "hv_state": hv_state,
        "summary": summary,
        "passive": bool(passive),
    }
    rec.update(extra)
    return rec


def summarize(checks):
    """Compute (result, exit_code, counts) for a list of check rows.

    Skipped optional/non-applicable checks do not fail a read-only run:
      0 = pass (or all skipped)
      1 = warn
      2 = fail
    """
    counts = {k: 0 for k in LEVELS}
    for c in checks:
        lvl = c.get("level", "warn")
        counts[lvl] = counts.get(lvl, 0) + 1
    if counts["fail"]:
        return "fail", 2, counts
    if counts["warn"]:
        return "warn", 1, counts
    if counts["pass"]:
        return "pass", 0, counts
    return "skip", 0, counts


def run_cmd(cmd, timeout=5.0, env=None):
    """Run a bounded read-only command, returning (rc, stdout, stderr, err)."""
    if not cmd or not shutil.which(cmd[0]):
        return None, "", "", "command not found: %s" % (cmd[0] if cmd else "")
    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        return r.returncode, r.stdout, r.stderr, None
    except subprocess.TimeoutExpired:
        return None, "", "", "timed out after %gs" % timeout
    except OSError as e:
        return None, "", "", str(e)


def default_options(**overrides):
    opts = {
        "timeout": 15.0,
        "no_api": False,
        "audible": False,
        "owner_allow_audible": False,
        "sleep": False,
        "sleep_mode": "s2idle",
        "sleep_seconds": 15,
    }
    opts.update(overrides)
    return opts


def _select_suites(names):
    from . import suites

    available = suites.discover()
    by_name = {m.NAME: m for m in available}
    if not names or names == ["all"] or "all" in names:
        return available
    selected = []
    seen = set()
    for n in names:
        key = n.strip().lower()
        if key not in by_name:
            raise ValueError("unknown suite %r (available: %s)" % (n, ", ".join(by_name)))
        if key not in seen:
            selected.append(by_name[key])
            seen.add(key)
    return selected


def _suite_timeout(mod, opts):
    """Per-suite wall-clock deadline passed to `timed()`."""
    base = max(float(opts.get("timeout", 15.0)) * 2.0, 30.0)
    if getattr(mod, "NAME", None) == "sleep" and opts.get("sleep"):
        sleep_s = max(int(opts.get("sleep_seconds", 15)), 0)
        # Cover the RTC wake interval, rtcwake's own +45s margin, and probe overhead.
        return max(base, float(sleep_s + 60))
    return base


def run_suites(machine, names=None, options=None, redactor=None):
    """Run one or more integration verification suites and return one redacted document."""
    t0 = time.monotonic()
    opts = default_options(**(options or {}))
    selected = _select_suites(list(names) if names else None)

    suite_docs = {}
    all_checks = []
    all_cells = {}

    for mod in selected:
        st0 = time.monotonic()
        res, err = timed(mod.run, _suite_timeout(mod, opts), machine, opts)
        elapsed = round(time.monotonic() - st0, 3)
        if err or not isinstance(res, dict):
            checks = [row("%s.probe" % mod.NAME, "fail", "suite %s %s" % (mod.NAME, err or "failed"))]
            cells = {}
            for cid in getattr(mod, "CELLS", ()):
                cells[cid] = cell("fail", "broken", "suite %s %s" % (mod.NAME, err or "failed"))
            details = {"error": err or "invalid suite result"}
        else:
            checks = list(res.get("checks") or [])
            cells = dict(res.get("cells") or {})
            details = dict(res.get("details") or {})

        sres, src, scounts = summarize(checks)
        suite_docs[mod.NAME] = {
            "title": getattr(mod, "TITLE", mod.NAME),
            "description": getattr(mod, "DESCRIPTION", ""),
            "result": sres,
            "exit": src,
            "counts": scounts,
            "checks": checks,
            "cells": cells,
            "details": details,
            "elapsed_s": elapsed,
        }
        for c in checks:
            all_checks.append(dict(c, suite=mod.NAME))
        for cid, cinfo in cells.items():
            entry = dict(cinfo)
            entry["suite"] = mod.NAME
            all_cells[cid] = entry

    overall, exit_code, counts = summarize(all_checks)
    modes = []
    if opts.get("audible") and opts.get("owner_allow_audible"):
        modes.append("audible")
    if opts.get("sleep"):
        modes.append("sleep")
    mode = "+".join(modes) if modes else "read-only"

    raw_board = board_id(machine)
    raw_mboard = getattr(machine, "board", None)
    raw_model = getattr(machine, "model", None)
    raw_compat = list(getattr(machine, "compatible", None) or [])
    doc = {
        "schema": SCHEMA,
        "version": SCHEMA_VERSION,
        "tool_version": __version__,
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "board": raw_board,
        "host": os.uname().nodename,
        "kernel": os.uname().release,
        "machine": machine.as_dict() if machine else {},
        "mode": mode,
        "result": overall,
        "exit": exit_code,
        "counts": counts,
        "suites": suite_docs,
        "cells": all_cells,
        "elapsed_s": round(time.monotonic() - t0, 3),
        "redacted": True,
    }
    red = redactor if redactor is not None else privacy.for_report()
    out = red.tree(json.loads(json.dumps(doc, default=str)))
    out["host"] = "<host>"
    # Preserve public DT hardware identifiers even if the host was named after its board/model (e.g. k114s, mini).
    if raw_board:
        out["board"] = raw_board
    if isinstance(out.get("machine"), dict):
        if raw_mboard:
            out["machine"]["board"] = raw_mboard
        if raw_model:
            out["machine"]["model"] = raw_model
        if raw_compat:
            out["machine"]["compatible"] = raw_compat
    out["redacted"] = True
    return out


def render(doc, verbose=False):
    """Render a human-readable per-board summary matching hardware-validation cells."""
    m = doc.get("machine") or {}
    board = doc.get("board") or m.get("board") or "unknown"
    model = m.get("model") or "unknown Mac"
    soc = m.get("soc") or "-"
    lines = [
        "aurora-diag suite  board=%s  (%s, %s)" % (board, model, soc),
        "kernel: %s  mode: %s  generated: %s" % (doc.get("kernel"), doc.get("mode"), doc.get("generated")),
        "",
    ]

    for sname, sdoc in (doc.get("suites") or {}).items():
        c = sdoc.get("counts") or {}
        lines.append("[%s] %s: %s (%d pass, %d warn, %d skip, %d fail, %.2fs)" % (
            sname,
            sdoc.get("title") or sname,
            (sdoc.get("result") or "?").upper(),
            c.get("pass", 0), c.get("warn", 0), c.get("skip", 0), c.get("fail", 0),
            sdoc.get("elapsed_s", 0.0),
        ))
        checks = sdoc.get("checks") or []
        w = min(max((len(r["name"]) for r in checks), default=12), 36)
        for r in checks:
            if not verbose and r.get("level") == "skip" and len(checks) > 6:
                continue
            lines.append("  %-4s  %-*s  %s" % (r["level"].upper(), w, r["name"][:w], r["reason"]))

    cells = doc.get("cells") or {}
    if cells:
        lines += ["", "Hardware-validation cells (%s)" % board]
        cw = min(max([len("cell")] + [len(k) for k in cells]), 24)
        lines.append("  %-*s  %-6s  %-8s  %-10s  %s" % (cw, "cell", "status", "hv_state", "suite", "summary"))
        for cid, info in cells.items():
            lines.append("  %-*s  %-6s  %-8s  %-10s  %s" % (
                cw,
                cid[:cw],
                (info.get("status") or "?").upper(),
                info.get("hv_state") or "untested",
                info.get("suite") or "-",
                info.get("summary") or "",
            ))

    tot = doc.get("counts") or {}
    lines += [
        "",
        "RESULT: %s (%d pass, %d warn, %d skip, %d fail, %.2fs)" % (
            (doc.get("result") or "?").upper(),
            tot.get("pass", 0), tot.get("warn", 0), tot.get("skip", 0), tot.get("fail", 0),
            doc.get("elapsed_s", 0.0),
        ),
    ]
    return "\n".join(lines) + "\n"


def write(doc, outdir):
    """Write redacted JSON and human text summary named after the board (mode 0600)."""
    os.makedirs(outdir, exist_ok=True)
    board = report_mod._safe_name_part(doc.get("board") or (doc.get("machine") or {}).get("board"), default="unknown")
    stem = os.path.join(outdir, "%s-suite" % board)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    for path, body in (
        (stem + ".json", json.dumps(doc, indent=2, default=str) + "\n"),
        (stem + ".txt", render(doc, verbose=True)),
    ):
        fd = os.open(path, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
        except Exception:
            os.close(fd)
            raise
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
    return stem + ".json", stem + ".txt"
