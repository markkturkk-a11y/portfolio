"""Bearer token auth. One shared token in env CP_API_TOKEN."""

from __future__ import annotations

import hmac
import os

from fastapi import Header, HTTPException, status


def get_expected_token() -> str:
    tok = os.environ.get("CP_API_TOKEN")
    if not tok:
        raise RuntimeError("CP_API_TOKEN env var is required")
    return tok


def bearer_auth(authorization: str | None = Header(default=None)) -> None:
    expected = get_expected_token()
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="missing bearer token")
    if not hmac.compare_digest(authorization.removeprefix("Bearer ").strip().encode(), expected.encode()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid token")
