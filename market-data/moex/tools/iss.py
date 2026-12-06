"""Minimal MOEX ISS / AlgoPack client for exploration scripts.

    import sys; sys.path.insert(0, r"<repo>\\market-data\\moex\\tools")
    from iss import iss, rows, blocks

    d = iss("/engines/stock/markets/shares/boards/TQBR/securities", auth=False)
    rows(d, "securities")            # -> list[dict]
    iss("/datashop/algopack/eq/tradestats", date="2025-09-24")   # auth=True default

auth=True  -> https://apim.moex.com/iss (bearer token MOEX_TOKEN from the environment or market-data/.env)
auth=False -> https://iss.moex.com/iss  (anonymous)
apim.moex.com is signed by the Russian Trusted Root CA (Mintsifry), not in the
default trust stores; certs/ holds it (official gu-st.ru copies, fingerprints
checked against the chain apim.moex.com presents).
The token is never printed or logged.
"""
from __future__ import annotations

import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import certifi

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT.parent / ".env"
_CERTS = [ROOT / "certs" / "russian_trusted_root_ca.pem", ROOT / "certs" / "russian_trusted_sub_ca.pem"]


def _token() -> str | None:
    if not ENV.exists():
        return None
    for line in ENV.read_text(encoding="utf-8").splitlines():
        if line.startswith("MOEX_TOKEN="):
            return line.split("=", 1)[1].strip()
    return None


def _ctx() -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=certifi.where())
    for c in _CERTS:
        ctx.load_verify_locations(cafile=str(c))
    return ctx


_CTX = _ctx()
_TOKEN = _token()
STATS = {"requests": 0, "seconds": 0.0, "bytes": 0}


def iss(path: str, auth: bool = True, fmt: str = "json", retries: int = 3, timeout: float = 60, **params):
    """GET an ISS path ('/engines/...', no extension). Returns parsed JSON
    (fmt='json') or raw text (fmt='csv'/'xml'). iss.meta=off is added."""
    base = "https://apim.moex.com/iss" if auth else "https://iss.moex.com/iss"
    params = {"iss.meta": "off", **params}
    url = f"{base}{path}.{fmt}?{urllib.parse.urlencode(params)}"
    headers = {"User-Agent": "moex-data-research"}
    if auth and _TOKEN:
        headers["Authorization"] = f"Bearer {_TOKEN}"
    last = None
    for attempt in range(retries):
        t = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout,
                                        context=_CTX) as r:
                body = r.read()
            STATS["requests"] += 1
            STATS["seconds"] += time.time() - t
            STATS["bytes"] += len(body)
            return json.loads(body) if fmt == "json" else body.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = RuntimeError(f"HTTP {e.code} for {path} {params}: {e.read()[:200]!r}")
            if e.code in (401, 403, 404):
                raise last
        except Exception as e:      # network hiccup
            last = e
        time.sleep(1.5 * (attempt + 1))
    raise last


def blocks(d: dict) -> dict:
    """{block name: (row count, columns)} of a response."""
    return {k: (len(v.get("data", [])), v.get("columns", [])) for k, v in d.items() if isinstance(v, dict)}


def rows(d: dict, block: str) -> list[dict]:
    b = d[block]
    return [dict(zip(b["columns"], r)) for r in b["data"]]


def paged(path: str, block: str, auth: bool = True, page: int | None = None, max_pages: int = 10_000, **params):
    """All rows of a block, following start= pagination (ISS pages are 100 by
    default; pass limit= where the endpoint allows more)."""
    out, start = [], 0
    for _ in range(max_pages):
        d = iss(path, auth=auth, start=start, **({"limit": page} if page else {}), **params)
        chunk = rows(d, block)
        out += chunk
        if not chunk:
            break
        start += len(chunk)
        cursor = d.get(f"{block}.cursor")
        if cursor and cursor["data"]:
            idx, total, size = cursor["data"][0][:3]
            if idx + size >= total:
                break
    return out
