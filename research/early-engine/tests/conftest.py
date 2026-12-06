"""Test helpers added for the public copy.

1. Puts src/ on the import path, so the tests run without installing the package.
2. experiment/runner.py imports the Chronos model wrapper, which imports torch and
   chronos-forecasting at import time. The tests never load the model, so if those
   packages are missing, small stand-in modules are registered instead of downloading
   about a gigabyte of dependencies. With the real packages installed, they are used.
"""

import importlib.util
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

if importlib.util.find_spec("torch") is None:
    torch_stub = types.ModuleType("torch")
    torch_stub.backends = types.SimpleNamespace(mps=types.SimpleNamespace(is_available=lambda: False))
    torch_stub.cuda = types.SimpleNamespace(is_available=lambda: False)
    sys.modules["torch"] = torch_stub

if importlib.util.find_spec("chronos") is None:
    chronos_stub = types.ModuleType("chronos")

    class BaseChronosPipeline:  # never instantiated by the tests
        @classmethod
        def from_pretrained(cls, *args, **kwargs):
            raise RuntimeError("chronos-forecasting is not installed")

    chronos_stub.BaseChronosPipeline = BaseChronosPipeline
    sys.modules["chronos"] = chronos_stub
