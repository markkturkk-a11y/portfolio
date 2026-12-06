import asyncio

from nautilus_trader.cache.cache import Cache
from nautilus_trader.common.component import LiveClock, MessageBus
from nautilus_trader.model.identifiers import ClientId, Venue

from algotrading_platform.adapters.mt5.client import LocalMT5Client, RemoteMT5Client
from algotrading_platform.adapters.mt5.data import MT5DataClient
from algotrading_platform.adapters.mt5.execution import MT5ExecutionClient
from algotrading_platform.adapters.mt5.providers import MT5InstrumentProvider


def create_mt5_adapter(
    loop: asyncio.AbstractEventLoop,
    msgbus: MessageBus,
    cache: Cache,
    clock: LiveClock,
    client_id_prefix: str = "MT5",
    venue: str = "MT5",
    host: str | None = None,
    port: int = 18812,
    path: str | None = None,
):
    """
    Convenience factory for creating MT5 data and execution clients.
    If 'host' is passed, RemoteMT5Client (RPyC) is used.
    Otherwise LocalMT5Client (native) is used.
    """
    if host:
        client = RemoteMT5Client(host=host, port=port)
    else:
        client = LocalMT5Client(path=path)

    venue_obj = Venue(venue)
    instrument_provider = MT5InstrumentProvider(client, venue_obj)

    data_client = MT5DataClient(
        loop=loop,
        client_id=ClientId(f"{client_id_prefix}-DATA"),
        msgbus=msgbus,
        cache=cache,
        clock=clock,
        instrument_provider=instrument_provider,
        mt5_client=client,
        venue=venue_obj,
    )

    exec_client = MT5ExecutionClient(
        loop=loop,
        client_id=ClientId(client_id_prefix), # Use the bare prefix (e.g. MT5)
        msgbus=msgbus,
        cache=cache,
        clock=clock,
        instrument_provider=instrument_provider,
        mt5_client=client,
        venue=venue_obj,
    )

    return data_client, exec_client, instrument_provider

def create_docker_adapter(
    loop: asyncio.AbstractEventLoop,
    msgbus: MessageBus,
    cache: Cache,
    clock: LiveClock,
    instance_id: int = 1,
    host: str = "127.0.0.1",
    venue: str = "MT5",
):
    """
    Convenience helper for connecting to the Docker fleet (mt5-fleet).
    Automatically computes the port from instance_id (1 -> 8001, 2 -> 8002, etc.).
    """
    port = 8000 + instance_id
    return create_mt5_adapter(
        loop=loop,
        msgbus=msgbus,
        cache=cache,
        clock=clock,
        client_id_prefix=f"MT5-{instance_id}",
        venue=venue,
        host=host,
        port=port,
    )

__all__ = [
    "create_mt5_adapter",
    "create_docker_adapter",
    "MT5DataClient",
    "MT5ExecutionClient",
    "MT5InstrumentProvider",
    "LocalMT5Client",
    "RemoteMT5Client",
]
