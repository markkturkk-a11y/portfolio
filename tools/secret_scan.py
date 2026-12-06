"""Stdlib-only secret scanner for the repository.

Scans every git-tracked file plus untracked files that are not ignored
(`git ls-files -co --exclude-standard`). Prints `file:line:rule` for each hit.
The matched text is never printed. Exit code 0 = clean, 1 = hits, 2 = usage or git error.

Hits can be allowed per file and rule in `tools/secret_scan_allow.txt`
(`relative/path<TAB>rule<TAB>reason`, `#` starts a comment line). Allowed hits are counted,
not failures. Allowlist entries that match nothing are reported as stale, not as failures.

Usage: python tools/secret_scan.py [--root DIR]
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

MAX_BYTES = 5_000_000  # larger files are skipped (not text sources; reported as a note)
ALLOWLIST = "tools/secret_scan_allow.txt"

RULES: list[tuple[str, re.Pattern[str]]] = [
    ("telegram-bot-token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")),
    ("aws-access-key-id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private-key-block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    # api_key / secret / token / password assigned a literal string value (not an env lookup or placeholder)
    ("generic-secret-assignment", re.compile(
        r"""(?ix)\b(?:api[_-]?key|apikey|secret(?:[_-]?key)?|access[_-]?token|auth[_-]?token|token|password|passwd)\b"""
        r"""\s*[:=]\s*(?P<q>['"])(?P<v>[^'"\s]{8,})(?P=q)""")),
    # MT5 / broker account number (5-12 digits) on the same line as the word "account"
    ("account-number-near-account", re.compile(r"(?i)\baccount\b[^\n]{0,40}?(?<![\d.])\d{5,12}(?![\d.])")),
    ("email-address", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    # Concrete user directory: C:\Users\<name>, C:/Users/<name> (also doubled backslashes as in JSON),
    # /home/<name>, /Users/<name>. Placeholders are filtered in is_hit().
    ("user-home-path", re.compile(
        r"(?i)(?:\b[A-Za-z]:(?:\\{1,2}|/)Users(?:\\{1,2}|/)|(?<![\w.~/-])/(?:home|Users)/)"
        r"""(?P<name>all users|[^\\/\s"'<>|:*?`,;()\[\]{}]+)""")),
]

# Values that look like placeholders are not secrets.
PLACEHOLDER_VALUE = re.compile(r"(?i)^(<.*>|\$\{.*\}|x{4,}|\*+|changeme|your[_-].*|placeholder.*|example.*|dummy.*|none|null)$")
# Emails on reserved/placeholder domains are allowed.
PLACEHOLDER_EMAIL = re.compile(r"(?i)@(example\.(com|org|net)|example|invalid|localhost|test)$|^(you|user|name|email|owner|your[-_.]?\w*|noreply|no-reply)@")
# Generic profile folders are not personal directories.
GENERIC_USER_DIRS = {"public", "default", "default user", "all users"}


def git_files(root: Path) -> list[Path]:
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-co", "--exclude-standard", "-z"],
                             capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"secret_scan: git ls-files failed in {root}: {exc}") from exc
    return [root / p for p in out.decode("utf-8", "surrogateescape").split("\0") if p]


def is_hit(rule: str, match: re.Match[str]) -> bool:
    if rule == "generic-secret-assignment":
        return not PLACEHOLDER_VALUE.match(match.group("v"))
    if rule == "email-address":
        return not PLACEHOLDER_EMAIL.search(match.group(0))
    if rule == "user-home-path":
        name = match.group("name")
        if name.lower() in GENERIC_USER_DIRS:
            return False
        if name[0] in "<$%~{" or name.strip(".") == "":  # <user>, $USER, %USERNAME%, ~, ...
            return False
        return True
    return True


def scan_file(path: Path, rel: str) -> list[tuple[int, str]]:
    """Return (line number, rule) for each hit. Matched text is not kept."""
    data = path.read_bytes()
    if b"\0" in data[:8192]:  # binary file
        return []
    text = data.decode("utf-8", errors="replace")
    hits: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule, pattern in RULES:
            for m in pattern.finditer(line):
                if is_hit(rule, m):
                    hits.append((lineno, rule))
                    break  # one report per rule per line
    return hits


def load_allowlist(path: Path) -> dict[tuple[str, str], int]:
    """Map (relative path, rule) -> line number in the allowlist file.

    Raises ValueError on a malformed line (fail closed: a typo must not silently allow nothing).
    """
    entries: dict[tuple[str, str], int] = {}
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = raw.split("\t", 2)
        if len(fields) != 3 or not fields[0].strip() or not fields[1].strip() or not fields[2].strip():
            raise ValueError(f"malformed allowlist line {lineno} in {ALLOWLIST} "
                             "(expected: path<TAB>rule<TAB>reason)")
        key = (fields[0].strip(), fields[1].strip())
        entries.setdefault(key, lineno)
    return entries


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=".", help="repository root (default: current directory)")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()

    allow_path = root / ALLOWLIST
    try:
        allow = load_allowlist(allow_path) if allow_path.is_file() else None
    except ValueError as exc:
        print(f"secret_scan: {exc}", file=sys.stderr)
        return 2
    allow = allow or {}

    hits: list[str] = []
    used: set[tuple[str, str]] = set()
    allowed = scanned = skipped = 0
    for path in git_files(root):
        if not path.is_file():  # tracked but deleted in the working tree
            continue
        rel = path.relative_to(root).as_posix()
        if path.stat().st_size > MAX_BYTES:
            skipped += 1
            print(f"note: skipped large file {rel} ({path.stat().st_size} bytes)", file=sys.stderr)
            continue
        scanned += 1
        for lineno, rule in scan_file(path, rel):
            key = (rel, rule)
            if key in allow:
                used.add(key)
                allowed += 1
            else:
                hits.append(f"{rel}:{lineno}:{rule}")

    for h in hits:
        print(h)
    if allow_path.is_file():
        print(f"allowed: {allowed} ({ALLOWLIST})", file=sys.stderr)
        for key, lineno in sorted(allow.items(), key=lambda kv: kv[1]):
            if key not in used:
                print(f"stale allowlist entry: {ALLOWLIST}:{lineno} ({key[0]}, {key[1]})", file=sys.stderr)
    print(f"secret_scan: {scanned} files scanned, {skipped} skipped, {len(hits)} hit(s)", file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
