"""Recompute the key published numbers from committed result files and check them (F3).

Pre-registered in bench/post/PREREG_followups_2026-11-30.md (section F3). Standard library only; reads only:
  bench/results/run1/run_dr_struct/h3.csv, bench/results/run2/run_dr_struct/h3.csv,
  bench/results/run1/posthoc/p1_h3_ratio_ci.csv,
  bench/results/run1/post/error_prices/error_prices.csv, bench/results/run2/run_bugs/bugs.csv.

A check passes when the recomputed value rounds to the published number at the published precision (that is,
|value - published| <= half a unit of the last published digit). Counts must match exactly. Ratios from h3.csv are
recomputed from the counts and also compared with the file's own `ratio` column.

    python bench/verify_key_numbers.py          # one line per check; exit 1 on any mismatch, 2 on a missing file/row
"""
import csv
import math
import sys
from pathlib import Path
from statistics import NormalDist

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "bench" / "results"
FILES = {
    "h3_run1": RES / "run1" / "run_dr_struct" / "h3.csv",
    "h3_run2": RES / "run2" / "run_dr_struct" / "h3.csv",
    "p1": RES / "run1" / "posthoc" / "p1_h3_ratio_ci.csv",
    "err": RES / "run1" / "post" / "error_prices" / "error_prices.csv",
    "bugs2": RES / "run2" / "run_bugs" / "bugs.csv",
}

results = []          # (ok, line)


def rel(path):
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


class Missing(Exception):
    pass


def rows(key):
    path = FILES[key]
    if not path.exists():
        raise Missing(f"missing file {rel(path)}")
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def one(key, **match):
    hits = [r for r in rows(key) if all(r.get(k) == v for k, v in match.items())]
    if len(hits) != 1:
        raise Missing(f"{key}: expected 1 row for {match}, found {len(hits)}")
    return hits[0]


def decimals(published):
    s = published.lstrip("+-")
    return len(s.split(".")[1]) if "." in s else 0


def check_num(label, value, published, source):
    """value rounds to the string `published` at its precision."""
    p = float(published.replace("−", "-"))
    tol = 0.5 * 10 ** (-decimals(published)) + 1e-12
    ok = value is not None and math.isfinite(value) and abs(value - p) <= tol
    shown = "nan" if value is None else f"{value:.6g}"
    results.append((ok, f"{'OK  ' if ok else 'FAIL'} {label}: recomputed {shown} vs published {published}  [{source}]"))
    return ok


def check_eq(label, got, want, source):
    ok = got == want
    results.append((ok, f"{'OK  ' if ok else 'FAIL'} {label}: {got} vs published {want}  [{source}]"))
    return ok


def counts(r):
    return tuple(int(float(r[c])) for c in ("k_with", "n_with", "k_without", "n_without"))


def ratio(k1, n1, k0, n0):
    return (k1 / n1) / (k0 / n0)


def katz(k1, n1, k0, n0, level=0.95):
    z = NormalDist().inv_cdf(0.5 + level / 2)
    se = math.sqrt(1 / k1 - 1 / n1 + 1 / k0 - 1 / n0)
    r = ratio(k1, n1, k0, n0)
    return r, r * math.exp(-z * se), r * math.exp(z * se)


def h3_flip(key, asset, flag, published_ratio, published_counts=None):
    src = f"{rel(FILES[key])} H3 {asset} flip {flag}"
    r = one(key, table="H3", asset=asset, kind="flip", definition=flag, group="ALL")
    c = counts(r)
    if published_counts is not None:
        check_eq(f"H3 {asset} flag ({flag}) counts k_with/n_with, k_without/n_without", c, published_counts, src)
    rr = ratio(*c)
    check_num(f"H3 {asset} flag ({flag}) ratio from counts", rr, published_ratio, src)
    ok = abs(rr - float(r["ratio"])) < 1e-9
    results.append((ok, f"{'OK  ' if ok else 'FAIL'} H3 {asset} flag ({flag}) counts agree with the file's ratio column "
                        f"{float(r['ratio']):.6g}  [{src}]"))
    return c


