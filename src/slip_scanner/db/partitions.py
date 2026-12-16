"""Monthly partitions of prop_snapshot, with bounds at midnight UTC."""

import re
from datetime import UTC, datetime

from sqlalchemy import Connection, text

_PARTITION_NAME = re.compile(r"prop_snapshot_\d{4}_\d{2}")


def is_partition(table_name: str) -> bool:
    return _PARTITION_NAME.fullmatch(table_name) is not None


def ensure_month_partition(connection: Connection, moment: datetime) -> str:
    """Create the partition that holds `moment` if it is missing, and return its name."""
    if moment.tzinfo is None:
        raise ValueError("moment must be timezone-aware")
    start = moment.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = (
        start.replace(year=start.year + 1, month=1)
        if start.month == 12
        else start.replace(month=start.month + 1)
    )
    name = f"prop_snapshot_{start:%Y_%m}"
    # Identifiers and partition bounds cannot be bound parameters. Both come from a datetime only.
    connection.execute(
        text(
            f"CREATE TABLE IF NOT EXISTS {name} PARTITION OF prop_snapshot "
            f"FOR VALUES FROM ('{start.isoformat()}') TO ('{end.isoformat()}')"
        )
    )
    return name
