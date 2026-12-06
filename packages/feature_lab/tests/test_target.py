import numpy as np, pandas as pd
from feature_lab.target import forward_return

def test_forward_return_values():
    df = pd.DataFrame({"close": [100.0, 110.0, 121.0]})
    fr = forward_return(df, horizon=1)
    assert np.isclose(fr.iloc[0], np.log(110/100))
    assert np.isclose(fr.iloc[1], np.log(121/110))
    assert np.isnan(fr.iloc[2])            # no future bar

def test_forward_return_alignment(ohlcv):
    fr = forward_return(ohlcv, horizon=4)
    assert fr.index.equals(ohlcv.index)
    assert fr.iloc[-4:].isna().all()
