"""``algoplat`` CLI entrypoint.

Subcommands:
  data fetch / sync / check
  backtest
  wfa
  optimize
  ml-replay
  live submit            (talks to a remote control plane)
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

import click

# Ensure user's current working directory is importable so that local strategy
# packages (e.g. `my_strategies/` next to a YAML config) can be resolved by
# their dotted path. pip-installed console scripts do NOT add cwd to sys.path
# automatically (unlike `python -m`), so we do it explicitly here.
_cwd = os.getcwd()
if _cwd not in sys.path:
    sys.path.insert(0, _cwd)

from algotrading_platform.config.loader import load_config  # noqa: E402


@click.group()
@click.option("--verbose/--quiet", default=False, help="Verbose logging")
def cli(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


# ===== data ==============================================================
@cli.group()
def data() -> None:
    """Manage local market-data catalog."""


@data.command("fetch")
@click.option("--symbol", required=True, help="e.g. EURUSD (FX) or BTCUSDT (crypto)")
@click.option("--from", "from_", required=True, type=click.DateTime(formats=["%Y-%m-%d"]))
@click.option("--to", "to_", required=True, type=click.DateTime(formats=["%Y-%m-%d"]))
@click.option(
    "--source",
    type=click.Choice(["dukascopy", "bybit"]),
    default="dukascopy",
    show_default=True,
)
@click.option("--interval", default="M5", show_default=True, help="bybit: timeframe code, e.g. M5")
@click.option(
    "--product-type",
    type=click.Choice(["auto", "spot", "linear", "inverse"]),
    default="auto",
    show_default=True,
    help="bybit product category (auto: USDT/USDC→linear, USD→inverse, crypto-crypto→spot)",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="bybit: refetch the whole range even if some of it is already on disk",
)
def data_fetch(symbol: str, from_, to_, source: str, interval: str, product_type: str, force: bool) -> None:
    """Download market data into the local raw catalog (Dukascopy FX or Bybit crypto).

    Bybit fetch is incremental: data already on disk is not re-downloaded, only
    the missing forward tail is fetched. Use --force to refetch the whole range.
    """
    from algotrading_platform.data.catalog import CatalogManager

    mgr = CatalogManager()
    start = from_.date() if hasattr(from_, "date") else from_
    end = to_.date() if hasattr(to_, "date") else to_

    if source == "bybit":
        from algotrading_platform.data.bybit import KlineFetchSpec, fetch_klines
        from algotrading_platform.data.catalog import infer_product_type

        category = infer_product_type(symbol, None if product_type == "auto" else product_type)
        spec = KlineFetchSpec(
            symbol=symbol.upper(),
            interval=interval.upper(),
            start=start,
            end=end,
            out_dir=mgr.raw_klines_dir(symbol, interval),
            category=category,
        )
        written = fetch_klines(spec, force=force)
        click.echo(f"wrote {len(written)} kline files for {symbol} {interval}")
        return

    from algotrading_platform.data.dukascopy import FetchSpec, fetch_ticks

    spec = FetchSpec(
        symbol=symbol.upper(),
        start=start,
        end=end,
        out_dir=mgr.raw_ticks_dir(symbol),
    )
    written = fetch_ticks(spec)
    click.echo(f"wrote {len(written)} files for {symbol}")


@data.command("ingest")
@click.option("--symbol", required=True)
@click.option(
    "--months",
    default=None,
    help="comma-separated YYYY-MM list (default: all months on disk)",
)
@click.option(
    "--source",
    type=click.Choice(["dukascopy", "bybit"]),
    default="dukascopy",
    show_default=True,
)
@click.option("--interval", default="M5", show_default=True, help="bybit: timeframe code")
@click.option(
    "--product-type",
    type=click.Choice(["auto", "spot", "linear", "inverse"]),
    default="auto",
    show_default=True,
)
def data_ingest(symbol: str, months: str | None, source: str, interval: str, product_type: str) -> None:
    """Convert raw parquet → Nautilus ParquetDataCatalog (FX ticks or crypto bars)."""
    from algotrading_platform.data.catalog import CatalogManager

    mgr = CatalogManager()
    months_list = [m.strip() for m in months.split(",")] if months else None
    if source == "bybit":
        from algotrading_platform.data.catalog import infer_product_type

        category = infer_product_type(symbol, None if product_type == "auto" else product_type)
        n = mgr.ingest_klines_to_nautilus(
            symbol, interval, product_type=category, months=months_list
        )
        click.echo(f"ingested {n} bars for {symbol} {interval}")
        return
    n = mgr.ingest_to_nautilus(symbol, months=months_list)
    click.echo(f"ingested {n} ticks for {symbol}")


@data.command("check")
@click.option("--symbol", required=True)
def data_check(symbol: str) -> None:
    """Show coverage report for a symbol."""
    from algotrading_platform.data.catalog import CatalogManager

    mgr = CatalogManager()
    rep = mgr.coverage_report(symbol)
    click.echo(json.dumps(rep, indent=2))


@data.command("install")
@click.option(
    "--symbols",
    default=None,
    help="comma-separated symbols. Defaults to 7 majors.",
)
@click.option(
    "--kinds",
    default="ticks,m1",
    help="data kinds to install: ticks,m1",
)
def data_install(symbols: str | None, kinds: str) -> None:
    """Install historical FX data from our S3 bucket into the local catalog.

    Idempotent: skips files whose local size already matches S3. Always re-pulls
    the current month (still being filled by the cron updater on the server).

    Required env: ALGOPLAT_DATA_S3_ROOT (e.g. s3://algotrading-data),
    ALGOPLAT_S3_ENDPOINT, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY.
    """
    from algotrading_platform.data.install import (
        DEFAULT_SYMBOLS,
        install_data,
    )

    syms = (
        tuple(s.strip().upper() for s in symbols.split(",")) if symbols else DEFAULT_SYMBOLS
    )
    knds = tuple(k.strip() for k in kinds.split(","))

    def progress(d: int, s: int, total: int) -> None:
        click.echo(f"  [{d + s}/{total}] downloaded={d} skipped={s}", nl=False)
        click.echo("\r", nl=False)

    stats = install_data(symbols=syms, kinds=knds, on_progress=progress)
    click.echo()
    click.echo(
        f"done: downloaded={stats.downloaded} skipped={stats.skipped} "
        f"({stats.bytes_downloaded / 1e6:.1f} MB)"
    )


@data.command("upload")
@click.option("--symbols", required=True, help="comma-separated symbols")
@click.option("--kinds", default="ticks,m1", help="data kinds to upload")
def data_upload(symbols: str, kinds: str) -> None:
    """Upload local catalog files to our S3 data bucket. Used by the cron updater
    on the Windows server (and manually for the initial seed).
    """
    from algotrading_platform.data.catalog import CatalogManager
    from algotrading_platform.data.install import _make_s3_from_env, data_bucket_root

    s3 = _make_s3_from_env()
    mgr = CatalogManager()
    root = data_bucket_root()
    syms = [s.strip().upper() for s in symbols.split(",")]
    knds = [k.strip() for k in kinds.split(",")]

    for sym in syms:
        for kind in knds:
            local_dir = mgr.raw_dir / sym / kind
            if not local_dir.exists():
                continue
            for f in sorted(local_dir.glob("*.parquet")):
                target = f"{root}/{kind}/{sym}/{f.name}"
                head = s3.head(target)
                if head is not None and head.get("ContentLength") == f.stat().st_size:
                    click.echo(f"skip {target}")
                    continue
                click.echo(f"upload {f.name} -> {target}")
                s3.upload_file(f, target, content_type="application/octet-stream")


@data.command("manifest")
@click.option("--write", is_flag=True, help="write a fresh manifest to s3 (cron job uses this)")
def data_manifest(write: bool) -> None:
    """Print or refresh the data bucket manifest (file list + sizes)."""
    from algotrading_platform.data.install import (
        DATA_KINDS,
        DEFAULT_SYMBOLS,
        _make_s3_from_env,
        read_manifest,
        write_manifest,
    )

    s3 = _make_s3_from_env()
    if write:
        path = write_manifest(s3, symbols=DEFAULT_SYMBOLS, kinds=DATA_KINDS)
        click.echo(f"wrote {path}")
        return
    m = read_manifest(s3)
    click.echo(json.dumps(m, indent=2) if m else "no manifest")


@data.command("sync")
@click.option("--symbols", required=True, help="comma-separated, e.g. EURUSD,GBPUSD")
@click.option("--bucket", default=None, help="s3://bucket/prefix root (defaults to env ALGOPLAT_S3_ROOT)")
def data_sync(symbols: str, bucket: str | None) -> None:
    """[deprecated] Use ``data install`` for the data bucket. This stays for legacy
    research-bucket-style structures.
    """
    import os

    from algotrading_platform.data.catalog import CatalogManager
    from algotrading_platform.persistence.s3 import S3Client

    bucket = bucket or os.environ.get("ALGOPLAT_S3_ROOT")
    if not bucket:
        raise click.ClickException("--bucket or ALGOPLAT_S3_ROOT required")
    mgr = CatalogManager()
    s3 = S3Client()
    for sym in [s.strip().upper() for s in symbols.split(",")]:
        prefix = f"{bucket.rstrip('/')}/catalog/{sym}/ticks/"
        keys = s3.list_keys(prefix)
        click.echo(f"syncing {sym}: {len(keys)} files")
        for uri in keys:
            name = uri.rsplit("/", 1)[-1]
            dest = mgr.raw_ticks_dir(sym) / name
            if dest.exists():
                continue
            s3.download_file(uri, dest)
        click.echo(f"  done {sym}")


# ===== backtest ==========================================================
@cli.command()
@click.option("--config", "config_path", required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--reports-dir", default=None, type=click.Path(file_okay=False))
def backtest(config_path: str, reports_dir: str | None) -> None:
    """Run a backtest from a YAML config."""
    from algotrading_platform.runners.backtest import run_backtest

    cfg = load_config(config_path)
    out = run_backtest(cfg, reports_dir=Path(reports_dir) if reports_dir else None)
    click.echo(json.dumps(out, indent=2, default=str))


# ===== wfa ===============================================================
@cli.command()
@click.option("--config", "config_path", required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--train-months", type=int, required=True)
@click.option("--test-months", type=int, required=True)
@click.option("--step-months", type=int, default=None, help="defaults to test-months")
def wfa(config_path: str, train_months: int, test_months: int, step_months: int | None) -> None:
    """Walk-forward analysis."""
    from algotrading_platform.runners.wfa import run_wfa

    cfg = load_config(config_path)
    out = run_wfa(cfg, train_months=train_months, test_months=test_months, step_months=step_months)
    click.echo(json.dumps(out, indent=2, default=str))


# ===== optimize ==========================================================
@cli.command()
@click.option("--config", "config_path", required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--param", "params", multiple=True, help="name:lo-hi (int or float). e.g. rsi_period:5-30")
@click.option("--trials", type=int, default=50)
@click.option("--metric", default="sharpe", help="metric to maximize from run.metrics")
def optimize(config_path: str, params: tuple[str, ...], trials: int, metric: str) -> None:
    """Optuna-driven parameter sweep."""
    from algotrading_platform.runners.optimize import run_optimize

    cfg = load_config(config_path)
    out = run_optimize(cfg, params=list(params), trials=trials, metric=metric)
    click.echo(json.dumps(out, indent=2, default=str))


# ===== ml-replay =========================================================
@cli.command("ml-replay")
@click.argument("prediction_id")
def ml_replay(prediction_id: str) -> None:
    """Reproduce a saved prediction offline and diff against the recorded output."""
    from algotrading_platform.runners.replay import replay_prediction

    out = replay_prediction(prediction_id)
    click.echo(json.dumps(out, indent=2, default=str))


# ===== strategy push =====================================================
@cli.group()
def strategy() -> None:
    """Publish strategy code to S3."""


@strategy.command("push")
@click.option("--file", "src_file", required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--name", required=True, help="e.g. rsi/v1.2 (goes to s3://<bucket>/strategies/<name>.py)")
@click.option("--bucket", default="algotrading-platform", show_default=True)
def strategy_push(src_file: str, name: str, bucket: str) -> None:
    from algotrading_platform.persistence.s3 import S3Client
    uri = f"s3://{bucket}/strategies/{name}.py"
    S3Client().upload_file(Path(src_file), uri, content_type="text/x-python")
    click.echo(uri)


# ===== ml push ===========================================================
@cli.group()
def ml() -> None:
    """Publish ML weights to S3."""


@ml.command("push")
@click.option("--file", "src_file", required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--name", required=True, help="e.g. chronos/v1 (goes to s3://<bucket>/ml-models/<name>.pt)")
@click.option("--bucket", default="algotrading-platform", show_default=True)
def ml_push(src_file: str, name: str, bucket: str) -> None:
    from algotrading_platform.persistence.s3 import S3Client
    uri = f"s3://{bucket}/ml-models/{name}.pt"
    S3Client().upload_file(Path(src_file), uri, content_type="application/octet-stream")
    click.echo(uri)


# ===== live runtime client ================================================
@cli.group()
def live() -> None:
    """Live runtime client (talks to the Windows server's control plane)."""


@live.command("run")
@click.option("--strategy", required=True, help="Strategy class path (e.g. examples.strategies.rsi_reversal.RSIReversal)")
@click.option("--symbol", default="EURUSD", help="Trading symbol")
@click.option("--config", "strat_config", type=click.Path(exists=True, dir_okay=False), help="Path to strategy JSON config")
@click.option("--bar-type", help="Explicit bar type")
@click.option("--interval", type=int, default=5, help="Bar interval (minutes)")
@click.option("--host", default="127.0.0.1", help="MT5 RPyC host")
@click.option("--port", type=int, default=8001, help="MT5 RPyC port")
def live_run(strategy: str, symbol: str, strat_config: str | None, bar_type: str | None, interval: int, host: str, port: int) -> None:
    """Run a strategy live locally via MT5 adapter."""
    import asyncio

    from algotrading_platform.cli.live_runner import run_node

    # Create an args object similar to the one run_node expects
    class Args:
        pass
    args = Args()
    args.strategy = strategy
    args.symbol = symbol
    args.config = strat_config
    args.bar_type = bar_type
    args.interval = interval
    args.host = host
    args.port = port

    asyncio.run(run_node(args))


@live.command("register-bybit-account")
@click.option("--account-id", required=True, help="unique id for this account row")
@click.option(
    "--environment",
    type=click.Choice(["testnet", "demo", "mainnet"]),
    default="demo",
    show_default=True,
)
@click.option(
    "--product-type",
    type=click.Choice(["spot", "linear", "inverse", "option"]),
    default="linear",
    show_default=True,
)
@click.option("--api-key", required=True, envvar="BYBIT_API_KEY")
@click.option("--api-secret", required=True, envvar="BYBIT_API_SECRET")
def live_register_bybit_account(
    account_id: str, environment: str, product_type: str, api_key: str, api_secret: str
) -> None:
    """Insert/replace a Bybit account row (API creds Fernet-encrypted) in the
    control-plane DB. Uses DATABASE_URL + ALGOPLAT_CREDS_KEY (or MT5_CREDS_KEY)."""
    import os

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from algotrading_platform.control_plane.creds import CredsCipher
    from algotrading_platform.persistence.models import BybitAccount

    cipher = CredsCipher.from_env()
    db_url = os.environ.get("DATABASE_URL", "sqlite:///:memory:").replace("+asyncpg", "")
    engine = create_engine(db_url, future=True)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    with SessionLocal() as s:
        row = s.get(BybitAccount, account_id)
        if row is None:
            row = BybitAccount(account_id=account_id)
            s.add(row)
        row.environment = environment
        row.product_type = product_type
        row.api_key_enc = cipher.encrypt(api_key)
        row.api_secret_enc = cipher.encrypt(api_secret)
        s.commit()
    click.echo(f"registered Bybit account '{account_id}' ({environment}/{product_type})")


@live.command("submit")
@click.option("--config", "cfg_path", required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("--hours", required=True, type=int)
@click.option("--server", required=True, help="control plane URL, e.g. https://server:8080")
@click.option("--token", envvar="CP_API_TOKEN", help="bearer token (default: env CP_API_TOKEN)")
def live_submit(cfg_path: str, hours: int, server: str, token: str) -> None:
    """Submit YAML config to remote control plane."""
    import httpx
    yaml_text = Path(cfg_path).read_text()
    with httpx.Client(timeout=30) as c:
        r = c.post(
            f"{server.rstrip('/')}/runs",
            json={"config_yaml": yaml_text, "duration_hours": hours},
            headers={"Authorization": f"Bearer {token}"},
        )
    if r.status_code != 201:
        click.echo(f"❌ {r.status_code}: {r.text}", err=True)
        raise click.Abort()
    click.echo(r.json()["run_id"])


@live.command("list")
@click.option("--server", required=True)
@click.option("--token", envvar="CP_API_TOKEN")
def live_list(server: str, token: str) -> None:
    """List recent runs."""
    import httpx
    with httpx.Client(timeout=10) as c:
        r = c.get(f"{server.rstrip('/')}/runs", headers={"Authorization": f"Bearer {token}"})
    if r.status_code != 200:
        click.echo(f"❌ {r.status_code}: {r.text}", err=True)
        raise click.Abort()
    for row in r.json():
        click.echo(
            f"{row['run_id'][:8]}  {row['status']:10}  {row['strategy_name']:30}  "
            f"{row['symbol']:8}  {row['started_at']}"
        )


@live.command("stop")
@click.argument("run_id")
@click.option("--server", required=True)
@click.option("--token", envvar="CP_API_TOKEN")
def live_stop(run_id: str, server: str, token: str) -> None:
    """Graceful stop of one run."""
    import httpx
    with httpx.Client(timeout=60) as c:
        r = c.post(
            f"{server.rstrip('/')}/runs/{run_id}/stop",
            headers={"Authorization": f"Bearer {token}"},
        )
    click.echo(f"{r.status_code}: {r.text}")


@live.command("logs")
@click.argument("run_id")
@click.option("--lines", type=int, default=200)
@click.option("--server", required=True)
@click.option("--token", envvar="CP_API_TOKEN")
def live_logs(run_id: str, lines: int, server: str, token: str) -> None:
    """Tail runner log file via control plane."""
    import httpx
    with httpx.Client(timeout=10) as c:
        r = c.get(
            f"{server.rstrip('/')}/runs/{run_id}/logs?lines={lines}",
            headers={"Authorization": f"Bearer {token}"},
        )
    if r.status_code != 200:
        click.echo(f"❌ {r.status_code}: {r.text}", err=True)
        raise click.Abort()
    for line in r.json().get("lines", []):
        click.echo(line)


def main() -> None:
    try:
        cli(standalone_mode=False)
    except click.Abort:
        sys.exit(1)


if __name__ == "__main__":
    main()
