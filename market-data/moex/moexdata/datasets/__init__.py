"""Dataset registry. Importing this package imports every module in it, and each module registers its datasets
with @register -- adding a dataset = adding a module, no list to edit here."""
import importlib
import logging
import pkgutil

from .base import REGISTRY, Ctx, Dataset, register  # noqa: F401

_log = logging.getLogger("moexdata.datasets")

for _m in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
    if _m.name.startswith("_") or _m.name == "base":
        continue
    try:
        importlib.import_module(f"{__name__}.{_m.name}")
    except Exception as _e:   # a broken module must not take the whole collector down
        _log.error("dataset module %s failed to import: %r", _m.name, _e)
