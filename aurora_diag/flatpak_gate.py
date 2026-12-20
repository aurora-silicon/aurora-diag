# SPDX-License-Identifier: MIT
"""Exercise an installed Flatpak's graphics stack with its normal permissions."""

import json
import os
from pathlib import Path
import re
import subprocess
import time

from . import gates


def _probe(ref):
    # Use the application's own runtime, loader, extension set and DRI grants.
    # A bare Platform runtime has no application to request DRI on its behalf.
    args = ["flatpak", "run", "--command=/usr/bin/python3"]
    if ref.startswith("org.freedesktop.Platform//"):
        args.append("--device=dri")
    args.extend([ref, "-IB", "-", "--flatpak"])
    result = subprocess.run(args, input=Path(__file__).with_name("glprobe.py").read_bytes(),
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
    if result.returncode:
        raise ValueError("sandbox probe failed")
    return json.loads(result.stdout)


def gate_flatpak(machine, ref, redactor=None):
    start = time.monotonic()
    checks = []
    details = {}
    if os.geteuid() == 0:
        checks.append(gates._row("flatpak.session", "fail", "run as the desktop user"))
    elif not re.fullmatch(r"[A-Za-z_][\w-]*(?:\.[\w-]+){2,}(?://[\w.-]+)?", ref, re.ASCII):
        checks.append(gates._row("flatpak.ref", "fail", "expected an app ID or ID//branch"))
    else:
        try:
            doc = _probe(ref)
            if not isinstance(doc, dict):
                raise ValueError("invalid response")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            checks.append(gates._row("flatpak.probe", "fail",
                                     "check installed ref, runtime Python, GPU access and EGL"))
        else:
            for name in ("aurora_egl", "aurora_gbm", "aurora_glx", "aurora_gallium"):
                loaded = doc.get(name) is True
                checks.append(gates._row("flatpak." + name, "pass" if loaded else "fail",
                                         "mapped" if loaded else "missing or conflicting Mesa library"))
            for api in ("gl_core", "gles"):
                info = doc.get(api)
                renderer = info.get("renderer") if isinstance(info, dict) else None
                renderer = renderer[:160] if isinstance(renderer, str) else ""
                details[api] = renderer
                hardware = (re.search(r"apple|asahi|aurora-agx", renderer, re.I)
                            and not re.search(r"llvmpipe|softpipe|swrast|lavapipe|software", renderer, re.I))
                checks.append(gates._row("flatpak." + api, "pass" if hardware else "fail",
                                         renderer or "no renderer"))
    return gates._finalize("flatpak", machine, checks, details, time.monotonic() - start, redactor=redactor)
