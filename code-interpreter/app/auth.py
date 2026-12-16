"""Shared-secret bearer authentication for the /v1 API."""

from __future__ import annotations

import hmac
import logging
import os
from collections.abc import Awaitable, Callable
from typing import Final

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

API_KEY_ENV: Final[str] = "CODE_INTERPRETER_API_KEY"
ALLOW_UNAUTHENTICATED_ENV: Final[str] = "CODE_INTERPRETER_ALLOW_UNAUTHENTICATED"
MIN_API_KEY_LENGTH: Final[int] = 32

logger = logging.getLogger(__name__)

_bearer = HTTPBearer(auto_error=False)


class ApiKeyConfigError(RuntimeError):
    """The service has no usable API key and was not told to run without one."""


def load_api_key() -> str | None:
    """Return the configured API key, or None when authentication is turned off.

    Raises ApiKeyConfigError when the key is missing or too short, unless
    CODE_INTERPRETER_ALLOW_UNAUTHENTICATED=true.
    """
    key = (os.environ.get(API_KEY_ENV) or "").strip()
    if key:
        if len(key) < MIN_API_KEY_LENGTH:
            raise ApiKeyConfigError(
                f"{API_KEY_ENV} must be at least {MIN_API_KEY_LENGTH} characters long."
            )
        return key
    if (os.environ.get(ALLOW_UNAUTHENTICATED_ENV) or "").strip().lower() == "true":
        logger.warning(
            "%s is not set and %s=true: the /v1 API accepts requests WITHOUT "
            "authentication. Use this only for local development.",
            API_KEY_ENV,
            ALLOW_UNAUTHENTICATED_ENV,
        )
        return None
    raise ApiKeyConfigError(
        f"{API_KEY_ENV} is not set. Set it to a random secret of at least "
        f"{MIN_API_KEY_LENGTH} characters and send it from clients as "
        f"'Authorization: Bearer <key>'. For local development only, set "
        f"{ALLOW_UNAUTHENTICATED_ENV}=true to run without authentication."
    )


def require_api_key(
    expected: str,
) -> Callable[[HTTPAuthorizationCredentials | None], Awaitable[None]]:
    """Build a dependency that rejects requests without the expected bearer token."""
    expected_bytes = expected.encode("utf-8")

    async def check(
        credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),  # noqa: B008
    ) -> None:
        supplied = credentials.credentials.encode("utf-8") if credentials else b""
        if not hmac.compare_digest(supplied, expected_bytes):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid API key.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    return check
