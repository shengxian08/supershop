"""Strict channel instants, without inferring a timezone or a missing date."""

import re
from datetime import datetime

_RFC3339 = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})"
)


def channel_time(value: object) -> datetime:
    if (not isinstance(value, str) or not _RFC3339.fullmatch(value)
            or value.endswith("-00:00")):
        raise ValueError("Invalid channel timestamp")
    # datetime also rejects impossible dates and offset ranges.
    return datetime.fromisoformat(value)
