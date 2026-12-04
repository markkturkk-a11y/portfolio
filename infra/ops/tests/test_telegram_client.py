import pytest

import telegram_client


class FakeResponse:
    def __init__(self, ok, payload):
        self.ok = ok
        self._payload = payload

    def json(self):
        return self._payload


def test_send_photo_returns_message_id(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")

    def fake_post(url, data, files, timeout):
        assert "tok" in url
        assert data["chat_id"] == "-100"
        assert data["caption"] == "hello"
        assert "reply_to_message_id" not in data
        return FakeResponse(True, {"ok": True, "result": {"message_id": 555}})

    monkeypatch.setattr(telegram_client.requests, "post", fake_post)
    message_id = telegram_client.send_photo(b"pngbytes", "hello")
    assert message_id == 555


def test_send_photo_includes_reply_to_message_id_when_given(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    captured = {}

    def fake_post(url, data, files, timeout):
        captured.update(data)
        return FakeResponse(True, {"ok": True, "result": {"message_id": 556}})

    monkeypatch.setattr(telegram_client.requests, "post", fake_post)
    telegram_client.send_photo(b"pngbytes", "hello", reply_to_message_id=555)
    assert captured["reply_to_message_id"] == 555


def test_send_photo_raises_telegram_error_on_api_failure(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")

    def fake_post(url, data, files, timeout):
        return FakeResponse(False, {"ok": False, "description": "Bad Request"})

    monkeypatch.setattr(telegram_client.requests, "post", fake_post)
    with pytest.raises(telegram_client.TelegramError):
        telegram_client.send_photo(b"pngbytes", "hello")


def test_chunk_text_under_limit_returns_single_chunk():
    text = "short text"
    assert telegram_client._chunk_text(text, max_len=100) == [text]


def test_chunk_text_splits_at_line_boundaries():
    text = "line one\nline two\nline three"
    chunks = telegram_client._chunk_text(text, max_len=18)
    assert all(len(c) <= 18 for c in chunks)
    assert "\n".join(chunks) == text


def test_chunk_text_never_splits_a_line_mid_line():
    text = "aaaa\nbbbb\ncccc\ndddd"
    chunks = telegram_client._chunk_text(text, max_len=9)
    for chunk in chunks:
        for line in chunk.split("\n"):
            assert line in ("aaaa", "bbbb", "cccc", "dddd")
    assert "\n".join(chunks) == text


def test_chunk_text_hard_splits_a_single_line_longer_than_limit():
    text = "a" * 25
    chunks = telegram_client._chunk_text(text, max_len=10)
    assert all(len(c) <= 10 for c in chunks)
    assert "".join(chunks) == text


@pytest.mark.parametrize(
    "text",
    [
        "\naaaaa\nbbbbb\nccccc",
        "aaaaaa\n\nbbbbb\nccccc",
        "xxxxxx\n\n\nyyyyy",
    ],
)
def test_chunk_text_preserves_blank_lines(text):
    chunks = telegram_client._chunk_text(text, max_len=6)
    assert all(len(c) <= 6 for c in chunks)
    assert "\n".join(chunks) == text


def test_send_message_sends_single_chunk_and_returns_message_id(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    captured = []

    def fake_post(url, data, timeout):
        captured.append(data)
        return FakeResponse(True, {"ok": True, "result": {"message_id": 701}})

    monkeypatch.setattr(telegram_client.requests, "post", fake_post)
    message_ids = telegram_client.send_message("hello world")

    assert message_ids == [701]
    assert captured == [{"chat_id": "-100", "text": "hello world"}]


def test_send_message_splits_long_text_into_multiple_calls(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    long_text = "\n".join(["line"] * 2000)
    captured = []

    def fake_post(url, data, timeout):
        captured.append(data)
        return FakeResponse(True, {"ok": True, "result": {"message_id": 700 + len(captured)}})

    monkeypatch.setattr(telegram_client.requests, "post", fake_post)
    message_ids = telegram_client.send_message(long_text)

    assert len(captured) > 1
    assert len(message_ids) == len(captured)
    assert all(len(c["text"]) <= 4096 for c in captured)
    assert "\n".join(c["text"] for c in captured) == long_text
