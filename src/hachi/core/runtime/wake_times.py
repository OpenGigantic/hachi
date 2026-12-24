"""Read the time that a suspended task waits for."""

from __future__ import annotations

from datetime import datetime


def read_wake_time(text: str) -> datetime:
    """Return the time that a model gave for the end of a wait, with its offset.

    Args:
        text: The time in ISO 8601. One without an offset is in the computer's time zone.

    Raises:
        ValueError: If it isn't a time, or if it is over. A task that waited for a time in the
            past would go on at once, and could do that again and again.
    """
    now = datetime.now().astimezone()
    try:
        time = datetime.fromisoformat(text.strip()).astimezone()
    except (ValueError, OverflowError) as exc:
        example = now.isoformat(timespec="seconds")
        raise ValueError(f"{text!r} is not an ISO-8601 time, such as {example}.") from exc
    if time <= now:
        raise ValueError(f"{text!r} is over. It is {now.isoformat(timespec='seconds')} now.")
    return time
