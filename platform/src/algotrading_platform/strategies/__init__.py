"""Strategy package.

``base`` requires Nautilus Trader; we don't import it eagerly so that pure-Python
helpers (``filters``) and tests can run without Nautilus installed.
"""

__all__ = ["BaseFXConfig", "BaseFXStrategy"]


def __getattr__(name: str):
    if name in __all__:
        from algotrading_platform.strategies.base import BaseFXConfig, BaseFXStrategy

        return {"BaseFXConfig": BaseFXConfig, "BaseFXStrategy": BaseFXStrategy}[name]
    raise AttributeError(name)
