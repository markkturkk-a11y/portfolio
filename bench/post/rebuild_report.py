"""Rebuild the run1 report from the committed outputs and compare it with the committed files.

Post-run tool. It does not run any benchmark runner and does not read the data. It is for checking that the committed
bench/results/run1/REPORT.md and bench/results/run1/figdata/*.csv are what bench/report.py produces from the committed
run outputs.

What it does:
  1. Writes the committed (HEAD) versions of the files of bench/results/run1 (git ls-files, contents from
     git show HEAD:<path>) into a temporary directory, laid out as a repository root (bench/results/run1/..., plus
     bench/SNAPSHOT.json, bench/PROTOCOL.md, bench/DEVIATIONS.md). Uncommitted edits in the working tree are not used.
  2. Runs bench/report.build("run1") against that copy. bench/report.py is not modified; this script only sets
     report.ROOT to the temporary directory and report.git_info to a function that asks the real repository for HEAD
     and the bench/ status (the temporary directory is not a git repository).
  3. Compares the rebuilt REPORT.md and figdata/*.csv with the committed ones. Text: line endings are normalised.
     CSV: cell by cell, numbers with a 1e-12 tolerance. Only these lines are not compared: the "- Generated:"
     timestamp line, the two code-state lines "- Git commit (HEAD):" and "- Working tree under bench/:" (they
     describe the repository when the report was generated, so they change with every later commit; both versions
     are printed), and any occurrence of an absolute root path (replaced by a placeholder before comparison).
  4. Checks that the set of figures/*.png names is the same. PNG bytes are not compared (matplotlib output can differ).
  5. Prints a table "file | identical / differs (first differing line)".

Exit status: 0 if REPORT.md, all figdata/*.csv and the set of figure names match, 1 otherwise.
It never writes into bench/results/run1; everything is written to a temporary directory that is removed at the end.

Run (post-run, from the repository root):
  .venv/Scripts/python.exe bench/post/rebuild_report.py
  or: .venv/Scripts/python.exe -m bench.post.rebuild_report

The repository copies of feature_lab, deal_lab and leakcheck are put first on sys.path, so the editable installs in
the venv that point to other folders are not used. The script prints the module paths it imports.
"""
from __future__ import annotations

import csv
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RUN = "run1"
RUN_REL = f"bench/results/{RUN}"
EXTRA_FILES = ["bench/SNAPSHOT.json", "bench/PROTOCOL.md", "bench/DEVIATIONS.md"]
PKG_DIRS = [REPO / "packages" / "feature_lab", REPO / "packages" / "deal_lab" / "src", REPO / "packages" / "leakcheck"]
TIMESTAMP_LINE = re.compile(r"^- Generated: \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
CODE_STATE_LINE = re.compile(r"^- (Git commit \(HEAD\)|Working tree under bench/): ")
TOL = 1e-12

sys.path[:0] = [str(REPO)] + [str(p) for p in PKG_DIRS]

from bench import report  # noqa: E402


def git_show_head(rel: str) -> bytes:
    return subprocess.run(["git", "-C", str(REPO), "show", f"HEAD:{rel}"], capture_output=True, check=True).stdout


def git_ls_files(pattern: str) -> list[str]:
    out = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z", "--", pattern], capture_output=True, check=True)
    return [p for p in out.stdout.decode("utf-8").split("\0") if p]


def real_git_info():
    """Same contract as report.git_info, but asks the real repository (REPO), not the temporary copy."""
    head = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()
    st = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", "bench"], capture_output=True,
                        text=True, check=True).stdout.splitlines()
    return head, st


def read_lines(path: Path) -> list[str]:
    # newline=None turns CRLF into LF, so Windows-written files compare equal to LF files
    return path.read_text(encoding="utf-8").split("\n")


def code_state(lines: list[str]) -> list[str]:
    return [ln.rstrip("\r") for ln in lines if CODE_STATE_LINE.match(ln.rstrip("\r"))]


def clean_lines(lines: list[str], roots: list[str]) -> tuple[list[str], int, int]:
    """Drop timestamp and code-state lines, replace absolute root paths by <root>. Returns (lines, dropped, replaced)."""
    kept, dropped, replaced = [], 0, 0
    for ln in lines:
        if TIMESTAMP_LINE.match(ln.rstrip("\r")) or CODE_STATE_LINE.match(ln.rstrip("\r")):
            dropped += 1
            continue
        for r in roots:
            if r and r in ln:
                ln = ln.replace(r, "<root>")
                replaced += 1
        kept.append(ln)
    return kept, dropped, replaced


def compare_text(committed: Path, rebuilt: Path, roots_c: list[str], roots_r: list[str]) -> tuple[bool, str]:
    a, da, ra = clean_lines(read_lines(committed), roots_c)
    b, db, rb = clean_lines(read_lines(rebuilt), roots_r)
    note = f"not compared: {da} timestamp/code-state line(s)" if da or db else ""
    if da != db:
        note += f"; such lines committed={da} rebuilt={db}"
    first, count = None, 0
    for i in range(max(len(a), len(b))):
        x = a[i] if i < len(a) else "<missing>"
        y = b[i] if i < len(b) else "<missing>"
        if x != y:
            count += 1
            if first is None:
                first = f"line {i + 1}: committed={x[:90]!r} rebuilt={y[:90]!r}"
    if first is not None:
        return False, f"{count} differing line(s); first {first}" + (f" [{note}]" if note else "")
    return True, note


