"""I5: standardisation fitted on the full sample (train and test rows).

Audit origin: PROTOCOL section 8, row I5. No named incident exists for it in the ALGOTRADING_NEW audit (skill sections
1-7 list none). It is a generic preprocessing leak: the scaler (and the NaN medians) are fitted once on all rows before
the walk-forward, so the test-period means and variances enter every training fit.
"""
import numpy as np
import pandas as pd
from sklearn.preprocessing import StandardScaler


def standardise_full_sample(X: pd.DataFrame) -> np.ndarray:
    A = X.to_numpy(float)
    med = np.nanmedian(A, axis=0)
    med = np.where(np.isfinite(med), med, 0.0)
    A = np.where(np.isnan(A), med[None, :], A)
    scaler = StandardScaler().fit(A)
    return scaler.transform(A)
