# SPDX-License-Identifier: MIT
"""Takes personal data out of anything meant to leave the machine.

`report` and `dj-check` write files that people attach to bugs. Before
they are written, every string in them goes through a Redactor: the host
name, the login and real names of the people on the Mac, home paths, MAC
and IP addresses, the serial number, Wi-Fi network names and (for
`report`) file system and partition UUIDs. Hardware facts, versions and
readings stay as they are.
"""

import os
import pwd
import re
import shutil
import socket
import subprocess

from . import sysfs


def _vk_api(api):
    # Limit the exception to the Vulkan 1.0-1.4 APIs covered here.
    # VK_MAKE_API_VERSION gives the patch number 12 bits.
    m = re.fullmatch(r"1\.[0-4]\.(0|[1-9][0-9]{0,3})", api) if isinstance(api, str) else None
    return bool(m and int(m[1]) < 4096)


def _vk_conformance(api, value):
    if not _vk_api(api) or not isinstance(value, str):
        return False
    if value == "0.0.0.0":  # not submitted
        return True
    # VkConformanceVersion names the test suite, not the device API.
    # Accept four canonical decimal bytes for known suite versions only.
    m = re.fullmatch(r"1\.[0-4]\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})", value)
    return bool(m and int(m[1]) <= 255 and int(m[2]) <= 255)


def _vulkan_versions(doc):
    """A sparse copy of just the public version fields, rooted at the document.

    Never restart at nested dictionaries: e.g. profile limits are arbitrary
    data, even if they contain a whole device or compliance row.
    """
    if not isinstance(doc, dict):
        return {}
    status = doc.get("schema") == "aurora-diag/status"
    suite = doc.get("schema") == "aurora-diag/suite"
    if status or suite:
        if type(doc.get("version")) is not int or doc["version"] != 1:
            return {}
        # These two projections contain only summary fields, not profiles.
        fields = {"deviceName", "driverName", "apiVersion", "conformanceVersion"}
        if status:
            fields.add("driverInfo")
    elif "schema" in doc or doc.get("tool") != "aurora-diag" or not isinstance(doc.get("version"), str):
        return {}

    if suite:
        # The GPU suite projects the device list without the instance.
        rows = doc
        for key in ("suites", "gpu", "details", "vulkan"):
            if not isinstance(rows, dict):
                return {}
            rows = rows.get(key)
    else:
        root = doc.get("apis") if status else doc
        vk = root.get("vulkan") if isinstance(root, dict) else None
        if not isinstance(vk, dict) or "error" in vk:
            return {}
        if not _vk_api(vk.get("instance" if status else "instance_version")):
            return {}
        rows = vk.get("devices")
    if not isinstance(rows, list):
        return {}

    compliance = None if status or suite else doc.get("compliance")
    devices, checks = {}, {}
    for i, dev in enumerate(rows):
        if not isinstance(dev, dict):
            continue
        name, dtype = dev.get("deviceName"), dev.get("deviceType")
        key = None
        if isinstance(compliance, dict) and not (isinstance(dtype, str) and "CPU" in dtype):
            # compliance.summary keeps the last non-CPU device of each name,
            # even if its version fails validation below.
            key = f"vulkan:{name}"
            checks.pop(key, None)
        if not isinstance(name, str) or not name.strip():
            continue
        api, cv = dev.get("apiVersion"), dev.get("conformanceVersion")
        if not _vk_conformance(api, cv):
            continue
        if status or suite:
            if dev.keys() == fields and all(v is None or isinstance(v, str) for v in dev.values()):
                devices[i] = {"conformanceVersion": cv}
            continue
        if type(dev.get("index")) is not int or dev["index"] < 0 or not isinstance(dtype, str):
            continue
        # compliance.vulkan_device prefers the profile over the summary.
        # If the two disagree, leave both to normal redaction.
        if dev.get("conformance") not in (None, cv):
            continue
        devices[i] = {"conformanceVersion": cv}
        if dev.get("conformance") == cv:
            devices[i]["conformance"] = cv
        if key is None:
            continue
        row = compliance.get(key)
        if (isinstance(row, dict) and row.get("api") == api and row.get("conformance") == cv
                and row.get("conformance_submitted") is (cv != "0.0.0.0")
                and type(row.get("required_checked")) is int and isinstance(row.get("missing"), list)):
            checks[key] = {"conformance": cv}
    if status:
        return {"apis": {"vulkan": {"devices": devices}}}
    if suite:
        return {"suites": {"gpu": {"details": {"vulkan": devices}}}}
    return {"vulkan": {"devices": devices}, "compliance": checks}


