"""Tests for tools/secret_scan.py: user-home-path rule, allowlist handling, output.

Test strings that look like personal paths are built with join() so that this file
does not contain such a path literally and does not trigger the scanner on itself.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import secret_scan as ss  # noqa: E402

NAME = "zqxname"  # distinctive fake user name, must never appear in scanner output


def win(*parts: str) -> str:
    return "\\".join(parts)


def win_json(*parts: str) -> str:
    return "\\\\".join(parts)


def posix(*parts: str) -> str:
    return "/".join(parts)


POSITIVE = [
    win("C:", "Users", NAME),
    win("C:", "Users", NAME, "AppData"),
    win_json("C:", "Users", NAME),  # doubled backslashes as in JSON
    posix("C:", "Users", NAME),  # forward slashes on Windows
    posix("c:", "Users", NAME, "x"),
    posix("", "home", NAME),
    posix("", "home", NAME, "scripts"),
    posix("", "Users", NAME),
]

NEGATIVE = [
    posix("C:", "Users", "..."),  # placeholder
    win("C:", "Users", "..."),
    win("C:", "Users", "<user>"),
    win_json("C:", "Users", "<user>"),
    posix("", "home", "<user>"),
    "~/research/portfolio",
    "$HOME/scripts",
    "%USERPROFILE%\\scripts",
    win("C:", "Users", "%USERNAME%"),
    win("C:", "Users", "Public"),
    win("C:", "Users", "Default"),
    win("C:", "Users", "Default User"),
    win("C:", "Users", "All Users"),
    posix("", "home", "$USER"),
    "https://example.com" + posix("", "Users", NAME),  # URL path, not a local user directory
    "no path here at all",
]


def rules_for(tmp_path: Path, text: str) -> list[tuple[int, str]]:
    f = tmp_path / "sample.txt"
    f.write_text(text, encoding="utf-8")
    return ss.scan_file(f, "sample.txt")


@pytest.mark.parametrize("line", POSITIVE)
def test_user_home_path_positive(tmp_path: Path, line: str) -> None:
    assert rules_for(tmp_path, f"x = {line}\n") == [(1, "user-home-path")]


@pytest.mark.parametrize("line", NEGATIVE)
def test_user_home_path_negative(tmp_path: Path, line: str) -> None:
    assert "user-home-path" not in [r for _, r in rules_for(tmp_path, f"x = {line}\n")]


def make_repo(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


def test_load_allowlist_parses_entries_and_comments(tmp_path: Path) -> None:
    allow = tmp_path / "allow.txt"
    allow.write_text(
        "# comment line\n"
        "\n"
        "a/b.log\tuser-home-path\tkept verbatim (evidence)\n"
        "c/d.json\temail-address\treason with\tan extra tab\n",
        encoding="utf-8",
    )
    entries = ss.load_allowlist(allow)
    assert entries == {("a/b.log", "user-home-path"): 3, ("c/d.json", "email-address"): 4}


@pytest.mark.parametrize("bad", [
    "a/b.log\tuser-home-path\n",  # no reason
    "a/b.log user-home-path reason\n",  # spaces instead of tabs
    "\tuser-home-path\treason\n",  # no path
])
def test_load_allowlist_rejects_malformed(tmp_path: Path, bad: str) -> None:
    allow = tmp_path / "allow.txt"
    allow.write_text(bad, encoding="utf-8")
    with pytest.raises(ValueError):
        ss.load_allowlist(allow)


def test_allowlist_matches_exact_path_and_rule(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = make_repo(tmp_path / "repo", {"out/run.log": f"path {win('C:', 'Users', NAME)}\n"})
    allow_line = "out/run.log\tuser-home-path\ttest reason\n"
    (repo / "tools").mkdir()
    (repo / "tools" / "secret_scan_allow.txt").write_text(allow_line, encoding="utf-8")
    assert ss.main(["--root", str(repo)]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "allowed: 1 (tools/secret_scan_allow.txt)" in captured.err


@pytest.mark.parametrize("allow_line", [
    "out/other.log\tuser-home-path\twrong path\n",  # same rule, other file
    "out/run.log\temail-address\twrong rule\n",  # same file, other rule
    "out/run.log/\tuser-home-path\twrong path\n",  # prefix-like path does not match
])
def test_allowlist_does_not_match_other_path_or_rule(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                    allow_line: str) -> None:
    repo = make_repo(tmp_path / "repo", {"out/run.log": f"path {win('C:', 'Users', NAME)}\n"})
    (repo / "tools").mkdir()
    (repo / "tools" / "secret_scan_allow.txt").write_text(allow_line, encoding="utf-8")
    assert ss.main(["--root", str(repo)]) == 1
    out = capsys.readouterr().out
    assert out.splitlines() == ["out/run.log:1:user-home-path"]


def test_stale_allowlist_entry_is_reported_not_failed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = make_repo(tmp_path / "repo", {"clean.txt": "nothing here\n"})
    (repo / "tools").mkdir()
    (repo / "tools" / "secret_scan_allow.txt").write_text(
        "gone.log\tuser-home-path\tfile no longer exists\n", encoding="utf-8")
    assert ss.main(["--root", str(repo)]) == 0
    err = capsys.readouterr().err
    assert "stale allowlist entry: tools/secret_scan_allow.txt:1 (gone.log, user-home-path)" in err
    assert "allowed: 0 (tools/secret_scan_allow.txt)" in err


def test_malformed_allowlist_is_usage_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = make_repo(tmp_path / "repo", {"clean.txt": "nothing here\n"})
    (repo / "tools").mkdir()
    (repo / "tools" / "secret_scan_allow.txt").write_text("broken line\n", encoding="utf-8")
    assert ss.main(["--root", str(repo)]) == 2
    assert "malformed allowlist line 1" in capsys.readouterr().err


def test_matched_text_is_never_printed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    secret_text = f"path {win('C:', 'Users', NAME)} and {posix('', 'home', NAME)}\n"
    repo = make_repo(tmp_path / "repo", {"dir/sample-file.txt": secret_text})
    assert ss.main(["--root", str(repo)]) == 1
    captured = capsys.readouterr()
    assert NAME not in captured.out
    assert NAME not in captured.err
    assert captured.out.splitlines() == ["dir/sample-file.txt:1:user-home-path"]
