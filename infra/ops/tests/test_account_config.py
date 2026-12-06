import json

import pytest

import account_config


def test_get_account_label_returns_login_str_when_file_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(account_config, "ACCOUNT_NAMES_PATH", tmp_path / "account_names.json")
    assert account_config.get_account_label(12345678) == "12345678"


def test_get_account_label_uses_mapping_when_present(tmp_path, monkeypatch):
    path = tmp_path / "account_names.json"
    path.write_text(json.dumps({"12345678": "Demo account"}), encoding="utf-8")
    monkeypatch.setattr(account_config, "ACCOUNT_NAMES_PATH", path)
    assert account_config.get_account_label(12345678) == "Demo account"


def test_get_account_label_falls_back_for_unmapped_login(tmp_path, monkeypatch):
    path = tmp_path / "account_names.json"
    path.write_text(json.dumps({"12345678": "Demo account"}), encoding="utf-8")
    monkeypatch.setattr(account_config, "ACCOUNT_NAMES_PATH", path)
    assert account_config.get_account_label(555) == "555"


def test_get_telegram_credentials_reads_env_vars(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "abc123")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100987")
    assert account_config.get_telegram_credentials() == ("abc123", "-100987")


def test_get_telegram_credentials_raises_when_missing(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    with pytest.raises(account_config.TelegramConfigError):
        account_config.get_telegram_credentials()
