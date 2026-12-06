import logging
from abc import ABC, abstractmethod
from typing import Any

import rpyc

logger = logging.getLogger(__name__)

class MT5Client(ABC):
    @property
    @abstractmethod
    def api(self) -> Any:
        pass

    @property
    @abstractmethod
    def connected(self) -> bool:
        pass

    @abstractmethod
    def connect(self) -> bool:
        pass

    @abstractmethod
    def disconnect(self) -> None:
        pass

    @abstractmethod
    def close(self) -> None:
        pass

    # High-level wrappers for MT5 methods to handle RPyC/Local differences
    @abstractmethod
    def get_symbol_info(self, symbol: str) -> Any:
        pass

    @abstractmethod
    def get_tick(self, symbol: str) -> Any:
        pass

    @abstractmethod
    def get_account_info(self) -> Any:
        pass

    @abstractmethod
    def get_orders(self) -> list[Any]:
        pass

    @abstractmethod
    def get_positions(self) -> list[Any]:
        pass

    @abstractmethod
    def place_order(self, request: dict) -> Any:
        pass

class LocalMT5Client(MT5Client):
    def __init__(self, path: str | None = None):
        self._path = path
        self._mt5 = None
        self.connect()

    @property
    def api(self) -> Any:
        return self._mt5

    @property
    def connected(self) -> bool:
        return self._mt5 is not None and self._mt5.terminal_info() is not None

    def connect(self) -> bool:
        try:
            import MetaTrader5 as mt5
            self._mt5 = mt5
            kwargs = {}
            if self._path:
                kwargs["path"] = self._path

            if not self._mt5.initialize(**kwargs):
                logger.error(f"MT5 initialize failed: {self._mt5.last_error()}")
                return False
            return True
        except ImportError:
            logger.error("MetaTrader5 library is not installed.")
            return False

    def disconnect(self) -> None:
        if self._mt5:
            self._mt5.shutdown()

    def close(self) -> None:
        self.disconnect()

    def get_symbol_info(self, symbol: str) -> Any:
        return self._mt5.symbol_info(symbol)

    def get_tick(self, symbol: str) -> Any:
        return self._mt5.symbol_info_tick(symbol)

    def get_account_info(self) -> Any:
        return self._mt5.account_info()

    def get_orders(self) -> list[Any]:
        return self._mt5.orders_get() or []

    def get_positions(self) -> list[Any]:
        return self._mt5.positions_get() or []

    def place_order(self, request: dict) -> Any:
        return self._mt5.order_send(request)

class RemoteMT5Client(MT5Client):
    def __init__(self, host: str = "localhost", port: int = 8001):
        self._host = host
        self._port = port
        self._conn = None
        self._mt5 = None
        self.connect()

    @property
    def api(self) -> Any:
        return self._mt5

    @property
    def connected(self) -> bool:
        try:
            return self._conn is not None and self._mt5.terminal_info() is not None
        except Exception:
            return False

    def connect(self) -> bool:
        try:
            # Use a 30-second timeout for network operations
            self._conn = rpyc.connect(
                self._host,
                self._port,
                service=rpyc.classic.SlaveService,
                config={"sync_request_timeout": 30}
            )

            try:
                self._mt5 = self._conn.modules.MetaTrader5
                logger.info("Remote MetaTrader5 module found.")
            except AttributeError:
                # In case mt5linux is used on the server
                try:
                    MT5Class = self._conn.modules.mt5linux.MetaTrader5
                    self._mt5 = MT5Class()
                    logger.info("Using mt5linux proxy.")
                except AttributeError:
                    logger.error("MetaTrader5 module not found on remote server.")
                    return False

            # Initialize the terminal if not done yet
            # In Docker the path is usually the default one
            MT5_PATH = "C:\\Program Files\\MetaTrader 5\\terminal64.exe"
            if not self._mt5.initialize(path=MT5_PATH, portable=True, timeout=10000):
                logger.error(f"MT5 remote initialize failed: {self._mt5.last_error()}")
                # We don't return False here, since the RPyC connection itself is alive

            logger.info(f"Connected to RPyC on {self._host}:{self._port}")
            return True
        except Exception as e:
            logger.error(f"Failed to connect to RPyC at {self._host}:{self._port}: {e}")
            return False

    def disconnect(self) -> None:
        # We don't call shutdown() on the remote server, so as not to kill the terminal for others
        # Just close the RPyC connection
        self.close()

    def close(self) -> None:
        try:
            if self._conn:
                self._conn.close()
                self._conn = None
        except Exception:
            pass

    def get_symbol_info(self, symbol: str) -> Any:
        return self._mt5.symbol_info(symbol)

    def get_tick(self, symbol: str) -> Any:
        return self._mt5.symbol_info_tick(symbol)

    def get_account_info(self) -> Any:
        return self._mt5.account_info()

    def get_orders(self) -> list[Any]:
        # RPyC may return a netref that behaves like a list
        orders = self._mt5.orders_get()
        return list(orders) if orders else []

    def get_positions(self) -> list[Any]:
        positions = self._mt5.positions_get()
        return list(positions) if positions else []

    def place_order(self, request: dict) -> Any:
        # Sanitize all dict values to primitive Python types (int, float, str)
        sanitized = {}
        for k, v in request.items():
            key_str = str(k)
            if key_str in ("action", "type", "deviation", "magic", "type_time", "type_filling", "order", "position"):
                sanitized[key_str] = int(v)
            elif key_str in ("volume", "price", "stoplimit", "sl", "tp"):
                sanitized[key_str] = float(v)
            elif key_str == "comment":
                # MT5 build 5836 strictly limits the comment to 28 characters
                sanitized[key_str] = str(v)[:28]
            else:
                sanitized[key_str] = str(v)

        logger.info(f"MT5 place_order request: {sanitized}")

        try:
            # CRITICAL: run order_send ENTIRELY inside the remote Python (Wine).
            # Build the dict DIRECTLY as a Python literal, without json.loads — the MT5 C extension
            # does not accept strings created by json.loads (error 'Invalid "comment" argument').
            # Use a POSITIONAL argument order_send(_req), not keyword (build 5836).
            dict_items = []
            for key, val in sanitized.items():
                if isinstance(val, str):
                    # Escape single quotes in string values
                    escaped_val = val.replace("\\", "\\\\").replace("'", "\\'")
                    dict_items.append(f"'{key}': '{escaped_val}'")
                elif isinstance(val, float):
                    dict_items.append(f"'{key}': {val}")
                elif isinstance(val, int):
                    dict_items.append(f"'{key}': {val}")
                else:
                    dict_items.append(f"'{key}': '{val}'")

            dict_literal = "{" + ", ".join(dict_items) + "}"

            code = f"""
import MetaTrader5 as _mt5
_req = {dict_literal}
_order_result = _mt5.order_send(_req)
_order_error = _mt5.last_error()
"""
            self._conn.execute(code)
            result = self._conn.namespace["_order_result"]
            last_error = self._conn.namespace["_order_error"]

            if result is not None:
                logger.info(
                    f"MT5 order_send result: retcode={result.retcode}, "
                    f"comment={result.comment}, order={result.order}, deal={result.deal}"
                )
            else:
                logger.error(f"MT5 order_send returned None! last_error={last_error}")
            return result
        except Exception as e:
            logger.error(f"MT5 place_order exception: {e}")
            return None
