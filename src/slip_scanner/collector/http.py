"""Requests to public addresses that need no key or login."""

from collections.abc import Callable, Mapping

import httpx

from slip_scanner.collector.provider import ProviderError

RETRY_WAITS = (5.0, 30.0)


def get(
    client: httpx.Client, url: str, params: Mapping[str, str], sleep: Callable[[float], None]
) -> httpx.Response:
    """GET with retries for temporary failures. A refusal is reported, never worked around."""
    for wait in (*RETRY_WAITS, None):
        try:
            response = client.get(url, params=params)
        except httpx.HTTPError as error:
            problem = ProviderError(f"Request failed: {type(error).__name__}", fatal=True)
        else:
            if response.is_success:
                return response
            status = response.status_code
            problem = ProviderError(f"HTTP {status}", fatal=status != httpx.codes.NOT_FOUND)
            if status != httpx.codes.TOO_MANY_REQUESTS and not response.is_server_error:
                break
        if wait is not None:
            sleep(wait)
    raise problem
