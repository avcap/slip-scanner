"""Requests to public addresses that need no key or login."""

import time
from collections.abc import Callable, Mapping

import httpx

from slip_scanner.collector.provider import ProviderError

RETRY_WAITS = (5.0, 30.0)
SECONDS_BETWEEN_REQUESTS = 1.0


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


class PublicSite:
    """A site read one request at a time, with a pause in between."""

    def __init__(
        self,
        name: str,
        base_url: str,
        *,
        headers: Mapping[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._name = name
        self._base_url = base_url
        self._sleep = sleep
        self._client = httpx.Client(timeout=30, transport=transport, headers=headers)
        self._requested = False

    def close(self) -> None:
        self._client.close()

    def read[T](self, path: str, params: Mapping[str, str], parse: Callable[[httpx.Response], T]) -> T:
        """Parse one answer. An answer that no longer fits is reported as a changed format."""
        if self._requested:
            self._sleep(SECONDS_BETWEEN_REQUESTS)
        self._requested = True
        response = get(self._client, f"{self._base_url}/{path}", params, self._sleep)
        try:
            return parse(response)
        except (LookupError, TypeError, ValueError, AttributeError, ArithmeticError) as error:
            raise ProviderError(
                f"{self._name}'s format changed: {type(error).__name__} {error}", fatal=True
            ) from error
