#!/usr/bin/env python3
"""Mirror MOEX's FORTS history archive (ftp.moex.com/pub/info/stats/history/F/) to the data lake.

What is there (listed 2026-09-26, ~16.7 GB, ~13.5k files, one folder per year):
  FT*.zip  every futures + options trade of the day      2003-01-04 .. 2017-04-13  (12.7 GB)
  TE*.zip  (per-day FORTS files)                          2008 .. 2017              (1.9 GB)
  FE*.zip, f*.zip  daily per-contract summaries           2003 .. 2021              (2.2 GB)
  fm*.zip                                                 2011 .. 2012
MOEX serves this archive over HTTPS; the mirror keeps a local copy.

Resumable: a file already present with the listed size is skipped; downloads go to *.part then are renamed; each
file is checked for its size and a zip/7z/xls signature. <= 2 requests/s.

    python mirror_moex_ftp.py [--root D:\\moex_data] [--years 2003 2004 ...] [--dry-run]
"""
from __future__ import annotations

import argparse
import html
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iss import _CTX  # certifi + Russian Trusted Root/Sub CA  # noqa: E402

BASE = "https://ftp.moex.com/pub/info/stats/history/F/"
ROW = re.compile(r'\s*(\d+/\d+/\d+\s+\d+:\d+\s+[AP]M)\s+(&lt;dir&gt;|\d+)\s+<A HREF="([^"]+)">([^<]+)</A>', re.I)
MAGIC = (b"PK", b"7z\xbc\xaf", b"\xd0\xcf\x11\xe0")      # zip, 7z, ole (xls)


def get(url: str, timeout: float = 300) -> tuple[int, bytes]:
    rq = urllib.request.Request(url, headers={"User-Agent": "moex-data-mirror"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(rq, timeout=timeout, context=_CTX) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404, 550):
                return e.code, e.read()
        except Exception:
            pass
        time.sleep(3 * (attempt + 1))
    return 0, b""


def listing(url: str) -> list[tuple[str, int, bool]]:
    st, body = get(url)
    t = body.decode("utf-8", "replace")
    if st != 200 or "<title>ftp.moex.com" not in t:
        raise RuntimeError(f"no listing at {url} (HTTP {st})")
    out = []
    for m in ROW.finditer(t.replace("<br>", "\n")):
        is_dir = m.group(2).startswith("&lt")
        out.append((html.unescape(m.group(4)), 0 if is_dir else int(m.group(2)), is_dir))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.environ.get("MOEX_DATA_ROOT", r"D:\moex_data"))
    ap.add_argument("--years", nargs="*", type=int)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    out_root = Path(a.root) / "raw" / "moex_ftp" / "stats_history_F"
    years = a.years or [int(n) for n, _, d in listing(BASE) if d and n.isdigit()]
    n_new = n_skip = n_fail = 0
    bytes_new = 0
    t0 = time.time()
    for y in sorted(years):
        files = [(n, s) for n, s, d in listing(f"{BASE}{y}/") if not d]
        for name, size in sorted(files):
            dst = out_root / str(y) / name
            if dst.exists() and dst.stat().st_size == size:
                n_skip += 1
                continue
            if a.dry_run:
                print("would get", y, name, size)
                continue
            st, body = get(f"{BASE}{y}/{name}")
            if st != 200 or len(body) != size or not body.startswith(MAGIC):
                n_fail += 1
                print(f"FAILED {y}/{name}: HTTP {st}, {len(body)} of {size} bytes", flush=True)
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                tmp = dst.with_suffix(dst.suffix + ".part")
                tmp.write_bytes(body)
                tmp.replace(dst)
                n_new += 1
                bytes_new += size
                if n_new % 100 == 0:
                    rate = bytes_new / max(time.time() - t0, 1) / 1e6
                    print(f"{n_new} files, {bytes_new / 1e9:.2f} GB, {rate:.1f} MB/s (at {y}/{name})", flush=True)
            time.sleep(0.5)
        print(f"year {y}: {len(files)} files listed", flush=True)
    print(f"done: new {n_new} ({bytes_new / 1e9:.2f} GB), skipped {n_skip}, failed {n_fail}", flush=True)
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
