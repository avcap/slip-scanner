"""Collector configuration, loaded from YAML."""

from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from slip_scanner.matching import STATS


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class WindowPull(_Strict):
    """Due between two local times on the day of the game."""

    start: time = Field(alias="from")
    until: time

    @model_validator(mode="after")
    def check_order(self) -> "WindowPull":
        if self.start >= self.until:
            raise ValueError("`from` must be earlier than `until`")
        return self

    def is_due(self, starts_at: datetime, now: datetime, timezone: ZoneInfo) -> bool:
        local = now.astimezone(timezone)
        same_day = starts_at.astimezone(timezone).date() == local.date()
        return same_day and self.start <= local.time() < self.until


class BeforeTipPull(_Strict):
    """Due in the last minutes before each game starts."""

    minutes_before_tip: int = Field(gt=0)

    def is_due(self, starts_at: datetime, now: datetime, timezone: ZoneInfo) -> bool:
        return starts_at - timedelta(minutes=self.minutes_before_tip) <= now


Names = Annotated[tuple[str, ...], Field(min_length=1)]


def _reject_duplicates(names: tuple[str, ...]) -> tuple[str, ...]:
    if len(set(names)) != len(names):
        raise ValueError("contains duplicates")
    return names


class SourceConfig(_Strict):
    books: Names
    markets: Names
    # Required for a source that charges credits.
    monthly_credits: int | None = Field(default=None, gt=0)

    _unique = field_validator("books", "markets")(_reject_duplicates)


class ComparisonConfig(_Strict):
    # The book whose price is taken as the true one.
    fair_book: str
    # Flag a bet worth at least this much more than it costs. 0.03 is 3%.
    minimum_value: float = Field(ge=0, lt=1)


class StorageConfig(_Strict):
    # How long the live database keeps a game's rows after it starts.
    keep_days: int = Field(gt=0)


class WatchConfig(_Strict):
    # The apps that are read every time.
    apps: Names
    every_seconds: int = Field(ge=10)
    # Every book and app, this often.
    everything_every_seconds: int = Field(ge=60)


class CollectorConfig(_Strict):
    sport: str
    timezone: ZoneInfo
    sources: dict[str, SourceConfig] = Field(min_length=1)
    apps: tuple[str, ...] = ()
    pulls: dict[str, WindowPull | BeforeTipPull] = Field(min_length=1)
    comparison: ComparisonConfig
    storage: StorageConfig
    watch: WatchConfig

    _unique = field_validator("apps")(_reject_duplicates)

    @field_validator("sport")
    @classmethod
    def check_sport(cls, sport: str) -> str:
        if sport not in STATS:
            raise ValueError(f"unknown sport; known: {', '.join(STATS)}")
        return sport

    @model_validator(mode="after")
    def check_fair_book(self) -> "CollectorConfig":
        if not any(self.comparison.fair_book in source.books for source in self.sources.values()):
            raise ValueError(f"no source collects the fair book {self.comparison.fair_book}")
        if unknown := set(self.watch.apps) - set(self.apps):
            raise ValueError(f"watch lists apps that are not under apps: {', '.join(sorted(unknown))}")
        return self

    @classmethod
    def load(cls, path: Path) -> "CollectorConfig":
        return cls.model_validate(yaml.safe_load(path.read_text()))
