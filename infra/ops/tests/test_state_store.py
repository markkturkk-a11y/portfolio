import state_store


def test_load_state_returns_default_when_file_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", tmp_path)
    result = state_store.load_state(12345)
    assert result == {"running_pnl": 0.0, "open_trades": {}}


def test_set_and_pop_open_trade_round_trips(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", tmp_path)
    state_store.set_open_trade(12345, ticket=999, message_id=42, chat_id=-100123)

    reloaded = state_store.load_state(12345)
    assert reloaded["open_trades"]["999"] == {"message_id": 42, "chat_id": -100123}

    popped = state_store.pop_open_trade(12345, ticket=999)
    assert popped == {"message_id": 42, "chat_id": -100123}
    assert state_store.load_state(12345)["open_trades"] == {}


def test_pop_open_trade_missing_ticket_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", tmp_path)
    assert state_store.pop_open_trade(12345, ticket=1) is None


def test_add_realized_pnl_accumulates_across_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", tmp_path)
    total1 = state_store.add_realized_pnl(12345, 130.0)
    assert total1 == 130.0
    total2 = state_store.add_realized_pnl(12345, -20.0)
    assert total2 == 110.0


def test_save_state_writes_atomically_no_leftover_tmp_file(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", tmp_path)
    state_store.save_state(12345, {"running_pnl": 5.0, "open_trades": {}})
    assert not (tmp_path / "telegram_12345.json.tmp").exists()
    assert (tmp_path / "telegram_12345.json").exists()


def test_different_accounts_use_separate_files(tmp_path, monkeypatch):
    monkeypatch.setattr(state_store, "STATE_DIR", tmp_path)
    state_store.add_realized_pnl(111, 50.0)
    state_store.add_realized_pnl(222, 75.0)
    assert state_store.load_state(111)["running_pnl"] == 50.0
    assert state_store.load_state(222)["running_pnl"] == 75.0
