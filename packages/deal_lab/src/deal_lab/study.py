"""High-level driver: point it at datasets, get verdicts with their caveats.

The order below is not a suggestion. Measuring before calibrating produces a
number nobody can interpret, and opening the hold-out after a failed research
phase destroys the only clean data you have.

    study = Study(datasets, workdir="runs")
    study.carve_holdout(months=12)     # first, before anything is measured
    study.correlation_structure()      # how many independent directions
    study.calibrate()                  # null + power, per cell (GATE)
    cells = study.phase0()             # the measurement
    study.controls()                   # what survives drift and selection
    study.verdict(cells)

Each step refuses to run out of order rather than quietly doing less:
calibrate() needs the carve, phase0() needs the calibration, and verdict()
measures the correlation structure itself if it was skipped.
"""
from __future__ import annotations

import json
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from . import features as builtin_features
from . import labeller as L
from . import phase0 as P
from .data import Dataset, DataWarning, Holdout

DEFAULT_CELLS = [(k, H) for k in (0.5, 1.0, 1.5, 2.0, 3.0)
                 for H in (4, 8, 16, 24)]


class CalibrationRequired(RuntimeError):
    """phase0() was asked for verdict-bearing numbers before calibrate()."""


def default_feature_fn(entry: pd.DataFrame) -> np.ndarray:
    """The seven mean-reversion features, as a fallback.

    Supply your own for anything serious: these were selected by a DIRECTIONAL
    screen on FX and carry no guarantee elsewhere.
    """
    return builtin_features.compute(entry).to_numpy(dtype=float)


