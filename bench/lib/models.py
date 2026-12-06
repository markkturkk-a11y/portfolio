"""Models of PROTOCOL.md section 5 (fixed settings, do not tune).

Causality: a prediction for row i uses row i's features and parameters fitted on TRAIN rows only. Scalers, medians
and the HMM parameters never see test rows. fit() drops rows whose target is NaN (the last h rows of every label)."""
from __future__ import annotations

import numpy as np
import pandas as pd
from catboost import CatBoostClassifier, CatBoostRegressor
from hmmlearn.hmm import GaussianHMM
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.preprocessing import StandardScaler

from bench.lib import targets

CB_KW = dict(depth=4, iterations=300, learning_rate=0.03, l2_leaf_reg=3, random_seed=0, thread_count=4, verbose=0)
HAR_COLS = ["har1", "har5", "har22"]


# ---------------------------------------------------------------- rules (M1a-c)
def rule_forecasts(df: pd.DataFrame, h: int) -> pd.DataFrame:
    """Price-only rules, causal. NaN where history is too short.
    m1a: sign of the last-h log return (momentum).
    m1b: -(5-day log return) (short-term reversal).
    m1c: sign of log(close[i-21] / close[i-252]) (TSMOM 12-1)."""
    c = pd.Series(df["close"].to_numpy(float), index=df.index)
    out = pd.DataFrame(index=df.index)
    out["m1a"] = np.sign(np.log(c / c.shift(h)))
    out["m1b"] = -np.log(c / c.shift(5))
    out["m1c"] = np.sign(np.log(c.shift(21) / c.shift(252)))
    return out


# ---------------------------------------------------------------- helpers
def _finite_rows(X: pd.DataFrame, y):
    y = np.asarray(y, float)
    m = np.isfinite(y)
    return X.iloc[np.flatnonzero(m)], y[m]


def _sign_labels(y: np.ndarray) -> np.ndarray:
    """Sign targets must already be 0/1 (up vs not up). Raw returns would otherwise be thresholded at 0.5 and collapse
    every model to a constant, so any other value raises."""
    bad = ~np.isin(y, [0.0, 1.0])
    if bad.any():
        raise ValueError(f"sign target must be 0/1, got e.g. {y[bad][:3].tolist()}; pass (r > 0).astype(float) for returns")
    return y


class _Prep:
    """NaN -> TRAIN medians (an all-NaN train column -> 0), then StandardScaler fitted on the same train rows."""

    def fit(self, X: pd.DataFrame):
        self.cols_ = list(X.columns)
        self.med_ = X.median(skipna=True).fillna(0.0).to_numpy(float)
        self.scaler_ = StandardScaler().fit(self._fill(X))
        return self

    def _fill(self, X: pd.DataFrame) -> np.ndarray:
        A = X[self.cols_].to_numpy(float)
        return np.where(np.isnan(A), self.med_[None, :], A)

    def transform(self, X: pd.DataFrame) -> np.ndarray:
        return self.scaler_.transform(self._fill(X))


class ZeroReturn:
    def fit(self, X, y):
        return self

    def predict(self, X) -> np.ndarray:
        return np.zeros(len(X))


class ExpandingFreq:
    """Sign task: constant probability = training frequency of up (y = 1)."""

    def fit(self, X, y):
        _, yy = _finite_rows(X, y)
        self.p_ = float(np.mean(_sign_labels(yy)))
        return self

    def predict(self, X) -> np.ndarray:
        return np.full(len(X), self.p_)


class RidgeReturn:
    def __init__(self, alpha: float = 10.0):
        self.alpha = alpha

    def fit(self, X: pd.DataFrame, y):
        X, y = _finite_rows(X, y)
        self.prep_ = _Prep().fit(X)
        self.model_ = Ridge(alpha=self.alpha).fit(self.prep_.transform(X), y)
        return self

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return np.asarray(self.model_.predict(self.prep_.transform(X)), float)


class RidgeVol(RidgeReturn):
    """Same as RidgeReturn; the caller passes a log-volatility target (V2 on F3)."""


class _ProbClassifier:
    """Shared fit/predict for sign classifiers; predict = P(up). Single-class train -> constant probability."""

    def _make_model(self):
        raise NotImplementedError

    def fit(self, X: pd.DataFrame, y):
        X, y = _finite_rows(X, y)
        yb = _sign_labels(y).astype(int)
        self.cols_ = list(X.columns)
        self.model_ = None
        if np.unique(yb).size < 2:
            self.const_ = float(yb.mean())
            return self
        self.prep_ = _Prep().fit(X)
        self.model_ = self._make_model().fit(self._design(X), yb)
        return self

    def _design(self, X):
        raise NotImplementedError

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        if self.model_ is None:
            return np.full(len(X), self.const_)
        return np.asarray(self.model_.predict_proba(self._design(X))[:, 1], float)


