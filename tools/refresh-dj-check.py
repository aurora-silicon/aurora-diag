#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Prepare an Aurora Diag snapshot update from the reviewed default branch."""

import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "dj-check.sh"
README = ROOT / "README.md"
REF = r"^REF=([0-9a-f]{40})$"
ARCHIVE_DIGEST = r"^SHA256=([0-9a-f]{64})$"
LAUNCHER_DIGEST = r"(?m)^    printf '%s  %s\\n' '([0-9a-f]{64})' \"\$launcher\""


def match(pattern, text):
    matches = list(re.finditer(pattern, text, re.M))
    if len(matches) != 1:
        raise SystemExit(f"Expected exactly one match for {pattern}")
    return matches[0]


def replace_value(text, pattern, value):
    start, end = match(pattern, text).span(1)
    return text[:start] + value + text[end:]


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the published pin and launcher checksum")
    parser.add_argument("--refresh", action="store_true", help="refresh the archive checksum even if the payload is unchanged")
    args = parser.parse_args()

    launcher = LAUNCHER.read_text()
    readme = README.read_text()
    pinned = match(REF, launcher)[1]
    match(ARCHIVE_DIGEST, launcher)
    tip = git("rev-parse", "origin/main")
    if git("merge-base", pinned, tip) != pinned:
        raise SystemExit(f"Pinned Aurora Diag commit {pinned} is outside origin/main")

    if args.check:
        if match(LAUNCHER_DIGEST, readme)[1] != hashlib.sha256(LAUNCHER.read_bytes()).hexdigest():
            raise SystemExit("README dj-check launcher checksum does not match dj-check.sh")
        return

    changed = git("diff", "--name-only", pinned, tip, "--", "aurora_diag/", "bin/aurora-diag")
    if not changed and not args.refresh:
        return

    url = f"https://codeload.github.com/aurora-silicon/aurora-diag/tar.gz/{tip}"
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["curl", "-fsSL", "--max-time", "60", url], stdout=archive, check=True)
        archive.seek(0)
        digest = hashlib.file_digest(archive, "sha256").hexdigest()

    launcher = replace_value(launcher, REF, tip)
    launcher = replace_value(launcher, ARCHIVE_DIGEST, digest)
    readme = replace_value(readme, LAUNCHER_DIGEST, hashlib.sha256(launcher.encode()).hexdigest())
    LAUNCHER.write_text(launcher)
    README.write_text(readme)


if __name__ == "__main__":
    main()
