"""Fernet encryption of credentials (MT5 and Bybit).

The key is taken from `ALGOPLAT_CREDS_KEY`, falling back to the legacy `MT5_CREDS_KEY`
(base64, 32 bytes). One key encrypts the credentials of all adapters.
"""

from __future__ import annotations

import os

from cryptography.fernet import Fernet


def generate_key() -> bytes:
    """Generate a new key. Use by hand:
    `python -c 'from algotrading_platform.control_plane.creds import generate_key; print(generate_key().decode())'`.
    """
    return Fernet.generate_key()


class CredsCipher:
    def __init__(self, key: bytes | str):
        if isinstance(key, str):
            key = key.encode()
        self._f = Fernet(key)

    @classmethod
    def from_env(cls) -> CredsCipher:
        key = os.environ.get("ALGOPLAT_CREDS_KEY") or os.environ.get("MT5_CREDS_KEY")
        if not key:
            raise RuntimeError(
                "ALGOPLAT_CREDS_KEY (or legacy MT5_CREDS_KEY) env var is required for live runtime"
            )
        return cls(key)

    def encrypt(self, plain: str) -> bytes:
        return self._f.encrypt(plain.encode("utf-8"))

    def decrypt(self, blob: bytes) -> str:
        return self._f.decrypt(blob).decode("utf-8")
