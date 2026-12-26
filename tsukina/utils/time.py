"""Duration parsing and formatting utilities."""

from __future__ import annotations

import re
from datetime import timedelta

MAX_TIMEOUT_SECONDS = 28 * 24 * 60 * 60  # 28 days (Discord API limit)
MAX_SLOWMODE_SECONDS = 21600  # 6 hours (Discord API limit)

_UNIT_SECONDS = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
}

_DURATION_RE = re.compile(r"^\s*(\d+)\s*([smhdSMHD])\s*$")


def parse_duration(
    raw: str,
    *,
    max_seconds: int | None = None,
) -> timedelta:
    """Parse a duration string like '10s', '10m', '2h', '7d' into a timedelta."""
    match = _DURATION_RE.match(raw)
    if not match:
        raise ValueError(
            f"Invalid duration '{raw}'. Use a positive integer followed by s, m, h, or d (e.g. 10m, 2h, 7d)."
        )

    amount = int(match.group(1))
    unit = match.group(2).lower()
    if amount <= 0:
        raise ValueError("Duration must be greater than zero.")

    seconds = amount * _UNIT_SECONDS[unit]
    if max_seconds is not None and seconds > max_seconds:
        raise ValueError(
            f"Duration exceeds maximum allowed ({format_duration(max_seconds)})."
        )

    return timedelta(seconds=seconds)


def format_duration(seconds: int) -> str:
    """Format a duration in seconds into a human-readable string."""
    if seconds <= 0:
        return "0s"

    parts: list[str] = []
    remaining = seconds
    for unit, unit_seconds in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if remaining >= unit_seconds:
            count, remaining = divmod(remaining, unit_seconds)
            parts.append(f"{count}{unit}")
    return " ".join(parts)
