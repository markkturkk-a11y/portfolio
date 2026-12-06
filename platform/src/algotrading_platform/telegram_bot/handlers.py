"""Inbound commands: /list, /status, /stop, /stop_all, /flatten, /logs, /help."""

from __future__ import annotations

import logging
import os

import httpx
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

log = logging.getLogger(__name__)

router = Router()


def _cp_url() -> str:
    return os.environ.get("CP_URL", "http://control-plane:8080")


def _headers() -> dict[str, str]:
    tok = os.environ.get("CP_API_TOKEN", "")
    return {"Authorization": f"Bearer {tok}"}


@router.message(Command("help"))
async def help_cmd(m: Message):
    await m.answer(
        "/list — active runs\n"
        "/status <run_id> — details\n"
        "/stop <run_id> — graceful stop\n"
        "/stop_all — stop all\n"
        "/flatten <run_id> — close positions (without killing the runner)\n"
        "/logs <run_id> [N] — last N log lines\n"
    )


@router.message(Command("list"))
async def list_runs(m: Message):
    async with httpx.AsyncClient() as c:
        r = await c.get(f"{_cp_url()}/runs", headers=_headers(), timeout=10)
    if r.status_code != 200:
        await m.answer(f"❌ CP returned {r.status_code}: {r.text}")
        return
    rows = r.json()
    if not rows:
        await m.answer("no runs in last 30d")
        return
    lines = []
    for row in rows[:20]:
        lines.append(
            f"#run_{row['run_id'][:8]} `{row['status']}` {row['strategy_name']} {row['symbol']}"
        )
    await m.answer("\n".join(lines), parse_mode="Markdown")


@router.message(Command("status"))
async def status_cmd(m: Message):
    parts = (m.text or "").split()
    if len(parts) < 2:
        await m.answer("usage: /status <run_id>")
        return
    run_id = parts[1]
    async with httpx.AsyncClient() as c:
        r = await c.get(f"{_cp_url()}/runs/{run_id}", headers=_headers(), timeout=10)
    if r.status_code == 404:
        await m.answer("not found")
        return
    if r.status_code != 200:
        await m.answer(f"❌ {r.status_code}: {r.text}")
        return
    d = r.json()
    metrics = d.get("metrics") or {}
    await m.answer(
        f"#run_{run_id[:8]} `{d['status']}`\n"
        f"strategy: {d['strategy_name']}\nsymbol: {d['symbol']}\n"
        f"mt5_account: {d['mt5_account_id']}\n"
        f"started: {d['started_at']}\nended: {d.get('ended_at')}\n"
        f"stop_reason: {d.get('stop_reason')}\n"
        f"metrics: {metrics}",
        parse_mode="Markdown",
    )


@router.message(Command("stop"))
async def stop_cmd(m: Message):
    parts = (m.text or "").split()
    if len(parts) < 2:
        await m.answer("usage: /stop <run_id>")
        return
    run_id = parts[1]
    async with httpx.AsyncClient() as c:
        r = await c.post(f"{_cp_url()}/runs/{run_id}/stop", headers=_headers(), timeout=60)
    await m.answer(f"{r.status_code}: {r.text}")


@router.message(Command("stop_all"))
async def stop_all_cmd(m: Message):
    async with httpx.AsyncClient() as c:
        r = await c.post(f"{_cp_url()}/runs/stop_all", headers=_headers(), timeout=120)
    await m.answer(f"{r.status_code}: {r.text}")


@router.message(Command("flatten"))
async def flatten_cmd(m: Message):
    parts = (m.text or "").split()
    if len(parts) < 2:
        await m.answer("usage: /flatten <run_id>")
        return
    run_id = parts[1]
    async with httpx.AsyncClient() as c:
        r = await c.post(f"{_cp_url()}/runs/{run_id}/flatten", headers=_headers(), timeout=60)
    await m.answer(f"{r.status_code}: {r.text}")


@router.message(Command("logs"))
async def logs_cmd(m: Message):
    parts = (m.text or "").split()
    if len(parts) < 2:
        await m.answer("usage: /logs <run_id> [lines]")
        return
    run_id = parts[1]
    n = int(parts[2]) if len(parts) >= 3 else 100
    async with httpx.AsyncClient() as c:
        r = await c.get(
            f"{_cp_url()}/runs/{run_id}/logs?lines={n}",
            headers=_headers(),
            timeout=10,
        )
    if r.status_code != 200:
        await m.answer(f"❌ {r.status_code}: {r.text}")
        return
    lines = r.json().get("lines", [])
    text = "\n".join(lines)[-3500:]
    await m.answer(f"```\n{text}\n```", parse_mode="Markdown")
