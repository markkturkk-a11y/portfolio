import textwrap, pytest, pandas as pd
from feature_lab.contract import validate_meta, load_feature, validate_output

def test_validate_meta_accepts_good():
    validate_meta({"name": "f", "kind": "continuous", "warmup": 20, "seed": None})

@pytest.mark.parametrize("meta", [
    {"name": "f", "kind": "bogus", "warmup": 1, "seed": None},   # bad kind
    {"name": "f", "kind": "continuous", "warmup": -1, "seed": None},  # bad warmup
    {"kind": "continuous", "warmup": 1, "seed": None},           # missing name
    {"name": "f", "kind": "continuous", "warmup": 1},             # missing seed
    {"name": 123, "kind": "continuous", "warmup": 1, "seed": None},  # non-str name
])
def test_validate_meta_rejects_bad(meta):
    with pytest.raises(ValueError):
        validate_meta(meta)

def test_load_feature(tmp_path):
    mod = tmp_path / "feat.py"
    mod.write_text(textwrap.dedent('''
        META = {"name": "cl", "kind": "continuous", "warmup": 1, "seed": None}
        def compute(df):
            return df["close"].diff()
    '''))
    feat = load_feature(str(mod))
    assert feat.name == "cl" and feat.kind == "continuous"

def test_validate_output_rejects_misaligned():
    df = pd.DataFrame({"close": [1, 2, 3]})
    with pytest.raises(ValueError):
        validate_output(df, pd.Series([1, 2]))  # wrong length
