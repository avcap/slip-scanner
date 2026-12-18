"""What each pick'em app pays, loaded from YAML."""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from slip_scanner.pricing.slips import PayoutSchedule, flex_break_even_probability


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Entry(_Strict):
    name: str
    picks: int
    # Total returned per 1 staked, by number of correct picks.
    pays: dict[int, float]

    @property
    def needs(self) -> float:
        """The chance each pick needs for the entry to break even, when all its picks are equally likely."""
        return flex_break_even_probability(PayoutSchedule(self.picks, self.pays))


class AppPayouts(_Strict):
    # Whether the numbers were checked by hand in the app.
    verified: bool
    source: str
    # Shown with the picks.
    note: str = ""
    # Whether every pick shows its own payout, like 1.78x, and an entry pays them multiplied together. `pays`
    # is then what the entry adds to that.
    priced_per_pick: bool = False
    entries: tuple[Entry, ...] = Field(min_length=1)

    @field_validator("entries")
    @classmethod
    def easiest_first(cls, entries: tuple[Entry, ...]) -> tuple[Entry, ...]:
        """Sorted by what they need, which also rejects payouts that cannot be right."""
        return tuple(sorted(entries, key=lambda entry: entry.needs))

    @property
    def easiest(self) -> Entry:
        return self.entries[0]


Payouts = dict[str, AppPayouts]


def load_payouts(path: Path) -> Payouts:
    return TypeAdapter(Payouts).validate_python(yaml.safe_load(path.read_text()) or {})
