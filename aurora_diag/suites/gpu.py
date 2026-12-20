# SPDX-License-Identifier: MIT
"""GPU verification suite: kernel driver bound, Vulkan/GL probes, bounded smoke via gpubench if present."""

import json
import os
import shutil
import sys

from .. import gates, gpu as gpu_mod, suite, sysfs
from ..probe import timed

NAME = "gpu"
ORDER = 30
TITLE = "GPU"
DESCRIPTION = "GPU binding, memory and AGX stats, OPP table, Vulkan/GL probes, and bounded smoke test"
CELLS = ("gpu",)


def _find_gpubench():
    for cand in ("gpubench-vk", "gpubench"):
        found = shutil.which(cand)
        if found:
            return cand, found
    for d in ("/usr/local/bin", "/usr/bin"):
        for cand in ("gpubench-vk", "gpubench"):
            p = os.path.join(d, cand)
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return cand, p
    return None, None


def _run_smoke(dev, timeout):
    tool, path = _find_gpubench()
    if tool == "gpubench-vk" and path:
        cmd = [
            path, "--test", "compute.light", "--depths", "1",
            "--warmup-ms", "50", "--runs", "1", "--run-ms", "250", "--verify",
        ]
        rc, out, err_out, cmd_err = suite.run_cmd(cmd, timeout=timeout)
        return {"tool": "gpubench-vk", "rc": rc, "stdout": out[-300:], "stderr": err_out[-300:], "error": cmd_err}
    if tool == "gpubench" and path:
        cmd = [path, "--help"]
        rc, out, _, cmd_err = suite.run_cmd(cmd, timeout=min(timeout, 5.0))
        if cmd_err is None and rc == 0 and "--verify" in out:
            cmd2 = [
                path, "--test", "compute.light", "--depths", "1",
                "--warmup-ms", "50", "--runs", "1", "--run-ms", "250", "--verify",
            ]
            rc2, out2, err2, cmd_err2 = suite.run_cmd(cmd2, timeout=timeout)
            return {"tool": "gpubench", "rc": rc2, "stdout": out2[-300:], "stderr": err2[-300:], "error": cmd_err2}

    node = dev.get("render_node") if dev else None
    if node and sysfs.exists(node):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
        code = (
            "import runpy,sys; sys.path.insert(0, sys.argv[1]); "
            "runpy.run_module('aurora_diag.glload', run_name='__main__')"
        )
        cmd = [sys.executable, "-IB", "-c", code, root, node]
        rc, out, err_out, cmd_err = suite.run_cmd(cmd, timeout=timeout)
        info = {"tool": "gles-compute", "rc": rc, "stderr": err_out[-300:], "error": cmd_err}
        if cmd_err is None and rc == 0:
            try:
                parsed = json.loads(out)
                info["parsed"] = parsed
                if not isinstance(parsed, dict) or parsed.get("verified_words") != 6 or not parsed.get("dispatches"):
                    info["error"] = "missing verified compute readback"
            except ValueError:
                info["error"] = "invalid JSON from gles-compute"
        return info

    return {"tool": None, "skipped": True}


