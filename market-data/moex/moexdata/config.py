"""Paths, secrets and per-host limits.

MOEX_TOKEN and MOEX_DATA_ROOT come from the environment or market-data/.env (gitignored).
The token is only ever placed in an Authorization header -- never logged, printed or written.
"""
from __future__ import annotations

import os
import ssl
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import certifi

PKG_DIR = Path(__file__).resolve().parent
PROJECT_DIR = PKG_DIR.parent                  # market-data/moex/
REPO_DIR = PROJECT_DIR.parent                 # market-data/
CERTS = [PROJECT_DIR / "certs" / "russian_trusted_root_ca.pem",
         PROJECT_DIR / "certs" / "russian_trusted_sub_ca.pem"]

HOSTS = {
    "iss": "https://iss.moex.com/iss",        # anonymous
    "apim": "https://apim.moex.com/iss",      # AlgoPack bearer token
}


def _dotenv() -> dict[str, str]:
    env_file = REPO_DIR / ".env"
    out: dict[str, str] = {}
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def setting(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name) or _dotenv().get(name) or default


@lru_cache(maxsize=1)
def token() -> str | None:
    return setting("MOEX_TOKEN")


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=certifi.where())
    for c in CERTS:
        ctx.load_verify_locations(cafile=str(c))
    return ctx


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def lake(self) -> Path:
        return self.root / "lake"

    @property
    def raw(self) -> Path:
        return self.root / "raw"

    @property
    def state(self) -> Path:
        return self.root / "state"

    @property
    def catalog(self) -> Path:
        return self.root / "catalog"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    def ensure(self) -> "Paths":
        for p in (self.lake, self.raw, self.state, self.catalog, self.logs):
            p.mkdir(parents=True, exist_ok=True)
        return self


def paths(root: str | Path | None = None) -> Paths:
    return Paths(Path(root or setting("MOEX_DATA_ROOT", r"D:\moex_data"))).ensure()
