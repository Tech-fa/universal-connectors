"""HTTP client with retries on 429 and 5xx."""

from __future__ import annotations

import time
from typing import Any

import httpx

MAX_ATTEMPTS = 3
BACKOFF_START_SECONDS = 0.1


def request(
    method: str,
    url: str,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 30.0,
    **kwargs: Any,
) -> httpx.Response:
    client_kwargs: dict[str, Any] = {"timeout": timeout}
    if transport is not None:
        client_kwargs["transport"] = transport

    with httpx.Client(**client_kwargs) as client:
        response: httpx.Response | None = None
        for attempt in range(MAX_ATTEMPTS):
            response = client.request(method, url, **kwargs)
            if not _retryable(response.status_code) or attempt == MAX_ATTEMPTS - 1:
                return response
            time.sleep(BACKOFF_START_SECONDS * (2**attempt))
        assert response is not None
        return response


def get(url: str, **kwargs: Any) -> httpx.Response:
    return request("GET", url, **kwargs)


def post(url: str, **kwargs: Any) -> httpx.Response:
    return request("POST", url, **kwargs)


def put(url: str, **kwargs: Any) -> httpx.Response:
    return request("PUT", url, **kwargs)


def patch(url: str, **kwargs: Any) -> httpx.Response:
    return request("PATCH", url, **kwargs)


def delete(url: str, **kwargs: Any) -> httpx.Response:
    return request("DELETE", url, **kwargs)


def _retryable(status_code: int) -> bool:
    return status_code == 429 or status_code >= 500
