"""Runner process. Started by the control plane as
    python -m algotrading_platform.runners.live --run-id <uuid>

Flow:
1. Read Run(run_id) from Postgres → config + mt5_account_id
2. Resolve the MT5 account (host/port/creds via AccountManager)
3. Pull strategy .py and ML .pt from S3 (cached by sha256)
4. Import the strategy class
5. Create a TradingNode via create_docker_adapter, attach the strategy
6. heartbeat + duration timer
7. SIGTERM → close_all → finalize → exit
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.util
import logging
import os
import signal
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from algotrading_platform.config.loader import load_config_from_dict
from algotrading_platform.control_plane.account_manager import AccountManager
from algotrading_platform.control_plane.creds import CredsCipher
from algotrading_platform.persistence.event_sink import LiveEventSink
from algotrading_platform.persistence.models import Run
from algotrading_platform.persistence.s3 import S3Client, S3Uri

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _pull_s3_to_cache(s3: S3Client, uri: str, cache_dir: Path, ext: str) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    S3Uri.parse(uri)
    tmp = cache_dir / f"_tmp_{uuid.uuid4().hex}.{ext}"
    s3.download_file(uri, tmp)
    sha = _sha256(tmp)
    final = cache_dir / f"{sha}.{ext}"
    if final.exists():
        tmp.unlink()
    else:
        tmp.rename(final)
    return final


def _load_strategy_class(file_path: Path, class_name: str):
    spec = importlib.util.spec_from_file_location("user_strategy_module", str(file_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {file_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cls = getattr(mod, class_name, None)
    if cls is None:
        raise RuntimeError(f"class {class_name} not found in {file_path}")
    return cls, mod


class GracefulExit(Exception):
    pass


def _install_signal_handlers():
    def handler(signum, frame):
        log.warning("received signal %s, raising GracefulExit", signum)
        raise GracefulExit()

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)


def _sync_db_url() -> str:
    url = os.environ.get("DATABASE_URL", "sqlite:///:memory:")
    return url.replace("+asyncpg", "")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    run_id = uuid.UUID(args.run_id)

    _install_signal_handlers()

    engine = create_engine(_sync_db_url(), future=True)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    cipher = CredsCipher.from_env()
    account_mgr = AccountManager(cipher)

    import redis as redis_lib

    redis_url = os.environ.get("REDIS_URL", "redis://redis:6379/0")
    redis_client = redis_lib.from_url(redis_url)
    event_sink = LiveEventSink(redis_client)

    # 1. Load Run + reserved account (Bybit if configured, else MT5)
    with SessionLocal() as s:
        run = s.get(Run, run_id)
        if run is None:
            log.error("run %s not found", run_id)
            sys.exit(2)
        cfg_dict = run.config_yaml
        cfg = load_config_from_dict(cfg_dict)
        use_bybit = bool(cfg.live and cfg.live.bybit)
        account = None
        bybit_account = None
        if use_bybit:
            bybit_account = account_mgr.get_bybit_for_run(s, run_id)
            if bybit_account is None:
                log.error("no Bybit account reserved for run %s", run_id)
                sys.exit(2)
        else:
            account = account_mgr.get_for_run(s, run_id)
            if account is None:
                log.error("no MT5 account reserved for run %s", run_id)
                sys.exit(2)
        run.status = "running"
        s.commit()

    # 2. Pull strategy + weights from S3
    s3 = S3Client()
    cache_dir = Path(os.environ.get("ALGOPLAT_RUNNER_CACHE", "/runners_workspace/_cache"))
    if not cfg.strategy.s3_source:
        log.error("strategy.s3_source is required for live runs")
        sys.exit(3)
    if not cfg.strategy.class_:
        log.error("strategy.class is required for live runs")
        sys.exit(3)
    strategy_file = _pull_s3_to_cache(s3, cfg.strategy.s3_source, cache_dir, "py")
    log.info("strategy file: %s", strategy_file)

    weights_file = None
    if cfg.ml and cfg.ml.enabled and cfg.ml.s3_weights:
        weights_file = _pull_s3_to_cache(s3, cfg.ml.s3_weights, cache_dir, "pt")
        log.info("weights file: %s", weights_file)

    # 3. Import strategy class
    strategy_cls, _mod = _load_strategy_class(strategy_file, cfg.strategy.class_)

    # 4. Bring up TradingNode (lazy imports — Nautilus is heavy)
    from nautilus_trader.live.config import TradingNodeConfig
    from nautilus_trader.live.node import TradingNode
    from nautilus_trader.model.identifiers import TraderId

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    if use_bybit:
        # Native Nautilus Bybit adapter: configs go into TradingNodeConfig and
        # the node instantiates clients via registered factories.
        from nautilus_trader.adapters.bybit import BYBIT

        from algotrading_platform.adapters.bybit_factory import (
            attach_bybit_clients,
            build_bybit_client_configs,
        )

        data_cfg, exec_cfg = build_bybit_client_configs(bybit_account)
        node_config = TradingNodeConfig(
            trader_id=TraderId(f"ALGOPLAT-{str(run_id)[:8]}"),
            log_level="INFO",
            data_clients={BYBIT: data_cfg},
            exec_clients={BYBIT: exec_cfg},
        )
        node = TradingNode(config=node_config)
        attach_bybit_clients(node, bybit_account)
        node.build()
        venue_suffix = "BYBIT"
    else:
        from algotrading_platform.adapters.mt5 import create_mt5_adapter

        node_config = TradingNodeConfig(
            trader_id=TraderId(f"ALGOPLAT-{str(run_id)[:8]}"),
            log_level="INFO",
        )
        node = TradingNode(config=node_config)
        data_client, exec_client, _instrument_provider = create_mt5_adapter(
            loop=loop,
            msgbus=node.kernel.msgbus,
            cache=node.kernel.cache,
            clock=node.kernel.clock,
            client_id_prefix=f"MT5-{account.account_id}",
            venue="MT5",
            host=account.terminal_host,
            port=account.terminal_port,
        )
        node.add_data_client(data_client)
        node.add_exec_client(exec_client)
        node.build()
        venue_suffix = "MT5"

    # 5. Strategy + config
    strategy_config_cls = getattr(strategy_cls, "Config", None)
    if strategy_config_cls is None:
        log.error("strategy class %s has no .Config", cfg.strategy.class_)
        sys.exit(3)

    instrument_id_str = f"{cfg.data.symbol.replace('/', '')}.{venue_suffix}"
    bar_type_str = f"{instrument_id_str}-{cfg.data.timeframes[0]}-BID-EXTERNAL"
    strat_cfg_kwargs = {
        "instrument_id": instrument_id_str,
        "bar_type": bar_type_str,
        **(cfg.params or {}),
    }
    strategy_config = strategy_config_cls(**strat_cfg_kwargs)
    strategy = strategy_cls(config=strategy_config)
    if hasattr(strategy, "set_event_sink"):
        strategy.set_event_sink(event_sink, run_id, SessionLocal)

    node.trader.add_strategy(strategy)

    # 6. Heartbeat + duration timer
    duration_h = float(cfg.live.duration_hours) if cfg.live else 24.0
    deadline = datetime.now(UTC) + timedelta(hours=duration_h)

    async def heartbeat():
        while True:
            try:
                with SessionLocal() as s:
                    r = s.get(Run, run_id)
                    if r is not None:
                        r.last_heartbeat_at = datetime.now(UTC)
                        s.commit()
            except Exception:
                log.exception("heartbeat failed")
            await asyncio.sleep(30)

    async def duration_watch():
        while True:
            if datetime.now(UTC) >= deadline:
                log.info("duration reached, requesting graceful exit")
                os.kill(os.getpid(), signal.SIGTERM)
                return
            await asyncio.sleep(30)

    log.info("starting TradingNode for run %s, duration=%sh", run_id, duration_h)
    stop_reason = "completed"
    try:
        loop.create_task(heartbeat())
        loop.create_task(duration_watch())
        node.run()
    except GracefulExit:
        log.info("graceful exit triggered")
        stop_reason = "manual"
    except Exception as e:
        log.exception("runner crashed: %s", e)
        stop_reason = "crashed"
        raise
    finally:
        try:
            node.stop()
        except Exception:
            log.exception("node.stop failed")
        with SessionLocal() as s:
            r = s.get(Run, run_id)
            if r is not None:
                if stop_reason == "manual":
                    r.status = "stopped"
                elif stop_reason == "completed":
                    r.status = "completed"
                else:
                    r.status = "failed"
                r.ended_at = datetime.now(UTC)
                r.stop_reason = stop_reason
                s.commit()
        log.info("runner exit: %s", stop_reason)


if __name__ == "__main__":
    main()