def run(machine, options):
    opts = options or {}
    timeout = float(opts.get("timeout", 15.0))
    no_api = bool(opts.get("no_api", False))
    checks = []
    details = {"devices": [], "opp_MHz": [], "vulkan": None, "gl": None, "smoke": None}

    dmesg_before, _ = timed(gates._dmesg_fresh, min(timeout, 5.0))

    gs, gerr = timed(gpu_mod.gpus, min(timeout, 6.0))
    if gerr:
        checks.append(suite.row("gpu.driver", "fail", "GPU discovery " + gerr, cell="gpu"))
        cells = {"gpu": suite.cell("fail", "broken", "GPU discovery " + gerr, passive=True)}
        return {"checks": checks, "cells": cells, "details": details}

    gs = gs or []
    details["devices"] = [
        {"device": d.get("device"), "driver": d.get("driver"), "render_node": d.get("render_node")}
        for d in gs
    ]
    if not gs:
        checks.append(suite.row("gpu.driver", "fail", "no DRM GPU render device bound", cell="gpu"))
        cells = {"gpu": suite.cell("fail", "broken", "no DRM render device bound", passive=True)}
        return {"checks": checks, "cells": cells, "details": details}

    primary = next((d for d in gs if gpu_mod.is_agx(d)), gs[0])
    checks.append(suite.row(
        "gpu.driver", "pass",
        "%d render device(s): %s" % (len(gs), ", ".join("%s (%s)" % (d.get("driver") or "?", d.get("render_node") or "?") for d in gs)),
        cell="gpu",
    ))

    for attr, level, reason in gpu_mod.agx_checks(primary):
        checks.append(suite.row("gpu." + attr, level, reason, cell="gpu"))
    if gpu_mod.is_agx(primary):
        libs = details["aurora_libraries"] = gpu_mod.aurora_libraries()
        for name, prefix in (("vulkan", "libvulkan_"), ("vaapi", "aurora-agx_drv_video.so")):
            found = [lib for lib in libs if lib.startswith(prefix)]
            checks.append(suite.row("gpu.library." + name, "pass" if found else "skip",
                                    ", ".join(found) or "no matching library in standard paths", cell="gpu"))

    opp, oerr = timed(gpu_mod.opp_table_hz, min(timeout, 5.0), primary["path"])
    if oerr:
        checks.append(suite.row("gpu.opp", "warn", "OPP table probe " + oerr, cell="gpu"))
    elif opp and any(h >= 1000000 for h in opp):
        opp_mhz = [round(h / 1e6, 1) for h in opp if h >= 1000000]
        details["opp_MHz"] = opp_mhz
        checks.append(suite.row("gpu.opp", "pass", "%d OPP states (%g-%g MHz)" % (len(opp_mhz), min(opp_mhz), max(opp_mhz)), cell="gpu"))
    else:
        checks.append(suite.row("gpu.opp", "skip", "no static DT opp-table-gpu exposed", cell="gpu"))

    smoke_ran = False
    if no_api:
        checks.append(suite.row("gpu.vulkan", "skip", "skipped (--no-api)", cell="gpu"))
        checks.append(suite.row("gpu.gl", "skip", "skipped (--no-api)", cell="gpu"))
        checks.append(suite.row("gpu.smoke", "skip", "skipped (--no-api)", cell="gpu"))
    else:
        vk, verr = timed(gpu_mod.vulkan, min(timeout, 15.0))
        if verr or not isinstance(vk, dict):
            checks.append(suite.row("gpu.vulkan", "fail", "vulkaninfo " + (verr or "failed"), cell="gpu"))
        elif vk.get("error"):
            err_msg = str(vk["error"])
            lvl = "skip" if "not installed" in err_msg.lower() else "fail"
            checks.append(suite.row("gpu.vulkan", lvl, "vulkaninfo: " + err_msg[:120], cell="gpu"))
        else:
            hw = [d for d in vk.get("devices", []) if "CPU" not in (d.get("deviceType") or "")]
            if gpu_mod.is_agx(primary):
                hw.sort(key=lambda d: not ("apple" in (d.get("deviceName") or "").lower()
                                           or "borealis" in (d.get("driverName") or "").lower()))
            details["vulkan"] = [
                {k: d.get(k) for k in ("deviceName", "driverName", "apiVersion", "conformanceVersion")}
                for d in hw
            ]
            if not hw:
                checks.append(suite.row("gpu.vulkan", "fail", "no hardware Vulkan device (CPU-only)", cell="gpu"))
            else:
                d0 = hw[0]
                drv_label = d0.get("driverName") or "Vulkan"
                if "honeykrisp" in drv_label.lower():
                    drv_label = "Borealis"
                checks.append(suite.row(
                    "gpu.vulkan", "pass",
                    "%s (%s, API %s)" % (d0.get("deviceName"), drv_label, d0.get("apiVersion")),
                    cell="gpu",
                ))

        gl, glerr = timed(gpu_mod.gl, min(timeout, 15.0), False)
        if glerr or not isinstance(gl, dict):
            checks.append(suite.row("gpu.gl", "fail", "GL probe " + (glerr or "failed"), cell="gpu"))
        else:
            details["gl"] = {k: gl.get(k) for k in ("gl_core", "gles", "error") if gl.get(k) is not None}
            core = gl.get("gl_core")
            gles = gl.get("gles")
            if not core and not gles:
                checks.append(suite.row("gpu.gl", "fail", gl.get("error") or "no OpenGL/GLES context", cell="gpu"))
            else:
                parts = []
                hw_ok = True
                for label, info in (("GL", core), ("GLES", gles)):
                    if info:
                        rend = str(info.get("renderer") or "")
                        path = info.get("path")
                        parts.append("%s %s (%s, %s)" % (label, info.get("version"), rend, path))
                        is_sw = bool(path not in ("native", "zink") or "llvmpipe" in rend.lower() or "softpipe" in rend.lower())
                        if is_sw:
                            hw_ok = False
                lvl = "pass" if hw_ok else "warn"
                checks.append(suite.row("gpu.gl", lvl, "; ".join(parts), cell="gpu"))

        sres, serr = timed(_run_smoke, timeout + 2.0, primary, timeout)
        if serr or sres is None:
            checks.append(suite.row("gpu.smoke", "fail", "GPU smoke " + (serr or "failed"), cell="gpu"))
        elif sres.get("skipped"):
            checks.append(suite.row("gpu.smoke", "skip", "no gpubench-vk or render node smoke available", cell="gpu"))
        else:
            details["smoke"] = {k: v for k, v in sres.items() if k != "stdout"}
            if sres.get("error"):
                checks.append(suite.row("gpu.smoke", "fail", "%s: %s" % (sres["tool"], sres["error"]), cell="gpu"))
            elif sres.get("rc") != 0:
                tail = (sres.get("stderr") or "").strip().splitlines()[-1:] or ["exit %s" % sres.get("rc")]
                checks.append(suite.row("gpu.smoke", "fail", "%s failed: %s" % (sres["tool"], tail[0][:120]), cell="gpu"))
            else:
                smoke_ran = True
                checks.append(suite.row("gpu.smoke", "pass", "%s smoke verified cleanly" % sres["tool"], cell="gpu"))

        dmesg_after, _ = timed(gates._dmesg_fresh, min(timeout, 5.0))
        drow, dlines = gates._check_dmesg_delta("gpu.dmesg", dmesg_before, dmesg_after, gates.GPU_FAULT_RE)
        drow["cell"] = "gpu"
        checks.append(drow)
        details["dmesg_faults"] = dlines

    res, _, _ = suite.summarize(checks)
    hv = {"pass": "working", "warn": "partial", "fail": "broken", "skip": "untested"}[res]
    summary = "%s (%s)" % (primary.get("driver") or "gpu", primary.get("render_node") or "?")
    if details.get("vulkan"):
        summary += "; VK %s" % details["vulkan"][0].get("apiVersion")
    if smoke_ran and details.get("smoke"):
        summary += "; %s smoke pass" % details["smoke"]["tool"]
    cells = {
        "gpu": suite.cell(res, hv, summary, passive=not smoke_ran),
    }
    return {"checks": checks, "cells": cells, "details": details}
