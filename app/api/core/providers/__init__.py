"""Thin HTTP clients for the external providers Drona HQ talks to.

Each module is synchronous (callers wrap them in asyncio.to_thread) and
raises ProviderError with a readable message on any failure, so agents
can record exactly why a send or lookup did not happen.
"""

from typing import Any

import httpx


class ProviderError(RuntimeError):
    """A provider call failed or the provider is not configured."""

    def __init__(self, provider: str, message: str, status: int | None = None):
        super().__init__(f"[{provider}] {message}")
        self.provider = provider
        self.status = status


TIMEOUT = httpx.Timeout(30.0, connect=10.0)


def raise_for_response(provider: str, response: httpx.Response) -> Any:
    """Return the decoded body, or raise ProviderError with its message."""

    try:
        data = response.json()
    except ValueError:
        data = {"raw": response.text[:500]}

    if response.is_success:
        return data

    message = None

    if isinstance(data, dict):
        message = (
            data.get("message")
            or data.get("error")
            or data.get("detail")
            or data.get("title")
        )

    raise ProviderError(
        provider,
        f"HTTP {response.status_code}: {message or str(data)[:300]}",
        status=response.status_code,
    )
