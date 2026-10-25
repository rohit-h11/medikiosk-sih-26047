"""Shared async HTTP client for outbound AI and database requests."""

import asyncio
from typing import Optional

import httpx


_client: Optional[httpx.AsyncClient] = None
_client_lock = asyncio.Lock()


async def get_async_http_client() -> httpx.AsyncClient:
    """Return a process-wide connection-pooled HTTP client.

    The interview path makes several sequential requests to Sarvam and Groq.
    Reusing one client avoids paying a new TCP/TLS connection setup cost for
    every stage of every turn.
    """
    global _client
    if _client is None or _client.is_closed:
        async with _client_lock:
            if _client is None or _client.is_closed:
                _client = httpx.AsyncClient(
                    limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
                    timeout=httpx.Timeout(45.0, connect=10.0),
                    http2=True,
                )
    return _client


async def close_async_http_client() -> None:
    """Close the shared client during application shutdown."""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None
