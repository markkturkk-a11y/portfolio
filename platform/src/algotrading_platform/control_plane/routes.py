"""Control plane endpoints."""

from __future__ import annotations

import logging
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from algotrading_platform.config.loader import config_hash, load_config_from_string
from algotrading_platform.control_plane.account_manager import NoAccountsAvailable
from algotrading_platform.control_plane.auth import bearer_auth
from algotrading_platform.persistence.models import Run

log = logging.getLogger(__name__)


class SubmitBody(BaseModel):
    config_yaml: str
    duration_hours: int


def build_router(deps) -> APIRouter:
    r = APIRouter(dependencies=[Depends(bearer_auth)])

    @r.post("/runs", status_code=201)
    def submit_run(body: SubmitBody):
        try:
            cfg = load_config_from_string(body.config_yaml)
            cfg_dict = yaml.safe_load(body.config_yaml)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"invalid config: {e}") from e

        run_id = uuid.uuid4()
        with deps.session_factory() as s:
            try:
                account = deps.account_manager.acquire(s, run_id)
            except NoAccountsAvailable as e:
                raise HTTPException(status_code=503, detail="no free MT5 accounts") from e

            run = Run(
                run_id=run_id,
                config_yaml=cfg_dict,
                config_hash=config_hash(cfg),
                strategy_name=cfg.strategy.name or cfg.strategy.class_ or "unknown",
                strategy_sha=cfg.strategy.git_sha,
                ml_weights_uri=(cfg.ml.s3_weights if cfg.ml and cfg.ml.s3_weights else None),
                symbol=cfg.data.symbol,
                timeframes=list(cfg.data.timeframes),
                mode="live",
                mt5_account_id=account.account_id,
                started_at=datetime.now(UTC),
                status="starting",
                starting_balance=cfg.venue.starting_balance,
            )
            s.add(run)
            s.commit()

        try:
            deps.runner_manager.spawn(run_id)
        except RuntimeError as e:
            with deps.session_factory() as s:
                deps.account_manager.release(s, run_id)
                s.commit()
            raise HTTPException(status_code=503, detail=str(e)) from e

        return {"run_id": str(run_id)}

    @r.get("/runs")
    def list_runs():
        with deps.session_factory() as s:
            cutoff = datetime.now(UTC) - timedelta(days=30)
            rows = (
                s.execute(select(Run).where(Run.started_at >= cutoff).order_by(Run.started_at.desc()))
                .scalars()
                .all()
            )
            return [
                {
                    "run_id": str(row.run_id),
                    "status": row.status,
                    "strategy_name": row.strategy_name,
                    "symbol": row.symbol,
                    "mt5_account_id": row.mt5_account_id,
                    "started_at": row.started_at.isoformat() if row.started_at else None,
                    "ended_at": row.ended_at.isoformat() if row.ended_at else None,
                }
                for row in rows
            ]

    @r.get("/runs/{run_id}")
    def get_run(run_id: uuid.UUID):
        with deps.session_factory() as s:
            row = s.get(Run, run_id)
            if row is None:
                raise HTTPException(status_code=404, detail="run not found")
            return {
                "run_id": str(row.run_id),
                "status": row.status,
                "strategy_name": row.strategy_name,
                "symbol": row.symbol,
                "mt5_account_id": row.mt5_account_id,
                "started_at": row.started_at.isoformat() if row.started_at else None,
                "ended_at": row.ended_at.isoformat() if row.ended_at else None,
                "last_heartbeat_at": row.last_heartbeat_at.isoformat() if row.last_heartbeat_at else None,
                "stop_reason": row.stop_reason,
                "metrics": row.metrics,
            }

    @r.post("/runs/{run_id}/stop", status_code=202)
    def stop_run(run_id: uuid.UUID):
        graceful = deps.runner_manager.stop(run_id, timeout=30)
        with deps.session_factory() as s:
            row = s.get(Run, run_id)
            if row is not None:
                row.status = "stopped" if graceful else "killed"
                row.ended_at = datetime.now(UTC)
                row.stop_reason = "manual" if graceful else "kill_timeout"
            deps.account_manager.release(s, run_id)
            s.commit()
        return {"graceful": graceful}

    @r.post("/runs/stop_all", status_code=202)
    def stop_all():
        stopped = deps.runner_manager.stop_all(timeout=30)
        with deps.session_factory() as s:
            for rid in stopped:
                row = s.get(Run, rid)
                if row is not None and row.status == "running":
                    row.status = "stopped"
                    row.ended_at = datetime.now(UTC)
                    row.stop_reason = "stop_all"
                deps.account_manager.release(s, rid)
            s.commit()
        return {"stopped": [str(x) for x in stopped]}

    @r.post("/runs/{run_id}/flatten", status_code=202)
    def flatten(run_id: uuid.UUID):
        from algotrading_platform.control_plane.flatten import flatten_positions

        with deps.session_factory() as s:
            account = deps.account_manager.get_for_run(s, run_id)
            if account is None:
                raise HTTPException(status_code=404, detail="run has no MT5 account")
        n_closed = flatten_positions(account)
        return {"positions_closed": n_closed}

    @r.get("/runs/{run_id}/logs")
    def logs(run_id: uuid.UUID, lines: int = 200):
        log_path = Path(deps.runner_manager._logs_dir) / f"{run_id}.log"
        if not log_path.exists():
            raise HTTPException(status_code=404, detail="no log file")
        out = subprocess.run(
            ["tail", "-n", str(lines), str(log_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        return {"lines": out.stdout.splitlines()}

    return r
