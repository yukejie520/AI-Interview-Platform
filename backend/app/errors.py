"""Unified API error model: every failure uses {code, message, requestId, retryable}."""
from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Domain error raised by services; rendered by the global exception handler."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        headers: dict[str, str] | None = None,
        **extra: Any,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retryable = retryable
        self.headers = headers or {}
        self.extra = extra

    def payload(self, request_id: str) -> dict[str, Any]:
        body: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "requestId": request_id,
            "retryable": self.retryable,
        }
        for key, value in self.extra.items():
            if value is not None:
                body[key] = value
        return body


def error_body(code: str, message: str, request_id: str, *, retryable: bool = False, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "code": code,
        "message": message,
        "requestId": request_id,
        "retryable": retryable,
    }
    for key, value in extra.items():
        if value is not None:
            body[key] = value
    return body