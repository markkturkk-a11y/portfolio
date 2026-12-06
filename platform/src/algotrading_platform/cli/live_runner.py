import argparse
import asyncio
import importlib
import json
import logging
import os
import sys

from nautilus_trader.accounting.accounts.margin import MarginAccount
from nautilus_trader.config import StrategyConfig
from nautilus_trader.core.uuid import UUID4
from nautilus_trader.live.config import TradingNodeConfig

# Nautilus Core imports
from nautilus_trader.live.node import TradingNode
from nautilus_trader.model.currencies import Currency
from nautilus_trader.model.enums import AccountType
from nautilus_trader.model.events.account import AccountState
from nautilus_trader.model.identifiers import (
    AccountId,
    ClientId,
    InstrumentId,
    Symbol,
    TraderId,
    Venue,
)
from nautilus_trader.model.objects import AccountBalance, Money
from nautilus_trader.trading.strategy import Strategy

# Platform imports
from algotrading_platform.adapters.mt5.client import RemoteMT5Client
from algotrading_platform.adapters.mt5.data import MT5DataClient
from algotrading_platform.adapters.mt5.execution import MT5ExecutionClient
from algotrading_platform.adapters.mt5.providers import MT5InstrumentProvider

# Using Rich for nice console output
try:
    from rich.logging import RichHandler
    logging.basicConfig(level=logging.INFO, format="%(message)s", datefmt="[%X]", handlers=[RichHandler(rich_tracebacks=True)])
except ImportError:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(name)s: %(message)s')

logger = logging.getLogger("Algotrading-Live")

def load_strategy(class_path: str) -> tuple[type[Strategy], type[StrategyConfig]]:
    """
    Dynamically imports the strategy class and its config.
    """
    try:
        parts = class_path.split('.')
        class_name = parts[-1]
        module_path = '.'.join(parts[:-1])

        if os.getcwd() not in sys.path:
            sys.path.append(os.getcwd())

        module = importlib.import_module(module_path)
        strategy_class = getattr(module, class_name)

        config_class_name = f"{class_name}Config"
        config_class = getattr(module, config_class_name, StrategyConfig)

        return strategy_class, config_class
    except Exception as e:
        logger.error(f"❌ Error importing strategy {class_path}: {e}")
        raise

def register_mt5_account(node: TradingNode, mt5_client: RemoteMT5Client):
    """
    Gets account info from MT5 and registers the account in the Nautilus cache.
    This is needed for correct position sync at startup.
    """
    account_info = mt5_client.get_account_info()
    if not account_info:
        logger.warning("⚠️ Failed to get account info from MT5")
        return

    clock = node.kernel.clock
    acc_id = AccountId(f"MT5-{account_info.login}")
    curr = Currency.from_str(account_info.currency)
    bal = Money(account_info.balance, curr)

    state = AccountState(
        acc_id,
        AccountType.MARGIN,
        curr,
        True,  # reported
        [AccountBalance(bal, Money(0, curr), bal)],
        [],    # margins
        {},    # asset_balances/info
        UUID4(),
        clock.timestamp_ns(),
        clock.timestamp_ns(),
    )

    account = MarginAccount(state, True)
    node.kernel.cache.add_account(account)
    logger.info(f"✅ Account [bold green]{acc_id}[/bold green] initialized: {account_info.balance} {curr}", extra={"markup": True})

async def run_node(args):
    """Main lifecycle of the trading node."""
    VENUE = Venue("MT5")
    CLIENT_ID = ClientId("MT5")

    logger.info(f"🔌 Connecting to MT5 [bold cyan]{args.host}:{args.port}[/bold cyan]...", extra={"markup": True})
    mt5_client = RemoteMT5Client(host=args.host, port=args.port)
    if not mt5_client.connect():
        logger.error("❌ Error connecting to the RPyC server")
        return

    # 1. Node initialization
    node_config = TradingNodeConfig(trader_id=TraderId("MT5-TRADER"))
    node = TradingNode(config=node_config, loop=asyncio.get_event_loop())

    # 2. Adapter setup
    instrument_provider = MT5InstrumentProvider(mt5_client, VENUE)
    instrument_provider.load_all() # Preload all symbols from MT5

    data_client = MT5DataClient(
        loop=asyncio.get_event_loop(),
        client_id=CLIENT_ID,
        msgbus=node.kernel.msgbus,
        cache=node.kernel.cache,
        clock=node.kernel.clock,
        instrument_provider=instrument_provider,
        mt5_client=mt5_client,
        venue=VENUE,
    )

    exec_client = MT5ExecutionClient(
        loop=asyncio.get_event_loop(),
        client_id=CLIENT_ID,
        msgbus=node.kernel.msgbus,
        cache=node.kernel.cache,
        clock=node.kernel.clock,
        instrument_provider=instrument_provider,
        mt5_client=mt5_client,
        venue=VENUE,
    )

    node.kernel.data_engine.register_client(data_client)
    node.kernel.exec_engine.register_client(exec_client)

    # 3. Account sync (Reconciliation)
    register_mt5_account(node, mt5_client)

    # 4. Strategy preparation
    strategy_class, config_class = load_strategy(args.strategy)

    instrument = instrument_provider.find(InstrumentId(Symbol(args.symbol), VENUE))
    if not instrument:
        logger.error(f"❌ Symbol {args.symbol} not found in the MT5 terminal")
        return
    node.kernel.cache.add_instrument(instrument)

    # Parameter parsing
    params = {}
    if args.config and os.path.exists(args.config):
        with open(args.config) as f:
            params = json.load(f)

    # Inject required parameters
    params['instrument_id'] = instrument.id
    if 'bar_type' not in params:
        params['bar_type'] = args.bar_type or f"{args.symbol}.{VENUE}-{args.interval}-MINUTE-LAST-INTERNAL"

    # Apply the config
    config = config_class(**params)
    strategy = strategy_class(config=config)
    node.trader.add_strategy(strategy)

    # 5. Start
    logger.info(f"🚀 Start: [bold yellow]{args.strategy}[/bold yellow] ({args.symbol})", extra={"markup": True})
    try:
        node._is_built = True # Mark the node as built (Nautilus requirement)
        await node.run_async()
        while True:
            await asyncio.sleep(1)
    except (KeyboardInterrupt, asyncio.CancelledError):
        logger.info("⏹ Stop signal received...")
    finally:
        await node.stop_async()
        mt5_client.close()
        logger.info("👋 Session finished")

def main():
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Algotrading Platform Live Runner")
    parser.add_argument("--strategy", type=str, required=True, help="Strategy class path")
    parser.add_argument("--symbol", type=str, default="EURUSD", help="Trading symbol")
    parser.add_argument("--config", type=str, help="Path to config JSON")
    parser.add_argument("--bar-type", type=str, help="Explicit bar type")
    parser.add_argument("--interval", type=int, default=5, help="Bar interval (minutes)")
    parser.add_argument("--host", default=os.environ.get("ALGOPLAT_MT5_HOST", "127.0.0.1"), help="MT5 Host")
    parser.add_argument("--port", type=int, default=int(os.environ.get("ALGOPLAT_MT5_PORT", 8001)), help="MT5 Port")

    args = parser.parse_args()
    asyncio.run(run_node(args))

if __name__ == "__main__":
    main()
