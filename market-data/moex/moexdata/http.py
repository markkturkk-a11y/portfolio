"""Async HTTP client for ISS (iss.moex.com, anonymous) and AlgoPack (apim.moex.com, token).

What it guarantees (ISS_API.md §2):
- keep-alive + gzip, TLS verified with certifi + the Russian Trusted Root/Sub CA;
- a token bucket per host (requests/second), shared by all workers of the process;
- HTTP 200 is not success: a text/html body is an access refusal (AccessDenied, not retried);
- network errors / 5xx / timeouts retried with exponential backoff; 429 (never seen so far) pauses the host and
  halves its rate for 10 minutes;
- after NET_RECOVER_STREAK network errors in a row (no HTTP answer at all) the client checks that the event loop still
  receives thread-pool results (re-arming its self-pipe if not, see aio.py) and replaces its connection pool;
- the token goes only into the Authorization header of apim requests; it is never logged.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from dataclasses import dataclass, field

import httpx

from . import __version__, aio
from .config import HOSTS, ssl_context, token

log = logging.getLogger("moexdata.http")


class AccessDenied(Exception):
    """The server answered with an HTML page (subscribers only / 404 page) instead of JSON."""


class NotFound(Exception):
    pass


class TokenRejected(Exception):
    """apim answered 401 (expired / revoked / missing token). Not a property of the task: the runner puts the task
    back without spending an attempt and stops the apim lane until the token is renewed."""


class TransientError(Exception):
    pass


NET_RECOVER_STREAK = 3          # network errors in a row (any request of this client) before a recovery
NET_RECOVER_MIN_GAP = 30.0      # s between two recoveries


class RateLimiter:
    """Token bucket: at most `rate` acquisitions per second on average, bursts up to `burst`."""

    def __init__(self, rate: float, burst: float | None = None):
        self.base_rate = rate
        self.rate = rate
        self.burst = burst or max(1.0, rate)
        self._tokens = self.burst
        self._t = time.monotonic()
        self._lock = asyncio.Lock()
        self._slow_until = 0.0

    def slow_down(self, factor: float = 0.5, secs: float = 600) -> None:
        self.rate = max(0.2, self.base_rate * factor)
        self._slow_until = time.monotonic() + secs

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                if self._slow_until and now > self._slow_until:
                    self.rate, self._slow_until = self.base_rate, 0.0
                self._tokens = min(self.burst, self._tokens + (now - self._t) * self.rate)
                self._t = now
                if self._tokens >= 1:
                    self._tokens -= 1
                    return
                await asyncio.sleep((1 - self._tokens) / self.rate)


@dataclass
class Stats:
    requests: int = 0
    bytes: int = 0
    seconds: float = 0.0
    retries: int = 0
    errors: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"requests": self.requests, "mb": round(self.bytes / 1e6, 1), "retries": self.retries,
                "avg_s": round(self.seconds / max(self.requests, 1), 3), "errors": dict(self.errors)}


class Client:
    """One per host per process. `get()` returns the parsed JSON document."""

    def __init__(self, host: str = "iss", rate: float = 5.0, max_connections: int = 8, timeout: float = 90.0,
                 max_attempts: int = 7):
        if host not in HOSTS:
            raise ValueError(host)
        self.host = host
        self.base = HOSTS[host]
        self.limiter = RateLimiter(rate)
        self.max_attempts = max_attempts
        self.stats = Stats()
        self.last_answer = time.monotonic()     # last HTTP answer of any status (live's watchdog reads it)
        self.net_streak = 0                     # network errors in a row, no HTTP answer in between
        self.recoveries = 0
        self._last_recovery = 0.0
        self._timeout, self._max_connections = timeout, max_connections
        self._retired: list[httpx.AsyncClient] = []     # pools replaced by a recovery, closed after their timeout
        headers = {"User-Agent": f"moexdata/{__version__} (research data collector)", "Accept-Encoding": "gzip"}
        if host == "apim":
            tok = token()
            if not tok:
                raise RuntimeError("MOEX_TOKEN is not set (environment or market-data/.env)")
            headers["Authorization"] = f"Bearer {tok}"
        self._headers = headers
        self._http = self._new_http()

    def _new_http(self) -> httpx.AsyncClient:
        n = self._max_connections
        return httpx.AsyncClient(
            headers=self._headers, verify=ssl_context(), timeout=self._timeout, follow_redirects=True,
            limits=httpx.Limits(max_connections=n, max_keepalive_connections=n))

    async def aclose(self) -> None:
        for old in self._retired:
            await old.aclose()
        self._retired.clear()
        await self._http.aclose()

    def _answered(self) -> None:
        self.net_streak = 0
        self.last_answer = time.monotonic()

    async def _network_error(self, err: str) -> None:
        """Called on every request that got no HTTP answer. After a streak: repair the loop if thread results no
        longer reach it (aio.py), then drop the connection pool -- connections opened before a network reset may
        hang until their timeout."""
        self.net_streak += 1
        now = time.monotonic()
        if self.net_streak < NET_RECOVER_STREAK or now - self._last_recovery < NET_RECOVER_MIN_GAP:
            return
        self._last_recovery = now
        self.recoveries += 1
        loop_ok = await aio.responsive()
        if not loop_ok:
            aio.rearm_self_pipe(asyncio.get_running_loop())
            loop_ok = await aio.responsive()
        log.warning("%s: %d network errors in a row (last %s): event loop %s, connection pool replaced", self.host,
                    self.net_streak, err, "responsive" if loop_ok else "STILL NOT RESPONSIVE")
        # the old pool is closed only after its requests in flight have had their full timeout (download(): up to
        # 600 s): closing it now would fail them with a RuntimeError (not a network error) and cost their tasks an attempt
        self._retired.append(self._http)
        self._http = self._new_http()
        asyncio.get_running_loop().call_later(max(self._timeout, 600) + 10, self._close_retired, self._retired[-1])

    def _close_retired(self, old: httpx.AsyncClient) -> None:
        if old in self._retired:
            self._retired.remove(old)
            asyncio.ensure_future(old.aclose())

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()

    def url(self, path: str) -> str:
        path = path if path.startswith("/") else "/" + path
        return f"{self.base}{path}" if path.endswith((".json", ".csv", ".xml")) else f"{self.base}{path}.json"

    async def get(self, path: str, params: dict | None = None, *, meta: bool = True) -> dict:
        """GET a JSON document. meta=True keeps ISS column metadata (types) in every block."""
        q = {"iss.meta": "on" if meta else "off", **{k: v for k, v in (params or {}).items() if v is not None}}
        url = self.url(path)
        delay = 1.5
        for attempt in range(1, self.max_attempts + 1):
            await self.limiter.acquire()
            t0 = time.monotonic()
            try:
                r = await self._http.get(url, params=q)
            except (httpx.TransportError, httpx.TimeoutException) as e:
                err = f"{type(e).__name__}"
                await self._network_error(err)
            else:
                self._answered()
                dt = time.monotonic() - t0
                self.stats.requests += 1
                self.stats.seconds += dt
                self.stats.bytes += len(r.content)
                ctype = r.headers.get("content-type", "")
                if r.status_code == 200 and not r.content.strip() and attempt >= 3:
                    # an empty 200 body keeps coming back: ISS does this for a bad parameter -> empty document
                    return {"_elapsed": dt, "_empty_body": True}
                if r.status_code == 200 and ctype.startswith("application/json"):
                    try:
                        doc = json.loads(r.content)
                    except ValueError:
                        err = "bad json"
                    else:
                        doc["_elapsed"] = dt
                        # apim: 'granted' proves the token was honoured (BACKFILL_PLAN §8); modules may check it.
                        # NOT enforced here: with a valid token apim still answers 'denied' (with JSON) for data
                        # outside the subscription, e.g. CETS marketdata (checked 2026-09-27) -- only the module
                        # knows whether its endpoint must be 'granted' (algopack.check_grant does so).
                        doc["_marker"] = r.headers.get("x-micexpassport-marker")
                        return doc
                elif r.status_code == 200 and "html" in ctype:
                    raise AccessDenied(f"{self.host}{path}: HTML answer ({r.headers.get('x-micexpassport-marker')})")
                elif r.status_code == 404:
                    raise NotFound(f"{self.host}{path}")
                elif r.status_code == 401 and self.host == "apim":
                    raise TokenRejected(f"apim{path}: HTTP 401 (token expired, revoked or missing)")
                elif r.status_code in (401, 403):
                    raise AccessDenied(f"{self.host}{path}: HTTP {r.status_code}")
                elif r.status_code == 429:
                    wait = float(r.headers.get("retry-after") or 60)
                    log.warning("429 from %s; pausing %.0fs and halving the rate", self.host, wait)
                    self.limiter.slow_down()
                    await asyncio.sleep(wait)
                    err = "429"
                else:
                    err = f"HTTP {r.status_code}"
            self.stats.retries += 1
            self.stats.errors[err] = self.stats.errors.get(err, 0) + 1
            if attempt == self.max_attempts:
                raise TransientError(f"{self.host}{path} {q}: {err} after {attempt} attempts")
            await asyncio.sleep(delay + random.uniform(0, delay / 2))
            delay = min(delay * 2, 120)
        raise AssertionError("unreachable")

    async def download(self, path_or_url: str, magic: bytes | tuple[bytes, ...] | None = b"PK",
                       timeout: float = 600.0) -> bytes:
        """GET a file (archive zip etc.) through this host's rate limiter, retries and stats. A relative path is
        resolved against the host root (https://iss.moex.com + path). 200 text/html -> AccessDenied; a body not
        starting with `magic` is retried as a transient error."""
        url = path_or_url if path_or_url.startswith("http") else self.base.rsplit("/iss", 1)[0] + path_or_url
        delay = 1.5
        for attempt in range(1, self.max_attempts + 1):
            await self.limiter.acquire()
            t0 = time.monotonic()
            try:
                r = await self._http.get(url, timeout=timeout)
            except (httpx.TransportError, httpx.TimeoutException) as e:
                err = type(e).__name__
                await self._network_error(err)
            else:
                self._answered()
                self.stats.requests += 1
                self.stats.seconds += time.monotonic() - t0
                self.stats.bytes += len(r.content)
                ctype = r.headers.get("content-type", "")
                if r.status_code == 200 and "html" in ctype:
                    raise AccessDenied(f"{url}: HTML answer ({r.headers.get('x-micexpassport-marker')})")
                if r.status_code == 404:
                    raise NotFound(url)
                if r.status_code == 401 and self.host == "apim":
                    raise TokenRejected(f"{url}: HTTP 401")
                if r.status_code in (401, 403):
                    raise AccessDenied(f"{url}: HTTP {r.status_code}")
                if r.status_code == 429:
                    self.limiter.slow_down()
                    await asyncio.sleep(float(r.headers.get("retry-after") or 60))
                    err = "429"
                elif r.status_code == 200 and (magic is None or r.content.startswith(magic)):
                    return r.content
                else:
                    err = f"HTTP {r.status_code}" if r.status_code != 200 else "bad magic"
            self.stats.retries += 1
            self.stats.errors[err] = self.stats.errors.get(err, 0) + 1
            if attempt == self.max_attempts:
                raise TransientError(f"{url}: {err} after {attempt} attempts")
            await asyncio.sleep(delay + random.uniform(0, delay / 2))
            delay = min(delay * 2, 120)
        raise AssertionError("unreachable")
