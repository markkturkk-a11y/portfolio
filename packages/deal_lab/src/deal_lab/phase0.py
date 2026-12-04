"""Phase 0: does market state move P(up_first | resolved) off its structural null?

One code path, used by BOTH the synthetic calibration and the real runs. If
the instrument were calibrated on a different path than the one that produces
verdicts, the calibration would prove nothing.

Per cell (k, H):
  target    y_up on RESOLVED rows only, ambiguous rows censored (spec 3, 4.2)
  offset    logit of the train-fold cell rate, shrunk toward logit 0.5 with a
            fixed prior weight of OFFSET_PRIOR_M pseudo-observations
  reduced   offset + free intercept
  full      reduced + standardised features
  statistic dLL = LL_reduced - LL_full, out of sample, per observation
"""
from __future__ import annotations

import numpy as np

from . import labeller as L
from . import models as M
from . import validation as V

K_GRID = (0.25, 0.5, 1.0, 2.0, 3.0, 4.0)
PRIMARY_K = (2.0, 3.0, 4.0)        # economically plausible (spec 6.2)
EXPLORATORY_K = (0.25, 0.5, 1.0)   # required edge 13-38pp: reported, not tradeable

MIN_RESOLVED_TEST = 500            # below this the cell is INSUFFICIENT, not FAIL
MIN_SIGN_CONSISTENCY = 0.66        # share of folds with dLL > 0 (spec 6.3)

# Weight of the anchor in the cell offset, in pseudo-observations. Declared,
# not estimated: an empirical-Bayes m needs several cell rates, and a single
# fold supplies one (v1.0 called eb_shrinkage_m with one rate, which always
# fell back to this same 100). Against ~3000 training rows it moves the
# offset by about 3% of the way toward the anchor.
OFFSET_PRIOR_M = 100.0