def main():
    # --- H3 run 1 (N14) -------------------------------------------------------------------------------------------
    h3_flip("h3_run1", "SPY", "a", "5.18", (30, 139, 5, 120))
    h3_flip("h3_run1", "QQQ", "a", "5.11")
    h3_flip("h3_run1", "GSPC62", "a", "20.9")
    h3_flip("h3_run1", "SPY", "b", "1.49", (14, 80, 21, 179))
    h3_flip("h3_run1", "QQQ", "b", "1.85", (21, 79, 25, 174))
    h3_flip("h3_run1", "GSPC62", "b", "1.63", (7, 37, 13, 112))
    gspc_a = one("h3_run1", table="H3", asset="GSPC62", kind="flip", definition="a", group="ALL")
    check_eq("H3 GSPC62 flag (a): true flips without displacement (\"rests on one event\")",
             int(float(gspc_a["k_without"])), 1, f"{rel(FILES['h3_run1'])}")
    # P1 bootstrap CIs (i.i.d. over events, 2,000 reps) as published
    p1src = rel(FILES["p1"])
    for asset, lo, hi in (("SPY", "0.75", "2.78"), ("QQQ", "1.13", "3.17"), ("GSPC62", "0.65", "3.76")):
        r = one("p1", asset=asset, kind="flip", definition="b")
        check_num(f"P1 {asset} causal ratio CI low", float(r["ratio_ci_lo"]), lo, p1src)
        check_num(f"P1 {asset} causal ratio CI high", float(r["ratio_ci_hi"]), hi, p1src)
        h3 = one("h3_run1", table="H3", asset=asset, kind="flip", definition="b", group="ALL")
        check_eq(f"P1 {asset} causal counts equal h3.csv", counts(r), counts(h3), p1src)
    check_num("P1 QQQ causal one-sided two-proportion p", float(one("p1", asset="QQQ", kind="flip", definition="b")
                                                               ["p_one_sided"]), "0.010", p1src)

    # --- H3 run 2 (N15, DEVIATIONS S2) ----------------------------------------------------------------------------
    pooled = [0, 0, 0, 0]
    katz_pub = {"N225": ("0.92", "2.36"), "GDAXI": ("0.63", "1.82"), "FTSE": ("0.89", "2.25")}
    for asset, rb, ra in (("N225", "1.48", "6.7"), ("GDAXI", "1.07", "6.4"), ("FTSE", "1.41", "29.9")):
        c = h3_flip("h3_run2", asset, "b", rb)
        h3_flip("h3_run2", asset, "a", ra)
        _, lo, hi = katz(*c)
        src = f"{rel(FILES['h3_run2'])} counts, Katz log CI (DEVIATIONS S2)"
        check_num(f"R2 {asset} causal Katz CI low", lo, katz_pub[asset][0], src)
        check_num(f"R2 {asset} causal Katz CI high", hi, katz_pub[asset][1], src)
        pooled = [p + x for p, x in zip(pooled, c)]
    src = f"{rel(FILES['h3_run2'])} summed flag (b) counts"
    check_eq("R2 pooled causal counts k_with/n_with, k_without/n_without", tuple(pooled), (77, 343, 86, 512), src)
    r, lo, hi = katz(*pooled)
    check_num("R2 pooled causal ratio", r, "1.34", src)
    check_num("R2 pooled causal Katz CI low", lo, "1.01", src)
    check_num("R2 pooled causal Katz CI high", hi, "1.76", src)

    # --- Error prices, run 1 (N10, N11) ---------------------------------------------------------------------------
    esrc = rel(FILES["err"])
    ic = "rank IC h=5"
    sh = "Sharpe (annual, after costs)"
    for bug, asset, clean, buggy in (
            ("I2", "SPY", "0.016", "0.356"), ("I2", "QQQ", "-0.014", "0.301"), ("I2", "GSPC62", "0.105", "0.395"),
            ("I3", "SPY", "0.014", "0.463"), ("I3", "QQQ", "-0.009", "0.447"), ("I3", "GSPC62", "0.106", "0.495")):
        r = one("err", bug=bug, asset=asset, metric=ic)
        check_num(f"{bug} {asset} {ic} clean", float(r["clean"]), clean, esrc)
        check_num(f"{bug} {asset} {ic} buggy", float(r["buggy"]), buggy, esrc)
    for bug, clean, buggy, clean2, buggy2 in (("I2", "0.145", "5.644", "0.15", "5.64"),
                                              ("I3", "0.147", "4.059", "0.15", "4.06")):
        r = one("err", bug=bug, asset="SPY", metric=sh)
        check_num(f"{bug} SPY Sharpe clean", float(r["clean"]), clean, esrc)
        check_num(f"{bug} SPY Sharpe buggy", float(r["buggy"]), buggy, esrc)
        check_num(f"{bug} SPY Sharpe clean (site, 2 dp)", float(r["clean"]), clean2, esrc + " N10/N11")
        check_num(f"{bug} SPY Sharpe buggy (site, 2 dp)", float(r["buggy"]), buggy2, esrc + " N10/N11")

    # --- Error prices, run 2: buggy I2/I3 IC (ic_mean) within the published 0.37-0.48 (RUN2.md) ----------------------
    bsrc = rel(FILES["bugs2"])
    vals = []
    for asset in ("N225", "GDAXI", "FTSE"):
        for bug in ("I2", "I3"):
            v = float(one("bugs2", bug=bug, asset=asset, version="buggy")["ic_mean"])
            vals.append(v)
            ok = 0.365 <= v < 0.485
            results.append((ok, f"{'OK  ' if ok else 'FAIL'} R2 {bug} {asset} buggy ic_mean {v:.4f} within 0.37-0.48 "
                                f"at 2 dp  [{bsrc}]"))
    check_num("R2 I2/I3 buggy ic_mean minimum (range low end)", min(vals), "0.37", bsrc)
    check_num("R2 I2/I3 buggy ic_mean maximum (range high end)", max(vals), "0.48", bsrc)


if __name__ == "__main__":
    try:
        main()
    except Missing as e:
        for _, line in results:
            print(line)
        print(f"ERROR {e}")
        sys.exit(2)
    for _, line in results:
        print(line)
    bad = sum(1 for ok, _ in results if not ok)
    print(f"\n{len(results)} checks, {len(results) - bad} OK, {bad} mismatch(es)")
    sys.exit(1 if bad else 0)
