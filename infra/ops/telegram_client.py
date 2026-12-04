"""Thin synchronous wrapper around the Telegram Bot API's sendPhoto call."""
from __future__ import annotations

import requests

import account_config

TELEGRAM_API_BASE = "https://api.telegram.org"
TELEGRAM_MESSAGE_LIMIT = 4096


class TelegramError(RuntimeError):
    pass


def send_photo(photo_bytes: bytes, caption: str, reply_to_message_id: int | None = None) -> int:
    """Send a photo with caption to the configured channel; returns the new message_id."""
    token, chat_id = account_config.get_telegram_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendPhoto"
    data = {"chat_id": chat_id, "caption": caption}
    if reply_to_message_id is not None:
        data["reply_to_message_id"] = reply_to_message_id
    files = {"photo": ("chart.png", photo_bytes, "image/png")}
    response = requests.post(url, data=data, files=files, timeout=30)
    payload = response.json()
    if not response.ok or not payload.get("ok"):
        raise TelegramError(f"Telegram sendPhoto failed: {payload}")
    return payload["result"]["message_id"]


def _chunk_text(text: str, max_len: int = TELEGRAM_MESSAGE_LIMIT) -> list[str]:
    """Split text into chunks <= max_len characters, breaking only at
    newlines. A single line longer than max_len is hard-split as a last
    resort.
    """
    if len(text) <= max_len:
        return [text]

    chunks = []
    current = ""
    started = False  # True once `current` holds real (possibly empty) chunk content
    for line in text.split("\n"):
        candidate = line if not started else current + "\n" + line
        if len(candidate) <= max_len:
            current = candidate
            started = True
            continue
        if started:
            chunks.append(current)
            current = ""
            started = False
        if len(line) <= max_len:
            current = line
            started = True
        else:
            for i in range(0, len(line), max_len):
                chunks.append(line[i:i + max_len])
            current = ""
            started = False
    if started:
        chunks.append(current)
    return chunks


def send_message(text: str) -> list[int]:
    """Send text to the configured channel, splitting into multiple
    messages if it exceeds Telegram's length limit; returns the resulting
    message_ids in order."""
    token, chat_id = account_config.get_telegram_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendMessage"
    message_ids = []
    for chunk in _chunk_text(text):
        response = requests.post(url, data={"chat_id": chat_id, "text": chunk}, timeout=30)
        payload = response.json()
        if not response.ok or not payload.get("ok"):
            raise TelegramError(f"Telegram sendMessage failed: {payload}")
        message_ids.append(payload["result"]["message_id"])
    return message_ids
