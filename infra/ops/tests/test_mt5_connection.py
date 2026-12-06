import json
from types import SimpleNamespace

import mt5_connection


def _fake_mt5(initialize_return=True):
    calls = []

    def fake_initialize(**kwargs):
        calls.append(kwargs)
        return initialize_return

    return SimpleNamespace(initialize=fake_initialize), calls


def test_no_config_file_calls_initialize_with_no_args(tmp_path, monkeypatch):
    monkeypatch.setattr(mt5_connection, "CONFIG_DIR", tmp_path)
    fake, calls = _fake_mt5()
    monkeypatch.setattr(mt5_connection, "mt5", fake)

    result = mt5_connection.initialize_from_env("Rules")

    assert result is True
    assert calls == [{}]


def test_terminal_path_only_passes_path_kwarg(tmp_path, monkeypatch):
    monkeypatch.setattr(mt5_connection, "CONFIG_DIR", tmp_path)
    (tmp_path / "mt5_account_XGB.json").write_text(
        json.dumps({"terminal_path": r"C:\MT5-XGB\terminal64.exe"}), encoding="utf-8"
    )
    fake, calls = _fake_mt5()
    monkeypatch.setattr(mt5_connection, "mt5", fake)

    result = mt5_connection.initialize_from_env("XGB")

    assert result is True
    assert calls == [{"path": r"C:\MT5-XGB\terminal64.exe"}]


def test_path_and_full_login_passes_all_kwargs(tmp_path, monkeypatch):
    monkeypatch.setattr(mt5_connection, "CONFIG_DIR", tmp_path)
    (tmp_path / "mt5_account_Chronos.json").write_text(
        json.dumps({
            "terminal_path": r"C:\MT5-Chronos\terminal64.exe",
            "login": 12345678,
            "password": "hunter2",
            "server": "Broker-Live",
        }),
        encoding="utf-8",
    )
    fake, calls = _fake_mt5()
    monkeypatch.setattr(mt5_connection, "mt5", fake)

    result = mt5_connection.initialize_from_env("Chronos")

    assert result is True
    assert calls == [{
        "path": r"C:\MT5-Chronos\terminal64.exe",
        "login": 12345678,
        "password": "hunter2",
        "server": "Broker-Live",
    }]


def test_login_without_path_omits_path_kwarg(tmp_path, monkeypatch):
    monkeypatch.setattr(mt5_connection, "CONFIG_DIR", tmp_path)
    (tmp_path / "mt5_account_Rules.json").write_text(
        json.dumps({"login": 111, "password": "pw", "server": "Srv"}), encoding="utf-8"
    )
    fake, calls = _fake_mt5()
    monkeypatch.setattr(mt5_connection, "mt5", fake)

    result = mt5_connection.initialize_from_env("Rules")

    assert result is True
    assert calls == [{"login": 111, "password": "pw", "server": "Srv"}]


def test_partial_login_fields_refuses_to_connect(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mt5_connection, "CONFIG_DIR", tmp_path)
    (tmp_path / "mt5_account_XGB.json").write_text(
        json.dumps({"login": 111, "server": "Srv"}), encoding="utf-8"
    )
    fake, calls = _fake_mt5()
    monkeypatch.setattr(mt5_connection, "mt5", fake)

    result = mt5_connection.initialize_from_env("XGB")

    assert result is False
    assert calls == []
    captured = capsys.readouterr()
    assert "password" in captured.out.lower()


def test_empty_string_password_counts_as_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(mt5_connection, "CONFIG_DIR", tmp_path)
    (tmp_path / "mt5_account_XGB.json").write_text(
        json.dumps({"login": 111, "password": "", "server": "Srv"}), encoding="utf-8"
    )
    fake, calls = _fake_mt5()
    monkeypatch.setattr(mt5_connection, "mt5", fake)

    result = mt5_connection.initialize_from_env("XGB")

    assert result is False
    assert calls == []


def test_empty_config_file_behaves_like_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(mt5_connection, "CONFIG_DIR", tmp_path)
    (tmp_path / "mt5_account_Rules.json").write_text("{}", encoding="utf-8")
    fake, calls = _fake_mt5()
    monkeypatch.setattr(mt5_connection, "mt5", fake)

    result = mt5_connection.initialize_from_env("Rules")

    assert result is True
    assert calls == [{}]


def test_initialize_failure_propagates_return_value(tmp_path, monkeypatch):
    monkeypatch.setattr(mt5_connection, "CONFIG_DIR", tmp_path)
    fake, calls = _fake_mt5(initialize_return=False)
    monkeypatch.setattr(mt5_connection, "mt5", fake)

    result = mt5_connection.initialize_from_env("Rules")

    assert result is False
