"""Baseline evaluation of leakcheck on injected-bug files and on clean code.

Run from packages/leakcheck (read-only on bench/):

    python tests/eval_injected.py > eval_output.md

Bug set:   bench/bugs/i1..i8 (one buggy function per file, bugs I1..I8 named in each docstring).
           Detected = at least one rule hit on a line inside the buggy function.
Clean set: bench/lib/*.py and bench/run_*.py. Every hit must be checked by hand; the verdicts are in EVAL.md.

This is a baseline on a small set. Do not tune rules on these files: new rules must be evaluated on a
separate held-out set of real audited code.

Not a pytest test (the file name does not start with test_).
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PKG))

from leakcheck import scan_file  # noqa: E402

BUG_DIR = REPO / "bench" / "bugs"
CLEAN_FILES = sorted((REPO / "bench" / "lib").glob("*.py")) + sorted((REPO / "bench").glob("run_*.py"))


def function_spans(path: Path) -> list[tuple[int, int]]:
    tree = ast.parse(path.read_text(encoding="utf8"))
    return [(n.lineno, n.end_lineno) for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def bug_rows() -> list[dict]:
    rows = []
    for path in sorted(BUG_DIR.glob("i[0-9]_*.py")):
        bug_id = "I" + path.name[1]
        spans = function_spans(path)
        hits = scan_file(path)
        inside = [h for h in hits if any(a <= h.line <= b for a, b in spans)]
        rows.append({
            "bug": bug_id,
            "file": f"bench/bugs/{path.name}",
            "detected": bool(inside),
            "rules": sorted({h.rule for h in inside}),
            "hits_in_function": len(inside),
            "hits_in_file": len(hits),
        })
    return rows


def clean_rows() -> tuple[list[dict], int, int]:
    rows, total_lines, total_hits = [], 0, 0
    for path in CLEAN_FILES:
        n_lines = len(path.read_text(encoding="utf8").splitlines())
        hits = scan_file(path)
        total_lines += n_lines
        total_hits += len(hits)
        rows.append({
            "file": path.relative_to(REPO).as_posix(),
            "lines": n_lines,
            "hits": len(hits),
            "detail": [f"{h.line} [{h.rule}]" for h in hits],
        })
    return rows, total_lines, total_hits


def main() -> None:
    bugs = bug_rows()
    detected = sum(r["detected"] for r in bugs)
    print("## Bug files (recall)\n")
    print("| bug | file | detected | rule(s) that fired inside the function | hits in function |")
    print("|---|---|---|---|---|")
    for r in bugs:
        print(f"| {r['bug']} | `{r['file']}` | {'yes' if r['detected'] else 'no'} | "
              f"{', '.join(r['rules']) or '-'} | {r['hits_in_function']} |")
    print(f"\nRecall = {detected} / {len(bugs)} = {detected / len(bugs):.2f}\n")

    rows, total_lines, total_hits = clean_rows()
    print("## Clean files (hits = candidates to check by hand)\n")
    print("| file | lines | hits | lines of hit |")
    print("|---|---|---|---|")
    for r in rows:
        print(f"| `{r['file']}` | {r['lines']} | {r['hits']} | {', '.join(r['detail']) or '-'} |")
    rate = 1000 * total_hits / total_lines
    print(f"\nTotal: {total_hits} hits in {total_lines} lines = {rate:.2f} hits per 1000 lines\n")


if __name__ == "__main__":
    main()