class Redactor:
    """Takes out the host name, user names, home paths, MAC and IP addresses
    and serial numbers before anything reaches the report. With uuids=True
    it also replaces UUIDs (root=UUID=..., partition and boot session ids)."""

    MAC = re.compile(r"\b[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}\b")
    IPV4 = re.compile(r"\b(?!127\.0\.0\.1\b)(?:\d{1,3}\.){3}\d{1,3}\b")
    IPV6 = re.compile(r"\b(?:[0-9a-fA-F]{1,4}:){3,7}[0-9a-fA-F]{1,4}\b")
    UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
    USB_PORT = re.compile(r"[1-9]\d*-[1-9]\d*(?:\.[1-9]\d*)*")
    USB_PRODUCT = re.compile(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{4}")

    def __init__(self, names=(), hosts=(), secrets=(), ssids=(), uuids=False):
        self.words = []
        self.uuids = uuids
        for h in hosts:
            if h and h.lower() not in ("localhost", "fedora", "archlinux", "nixos", "aurora"):
                self.words.append((h, "<host>"))
        for n in names:
            if n and len(n) >= 2 and n not in ("root", "gdm", "sddm", "nobody"):
                self.words.append((n, "<user>"))
        for s in secrets:
            if s and len(s) >= 6:
                self.words.append((s, "<serial>"))
        for s in ssids:
            if s and len(s) >= 2:
                self.words.append((s, "<ssid>"))
        # longest first, so "dj-mbp" goes before "dj"
        self.words.sort(key=lambda w: -len(w[0]))

    def __call__(self, text):
        return self._text(text)

    def _text(self, text, version=None):
        if not isinstance(text, str):
            return text
        text = re.sub(r'("unit_id"\s*:\s*")[0-9a-fA-F]{16,}', r"\1<unit>", text)
        text = re.sub(r"/home/[^/\s:]+", "/home/<user>", text)
        text = re.sub(r"/run/user/\d+", "/run/user/<uid>", text)
        for w, rep in self.words:
            text = re.sub(r"(?<![\w-])%s(?![\w-])" % re.escape(w), rep, text)
        text = re.sub(r"[\w-]+(?:\.[\w-]+)*\.local\b", "<mdns>.local", text)
        if self.uuids:
            text = self.UUID.sub("<uuid>", text)
        text = self.MAC.sub("<mac>", text)
        if text != version:
            text = self.IPV4.sub("<ip>", text)
        text = self.IPV6.sub("<ip6>", text)
        return text

    @classmethod
    def _is_usb_entry(cls, key, value):
        if not (isinstance(key, str) and cls.USB_PORT.fullmatch(key) and isinstance(value, dict)):
            return False
        if not set(value).issubset({"product", "address"}):
            return False
        product = value.get("product")
        address = value.get("address")
        if not (isinstance(product, str) and cls.USB_PRODUCT.fullmatch(product)):
            return False
        return address is None or (isinstance(address, int) and not isinstance(address, bool))

    def tree(self, obj, _usb_inventory=False):
        """The same document with every string (keys too) redacted.

        Validated USB bus-port keys inside a structured ``usb`` inventory map
        are preserved verbatim so 4-level paths like ``3-1.5.4.6`` do not
        collide under IPv4 redaction. Validated Vulkan version fields in a
        report, status or GPU suite skip only the IPv4 substitution. Logs
        and other strings still get the full filter.
        """
        return self._tree(obj, _vulkan_versions(obj), _usb_inventory)

    def _tree(self, obj, versions, _usb_inventory=False):
        if isinstance(obj, dict):
            out = {}
            for k, v in obj.items():
                keep_usb = _usb_inventory and self._is_usb_entry(k, v)
                key = k if keep_usb else (self(k) if isinstance(k, str) else k)
                usb = not _usb_inventory and k == "usb" and isinstance(v, dict)
                out[key] = self._tree(v, versions.get(k) if versions else None, usb)
            return out
        if isinstance(obj, (list, tuple)):
            return [self._tree(v, versions.get(i) if versions else None) for i, v in enumerate(obj)]
        return self._text(obj, versions) if versions else self(obj)


NOLOGIN = ("nologin", "false", "sync", "shutdown", "halt")


def local_names():
    """Login names and real-name words of the people on this Mac. System and
    systemd DynamicUser accounts (speakersafetyd, nqptp, ...) are left alone:
    their names are unit names, not people."""
    names = []
    for p in pwd.getpwall():
        if not 1000 <= p.pw_uid < 60000 or os.path.basename(p.pw_shell or "") in NOLOGIN:
            continue
        names += [p.pw_name] + [g for g in re.split(r"[ ,]+", p.pw_gecos or "") if len(g) >= 3]
    return names


def _out(cmd, timeout=4):
    if not shutil.which(cmd[0]):
        return ""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout if r.returncode == 0 else ""


def wifi_names():
    """The network the Mac is on and the networks NetworkManager remembers."""
    names = set()
    for line in _out(["iw", "dev"]).splitlines():
        m = re.match(r"\s*ssid (.+)$", line)
        if m:
            names.add(m.group(1).strip())
    for line in _out(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"]).splitlines():
        name, _, typ = line.rpartition(":")
        if typ.endswith("wireless") and name:
            names.add(name.replace("\\:", ":"))
    return sorted(names)


def serial():
    return (sysfs.read("/proc/device-tree/serial-number") or "").rstrip("\0").strip()


def for_report():
    """A Redactor for files that leave the machine."""
    host = socket.gethostname()
    return Redactor(local_names(), [host, host.split(".")[0]], [serial()], wifi_names(), uuids=True)
