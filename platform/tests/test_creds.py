import pytest
from cryptography.fernet import InvalidToken

from algotrading_platform.control_plane.creds import CredsCipher, generate_key


def test_round_trip():
    key = generate_key()
    c = CredsCipher(key)
    blob = c.encrypt("hunter2")
    assert isinstance(blob, bytes)
    assert blob != b"hunter2"
    assert c.decrypt(blob) == "hunter2"


def test_wrong_key_raises():
    blob = CredsCipher(generate_key()).encrypt("secret")
    with pytest.raises(InvalidToken):
        CredsCipher(generate_key()).decrypt(blob)


def test_from_env_missing(monkeypatch):
    monkeypatch.delenv("MT5_CREDS_KEY", raising=False)
    with pytest.raises(RuntimeError, match="MT5_CREDS_KEY"):
        CredsCipher.from_env()