def run_cell(tab, path, X_all, k, H, sub_per_entry: int | None = None,
             train: int = 6000, test: int = 1500, seed: int = 0,
             boosted: str | None = "catboost",
             offset_mode: str = "static",
             control: str = "none",
             target: str = "direction",
             ctrl_cols: tuple | None = None,
             bar_mask: np.ndarray | None = None,
             sub_per_h1: int | None = None) -> dict:
    """Walk-forward dLL for one geometry cell.

    ``sub_per_entry`` is the number of path bars per entry bar
    (``Dataset.sub_per_entry``); ``sub_per_h1`` is its 1.0 name.
    ``boosted`` ("catboost" / "xgboost" / None) is the robustness arm; it never gates.

    target:
      "direction" -- y_up_first on RESOLVED rows only, ambiguous censored.
                     The spec's phase-0 estimand.
      "resolve"   -- did EITHER barrier get touched within H, over ALL valid
                     rows. An amplitude question, i.e. a disguised volatility
                     forecast (spec 5.1), and structurally free of the collider
                     selection that the directional target suffers: nothing is
                     conditioned on, because the condition IS the target.

    offset_mode:
      "static"  -- one offset per cell from the training fold (spec default)
      "rolling" -- causal drift-tracking offset, so dLL measures what market
                   state adds ON TOP of a moving base rate
    """
    if sub_per_entry is None:
        sub_per_entry = sub_per_h1
    if sub_per_entry is None:
        raise TypeError("run_cell() needs sub_per_entry")
    lab = L.label_cell(tab, k, H, path)
    cut = L.horizon_cut(tab, H, path)

    if target == "resolve":
        usable = lab["valid"]
        y_all = lab["resolved"].astype(np.float64)
    elif target == "none_direction":
        # The one estimand in the EV equation nobody has ever modelled
        # (spec 11 lists it as future work): the terminal return of deals that
        # touched NEITHER barrier. Mechanism worth testing: 'none' selects
        # quiet, ranging windows, and all seven admitted features are
        # mean-reversion features, which is exactly where they should work.
        # Conditioning on 'none' is a collider just as 'resolved' was, so this
        # is run with the resolution-propensity control as a second arm.
        h_i = list(L.H_GRID).index(H) if H in L.H_GRID else None
        if h_i is None:
            return {"k": k, "H": H, "status": "NO_PX_AT_H", "n_folds": 0}
        px = tab.px_at_H[:, h_i].astype(np.float64)
        usable = lab["valid"] & lab["none"] & np.isfinite(px) & np.isfinite(tab.fill)
        y_all = (px > tab.fill).astype(np.float64)
    else:
        usable = lab["valid"] & lab["resolved"] & ~lab["ambiguous"]
        y_all = lab["y_up"].astype(np.float64)

    # Restrict to a calendar sub-window (used to split before/after a
    # pretrained model's release date, since its weights may have seen the
    # later period). Applied to `usable` rather than
    # by slicing, so bar indices and the fold layout stay comparable.
    if bar_mask is not None:
        usable = usable & bar_mask

    # The 0.5 anchor is the gambler's-ruin null for a SYMMETRIC-barrier
    # direction question. It is meaningless for resolution, whose rate runs
    # from ~0.1 to ~1.0 purely as a function of geometry, so the amplitude
    # target anchors on its own empirical rate instead -- measured on the
    # first training window only, which precedes every test window. (1.0
    # used the whole sample, test folds included.)
    if target in ("direction", "none_direction"):
        anchor = 0.5
    else:
        first = usable & (np.arange(len(y_all)) < max(train - V.H_MAX, 1))
        anchor = float(np.mean(y_all[first])) if first.any() else 0.5
    anchor = float(np.clip(anchor, 1e-4, 1 - 1e-4))

    roll_off = (V.rolling_offset(y_all, usable, H, anchor=anchor)
                if offset_mode == "rolling" else None)

    span = V.exit_bars(tab.t_up[:, L.level_index(k)],
                       tab.t_dn[:, L.level_index(k)], cut, H, sub_per_entry,
                       no_touch=tab.no_touch)
    w_all = V.average_uniqueness(span, len(y_all))

    n = len(y_all)
    folds = V.walk_forward(n, train=train, test=test)

    per_fold, d_obs_all, w_obs_all = [], [], []
    for fi, (tr_idx, te_idx) in enumerate(folds):
        tr = tr_idx[usable[tr_idx]]
        te = te_idx[usable[te_idx]]
        if len(tr) < 300 or len(te) < 100:
            continue
        if len(np.unique(y_all[tr])) < 2 or len(np.unique(y_all[te])) < 2:
            continue

        # standardisation fitted on the training fold only
        Xtr_raw, Xte_raw = X_all[tr], X_all[te]
        mu, sd = np.nanmean(Xtr_raw, axis=0), np.nanstd(Xtr_raw, axis=0)
        sd = np.where(sd > 1e-12, sd, 1.0)
        Xtr = np.nan_to_num((Xtr_raw - mu) / sd)
        Xte = np.nan_to_num((Xte_raw - mu) / sd)

        ytr, yte = y_all[tr], y_all[te]
        # Weights are rescaled to mean 1 INSIDE each fold. Scaled over the whole
        # sample (1.0), their size -- and so the strength of the L2 penalty
        # relative to the data -- depended on label spans in later folds.
        wtr, wte = _unit_mean(w_all[tr]), _unit_mean(w_all[te])

        # offset from the TRAIN fold, shrunk toward the anchor
        o = V.cell_offset(int(ytr.sum()), len(ytr), OFFSET_PRIOR_M, anchor=anchor)
        if roll_off is None:
            off_tr = np.full(len(tr), o)
            off_te = np.full(len(te), o)
        else:
            # both sides of the dLL comparison get the SAME offset, as always
            off_tr, off_te = roll_off[tr], roll_off[te]

        # Control: how likely was this row to resolve at all?
        # At wide barriers 'resolved' selects windows that contained a large
        # move, and the features partly forecast amplitude -- so conditioning
        # on resolution conditions on a feature-correlated event. Handing that
        # propensity to BOTH models isolates direction-specific information.
        C_tr = C_te = None

        # Explicit column split: the listed columns go to BOTH models as
        # controls, the rest stay as features. Used to ask "what do volatility
        # STATE features add beyond time-of-day seasonality?", since FX
        # volatility seasonality is large, real, and completely well known --
        # rediscovering it would not be a finding.
        if ctrl_cols is not None:
            keep = [i for i in range(Xtr.shape[1]) if i not in set(ctrl_cols)]
            C_tr, C_te = Xtr[:, list(ctrl_cols)], Xte[:, list(ctrl_cols)]
            Xtr, Xte = Xtr[:, keep], Xte[:, keep]

        if control == "resolve_propensity":
            tr_all = tr_idx[lab["valid"][tr_idx]]
            Xtr_all = np.nan_to_num((X_all[tr_all] - mu) / sd)
            y_res = lab["resolved"][tr_all].astype(np.float64)
            if len(np.unique(y_res)) == 2:
                prop = M.OffsetLogistic(lam=1.0, fit_beta=True).fit(
                    Xtr_all, y_res, _unit_mean(w_all[tr_all]), np.zeros(len(tr_all)))
                C_tr = prop.decision(Xtr, np.zeros(len(tr))).reshape(-1, 1)
                C_te = prop.decision(Xte, np.zeros(len(te))).reshape(-1, 1)
                cm, cs = C_tr.mean(), C_tr.std() or 1.0
                C_tr, C_te = (C_tr - cm) / cs, (C_te - cm) / cs

        lam = M.select_lambda(Xtr, ytr, wtr, off_tr, tr)
        res = M.fit_reduced_full(Xtr, ytr, wtr, off_tr, Xte, yte, wte, off_te, lam,
                                 C_tr=C_tr, C_te=C_te)

        row = {"fold": fi, "n_train": len(tr), "n_test": len(te),
               "lam": lam, "dLL": res["dLL"], "offset": o,
               "base_rate_train": float(ytr.mean()),
               "base_rate_test": float(yte.mean()),
               "offset_test_std": float(np.std(off_te)),
               "beta": res["beta"].tolist()}

        if boosted:
            try:
                bres = M.fit_boosted(Xtr, ytr, wtr, off_tr, Xte, yte, wte, off_te,
                                     kind=boosted, seed=seed)
                row["dLL_boosted"] = bres["dLL"]
            except Exception as e:  # robustness arm must never break the primary
                row["dLL_boosted"] = np.nan
                row["boosted_error"] = str(e)[:120]

        per_fold.append(row)
        d_obs_all.append(res["d_obs"])
        w_obs_all.append(wte)

    if not per_fold:
        return {"k": k, "H": H, "status": "NO_FOLDS", "n_folds": 0}

    d = np.concatenate(d_obs_all)
    w = np.concatenate(w_obs_all)
    n_test_total = int(sum(r["n_test"] for r in per_fold))

    if n_test_total < MIN_RESOLVED_TEST:
        status = "INSUFFICIENT"
        ci = None
    else:
        status = "OK"
        ci = V.widest_ci(d, w, seed=seed)

    dlls = np.array([r["dLL"] for r in per_fold])
    dlls_b = np.array([r.get("dLL_boosted", np.nan) for r in per_fold], dtype=float)

    return {
        "k": k, "H": H, "status": status,
        "offset_mode": offset_mode, "control": control, "target": target,
        "base_rate": float(np.mean(y_all[usable])) if usable.any() else float("nan"),
        "offset_test_std": float(np.mean([r["offset_test_std"] for r in per_fold])),
        "n_folds": len(per_fold),
        "n_test_total": n_test_total,
        "dLL_mean": float(dlls.mean()),
        "dLL_folds": dlls.tolist(),
        "sign_consistency": float((dlls > 0).mean()),
        "dLL_boosted_mean": float(np.nanmean(dlls_b)) if np.isfinite(dlls_b).any() else float("nan"),
        "ci": ci,
        "ambiguous_frac": float(lab["ambiguous"][lab["valid"]].sum()
                                / max(lab["resolved"][lab["valid"]].sum(), 1)),
        "resolve_rate": float(lab["resolved"][lab["valid"]].mean()),
        "per_fold": per_fold,
    }


