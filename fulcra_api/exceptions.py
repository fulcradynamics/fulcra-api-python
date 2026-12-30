"""Transport-independent exceptions for the Fulcra API client."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any


class FulcraError(Exception):
    """Base exception for errors raised by the Fulcra API client."""


class FulcraAuthError(FulcraError):
    """The access token could not be refreshed."""


class FulcraReauthRequired(FulcraAuthError):
    """
    Refresh token rejected (revoked, expired, or reused), so the
    user has to log in again.
    """


class FulcraAuthUnavailable(FulcraAuthError):
    """
    Identity provider couldn't be reached or failed (network error, timeout, 429, 5xx).
    The credentials are probably still good; try again later.
    """


class FulcraHTTPError(FulcraError):
    """Base exception for HTTP request and response failures."""


class FulcraRequestError(FulcraHTTPError):
    """An HTTP request failed before a response was received (network, DNS, TLS, etc.)."""

    def __init__(
        self,
        message: str,
        *,
        url: str | None = None,
        method: str | None = None,
    ) -> None:
        self.url = url
        self.method = method
        super().__init__(message)


class FulcraTimeoutError(FulcraRequestError):
    """An HTTP request timed out."""


class FulcraAPIError(FulcraHTTPError):
    """The server returned a non-2xx HTTP status (4xx or 5xx)."""

    def __init__(
        self,
        status_code: int,
        reason: str = "",
        *,
        body: bytes | str | None = b"",
        headers: Mapping[str, str] | None = None,
        url: str | None = None,
        method: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.reason = reason
        if body is None:
            self.body = b""
        elif isinstance(body, str):
            self.body = body.encode("utf-8")
        else:
            self.body = bytes(body)
        self.headers: dict[str, str] = dict(headers) if headers is not None else {}
        self.url = url
        self.method = method
        super().__init__(self._format_message())

    @property
    def text(self) -> str:
        """Response body decoded as UTF-8."""
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        """Parse the response body as JSON."""
        return json.loads(self.body)

    def _status_line(self) -> str:
        if self.reason:
            return f"HTTP {self.status_code}: {self.reason}"
        return f"HTTP {self.status_code}"

    @property
    def detail(self) -> str:
        """
        The server's error reason: the FastAPI `detail` field when present,
        otherwise the raw response text, otherwise the HTTP status line.
        """
        text = self.text.strip()
        if not text:
            return self._status_line()
        try:
            payload = json.loads(text)
            if isinstance(payload, dict) and "detail" in payload:
                detail = payload["detail"]
                if isinstance(detail, list):
                    return "; ".join(
                        item.get("msg", str(item))
                        if isinstance(item, dict)
                        else str(item)
                        for item in detail
                    )
                if detail is not None:
                    return str(detail)
        except (ValueError, TypeError):
            pass
        return text

    def _format_message(self) -> str:
        if self.text.strip():
            return f"HTTP {self.status_code}: {self.detail}"
        return self._status_line()
