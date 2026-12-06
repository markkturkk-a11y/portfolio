"""Daily server health report to Telegram (+ miner detector).

Run by a systemd timer (alpha-health.timer, 06:00 UTC):
collector freshness, data size, load average (CPU anomaly =
likely miner/hang), disk.
"""
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from alerts import alert, notify  # noqa: E402

CHECKS = {"liq_live": 20, "iv_live": 20, "fx_sent": 40,
          "logs/pcp_basis.csv": 20}


def age_min(p: Path) -> float:
    try:
        if p.is_dir():
            files = list(p.glob("*"))
            if not files:
                return 1e9
            return (time.time() - max(f.stat().st_mtime for f in files)) / 60
        return (time.time() - p.stat().st_mtime) / 60
    except Exception:
        return 1e9


def main():
    lines = ["🖥 ALPHA_DESK server: daily report"]
    bad = []
    for rel, thresh in CHECKS.items():
        a = age_min(ROOT / rel)
        ok = a < thresh * 3
        lines.append(f"{'✅' if ok else '❌'} {rel}: "
                     f"{'%.0f min ago' % a if a < 1e8 else 'NO DATA'}")
        if not ok:
            bad.append(rel)
    total = sum(f.stat().st_size for d in ("liq_live", "iv_live", "fx_sent")
                for f in (ROOT / d).glob("*") if f.is_file()) / 1e6 \
        if (ROOT / "liq_live").exists() else 0
    lines.append(f"📦 data accumulated: {total:,.0f} MB")
    load1 = os.getloadavg()[0]
    cores = os.cpu_count() or 1
    lines.append(f"⚙️ load: {load1:.2f} / {cores} cores")
    du = shutil.disk_usage(str(ROOT))
    lines.append(f"💾 disk free: {du.free/1e9:.1f} GB")
    notify("\n".join(lines))
    if load1 > cores * 0.8:
        alert("WARN", "server", f"abnormal CPU load: load={load1:.2f} "
              f"with {cores} cores. Collectors use ~1%; check whether "
              f"a miner has appeared: top -o %CPU")
    if bad:
        alert("WARN", "server", f"collectors are silent: {', '.join(bad)}")
    if du.free < 2e9:
        alert("WARN", "server", "disk almost full (<2GB)")


if __name__ == "__main__":
    main()
