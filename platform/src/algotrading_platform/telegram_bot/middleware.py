"""Whitelist by tg user_id."""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

log = logging.getLogger(__name__)


def _parse_admins() -> set[int]:
    raw = os.environ.get("TG_ADMINS", "")
    return {int(x.strip()) for x in raw.split(",") if x.strip()}


class WhitelistMiddleware(BaseMiddleware):
    def __init__(self, session_factory):
        self._admins = _parse_admins()
        self._session_factory = session_factory

    async def __call__(self, handler, event: TelegramObject, data):
        user = None
        if isinstance(event, (Message, CallbackQuery)):
            user = event.from_user
        if user is None:
            return await handler(event, data)
        if user.id not in self._admins:
            log.warning("access denied for tg_id=%s", user.id)
            try:
                with self._session_factory() as s:
                    from algotrading_platform.persistence.models import AuditLog
                    s.add(
                        AuditLog(
                            ts=datetime.now(UTC),
                            actor_tg_id=user.id,
                            action="access_denied",
                            payload={"text": getattr(event, "text", None)},
                        )
                    )
                    s.commit()
            except Exception:
                log.exception("audit_log write failed")
            if isinstance(event, Message):
                await event.answer("⛔ access denied")
            return None
        return await handler(event, data)