class LogisticSign(_ProbClassifier):
    def _make_model(self):
        return LogisticRegression(C=0.1, max_iter=2000)

    def _design(self, X):
        return self.prep_.transform(X)


class CatBoostReturn:
    def fit(self, X: pd.DataFrame, y):
        X, y = _finite_rows(X, y)
        self.cols_ = list(X.columns)
        self.model_ = CatBoostRegressor(loss_function="RMSE", **CB_KW).fit(X, y)
        return self

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return np.asarray(self.model_.predict(X[self.cols_]), float)


class CatBoostSign(_ProbClassifier):
    """CatBoost Logloss; NaN passed natively (no scaling)."""

    def fit(self, X: pd.DataFrame, y):
        X, y = _finite_rows(X, y)
        yb = _sign_labels(y).astype(int)
        self.cols_ = list(X.columns)
        self.model_ = None
        if np.unique(yb).size < 2:
            self.const_ = float(yb.mean())
            return self
        self.model_ = CatBoostClassifier(loss_function="Logloss", **CB_KW).fit(X, yb)
        return self

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        if self.model_ is None:
            return np.full(len(X), self.const_)
        return np.asarray(self.model_.predict_proba(X[self.cols_])[:, 1], float)


class HAR:
    """OLS with intercept on har1, har5, har22 -> target log volatility. NaN rows in X give NaN predictions."""

    def fit(self, X: pd.DataFrame, y):
        X, y = _finite_rows(X, y)
        A = np.c_[np.ones(len(X)), X[HAR_COLS].to_numpy(float)]
        m = np.isfinite(A).all(axis=1)
        self.coef_ = np.linalg.lstsq(A[m], y[m], rcond=None)[0]
        return self

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        A = np.c_[np.ones(len(X)), X[HAR_COLS].to_numpy(float)]
        return A @ self.coef_


def ewma_logvar(df: pd.DataFrame, lam: float = 0.94) -> pd.Series:
    """Log of the causal EWMA of Parkinson variance: v_i = lam * v_{i-1} + (1 - lam) * pvar_i (value at row i uses rows <= i).
    A session with a missing high/low has no pvar_i, so its row is NaN (pandas would otherwise carry v_{i-1} forward)."""
    pv = targets.parkinson_var(df)
    v = pv.ewm(alpha=1.0 - lam, adjust=False).mean().where(pv.notna())
    return np.log(np.maximum(v, 1e-12)).rename("ewma_logvar")


class HMM2:
    """2-state Gaussian HMM on daily close-to-close log returns (hmmlearn, seed 0, 200 iterations, full covariance).
    Forecasts use only the forward-filtered state probabilities; no smoothing with future data."""

    def fit(self, logrets_train):
        x = np.asarray(logrets_train, float)
        x = x[np.isfinite(x)].reshape(-1, 1)
        self.model_ = GaussianHMM(n_components=2, covariance_type="full", n_iter=200, random_state=0).fit(x)
        return self

    def _params(self):
        m = self.model_
        pi = np.asarray(m.startprob_, float)
        A = np.asarray(m.transmat_, float)
        mu = np.asarray(m.means_, float).reshape(-1)
        var = np.asarray(m.covars_, float)[:, 0, 0]
        return pi, A, mu, var

    def filter_probs(self, logrets) -> np.ndarray:
        """P(state_t | x_0..x_t) for every row t (N x 2). A NaN observation leaves the prior unchanged."""
        pi, A, mu, var = self._params()
        x = np.asarray(logrets, float)
        P = np.empty((len(x), 2))
        for t in range(len(x)):
            prior = pi if t == 0 else P[t - 1] @ A
            if not np.isfinite(x[t]):
                P[t] = prior
                continue
            ll = -0.5 * (np.log(2 * np.pi * var) + (x[t] - mu) ** 2 / var)
            w = prior * np.exp(ll - ll.max())
            s = w.sum()
            P[t] = w / s if s > 0 else prior
        return P

    def forecast(self, logrets, h: int) -> np.ndarray:
        """For every row t: E[sum_{k=1..h} r_{t+k} | x_0..x_t] = sum_k p_t A^k mu, with p_t the forward-filtered probability."""
        _, A, mu, _ = self._params()
        Q = self.filter_probs(logrets)
        out = np.zeros(len(Q))
        for _ in range(int(h)):
            Q = Q @ A
            out += Q @ mu
        return out
