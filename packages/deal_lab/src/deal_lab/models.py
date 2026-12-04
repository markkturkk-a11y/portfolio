"""Models and the dLL measurement (spec sections 5.3-5.5).

The measurement is dLL = LL_reduced - LL_full, where BOTH sides carry the same
fixed offset and the same unpenalised intercept. Only x'beta differs. Scoring
against the raw offset instead would credit unconditional recalibration to
predictive features -- the exact false-positive channel the spec calls out,
since the cell baseline is deliberately biased by shrinkage toward logit 0.5.

sklearn's LogisticRegression cannot take a per-row offset, so the logistic is
fitted directly with L-BFGS: weighted log-loss, L2 on beta only, intercept free.
"""
from __future__ import annotations

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit, log_expit


def weighted_logloss(y, p, w) -> float:
    """Mean weighted log-loss in nats per unit weight."""
    eps = 1e-12
    p = np.clip(p, eps, 1 - eps)
    ll = y * np.log(p) + (1 - y) * np.log(1 - p)
    return float(-np.sum(w * ll) / np.sum(w))


def _nll_grad(params, X, y, w, offset, lam, fit_beta: bool):
    if fit_beta:
        b0, beta = params[0], params[1:]
        z = offset + b0 + X @ beta
    else:
        b0, beta = params[0], None
        z = offset + b0

    # stable: log sigma(z) and log sigma(-z)
    ll = y * log_expit(z) + (1 - y) * log_expit(-z)
    nll = -np.sum(w * ll)
    p = expit(z)
    resid = w * (p - y)

    if fit_beta:
        nll += lam * np.dot(beta, beta)
        g = np.empty_like(params)
        g[0] = np.sum(resid)
        g[1:] = X.T @ resid + 2 * lam * beta
    else:
        g = np.array([np.sum(resid)])
    return nll, g


class OffsetLogistic:
    """L2-penalised logistic with a fixed per-row offset and free intercept."""

    def __init__(self, lam: float = 1.0, fit_beta: bool = True):
        self.lam = lam
        self.fit_beta = fit_beta
        self.b0_ = 0.0
        self.beta_ = None

    def fit(self, X, y, w, offset):
        X = np.asarray(X, dtype=np.float64)
        n_f = X.shape[1] if self.fit_beta else 0
        x0 = np.zeros(1 + n_f)
        res = minimize(
            _nll_grad, x0, args=(X, y, w, offset, self.lam, self.fit_beta),
            jac=True, method="L-BFGS-B",
            options={"maxiter": 500, "ftol": 1e-12, "gtol": 1e-9},
        )
        self.b0_ = float(res.x[0])
        self.beta_ = res.x[1:].copy() if self.fit_beta else np.zeros(0)
        self.converged_ = bool(res.success)
        return self

    def decision(self, X, offset):
        z = offset + self.b0_
        if self.fit_beta and len(self.beta_):
            z = z + np.asarray(X, dtype=np.float64) @ self.beta_
        return z

    def predict_proba(self, X, offset):
        return expit(self.decision(X, offset))


def fit_reduced_full(X_tr, y_tr, w_tr, off_tr, X_te, y_te, w_te, off_te, lam,
                     C_tr=None, C_te=None):
    """Fit both sides of the dLL comparison and score them on the test fold.

    C_tr / C_te are CONTROL columns given to BOTH models. The reduced model
    becomes offset + intercept + controls, the full model adds the features on
    top. dLL then measures what market-state features add BEYOND whatever the
    controls already explain -- the same device used for the drift offset, so
    a control can never flatter the full model.
    """
    if C_tr is None:
        red = OffsetLogistic(lam=lam, fit_beta=False).fit(X_tr, y_tr, w_tr, off_tr)
        full = OffsetLogistic(lam=lam, fit_beta=True).fit(X_tr, y_tr, w_tr, off_tr)
        Xte_red, Xte_full = X_te, X_te
    else:
        red = OffsetLogistic(lam=lam, fit_beta=True).fit(C_tr, y_tr, w_tr, off_tr)
        full = OffsetLogistic(lam=lam, fit_beta=True).fit(
            np.hstack([C_tr, X_tr]), y_tr, w_tr, off_tr)
        Xte_red, Xte_full = C_te, np.hstack([C_te, X_te])

    p_red = red.predict_proba(Xte_red, off_te)
    p_full = full.predict_proba(Xte_full, off_te)

    ll_red = weighted_logloss(y_te, p_red, w_te)
    ll_full = weighted_logloss(y_te, p_full, w_te)
    return {
        "ll_reduced": ll_red,
        "ll_full": ll_full,
        "dLL": ll_red - ll_full,          # >0 means features helped
        # per-observation loss difference, so CIs can be block-bootstrapped
        # at the observation level rather than across a handful of folds
        "d_obs": per_obs_loss(y_te, p_red) - per_obs_loss(y_te, p_full),
        "p_full": p_full,
        "p_reduced": p_red,
        "beta": full.beta_.copy(),
        "b0_full": full.b0_,
        "b0_reduced": red.b0_,
    }


