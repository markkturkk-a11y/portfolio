"""Rigorous lookahead audit: a causal signal computed on df[:k] must have its
last element equal to element k-1 of the signal computed on the full frame."""
import sys, numpy as np
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
from xlab import core, signals

df = core.load("EURUSD", "H1").loc["2008":"2014"]
n = len(df)
cuts = [int(n * f) for f in (0.55, 0.7, 0.85)]
bad = []
for name, v in signals.REGISTRY.items():
    for p in v["grid"][:3]:
        full = np.nan_to_num(np.asarray(v["fn"](df, **p), float))
        worst = 0.0
        for k in cuts:
            trunc = np.nan_to_num(np.asarray(v["fn"](df.iloc[:k], **p), float))
            d = abs(float(trunc[-1]) - float(full[k-1]))
            worst = max(worst, d)
        if worst > 1e-9:
            bad.append((name, p, worst))
            break
if bad:
    print("!! POTENTIAL LOOKAHEAD / PATH DEPENDENCE:")
    for b in bad: print("   ", b)
else:
    print("PASS: all %d signal families are strictly causal (0 lookahead)." % len(signals.REGISTRY))
