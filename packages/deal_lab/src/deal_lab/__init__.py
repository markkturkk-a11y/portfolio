"""deal_lab -- an instrument for deciding whether a trading edge is real.

It is built to be able to return "no" credibly. That sounds modest and is the
whole point: a pipeline that can only report discoveries is not a measurement
device, and every safeguard here exists to close a specific way the answer
could be faked.

    from deal_lab import Dataset, Study

    ds = [Dataset(entry=h1, path=m10, symbol="SBER")]   # ts tz-aware, bar open
    st = Study(ds, workdir="runs")
    st.carve_holdout(months=12)   # BEFORE anything is measured
    st.correlation_structure()    # how many INDEPENDENT instruments, really
    st.calibrate()                # GATE: reads zero on nothing, finds a planted effect
    cells = st.phase0()           # the measurement (refuses without calibrate)
    st.verdict(cells)

What each device defends against:

    symmetric barriers, resolved-only    geometry explaining the label
    dLL reduced-vs-full, same intercept  crediting recalibration to features
    fill at the next path-bar open       a directional half-bar execution leak
    purge + embargo                      training labels reaching into the test
    average-uniqueness weights           overlapping labels posing as independent
    block bootstrap, widest gates        overconfident intervals on a 1-3pp effect
    per-cell empirical null              a nominal p-value that misfires
    power curve                          mistaking a blind instrument for absence
    controls given to BOTH models        drift and selection posing as skill
    hold-out locked in code              looking twice at the confirmation data
"""
from . import audit, ev, features, features_amp, labeller, models, phase0, power, validation
from .data import DataError, Dataset, DataWarning, Holdout, HoldoutViolation
from .ev import CostModel
from .labeller import LabelTables, build_tables, label_cell
from .power import Calibration, calibrate, signflip_market, synthetic_market
from .study import DEFAULT_CELLS, CalibrationRequired, Study

__version__ = "1.1.0"
__all__ = [
    # data and hold-out
    "Dataset", "DataError", "DataWarning", "Holdout", "HoldoutViolation",
    # the driver
    "Study", "DEFAULT_CELLS", "CalibrationRequired",
    # building blocks
    "LabelTables", "build_tables", "label_cell",
    "Calibration", "calibrate", "signflip_market", "synthetic_market",
    "CostModel",
    # modules
    "audit", "ev", "features", "features_amp", "labeller", "models", "phase0",
    "power", "validation",
    "__version__",
]
