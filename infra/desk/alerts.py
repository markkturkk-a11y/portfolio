"""Desk alerts: always logs/alerts.csv, plus Telegram if it is configured.

Telegram (for the "check once a month" mode it MUST be set up):
  1. In Telegram, find @BotFather -> /newbot -> get a token.
  2. Send your bot any message, then open
     https://api.telegram.org/bot<TOKEN>/getUpdates and take chat.id.
  3. Add these lines to ../bybit_demo.env:
       TELEGRAM_BOT_TOKEN=123456:ABC...
       TELEGRAM_CHAT_ID=123456789
Without these lines, alerts are just written to the file and the console.
"""
from __future__ import annotations

import csv
import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOGS = HERE / "logs"
ENV = HERE / "bybit_demo.env"
if not ENV.exists():
    ENV = HERE.parent / "bybit_demo.env"

_creds = {}
try:
    for _line in ENV.read_text(encoding="utf-8-sig").splitlines():
        if "=" in _line and not _line.strip().startswith("#"):
            k, v = _line.split("=", 1)
            _creds[k.strip()] = v.strip()
except Exception:
    pass
TOKEN = _creds.get("TELEGRAM_BOT_TOKEN", "")
CHAT = _creds.get("TELEGRAM_CHAT_ID", "")
# several recipients: TELEGRAM_CHAT_IDS=111,222 (the main one is added automatically)
_extra = _creds.get("TELEGRAM_CHAT_IDS", "")
CHATS = [c.strip() for c in _extra.split(",") if c.strip()]
if CHAT and CHAT not in CHATS:
    CHATS.insert(0, CHAT)


def _telegram(text: str) -> bool:
    if not TOKEN or not CHATS:
        return False
    ok_any = False
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    for chat in CHATS:
        try:
            data = urllib.parse.urlencode(
                {"chat_id": chat, "text": text[:4000]}).encode()
            with urllib.request.urlopen(
                    urllib.request.Request(url, data=data), timeout=15) as r:
                ok_any = json.load(r).get("ok", False) or ok_any
        except Exception:
            pass
    return ok_any


def notify(text: str) -> bool:
    """Informational message to Telegram (not written to alerts.csv).
    For trade events and the tracker's periodic summaries."""
    return _telegram(text)


def notify_photo(png: bytes, caption: str = "") -> bool:
    """Send a PNG image to Telegram with a caption (multipart). Returns False
    on failure; the calling code then sends plain text as a fallback."""
    if not TOKEN or not CHATS:
        return False
    boundary = "----alphadeskBOUNDARY7f3a2c"

    def field(name, val):
        return (f"--{boundary}\r\nContent-Disposition: form-data; "
                f'name="{name}"\r\n\r\n{val}\r\n').encode()

    ok_any = False
    url = f"https://api.telegram.org/bot{TOKEN}/sendPhoto"
    for chat in CHATS:
        try:
            body = field("chat_id", chat) + field("caption", caption[:1024])
            body += (f"--{boundary}\r\nContent-Disposition: form-data; "
                     f'name="photo"; filename="chart.png"\r\n'
                     f"Content-Type: image/png\r\n\r\n").encode()
            body += png + f"\r\n--{boundary}--\r\n".encode()
            req = urllib.request.Request(
                url, data=body,
                headers={"Content-Type":
                         f"multipart/form-data; boundary={boundary}"})
            with urllib.request.urlopen(req, timeout=20) as r:
                ok_any = json.load(r).get("ok", False) or ok_any
        except Exception:
            pass
    return ok_any


TG_COOLDOWN_S = 6 * 3600           # the same WARN goes to TG at most once per 6h
_TG_STATE = LOGS / ".alert_tg_state.json"


def _tg_allowed(source: str, msg: str, now) -> bool:
    """Telegram throttling: suppresses a repeat of an identical (source,msg) within
    COOLDOWN, so the same warning does not spam every audit. A change of text
    (e.g. a new orphan symbol) = a new key -> the alert goes through again."""
    import hashlib
    key = hashlib.md5(f"{source}|{msg}".encode("utf-8")).hexdigest()
    ep = now.timestamp()
    st = {}
    try:
        st = json.loads(_TG_STATE.read_text())
    except Exception:
        pass
    if ep - st.get(key, 0) < TG_COOLDOWN_S:
        return False
    st[key] = ep
    st = {k: v for k, v in st.items() if ep - v < TG_COOLDOWN_S * 4}
    try:
        LOGS.mkdir(exist_ok=True)
        tmp = _TG_STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st))
        tmp.replace(_TG_STATE)
    except Exception:
        pass
    return True


def alert(level: str, source: str, msg: str) -> None:
    """level: INFO / WARN / CRITICAL."""
    now = datetime.now(timezone.utc)
    LOGS.mkdir(exist_ok=True)
    f = LOGS / "alerts.csv"
    new = not f.exists()
    with f.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["ts", "level", "source", "msg"])
        w.writerow([now.isoformat(timespec="seconds"), level, source, msg])
    # CRITICAL (kill-switch) is ALWAYS sent; WARN is throttled against spam
    sent = False
    if level == "CRITICAL":
        sent = _telegram(f"[{level}] ALPHA_DESK {source}\n{msg}")
    elif level == "WARN" and _tg_allowed(source, msg, now):
        sent = _telegram(f"[{level}] ALPHA_DESK {source}\n{msg}")
    print(f"[alert:{level}] {source}: {msg}"
          f"{' (tg ok)' if sent else ''}", flush=True)
