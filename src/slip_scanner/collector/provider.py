"""The interface every odds provider implements."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from types import TracebackType
from typing import Protocol, Self, runtime_checkable


class ProviderError(Exception):
    """A request failed. `fatal` means later requests in this run would fail too.

    Messages are stored and logged, so they must never contain the API key or a URL that includes it.
    """

    def __init__(self, message: str, *, fatal: bool = False) -> None:
        super().__init__(message)
        self.fatal = fatal


@dataclass(frozen=True)
class ScheduledGame:
    external_id: str
    home_team: str
    away_team: str
    starts_at: datetime


@dataclass(frozen=True)
class PropQuote:
    """One book's price for one prop. Prices are American odds."""

    book_key: str
    book_name: str
    market: str
    player: str
    line: Decimal
    over_price: int | None
    under_price: int | None
    updated_at: datetime | None


@dataclass(frozen=True)
class Usage:
    """Credits for the current billing month, as reported by the provider."""

    used: int
    remaining: int


class OddsProvider(Protocol):
    def __enter__(self) -> Self: ...

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None: ...

    @property
    def key(self) -> str: ...

    @property
    def sport(self) -> str: ...

    @property
    def usage(self) -> Usage | None:
        """Usage as of the latest response. None before the first."""

    def games(self, start: datetime, end: datetime) -> list[ScheduledGame]:
        """Games starting in [start, end]. Must not cost credits."""

    def props(self, game_id: str, markets: Sequence[str], books: Sequence[str]) -> list[PropQuote]: ...

    def props_cost(self, markets: Sequence[str], books: Sequence[str]) -> int:
        """The most credits one `props` call can cost."""


@runtime_checkable
class RefreshedOnAClock(Protocol):
    """A provider that hands out a stored copy of its prices and says when the next one comes."""

    def next_price_in(self, game_id: str) -> timedelta:
        """How long until the copy of this game's prices is replaced."""
