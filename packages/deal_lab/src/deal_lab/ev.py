"""EV gate (spec section 6.4).

    EV_long  = P(resolve)*k*(2p-1) + P(none)*E[D|none] - cost
    EV_short = P(resolve)*k*(1-2p) - P(none)*E[D|none] - cost

Everything is denominated in ATR units, and costs are charged PER ROW as
cost_t/ATR_t -- dividing one representative cost by one representative ATR is
not equivalent when ATR moves by an order of magnitude across the sample.

P(resolve) and E[D|none] come from tables conditioned on (k, H, decile of
p-hat), fitted on training folds only. The marginal (k,H) form is biased here:
resolution and direction are both functions of volatility, so substituting
marginals into a row-level EV is wrong in general, and in high-none cells the
E[D|none] term dominates EV entirely.

Ambiguous resolutions are priced as LOSSES here. They are censored from the
directional label because a side-free label cannot carry a side-dependent
adverse rule, but conservatism belongs in the cost layer, and this is it.

Stops are priced where they would actually fill: when the path bar that
touches the stop OPENS beyond it (an overnight, weekend or news gap), the exit
is that open, not the level. Take-profits are booked at the level -- no credit
for gap-through price improvement. Costs come from a ``CostModel`` per symbol.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import labeller as L
from . import models as M
from . import phase0 as P
from . import validation as V
from .data import DataError


@dataclass(frozen=True)
class CostModel:
    """What one deal costs, declared rather than hidden.

    ``spread``                 round-trip spread, price units (paid once per deal)
    ``commission_bp_per_side`` commission, basis points of price, each side
    ``slippage_atr``           extra adverse fill per side, in ATR units
    ``carry_bp_per_day``       holding cost (swap, funding) in basis points of
                               price per day held; positive is a cost
    """
    spread: float
    commission_bp_per_side: float = 0.7
    slippage_atr: float = 0.0
    carry_bp_per_day: float = 0.0

    def per_row(self, price, atr, multiplier: float = 1.0) -> np.ndarray:
        """Round-trip cost in ATR units, excluding carry."""
        price = np.asarray(price, dtype=np.float64)
        atr = np.asarray(atr, dtype=np.float64)
        px = (self.spread + 2.0 * (self.commission_bp_per_side / 1e4) * price) * multiplier
        out = px / np.maximum(atr, 1e-12) + 2.0 * self.slippage_atr * multiplier
        return np.where(atr > 0, out, np.nan)

    def carry(self, price, atr, days, multiplier: float = 1.0) -> np.ndarray:
        """Holding cost in ATR units for positions held ``days``."""
        price = np.asarray(price, dtype=np.float64)
        atr = np.asarray(atr, dtype=np.float64)
        c = (self.carry_bp_per_day / 1e4) * price * np.asarray(days, dtype=np.float64)
        return np.where(atr > 0, c * multiplier / np.maximum(atr, 1e-12), np.nan)


# Measured on one broker (mid spread at the time of the 1.0 runs) plus a
# commission assumption. Anything else needs its own CostModel; the gate
# additionally requires EV>0 at 2x these numbers.
COMMISSION_BP_PER_SIDE = 0.7
DEFAULT_COSTS = {
    "EURUSD": CostModel(spread=0.00003, commission_bp_per_side=COMMISSION_BP_PER_SIDE),
    "XAUUSD": CostModel(spread=0.30, commission_bp_per_side=COMMISSION_BP_PER_SIDE),
    "XAGUSD": CostModel(spread=0.019, commission_bp_per_side=COMMISSION_BP_PER_SIDE),
}
SPREAD_PX = {k: v.spread for k, v in DEFAULT_COSTS.items()}   # 1.0 name, kept

N_DECILES = 10
MIN_DEALS_PER_WINDOW = 30


def cost_model_for(symbol: str, costs=None) -> CostModel:
    """The cost model for ``symbol``: ``costs`` may be a CostModel or a dict
    of them; the three built-in symbols fall back to DEFAULT_COSTS."""
    if isinstance(costs, CostModel):
        return costs
    if isinstance(costs, dict) and symbol in costs:
        return costs[symbol]
    if symbol in DEFAULT_COSTS:
        return DEFAULT_COSTS[symbol]
    raise DataError(
        f"no cost model for {symbol!r}: pass costs=CostModel(spread=..., "
        f"commission_bp_per_side=..., slippage_atr=..., carry_bp_per_day=...). "
        f"Built in: {sorted(DEFAULT_COSTS)}")


def cost_per_row(symbol: str, price: np.ndarray, atr: np.ndarray,
                 multiplier: float = 1.0, costs=None) -> np.ndarray:
    """Round-trip cost in ATR units, per observation (carry excluded)."""
    return cost_model_for(symbol, costs).per_row(price, atr, multiplier)


def barrier_gaps(tab, path, k: float, H: int):
    """How far past each barrier the touching path bar OPENED, in ATR units.

    Returns ``(up_over, dn_over, exit_idx)``: ``up_over`` >= 0 is how far
    above the up barrier the touching bar opened (0 when it was touched from
    inside), ``dn_over`` the same below the down barrier, and ``exit_idx`` the
    path index of the first touch -- or of the horizon end when neither was.
    """
    li = L.level_index(k)
    cut = L.horizon_cut(tab, H, path)
    p_ts = L._seconds(path["ts"])
    p_open = path["open"].to_numpy(np.float64)
    f_idx = np.searchsorted(p_ts, tab.close, side="left")
    NO = tab.no_touch
    tu = tab.t_up[:, li].astype(np.int64)
    td = tab.t_dn[:, li].astype(np.int64)
    up_hit = (tu != NO) & (tu < cut)
    dn_hit = (td != NO) & (td < cut)
    last = len(p_open) - 1
    iu = np.clip(f_idx + np.where(up_hit, tu, 0), 0, last)
    idn = np.clip(f_idx + np.where(dn_hit, td, 0), 0, last)
    a = np.maximum(tab.atr, 1e-12)
    up_lvl = tab.fill + k * tab.atr
    dn_lvl = tab.fill - k * tab.atr
    up_over = np.where(up_hit, np.maximum(p_open[iu] - up_lvl, 0.0) / a, 0.0)
    dn_over = np.where(dn_hit, np.maximum(dn_lvl - p_open[idn], 0.0) / a, 0.0)
    first = np.minimum(np.where(up_hit, tu, np.iinfo(np.int64).max),
                       np.where(dn_hit, td, np.iinfo(np.int64).max))
    exit_idx = np.where(up_hit | dn_hit, f_idx + first, f_idx + np.maximum(cut, 1) - 1)
    exit_idx = np.clip(exit_idx, 0, last)
    up_over = np.nan_to_num(up_over)
    dn_over = np.nan_to_num(dn_over)
    return up_over, dn_over, exit_idx


def decile_tables(p_hat, resolved, none_mask, delta_none, edges):
    """P(resolve | decile) and E[D | none, decile], from TRAIN rows only."""
    d = np.clip(np.digitize(p_hat, edges), 0, N_DECILES - 1)
    p_res = np.full(N_DECILES, np.nan)
    e_none = np.full(N_DECILES, np.nan)
    for i in range(N_DECILES):
        m = d == i
        if m.sum() >= 20:
            p_res[i] = float(resolved[m].mean())
            mn = m & none_mask
            if mn.sum() >= 10:
                e_none[i] = float(np.nanmean(delta_none[mn]))
    # fall back to the pooled value where a decile is too thin to estimate
    p_res = np.where(np.isfinite(p_res), p_res, float(resolved.mean()))
    pooled_none = float(np.nanmean(delta_none[none_mask])) if none_mask.sum() else 0.0
    e_none = np.where(np.isfinite(e_none), e_none, pooled_none)
    return p_res, e_none


def realised_pnl(k, y_up, resolved, ambiguous, delta, side,
                 up_over=0.0, dn_over=0.0) -> np.ndarray:
    """PnL in ATR units before costs. side=+1 long, -1 short.

    A stop that the price gapped through fills at the gap: a long stopped on
    the down barrier loses ``k + dn_over``, a short stopped on the up barrier
    ``k + up_over``. Take-profits are booked at ``k`` exactly. Ambiguous rows
    resolved in the same path bar are charged as stop-outs for whichever side
    is being evaluated -- the adverse convention lives here.
    """
    side = np.asarray(side)
    stop_over = np.where(side > 0, dn_over, up_over)
    win = np.where(y_up > 0, side, -side) > 0          # the take side came first
    pnl = np.where(resolved, np.where(win, abs(k), -(abs(k) + stop_over)), side * delta)
    pnl = np.where(ambiguous, -(abs(k) + stop_over), pnl)
    return pnl


def run_ev_cell(symbol, tab, path, X_all, k, H, sub_per_entry=None,
                train=4000, test=1000, cost_mult=1.0, seed=0, costs=None,
                sub_per_h1=None) -> dict:
    """Walk-forward EV for one cell, both sides, with the no-overlap rule.

    ``costs`` is a ``CostModel`` (or a dict symbol -> CostModel); the three
    built-in symbols have defaults. ``sub_per_h1`` is the 1.0 name of
    ``sub_per_entry``.
    """
    if sub_per_entry is None:
        sub_per_entry = sub_per_h1
    if sub_per_entry is None:
        raise TypeError("run_ev_cell() needs sub_per_entry")
    cm = cost_model_for(symbol, costs)
    lab = L.label_cell(tab, k, H, path)
    cut = L.horizon_cut(tab, H, path)
    li = L.level_index(k)

    y_all = lab["y_up"].astype(np.float64)
    usable = lab["valid"] & lab["resolved"] & ~lab["ambiguous"]

    atr = tab.atr
    fill = tab.fill
    h_i = list(L.H_GRID).index(H)
    px_H = tab.px_at_H[:, h_i].astype(np.float64)
    delta = np.where(np.isfinite(px_H) & (atr > 0), (px_H - fill) / np.maximum(atr, 1e-12), np.nan)

    span = V.exit_bars(tab.t_up[:, li], tab.t_dn[:, li], cut, H, sub_per_entry,
                       no_touch=tab.no_touch)
    w_all = V.average_uniqueness(span, len(y_all))
    cost = cm.per_row(fill, atr, cost_mult)
    up_over, dn_over, exit_idx = barrier_gaps(tab, path, k, H)
    p_ts = L._seconds(path["ts"])
    f_idx = np.clip(np.searchsorted(p_ts, tab.close, side="left"), 0, len(p_ts) - 1)
    held_days = (p_ts[exit_idx] - p_ts[f_idx]) / 86400.0

    n = len(y_all)
    folds = V.walk_forward(n, train=train, test=test)

    per_fold = []
    all_pnl, all_ts_idx = [], []

    for fi, (tr_idx, te_idx) in enumerate(folds):
        tr = tr_idx[usable[tr_idx]]
        if len(tr) < 300:
            continue
        te_valid = te_idx[lab["valid"][te_idx]]
        if len(te_valid) < 100:
            continue

        mu, sd = np.nanmean(X_all[tr], axis=0), np.nanstd(X_all[tr], axis=0)
        sd = np.where(sd > 1e-12, sd, 1.0)
        Xtr = np.nan_to_num((X_all[tr] - mu) / sd)

        ytr, wtr = y_all[tr], P._unit_mean(w_all[tr])        # fold-local scale, as in phase0
        if len(np.unique(ytr)) < 2:
            continue
        o = V.cell_offset(int(ytr.sum()), len(ytr), P.OFFSET_PRIOR_M)
        lam = M.select_lambda(Xtr, ytr, wtr, np.full(len(tr), o), tr)
        full = M.OffsetLogistic(lam=lam, fit_beta=True).fit(Xtr, ytr, wtr, np.full(len(tr), o))

        # --- tables on TRAIN rows (all valid train rows, not just resolved) ---
        tr_all = tr_idx[lab["valid"][tr_idx]]
        Xtr_all = np.nan_to_num((X_all[tr_all] - mu) / sd)
        p_tr = full.predict_proba(Xtr_all, np.full(len(tr_all), o))
        edges = np.quantile(p_tr, np.linspace(0, 1, N_DECILES + 1)[1:-1])
        p_res_tab, e_none_tab = decile_tables(
            p_tr, lab["resolved"][tr_all], lab["none"][tr_all], delta[tr_all], edges)

        # --- EV threshold frozen on TRAIN: smallest value giving >=30 deals ---
        ev_tr_long, ev_tr_short = _ev_both(p_tr, p_res_tab, e_none_tab, edges, k,
                                           cost[tr_all])
        best_tr = np.maximum(ev_tr_long, ev_tr_short)
        finite = best_tr[np.isfinite(best_tr)]
        if len(finite) < MIN_DEALS_PER_WINDOW:
            continue
        scale = len(te_valid) / max(len(tr_all), 1)
        want = max(int(MIN_DEALS_PER_WINDOW / max(scale, 1e-9)), MIN_DEALS_PER_WINDOW)
        want = min(want, len(finite) - 1)
        threshold = float(np.sort(finite)[::-1][want])

        # --- apply to TEST ---
        Xte = np.nan_to_num((X_all[te_valid] - mu) / sd)
        p_te = full.predict_proba(Xte, np.full(len(te_valid), o))
        ev_long, ev_short = _ev_both(p_te, p_res_tab, e_none_tab, edges, k, cost[te_valid])

        side = np.where(ev_long >= ev_short, 1, -1)
        ev_best = np.maximum(ev_long, ev_short)
        fires = np.isfinite(ev_best) & (ev_best > threshold)

        # --- no overlap: while a deal is open later signals are skipped ---
        taken, suppressed = [], 0
        busy_until = -1
        for j in np.nonzero(fires)[0]:
            bar = te_valid[j]
            if bar <= busy_until:
                suppressed += 1
                continue
            taken.append(j)
            busy_until = bar + int(span[bar])

        if not taken:
            continue
        taken = np.array(taken)
        bars = te_valid[taken]
        pnl = (realised_pnl(k, y_all[bars], lab["resolved"][bars], lab["ambiguous"][bars],
                            delta[bars], side[taken], up_over[bars], dn_over[bars])
               - cost[bars]
               - cm.carry(fill[bars], atr[bars], held_days[bars], cost_mult))
        pnl = pnl[np.isfinite(pnl)]
        if not len(pnl):
            continue

        per_fold.append({
            "fold": fi, "deals": int(len(pnl)), "suppressed": int(suppressed),
            "raw_opportunities": int(fires.sum()),
            "ev_predicted": float(np.nanmean(ev_best[taken])),
            "pnl_mean": float(pnl.mean()), "pnl_total": float(pnl.sum()),
            "win_rate": float((pnl > 0).mean()), "threshold": threshold,
            "long_frac": float((side[taken] > 0).mean()),
        })
        all_pnl.append(pnl)
        all_ts_idx.append(bars)

    if not per_fold:
        return {"k": k, "H": H, "status": "NO_DEALS", "n_folds": 0}

    pnl = np.concatenate(all_pnl)
    ci = V.block_bootstrap_mean(pnl, np.ones_like(pnl), block=min(20, max(len(pnl)//5, 1)),
                                n_boot=2000, seed=seed)
    fold_ev = np.array([f["pnl_mean"] for f in per_fold])
    deals_per_window = np.array([f["deals"] for f in per_fold])

    return {
        "k": k, "H": H, "status": "OK", "cost_mult": cost_mult,
        "n_folds": len(per_fold),
        "deals_total": int(len(pnl)),
        "deals_per_window_median": float(np.median(deals_per_window)),
        "ev_per_deal": float(pnl.mean()),
        "ev_ci_lo": ci["lo"], "ev_ci_hi": ci["hi"],
        "folds_positive": float((fold_ev > 0).mean()),
        "win_rate": float((pnl > 0).mean()),
        "predicted_ev": float(np.mean([f["ev_predicted"] for f in per_fold])),
        "suppressed_total": int(sum(f["suppressed"] for f in per_fold)),
        "per_fold": per_fold,
    }


def _ev_both(p, p_res_tab, e_none_tab, edges, k, cost):
    d = np.clip(np.digitize(p, edges), 0, N_DECILES - 1)
    p_res = p_res_tab[d]
    e_none = e_none_tab[d]
    p_none = 1.0 - p_res
    ev_long = p_res * k * (2 * p - 1) + p_none * e_none - cost
    ev_short = p_res * k * (1 - 2 * p) - p_none * e_none - cost
    return ev_long, ev_short


def required_edge_pp(k: float, p_resolve: float, cost_atr: float) -> float:
    """Breakeven directional edge in percentage points (spec 6.2)."""
    denom = 2.0 * p_resolve * k
    return float(100.0 * cost_atr / denom) if denom > 0 else float("inf")