def _unit_mean(w: np.ndarray) -> np.ndarray:
    m = float(np.mean(w)) if len(w) else 1.0
    return w / m if m > 0 else w


def family_of(k: float) -> str:
    return "primary" if k in PRIMARY_K else "exploratory"


def fdr_flags(ks, pvals, alpha: float = 0.05) -> np.ndarray:
    """BH at ``alpha`` within each pre-registered family (spec 6.3).

    ``ks`` and ``pvals`` describe the OK cells of ONE symbol (or one synthetic
    market); INSUFFICIENT cells are left out of their family, not counted.
    """
    ks = np.asarray(ks, dtype=float)
    p = np.asarray(pvals, dtype=float)
    out = np.zeros(len(p), dtype=bool)
    fam = np.array([family_of(k) for k in ks])
    for f in ("primary", "exploratory"):
        idx = np.nonzero(fam == f)[0]
        if len(idx):
            out[idx] = V.benjamini_hochberg(p[idx], alpha)
    return out


def cell_pass(dLL: float, ci_lo: float, sign: float, threshold: float,
              eligible: bool, fdr_significant: bool) -> bool:
    """The one pass rule, shared by real runs and by the power curve.

    A cell passes when its nominal test is trustworthy (eligible), its dLL
    clears the per-cell empirical null, its widest-block CI excludes zero, it
    survives BH within its family, and most folds agree in sign.
    """
    return bool(eligible and np.isfinite(threshold) and dLL > threshold
                and ci_lo > 0 and fdr_significant
                and sign >= MIN_SIGN_CONSISTENCY)


def assign_verdicts(cells: list[dict], alpha: float = 0.05) -> list[dict]:
    """BH-FDR within each pre-registered family, then the verdict rule."""
    out = [dict(c) for c in cells]
    for fam in ("primary", "exploratory"):
        idx = [i for i, c in enumerate(out)
               if c.get("status") == "OK" and family_of(c["k"]) == fam]
        if not idx:
            continue
        pv = np.array([out[i]["ci"]["gating"]["p_value"] for i in idx])
        rej = V.benjamini_hochberg(pv, alpha)
        for j, i in enumerate(idx):
            out[i]["fdr_significant"] = bool(rej[j])
            out[i]["family"] = fam
    for c in out:
        c.setdefault("family", family_of(c["k"]))
        c.setdefault("fdr_significant", False)
    return out
