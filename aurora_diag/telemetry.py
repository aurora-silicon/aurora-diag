# SPDX-License-Identifier: MIT
"""Opt-in uploader for redacted Aurora Silicon device qualification telemetry.

Nothing is uploaded automatically. Callers must pass an explicit upload flag,
personal identifiers are redacted via privacy.for_report() before encoding, and
interactive confirmation defaults to no unless --yes is supplied.
"""

from __future__ import annotations

import copy
import gzip
import http.client
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

from . import __version__, privacy

DEFAULT_URL = "https://telemetry.aurorasilicon.org/v1/events"
MAX_PAYLOAD_BYTES = 1024 * 1024  # 1 MiB uncompressed server limit
MAX_RESPONSE_BYTES = 64 * 1024   # 64 KiB cap on server JSON reply
MAX_ERROR_BYTES = 4096           # 4 KiB cap on HTTP error detail
HTTP_TIMEOUT_S = 15.0


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            "Refusing HTTP redirect during telemetry upload",
            headers,
            fp,
        )


def default_url() -> str:
    return os.environ.get("AURORA_TELEMETRY_URL") or DEFAULT_URL


def validate_url(url: str) -> str:
    if not isinstance(url, str) or not url or any(
        ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in url
    ):
        raise ValueError(f"telemetry URL is invalid (got {url!r})")
    parsed = urllib.parse.urlparse(url)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("telemetry URL must not embed credentials")
    try:
        _ = parsed.port
    except ValueError:
        raise ValueError(f"telemetry URL has invalid port (got {url!r})") from None
    if parsed.scheme == "https" and parsed.hostname:
        return url
    if parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1"):
        return url
    raise ValueError(f"telemetry URL must use https:// (got {url!r})")


def _board_id(machine_dict: dict) -> str:
    raw = machine_dict.get("board")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().removeprefix("apple,")
    return "unknown"


def build_status_event(doc: dict, redactor=None) -> tuple[dict, bytes]:
    """Build a redacted device-qualification event from an aurora-diag status doc."""
    red = redactor if redactor is not None else privacy.for_report()
    cleaned = copy.deepcopy(doc)
    cleaned.pop("euid", None)
    redacted = red.tree(cleaned)

    machine = redacted.get("machine") if isinstance(redacted.get("machine"), dict) else {}
    board = _board_id(machine)

    feature_rows: dict[str, dict] = {}
    for row in redacted.get("hardware") or []:
        if not isinstance(row, dict):
            continue
        label = row.get("block") or row.get("key")
        if not isinstance(label, str) or not label:
            continue
        entry = {
            "state": row.get("state"),
            "reported": bool(row.get("reported")),
            "working": bool(row.get("working")),
        }
        if row.get("firmware"):
            entry["firmware"] = row["firmware"]
        feature_rows[label] = entry

    data = {
        "schema": "aurora-diag/device-qualification",
        "schema_version": 1,
        "version": __version__,
        "device": board,
        "redacted": True,
        "results": {board: feature_rows},
        "counts": redacted.get("counts") or {},
        "machine": machine,
        "software": redacted.get("software") or {},
        "apis": redacted.get("apis"),
        "services": redacted.get("services") or [],
        "generated": redacted.get("generated"),
    }

    event = {
        "type": "device-qualification",
        "schema_version": 1,
        "source": "aurora-diag",
        "data": data,
    }
    encoded = json.dumps(event, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")
    if len(encoded) > MAX_PAYLOAD_BYTES:
        raise ValueError(
            f"telemetry payload is {len(encoded)} bytes, exceeding {MAX_PAYLOAD_BYTES} bytes"
        )
    return event, encoded


def post_event(url: str, encoded_json: bytes, timeout: float = HTTP_TIMEOUT_S) -> dict:
    validate_url(url)
    if len(encoded_json) > MAX_PAYLOAD_BYTES:
        raise ValueError(
            f"telemetry payload is {len(encoded_json)} bytes, exceeding {MAX_PAYLOAD_BYTES} bytes"
        )
    compressed = gzip.compress(encoded_json)
    req = urllib.request.Request(
        url,
        data=compressed,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Content-Encoding": "gzip",
            "Accept": "application/json",
            "User-Agent": f"aurora-diag/{__version__}",
        },
        method="POST",
    )
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise RuntimeError(
                    f"telemetry upload response exceeded {MAX_RESPONSE_BYTES} bytes"
                )
            body = raw.decode("utf-8", errors="replace")
            if not body.strip():
                return {"ok": True}
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    f"telemetry upload returned invalid JSON: {exc.msg}"
                ) from None
            if not isinstance(parsed, dict):
                raise RuntimeError(
                    "telemetry upload returned non-object JSON response"
                )
            return parsed
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read(MAX_ERROR_BYTES).decode("utf-8", errors="replace").strip()
        except OSError:
            detail = ""
        raise RuntimeError(f"telemetry upload HTTP {exc.code}: {detail}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"telemetry upload network error: {exc.reason}") from None
    except (TimeoutError, http.client.HTTPException, OSError) as exc:
        raise RuntimeError(f"telemetry upload network error: {exc}") from None


def confirm(prompt: str, err=None) -> bool:
    if not sys.stdin.isatty():
        return False
    stream = err if err is not None else sys.stderr
    stream.write(prompt)
    stream.flush()
    try:
        answer = sys.stdin.readline().strip().lower()
    except EOFError:
        return False
    return answer in ("y", "yes")


def submit_status(
    doc: dict,
    *,
    url: str | None = None,
    dry_run: bool = False,
    yes: bool = False,
    timeout: float = HTTP_TIMEOUT_S,
    redactor=None,
    err=None,
) -> dict | None:
    """Preview or optionally upload a redacted aurora-diag status report."""
    target_url = validate_url(url or default_url())
    event, encoded = build_status_event(doc, redactor=redactor)
    stream = err if err is not None else sys.stderr

    data = event["data"]
    board = data["device"]
    feature_count = len(data["results"].get(board, {}))
    gz_size = len(gzip.compress(encoded))

    if dry_run:
        stream.write(
            f"Telemetry dry run: endpoint={target_url} device={board} "
            f"blocks={feature_count} size={len(encoded)}B (gzip {gz_size}B); nothing uploaded.\n"
        )
        return event

    if not yes:
        if not sys.stdin.isatty():
            raise ValueError("refusing to upload telemetry non-interactively without --yes")
        stream.write(
            f"Telemetry endpoint: {target_url}\n"
            f"Payload: device={board} blocks={feature_count} size={len(encoded)}B (gzip {gz_size}B); "
            "hostnames, usernames, serials, Wi-Fi names, IPs, MACs and UUIDs are redacted.\n"
        )
        if not confirm("Upload redacted device qualification status? [y/N] ", err=stream):
            stream.write("Telemetry upload cancelled.\n")
            return None

    reply = post_event(target_url, encoded, timeout=timeout)
    event_id = reply.get("id", "ok")
    stream.write(f"Uploaded device qualification status -> id={event_id}\n")
    return reply
