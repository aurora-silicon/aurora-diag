#!/bin/sh
# SPDX-License-Identifier: MIT
# See README.md for the verified launcher command. The report lands in
# the invoking user's home directory.
set -eu
# The snapshot workflow keeps the commit and archive digest in sync.
REF=40d2a3fda4ff76cba5532fe8db678b15dfb6d344
SHA256=b6e71469f7ba1b229844497db5700ba91dbee594f7bed67c9c380c81c39ce7b3
HELP=https://github.com/aurora-silicon/aurora-diag#tester-check-dj-check
if command -v python3 >/dev/null 2>&1; then PY=python3
elif command -v nix-shell >/dev/null 2>&1; then
  # NixOS without a python3 in the system profile
  PY=$(nix-shell -p python3 --run 'command -v python3')
else
  echo "dj-check needs python3: install it (sudo pacman -S python, or sudo dnf install python3) and run this again" >&2
  exit 2
fi

DOWNLOAD=$(mktemp -d)
trap 'rm -rf -- "$DOWNLOAD"' EXIT
trap 'exit 130' INT TERM
ARCHIVE=$DOWNLOAD/aurora-diag.tar.gz
URL="https://codeload.github.com/aurora-silicon/aurora-diag/tar.gz/$REF"
if command -v curl >/dev/null 2>&1; then curl -fsSL "$URL" -o "$ARCHIVE"
else wget -qO "$ARCHIVE" "$URL"; fi
if ! printf '%s  %s\n' "$SHA256" "$ARCHIVE" | sha256sum --check --status; then
    echo 'dj-check: downloaded archive failed SHA-256 verification' >&2
    printf 'Get the current command from %s\n' "$HELP" >&2
    exit 1
fi

SUDO=; [ "$(id -u)" = 0 ] || SUDO=sudo
# Verify the root-owned copy before extracting it.
$SUDO sh -eu -c '
ARCHIVE=$1 SHA256=$2 PY=$3
shift 3
T=$(mktemp -d /tmp/aurora-diag.XXXXXX)
trap "rm -rf -- \"\$T\"" EXIT
trap "exit 130" INT TERM
cat < "$ARCHIVE" > "$T/aurora-diag.tar.gz"
if ! printf "%s  %s\n" "$SHA256" "$T/aurora-diag.tar.gz" | sha256sum --check --status; then
    echo "dj-check: root-owned archive failed SHA-256 verification" >&2
    exit 1
fi
tar -xzf "$T/aurora-diag.tar.gz" --no-same-owner -C "$T" --strip-components=1
"$PY" -I "$T/bin/aurora-diag" dj-check "$@"
' dj-check "$ARCHIVE" "$SHA256" "$PY" "$@"