@dataclass
class Study:
    datasets: list[Dataset]
    workdir: Path = Path("runs")
    cells: list = field(default_factory=lambda: list(DEFAULT_CELLS))
    feature_fn: Callable[[pd.DataFrame], np.ndarray] = default_feature_fn
    target: str = "direction"
    train: int = 6000
    test: int = 1500
    effective_directions: float | None = None
    alpha_fdr: float = 0.05

    def __post_init__(self):
        self.workdir = Path(self.workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.holdout = Holdout(self.workdir / "holdout.lock.json")
        self._tables: dict[str, tuple] = {}
        self.calibration = None          # Calibration, or {symbol: Calibration}

    # ---- step 0 --------------------------------------------------------
    def carve_holdout(self, months: int = 12) -> pd.DataFrame:
        """One hold-out boundary for every symbol: ``months`` before the
        EARLIEST last bar, so each symbol keeps at least that much hold-out and
        no research window runs into another symbol's hold-out."""
        lasts = [d.entry["ts"].iloc[-1] for d in self.datasets]
        boundary = min(lasts) - pd.DateOffset(months=months)
        if self.holdout.boundary is None and max(lasts) - min(lasts) > pd.Timedelta(days=31):
            warnings.warn(
                f"datasets end between {min(lasts)} and {max(lasts)}; the common "
                f"hold-out starts {boundary}, so later-ending symbols get a longer "
                f"hold-out", DataWarning, stacklevel=2)
        rows = [dict(symbol=d.symbol, **self.holdout.carve(d, months, boundary))
                for d in self.datasets]
        return pd.DataFrame(rows)

    def correlation_structure(self) -> dict:
        """How many INDEPENDENT directions the instruments really contain.

        Twenty correlated names are not twenty replications. The participation
        ratio of the return-correlation eigenvalues gives the effective count,
        and the verdict rule uses it instead of a ticker count. When it cannot
        be measured (bars do not overlap), the instruments count as ONE.
        """
        rets = {}
        for d in self.datasets:
            r = self.holdout.research(d).entry
            rets[d.symbol] = pd.Series(
                np.log(r["close"]).diff().to_numpy(), index=r["ts"])
        R = pd.DataFrame(rets).dropna()
        if R.shape[1] < 2:
            out = {"effective_directions": float(R.shape[1]), "n": int(R.shape[1])}
        elif len(R) < 10:
            out = {"effective_directions": 1.0, "n": int(R.shape[1]),
                   "note": f"only {len(R)} overlapping bars: correlation not "
                           f"measurable, instruments counted as one direction"}
        else:
            C = R.corr().to_numpy()
            ev = np.linalg.eigvalsh(C)[::-1]
            ev = ev[ev > 0]
            pr = float((ev.sum() ** 2) / (ev ** 2).sum())
            off = C[~np.eye(len(C), dtype=bool)]
            out = {"mean_pairwise": float(off.mean()),
                   "pc1_share_pct": float(100 * ev[0] / ev.sum()),
                   "effective_directions": pr, "n": int(len(C)),
                   "overlapping_bars": int(len(R))}
        self.effective_directions = float(out["effective_directions"])
        (self.workdir / "correlation.json").write_text(
            json.dumps(out, indent=2), encoding="utf-8")
        return out

    # ---- step 1 --------------------------------------------------------
    def tables(self, ds: Dataset):
        if ds.symbol not in self._tables:
            r = self.holdout.research(ds)
            self._tables[ds.symbol] = (
                L.build_tables(r.entry, r.path, bar_seconds=r.bar_seconds),
                r.path,
                np.asarray(self.feature_fn(r.entry), dtype=float),
                r.sub_per_entry)
        return self._tables[ds.symbol]

    # ---- step 2: GATE --------------------------------------------------
    def calibrate(self, dataset=None, per_symbol: bool = False,
                  synthetic: bool = False, **kw):
        """Null and power curve for this study's cells, features and target.

        By default on the research slice of ``dataset`` (a Dataset or symbol;
        the first one if omitted): sign-flipped copies of it for a directional
        target, a constant-volatility market on its calendar for "resolve".
        ``per_symbol=True`` calibrates every dataset on its own data, which is
        the honest choice when their calendars or volatility differ.
        ``synthetic=True`` uses the 1.0 synthetic 1h market instead.
        Extra keywords go to ``power.calibrate`` (n_null, n_entry, effects ...).
        """
        from .power import calibrate as _cal
        if per_symbol:
            chosen = list(self.datasets)
        elif dataset is None:
            chosen = [self.datasets[0]]
        elif isinstance(dataset, str):
            chosen = [d for d in self.datasets if d.symbol == dataset]
            if not chosen:
                raise KeyError(f"no dataset {dataset!r}")
        else:
            chosen = [dataset]

        cals = {}
        for d in chosen:
            src = self.holdout.research(d)          # refuses before the carve
            cal = _cal(self.cells, self.feature_fn, target=self.target,
                       source=None if synthetic else src,
                       sub_per_entry=src.sub_per_entry, train=self.train,
                       test=self.test, alpha_fdr=self.alpha_fdr, **kw)
            cal.meta["symbol"] = d.symbol
            cals[d.symbol] = cal

        if not per_symbol:
            ref = chosen[0]
            other = [d.symbol for d in self.datasets
                     if (d.bar_seconds, d.sub_per_entry) != (ref.bar_seconds, ref.sub_per_entry)]
            if other:
                warnings.warn(
                    f"calibrated on {ref.symbol} only, but {other} have a different "
                    f"bar length or path resolution; use per_symbol=True",
                    DataWarning, stacklevel=2)
        self.calibration = cals if per_symbol else cals[chosen[0].symbol]

        null = pd.concat([c.null.assign(symbol=s) for s, c in cals.items()], ignore_index=True)
        curve = pd.concat([c.curve.assign(symbol=s) for s, c in cals.items()], ignore_index=True)
        null.to_csv(self.workdir / "null.csv", index=False)
        curve.to_csv(self.workdir / "power_curve.csv", index=False)
        (self.workdir / "calibration.json").write_text(
            json.dumps({s: c.meta for s, c in cals.items()}, indent=2, default=str),
            encoding="utf-8")
        return self.calibration

    def _cal_for(self, symbol: str):
        if isinstance(self.calibration, dict):
            return self.calibration.get(symbol)
        return self.calibration

    # ---- step 3 --------------------------------------------------------
    def phase0(self, controls: str = "none", offset_mode: str = "static",
               verbose: bool = True, allow_uncalibrated: bool = False) -> pd.DataFrame:
        """The measurement, one row per (symbol, k, H).

        A cell passes only if it is eligible, beats its per-cell empirical null,
        has a CI above zero, survives BH within its family (per symbol, spec
        6.3) and most folds agree in sign. Without a calibration this raises;
        ``allow_uncalibrated=True`` runs it anyway for exploration, with every
        ``pass`` False and the verdict UNCALIBRATED.
        """
        if self.calibration is None and not allow_uncalibrated:
            raise CalibrationRequired(
                "calibrate() first: without the per-cell null and the power curve "
                "a dLL cannot be read. allow_uncalibrated=True explores without "
                "any pass.")
        rows = []
        for i, ds in enumerate(self.datasets, 1):
            tab, path, X, sub = self.tables(ds)
            cal = self._cal_for(ds.symbol)
            for k, H in self.cells:
                r = P.run_cell(tab, path, X, k, H, sub, train=self.train,
                               test=self.test, seed=0, boosted=None,
                               target=self.target, control=controls,
                               offset_mode=offset_mode)
                row = {"symbol": ds.symbol, "k": k, "H": H,
                       "status": r["status"], "calibrated": cal is not None}
                if r["status"] == "OK":
                    g = r["ci"]["gating"]
                    row.update({"dLL": r["dLL_mean"], "ci_lo": g["lo"],
                                "ci_hi": g["hi"], "p": g["p_value"],
                                "sign": r["sign_consistency"],
                                "folds": r["n_folds"],
                                "n_test": r["n_test_total"],
                                "resolve": r["resolve_rate"],
                                "eligible": cal.eligible(k, H) if cal else False,
                                "threshold": cal.threshold(k, H) if cal else float("nan")})
                rows.append(row)
            if verbose:
                print(f"[{i}/{len(self.datasets)}] {ds.symbol}", flush=True)

        cols = ["symbol", "k", "H", "status", "calibrated", "dLL", "ci_lo", "ci_hi",
                "p", "sign", "folds", "n_test", "resolve", "eligible", "threshold"]
        df = pd.DataFrame(rows).reindex(columns=cols)
        df["family"] = [P.family_of(k) for k in df["k"]]
        df["fdr"] = False
        ok = df["status"] == "OK"
        for sym in df.loc[ok, "symbol"].unique():
            m = ok & (df["symbol"] == sym)
            df.loc[m, "fdr"] = P.fdr_flags(df.loc[m, "k"], df.loc[m, "p"], self.alpha_fdr)
        df["pass"] = [bool(o) and P.cell_pass(r.dLL, r.ci_lo, r.sign, r.threshold,
                                              bool(r.eligible), bool(r.fdr))
                      for o, r in zip(ok, df.itertuples(index=False), strict=True)]
        df.to_csv(self.workdir / f"phase0_{controls}_{offset_mode}.csv", index=False)
        return df

    # ---- step 4 --------------------------------------------------------
    def controls(self, verbose: bool = True,
                 allow_uncalibrated: bool = False) -> pd.DataFrame:
        """Three arms: nothing, drift, drift+selection.

        Only what the REDUCED model may know changes, so any drop is
        attributable. On every dataset tried so far, apparent wide-barrier
        effects have shrunk sharply under these two.
        """
        arms = [("A_none", "static", "none"),
                ("B_drift", "rolling", "none"),
                ("C_drift_sel", "rolling", "resolve_propensity")]
        out = []
        for name, mode, ctrl in arms:
            d = self.phase0(controls=ctrl, offset_mode=mode, verbose=verbose,
                            allow_uncalibrated=allow_uncalibrated)
            d["arm"] = name
            out.append(d)
            if verbose:
                print(f"  arm {name} done", flush=True)
        df = pd.concat(out, ignore_index=True)
        df.to_csv(self.workdir / "controls.csv", index=False)
        return df

    # ---- verdict -------------------------------------------------------
    def verdict(self, df: pd.DataFrame, min_directions: float = 3.0) -> dict:
        if self.effective_directions is None:
            self.correlation_structure()          # never count tickers instead
        eff = float(self.effective_directions)
        ok = df[df["status"] == "OK"]
        per_cell = []
        for (k, H), g in ok.groupby(["k", "H"]):
            n_pass = int(g["pass"].sum()) if "pass" in g else 0
            per_cell.append({"k": k, "H": H, "passes": n_pass,
                             "eff_dirs": round(n_pass / len(self.datasets) * eff, 2),
                             "mean_dLL": float(g["dLL"].mean())})
        rep = pd.DataFrame(per_cell, columns=["k", "H", "passes", "eff_dirs", "mean_dLL"])
        winners = rep[rep["eff_dirs"] >= min_directions]
        uncalibrated = "calibrated" in df and not bool(df["calibrated"].all())
        # A cross-instrument rule cannot be satisfied by one instrument. Say so
        # rather than returning a FAIL that looks like evidence of absence.
        note = None
        if uncalibrated:
            note = ("phase0 ran without a calibration: no cell can pass. "
                    "Run calibrate() and measure again.")
        elif eff < min_directions:
            note = (f"only {eff:.1f} effective directions available "
                    f"(rule needs {min_directions}): a cross-instrument PASS is "
                    f"unreachable here. Read the per-cell CIs instead.")
        if uncalibrated:
            verdict = "UNCALIBRATED"
        elif len(winners):
            verdict = "PASS"
        else:
            verdict = "UNDERPOWERED" if note else "FAIL"
        res = {"cells_ok": int(len(ok)),
               "dLL_positive": int((ok["dLL"] > 0).sum()) if "dLL" in ok else 0,
               "mean_dLL": float(ok["dLL"].mean()) if len(ok) else None,
               "effective_directions": eff,
               "cells_passing": int(ok["pass"].sum()) if "pass" in ok else 0,
               "cells_fdr_significant": int(ok["fdr"].sum()) if "fdr" in ok else 0,
               "cells_replicating": int(len(winners)),
               "cells_ci_excludes_zero": int((ok["ci_lo"] > 0).sum())
                                          if "ci_lo" in ok else 0,
               "note": note,
               "verdict": verdict}
        (self.workdir / "verdict.json").write_text(
            json.dumps(res, indent=2), encoding="utf-8")
        return res
