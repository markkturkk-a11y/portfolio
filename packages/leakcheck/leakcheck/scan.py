"""Heuristic scanner for look-ahead and overfitting patterns in trading code.

Each rule is a regular expression matched against single lines. A hit means "a human should look at
this line against docs/CHECKLIST.md"; it is not a verdict. Misses are possible: the rules see text, not
data flow. Comment lines (starting with '#') are skipped.

Command line:  python -m leakcheck <path> [<path> ...]
               exit code 0 = no hits, 1 = hits, 2 = a path does not exist
Library:       from leakcheck import scan_file

Jupyter notebooks (.ipynb) are parsed as JSON and only code cells are scanned; a notebook hit is
reported as path:cell N:line, both counted from 1. A notebook that is not valid JSON is scanned as text.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, List, Optional, Sequence, Tuple, Union

# (rule id, pattern). The rule id is the checklist section number plus a short label.
RULES = [
    ("1 forming bar", re.compile(r"copy_rates_from_pos\([^)]*?,[^)]*?,\s*0\s*,")),
    ("1 forming bar", re.compile(r"copy_rates_from\(|copy_rates_range\(")),
    ("2 pause in iterations", re.compile(r"(pause|cooldown|wait|skip|block|\bcd\b)[\w\"'\]]*\s*-=\s*1\b", re.I)),
    ("3 MT5 time as UTC", re.compile(r"unit\s*=\s*['\"]s['\"][^)]*utc\s*=\s*True")),
    ("3 wall clock vs bar time", re.compile(r"datetime\.(utcnow|now)\(|pd\.Timestamp\.(utcnow|now)\(")),
    ("4 HTF alignment", re.compile(r"\.resample\(|merge_asof\(|method\s*=\s*['\"]ffill|\.ffill\(")),
    ("4 future shift", re.compile(r"\.shift\(\s*-\s*\d|center\s*=\s*True|\.bfill\(|method\s*=\s*['\"]bfill")),
    ("5 selection on test", re.compile(r"(test|holdout|oos|hold_out)\w*.*\b(idxmax|argmax|max\(|best|threshold|thr)\b", re.I)),
    ("6 SL/TP inside bar", re.compile(r"\b(high|low|hi|lo)\b[^#\n]*[<>]=?[^#\n]*\b(tp|sl|take|stop|target)\w*", re.I)),
    ("7 filled-only sample", re.compile(r"\b(filled|executed|is_fill|fill_ok)\b\s*(==\s*True|\]|\))", re.I)),
]

EXT = {".py", ".mq5", ".mqh", ".ipynb"}
EXCLUDED_DIRS = (".venv", "venv", "site-packages", ".git")
MAX_TEXT = 140


@dataclass(frozen=True)
class Hit:
    """One matched line: where it is, which rule matched, and the (stripped, truncated) line text.

    For a notebook, `cell` is the code cell number (from 1) and `line` is the line inside that cell.
    """

    path: Path
    line: int
    rule: str
    text: str
    cell: Optional[int] = None

    @property
    def location(self) -> str:
        """`path:line`, or `path:cell N:line` for a notebook cell."""
        if self.cell is None:
            return f"{self.path}:{self.line}"
        return f"{self.path}:cell {self.cell}:{self.line}"


PathLike = Union[str, Path]


def iter_files(paths: Iterable[PathLike]) -> Iterator[Path]:
    """Yield the files to scan: given files as-is, directories searched recursively for EXT files."""
    for p in map(Path, paths):
        if p.is_file():
            yield p
        else:
            for f in p.rglob("*"):
                if f.suffix in EXT and not any(s in f.parts for s in EXCLUDED_DIRS):
                    yield f


def _notebook_cells(text: str) -> Optional[List[Tuple[int, List[str]]]]:
    """(cell number from 1, lines) for every code cell, or None if the text is not a notebook."""
    try:
        nb = json.loads(text)
    except ValueError:
        return None
    if not isinstance(nb, dict) or not isinstance(nb.get("cells"), list):
        return None
    cells = []
    for n, cell in enumerate(nb["cells"], 1):
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        src = cell.get("source", "")
        if isinstance(src, list):
            src = "".join(str(x) for x in src)
        cells.append((n, str(src).splitlines()))
    return cells


def _scan_lines(p: Path, lines: Sequence[str], cell: Optional[int] = None) -> List[Hit]:
    hits: List[Hit] = []
    for i, line in enumerate(lines, 1):
        if line.lstrip().startswith("#"):
            continue
        for name, rx in RULES:
            if rx.search(line):
                hits.append(Hit(p, i, name, line.strip()[:MAX_TEXT], cell))
    return hits


def scan_file(path: PathLike) -> List[Hit]:
    """Return every rule hit in one file, in line order. Unreadable files give an empty list.

    A .ipynb file is read as JSON and each code cell is scanned on its own (markdown cells and
    outputs are ignored); if it is not valid notebook JSON it is scanned as plain text.
    """
    p = Path(path)
    try:
        text = p.read_text(encoding="utf8", errors="replace")
    except OSError:
        return []
    if p.suffix == ".ipynb":
        cells = _notebook_cells(text)
        if cells is not None:
            hits: List[Hit] = []
            for n, lines in cells:
                hits.extend(_scan_lines(p, lines, n))
            return hits
    return _scan_lines(p, text.splitlines())


def scan_paths(paths: Sequence[PathLike]) -> List[Hit]:
    """Scan files and directories (recursively) and return all hits."""
    hits: List[Hit] = []
    for f in iter_files(paths):
        hits.extend(scan_file(f))
    return hits


def build_parser() -> argparse.ArgumentParser:
    from . import __version__

    ap = argparse.ArgumentParser(
        prog="leakcheck",
        description="Flag lines in trading code that match known look-ahead and overfitting patterns. "
                    "A hit is a line for a human to review against docs/CHECKLIST.md, not a verdict.",
        epilog="Exit code: 0 = no hits, 1 = at least one hit, 2 = a path does not exist.",
    )
    ap.add_argument("paths", nargs="*", default=["."], metavar="PATH",
                    help="files or directories (searched recursively for .py, .mq5, .mqh, .ipynb); "
                         "default: the current directory")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point. Prints one line per hit and returns 1 if there was any hit, 0 if none,
    and 2 (with a message on stderr) if a given path does not exist."""
    args = build_parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    missing = [p for p in args.paths if not Path(p).exists()]
    if missing:
        for p in missing:
            print(f"leakcheck: error: path does not exist: {p}", file=sys.stderr)
        return 2
    hits = scan_paths(args.paths)
    for h in hits:
        print(f"{h.location}: [{h.rule}] {h.text}")
    print(f"-- {len(hits)} hits (heuristic; review each against docs/CHECKLIST.md)")
    return 1 if hits else 0