def per_obs_loss(y, p) -> np.ndarray:
    eps = 1e-12
    p = np.clip(p, eps, 1 - eps)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def select_lambda(X, y, w, offset, ts_idx=None, lams=(0.1, 1.0, 10.0, 100.0),
                  n_inner: int = 3, purge: int = 48):
    """Pick L2 strength on PURGED inner folds carved from the training fold.

    The inner split needs purge and embargo just as the outer one does: labels
    overlap for up to H_max bars, so an ordinary inner split leaks overlapping
    outcomes between inner-train and inner-validation (spec section 6.1).

    ``ts_idx`` gives each row's entry-bar index (rows are a subset of bars), so
    the purge is ``purge`` BARS, not rows. Without it rows are taken as bars.
    """
    n = len(y)
    if n < 400:
        return 1.0
    pos = np.arange(n) if ts_idx is None else np.asarray(ts_idx, dtype=np.int64)
    if len(pos) != n:
        raise ValueError("ts_idx must have one bar index per row")
    bounds = np.linspace(0, n, n_inner + 2).astype(int)
    best, best_ll = 1.0, np.inf
    for lam in lams:
        lls = []
        for i in range(1, n_inner + 1):
            v0, v1 = bounds[i], bounds[i + 1]
            # forward-chaining: train on rows whose label window closed at least
            # `purge` bars before the first validation row
            tr_idx = np.nonzero(pos[:v0] < pos[v0] - purge)[0]
            va_idx = np.arange(v0, v1)
            if len(tr_idx) < 200 or len(va_idx) < 100:
                continue
            if len(np.unique(y[tr_idx])) < 2 or len(np.unique(y[va_idx])) < 2:
                continue
            m = OffsetLogistic(lam=lam, fit_beta=True).fit(
                X[tr_idx], y[tr_idx], w[tr_idx], offset[tr_idx])
            p = m.predict_proba(X[va_idx], offset[va_idx])
            lls.append(weighted_logloss(y[va_idx], p, w[va_idx]))
        if lls and np.mean(lls) < best_ll:
            best_ll, best = float(np.mean(lls)), lam
    return best


# --------------------------------------------------------------------------
# gradient boosting -- robustness only, never a discovery path (spec 6.3)
# --------------------------------------------------------------------------

def fit_boosted(X_tr, y_tr, w_tr, off_tr, X_te, y_te, w_te, off_te,
                kind: str = "catboost", seed: int = 0):
    """CatBoost (or XGBoost) with the offset as baseline.

    Its reduced model is the offset plus a fitted scalar bias, trained with
    identical weights and folds, so dLL means the same thing on both sides.
    """
    # reduced side: offset + scalar bias, same as the logistic's reduced model
    red = OffsetLogistic(lam=1.0, fit_beta=False).fit(X_tr, y_tr, w_tr, off_tr)
    ll_red = weighted_logloss(y_te, red.predict_proba(X_te, off_te), w_te)

    if kind == "catboost":
        from catboost import CatBoostClassifier, Pool
        tr = Pool(X_tr, y_tr, weight=w_tr, baseline=off_tr)
        te = Pool(X_te, y_te, weight=w_te, baseline=off_te)
        m = CatBoostClassifier(
            iterations=300, depth=4, learning_rate=0.03, l2_leaf_reg=10.0,
            loss_function="Logloss", random_seed=seed, verbose=False,
            allow_writing_files=False,
        )
        # No eval_set: with one, CatBoost defaults to use_best_model=True and
        # picks the tree count on the TEST fold, which flatters the test dLL.
        m.fit(tr)
        raw = m.predict(te, prediction_type="RawFormulaVal")
        p_full = expit(raw)
    else:
        import xgboost as xgb
        dtr = xgb.DMatrix(X_tr, label=y_tr, weight=w_tr, base_margin=off_tr)
        dte = xgb.DMatrix(X_te, label=y_te, weight=w_te, base_margin=off_te)
        params = {"objective": "binary:logistic", "eta": 0.03, "max_depth": 3,
                  "lambda": 10.0, "subsample": 0.8, "colsample_bytree": 0.8,
                  "seed": seed, "verbosity": 0}
        m = xgb.train(params, dtr, num_boost_round=300)
        p_full = m.predict(dte)

    ll_full = weighted_logloss(y_te, p_full, w_te)
    p_red_te = red.predict_proba(X_te, off_te)
    return {"ll_reduced": ll_red, "ll_full": ll_full, "dLL": ll_red - ll_full,
            "d_obs": per_obs_loss(y_te, p_red_te) - per_obs_loss(y_te, p_full),
            "p_full": p_full}
