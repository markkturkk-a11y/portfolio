"""Download the two pre-registered datasets and record where they came from.

    python generalize/fetch_data.py [<data dir>]     (default: generalize/data)

Writes <data dir>/bike/{day.csv,hour.csv}, <data dir>/retail/online_retail_II.xlsx
and <data dir>/SNAPSHOT.json (URL, UTC download time, size and SHA-256 of every
zip and every extracted file). Both datasets are CC BY 4.0; the prereg
(PREREG_2026-11-30.md section 3) keeps raw data out of the repository anyway,
so only this script and SNAPSHOT.json are committed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import urllib.request
import zipfile
from pathlib import Path

SOURCES = {
    "bike": {
        "url": "https://archive.ics.uci.edu/static/public/275/bike+sharing+dataset.zip",
        "licence": "CC BY 4.0",
        "citation": "Fanaee-T, H. and Gama, J. (2013). Bike Sharing. UCI Machine Learning Repository.",
        "expected_zip_sha256": "b70182d0d0508e9abbb79306ce5c0cec34869000f8220175ac83d11dbe845401",
        "keep": ["day.csv", "hour.csv"],
    },
    "retail": {
        "url": "https://archive.ics.uci.edu/static/public/502/online+retail+ii.zip",
        "licence": "CC BY 4.0",
        "citation": "Chen, D. (2019). Online Retail II. UCI Machine Learning Repository.",
        "expected_zip_sha256": None,
        "keep": None,
    },
}


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    snap = {}
    for name, s in SOURCES.items():
        d = root / name
        d.mkdir(exist_ok=True)
        z = d / Path(s["url"]).name.replace("+", "_")
        req = urllib.request.Request(s["url"], headers={"User-Agent": "python-urllib"})
        with urllib.request.urlopen(req, timeout=300) as r, open(z, "wb") as f:
            f.write(r.read())
        rec = {"url": s["url"], "licence": s["licence"], "citation": s["citation"],
               "downloaded_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
               "zip": z.name, "zip_bytes": z.stat().st_size, "zip_sha256": sha256(z),
               "expected_zip_sha256": s["expected_zip_sha256"], "files": {}}
        if s["expected_zip_sha256"]:
            rec["matches_expected"] = rec["zip_sha256"] == s["expected_zip_sha256"]
        with zipfile.ZipFile(z) as zf:
            for m in zf.infolist():
                base = Path(m.filename).name
                if m.is_dir() or not base or (s["keep"] and base not in s["keep"]):
                    continue
                out = d / base
                out.write_bytes(zf.read(m))
                rec["files"][base] = {"bytes": out.stat().st_size, "sha256": sha256(out)}
        snap[name] = rec
    (root / "SNAPSHOT.json").write_text(json.dumps(snap, indent=2))
    print(json.dumps(snap, indent=2))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Download the two pre-registered public datasets (UCI, CC BY 4.0) "
                                             "and write SNAPSHOT.json with their hashes.")
    ap.add_argument("data_dir", nargs="?", type=Path, default=Path(__file__).resolve().parent / "data",
                    help="where to write bike/, retail/ and SNAPSHOT.json (default: generalize/data)")
    main(ap.parse_args().data_dir)
