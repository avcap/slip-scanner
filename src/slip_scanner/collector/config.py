"""Collector configuration, loaded from YAML."""

from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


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


class CollectorConfig(_Strict):
    sport: str
    timezone: ZoneInfo
    sources: dict[str, SourceConfig] = Field(min_length=1)
    apps: tuple[str, ...] = ()
    pulls: dict[str, WindowPull | BeforeTipPull] = Field(min_length=1)

    _unique = field_validator("apps")(_reject_duplicates)

    @classmethod
    def load(cls, path: Path) -> "CollectorConfig":
        return cls.model_validate(yaml.safe_load(path.read_text()))
