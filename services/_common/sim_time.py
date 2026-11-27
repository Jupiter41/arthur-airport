"""Simulation instants use naive UTC internally, including legacy naive inputs."""
from datetime import datetime, timezone
from typing import Any


def parse_sim_time(value: Any) -> datetime:
    if not isinstance(value, datetime):
        value = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc)
    return value.replace(tzinfo=None)
