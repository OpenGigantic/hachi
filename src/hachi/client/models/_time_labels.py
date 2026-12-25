"""Turn gateway timestamps and schedules into the short labels the cockpit shows."""

from __future__ import annotations

from datetime import UTC, datetime

from hachi.core.display import EMPTY_VALUE

# What reading a timestamp from gateway JSON can raise: AttributeError when the value
# isn't a string, ValueError when the string isn't ISO 8601, and TypeError when it has
# no timezone, so it can't be compared with the current time.
_UNREADABLE_TIMESTAMP = (AttributeError, TypeError, ValueError)

# (upper bound in days, divisor, unit) for a last-used age that isn't today or yesterday.
_AGE_UNITS = ((7, 1, "d"), (30, 7, "w"), (365, 30, "mo"))
# (upper bound in seconds, divisor, unit) for a schedule interval of a minute or more.
_INTERVAL_UNITS = ((3600, 60, "m"), (86400, 3600, "h"))
# Cron day-of-week fields that mean Monday to Friday.
_WEEKDAYS = ("1-5", "1,2,3,4,5")


def _parse_iso(value: str) -> datetime:
    """Return the datetime for an ISO 8601 string, reading a trailing `Z` as UTC."""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _humanize_last_used(iso_date: str | None) -> str:
    """Return a human-readable relative date string or 'never'."""
    if not iso_date:
        return "never"
    try:
        diff_days = (datetime.now(tz=UTC) - _parse_iso(iso_date)).days
    except _UNREADABLE_TIMESTAMP:
        return "never"
    if diff_days == 0:
        return "today"
    if diff_days == 1:
        return "yesterday"
    for bound, divisor, unit in _AGE_UNITS:
        if diff_days < bound:
            return f"{diff_days // divisor}{unit} ago"
    return f"{diff_days // 365}y ago"


def _is_stale(iso_date: str | None) -> bool:
    """True when last_used is None or more than 30 days ago."""
    if not iso_date:
        return True
    try:
        d = _parse_iso(iso_date)
        now = datetime.now(tz=UTC)
        return (now - d).total_seconds() > 30 * 24 * 3600
    except _UNREADABLE_TIMESTAMP:
        return True


def _humanize_cron(cron: str, timezone: str | None) -> str:
    """Return a label such as `weekdays at 09:00` for a cron expression, or the expression.

    A time that isn't on the user's clock is marked, as in `weekdays at 09:00 UTC`.
    """
    parts = cron.split()
    if len(parts) < 5:
        return cron
    mn, hr, dom, month, dow = parts[:5]
    if dom != "*" or month != "*":
        return cron
    if dow == "*":
        day_str = "every day"
    elif dow in _WEEKDAYS:
        day_str = "weekdays"
    else:
        day_str = f"day {dow}"
    zone = " UTC" if timezone == "utc" else ""
    time_str = f" at {hr.zfill(2)}:{mn.zfill(2)}{zone}" if hr != "*" and mn != "*" else ""
    return f"{day_str}{time_str}"


def _humanize_interval(interval_seconds: float) -> str:
    """Return a label such as `every 5m` for an interval in seconds."""
    secs = int(interval_seconds)
    if secs < 60:
        return f"every {secs}s"
    for bound, divisor, unit in _INTERVAL_UNITS:
        if secs < bound:
            return f"every {round(secs / divisor)}{unit}"
    return f"every {round(secs / 86400)}d"


def _humanize_schedule(
    kind: str, cron: str | None, interval_seconds: float | None, timezone: str | None
) -> str:
    if kind == "cron" and cron:
        return _humanize_cron(cron, timezone)
    if kind == "interval" and interval_seconds is not None:
        return _humanize_interval(interval_seconds)
    return "scheduled"


def _humanize_next_run(next_run: str | None) -> str:
    if not next_run:
        return EMPTY_VALUE
    try:
        d = _parse_iso(next_run)
        diff_s = (d - datetime.now(tz=UTC)).total_seconds()
    except _UNREADABLE_TIMESTAMP:
        return next_run
    return _time_until(d, diff_s)


def _time_until(when: datetime, diff_s: float) -> str:
    """Return a label such as `in 5 min` for a run at `when`, `diff_s` seconds from now."""
    if diff_s < 0:
        return "overdue"
    if diff_s < 60:
        return "< 1 min"
    if diff_s < 3600:
        return f"in {round(diff_s / 60)} min"
    if diff_s < 86400:
        return f"in {round(diff_s / 3600)}h"
    return when.strftime("%a %H:%M")


def _format_ts(iso_ts: str | None) -> str:
    if not iso_ts:
        return EMPTY_VALUE
    try:
        d = _parse_iso(iso_ts)
    except _UNREADABLE_TIMESTAMP:
        return iso_ts or EMPTY_VALUE
    return d.strftime("%H:%M:%S")
