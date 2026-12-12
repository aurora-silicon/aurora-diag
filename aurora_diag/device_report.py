# SPDX-License-Identifier: MIT
"""Read-only, per-device observations for the website's support.json."""
import datetime
import json
import os
import re
from pathlib import Path

from . import __version__, sysfs
from .device_catalog import FEATURES
from .probe import timed

# Only direct equivalents. A GPU benchmark need not use Vulkan, a sensor
# reading does not exercise fan control, and suspend alone does not prove wake.
VALIDATION = {
    "Boot": "boot", "All CPU cores": "cpu-info", "Internal storage": "nvme",
    "Internal display": "display", "External display": "ext-display",
    "Display output": "ext-display", "HDMI": "hdmi-out", "ProMotion": "refresh",
    "Keyboard backlight": "kbd-backlight", "Headset jack": "headphones",
    "Touch ID": "touchid-internal", "Camera": "camera", "Microphone": "mics",
    "Ethernet": "ethernet", "Wi-Fi": "wifi", "Bluetooth": "bluetooth",
    "GPU acceleration": "gpu", "Video encoding": "video-enc",
    "Video decoding": "video", "ProRes encoding": "prores", "JPEG encoding": "jpeg",
    "Sleep / resume": "deep-sleep",
    "SDXC card slot": "sdcard", "Variable refresh rate": "vrr",
}
STATES = {"working": "works", "partial": "partial", "broken": "none"}


def cpu_count(value):
    if not value:
        return 0
    count = 0
    last = -1
    for item in value.split(","):
        if not re.fullmatch(r"[0-9]+(-[0-9]+)?", item):
            return 0
        first, _, end = item.partition("-")
        start, stop = int(first), int(end or first)
        if start <= last or stop < start:
            return 0
        count += stop - start + 1
        last = stop
    return count


def cores():
    base = "/sys/devices/system/cpu/"
    present = sysfs.read(base + "present")
    count = cpu_count(present)
    if count and present == sysfs.read(base + "online") == sysfs.read(base + "possible"):
        return f"All {count} CPUs reported by Linux online."


def storage():
    for disk in sysfs.listdir("/sys/block"):
        path = "/sys/block/" + disk
        if not re.fullmatch(r"nvme[0-9]+n[0-9]+", disk):
            continue
        # Exclude PCIe drives in docks and enclosures.
        if not re.search(r"/[0-9a-f]+\.nvme/nvme/", os.path.realpath(sysfs.root(path))):
            continue
        fields = (sysfs.read(path + "/stat") or "").split()
        if len(fields) >= 7 and int(fields[2]) > 0 and int(fields[6]) > 0:
            return "Internal NVMe recorded completed reads and writes."


def wifi():
    for interface in sysfs.listdir("/sys/class/net"):
        base = "/sys/class/net/" + interface + "/"
        if (sysfs.exists(base + "phy80211") and sysfs.read(base + "operstate") == "up"
                and sysfs.read(base + "carrier") == "1"
                and all((sysfs.read_int(base + "statistics/" + direction + "_bytes") or 0) > 0
                        for direction in ("rx", "tx"))):
            return "Wireless link up with traffic in both directions."


def panel():
    for name in sysfs.listdir("/sys/class/drm"):
        if not re.fullmatch(r"card[0-9]+-(eDP|DSI)-[0-9]+", name):
            continue
        base = "/sys/class/drm/" + name + "/"
        if sysfs.read(base + "status") == "connected" and sysfs.read(base + "enabled") == "enabled":
            return "Internal panel connected and enabled by DRM."


PROBES = {"All CPU cores": cores, "Internal storage": storage, "Wi-Fi": wifi,
          "Internal display": panel}


def live(machine):
    board = (machine.board or "").removeprefix("apple,")
    if not machine.apple or machine.board != "apple," + board or board not in FEATURES:
        raise ValueError("no matching Apple device in the website catalog")
    rows = {"Boot": {"state": "works", "note": "Linux reached userspace."}}
    gaps = {}
    for feature, probe in PROBES.items():
        if feature not in FEATURES[board]:
            continue
        note, error = timed(probe, 2)
        if note:
            rows[feature] = {"state": "works", "note": note}
        else:
            gaps[feature] = "probe unavailable" if error else "no conclusive observation"
    # Never include arbitrary machine strings, interface names, SSIDs, paths,
    # raw exceptions or the kernel command line in the public document.
    release = sysfs.read("/proc/sys/kernel/osrelease") or ""
    version = re.match(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?", release)
    return document(board, rows, gaps, {"source": "live", "kernel": version[0] if version else None,
                                        "utc": datetime.datetime.now(datetime.timezone.utc).isoformat()})


def recorded(board, directory):
    """Import a reviewed hardware-validation checkout without probing the host."""
    if board not in FEATURES:
        raise ValueError("unknown website device")
    try:
        import yaml
    except ImportError:
        raise ValueError("offline import needs PyYAML") from None
    path = Path(directory) / "status" / (board + ".yml")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        raise ValueError("invalid validation YAML") from None
    if not isinstance(data, dict) or not isinstance(data.get("features"), dict):
        raise ValueError("expected a validation feature map")
    rows, citations = {}, {}
    for feature in FEATURES[board]:
        key = VALIDATION.get(feature)
        if not key:
            continue
        row = data["features"].get(key)
        if not isinstance(row, dict):
            continue
        if not isinstance(row.get("state"), str):
            continue
        state = STATES.get(row["state"])
        url = row.get("evidence") or (row.get("issue") if state == "none" else None)
        note = row.get("note")
        if not state or not isinstance(url, str) or not re.fullmatch(r"https://[^\s]+", url):
            continue
        if not isinstance(note, str) or not note.strip() or not row.get("date"):
            continue
        rows[feature] = {"state": state, "note": " ".join(note.split()), "evidence": url}
        citations[feature] = {"feature": key, "url": url, "date": str(row["date"]),
                              "kernel": str(row.get("kernel") or ""), "aura": str(row.get("aura") or "")}
    return document(board, rows, {}, {"source": "hardware-validation", "evidence": citations})


def document(board, rows, gaps, provenance):
    return {"schema": "aurora-diag/device-report", "schema_version": 1, "version": __version__,
            "device": board, "provenance": provenance, "results": {board: rows},
            "unverified": {key: gaps.get(key, "needs a separate test")
                           for key in FEATURES[board] if key not in rows}}


def run(args, machine):
    if bool(args.validation) != bool(args.device):
        raise ValueError("use --validation and --device together for archived results")
    doc = recorded(args.device, args.validation) if args.validation else live(machine)
    if args.compare:
        site = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        if not isinstance(site, dict) or not isinstance(site.get("results"), dict):
            raise ValueError("expected the website support.json")
        board = doc["device"]
        current = site["results"].get(board, {})
        if not isinstance(current, dict) or not all(isinstance(row, dict) for row in current.values()):
            raise ValueError("expected a map of website feature records")
        doc["differences"] = {key: {"site": current.get(key, {}).get("state"), "observed": item["state"]}
                              for key, item in doc["results"][board].items()
                              if current.get(key, {}).get("state") != item["state"]}
    print(json.dumps(doc, indent=2, ensure_ascii=False))