def same_cell(x: str, y: str) -> bool:
    if x == y:
        return True
    try:
        fx, fy = float(x), float(y)
    except ValueError:
        return False
    if math.isnan(fx) and math.isnan(fy):
        return True
    return math.isclose(fx, fy, rel_tol=TOL, abs_tol=TOL)


def compare_csv(committed: Path, rebuilt: Path) -> tuple[bool, str]:
    with committed.open(newline="", encoding="utf-8") as f:
        a = list(csv.reader(f))
    with rebuilt.open(newline="", encoding="utf-8") as f:
        b = list(csv.reader(f))
    if len(a) != len(b):
        return False, f"row count committed={len(a)} rebuilt={len(b)}"
    for i, (ra, rb) in enumerate(zip(a, b)):
        if len(ra) != len(rb):
            return False, f"row {i + 1}: column count committed={len(ra)} rebuilt={len(rb)}"
        for j, (x, y) in enumerate(zip(ra, rb)):
            if not same_cell(x, y):
                return False, f"row {i + 1}, col {j + 1}: committed={x[:60]!r} rebuilt={y[:60]!r}"
    return True, ""


def main() -> int:
    report.git_info = real_git_info
    committed_run = REPO / RUN_REL
    tracked = git_ls_files(RUN_REL)
    if not tracked:
        print(f"no git-tracked files under {RUN_REL}")
        return 1

    with tempfile.TemporaryDirectory(prefix="rebuild_report_") as tmp:
        troot = Path(tmp)
        for rel in tracked + EXTRA_FILES:
            dst = troot / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(git_show_head(rel))
        committed_dir = troot / "_committed"
        for rel in tracked:
            dst = committed_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(git_show_head(rel))
        report.ROOT = troot
        print(f"module: {report.__file__}")
        print(f"wrote the HEAD versions of {len(tracked)} tracked files of {RUN_REL} to a temporary root (removed at exit)")
        out = report.build(RUN)
        import matplotlib.pyplot as plt
        plt.close("all")
        rebuilt_run = troot / RUN_REL
        assert Path(out).resolve() == (rebuilt_run / "REPORT.md").resolve(), out

        committed_run = committed_dir / RUN_REL
        state_c = code_state(read_lines(committed_run / "REPORT.md"))
        state_r = code_state(read_lines(rebuilt_run / "REPORT.md"))
        roots_c = [str(REPO)]
        roots_r = [str(troot)]
        rows = []
        ok_main = True

        ok, info = compare_text(committed_run / "REPORT.md", rebuilt_run / "REPORT.md", roots_c, roots_r)
        rows.append(("REPORT.md", ok, info))
        ok_main &= ok

        committed_fd = sorted(p.name for p in (committed_run / "figdata").glob("*.csv"))
        rebuilt_fd = sorted(p.name for p in (rebuilt_run / "figdata").glob("*.csv"))
        if committed_fd != rebuilt_fd:
            rows.append(("figdata/ (file set)", False, f"committed={committed_fd} rebuilt={rebuilt_fd}"))
            ok_main = False
        for name in committed_fd:
            if name not in rebuilt_fd:
                continue
            ok, info = compare_csv(committed_run / "figdata" / name, rebuilt_run / "figdata" / name)
            rows.append((f"figdata/{name}", ok, info))
            ok_main &= ok

        committed_png = sorted(p.name for p in (committed_run / "figures").glob("*.png"))
        rebuilt_png = sorted(p.name for p in (rebuilt_run / "figures").glob("*.png"))
        png_ok = committed_png == rebuilt_png
        rows.append(("figures/ (PNG names only)", png_ok,
                     f"{len(committed_png)} names" if png_ok else f"committed={committed_png} rebuilt={rebuilt_png}"))
        ok_main &= png_ok

    width = max(len(r[0]) for r in rows)
    print()
    print(f"{'file'.ljust(width)} | result")
    print(f"{'-' * width}-+-{'-' * 60}")
    for name, ok, info in rows:
        if name.startswith("figures/"):
            status = "same set of figure names" if ok else "DIFFERENT SET"
            if info and not ok:
                status += f" ({info})"
        elif ok:
            status = "identical" + (f" ({info})" if info else "")
        else:
            status = f"differs ({info})"
        print(f"{name.ljust(width)} | {status}")
    print()
    print("code state recorded in REPORT.md (not compared):")
    for c in state_c:
        print(f"  committed: {c}")
    for r in state_r:
        print(f"  rebuilt:   {r}")
    print()
    print("overall: " + ("MATCH" if ok_main else "DIFFERENCES FOUND"))
    return 0 if ok_main else 1


if __name__ == "__main__":
    raise SystemExit(main())
