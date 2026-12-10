"""A dependency-free matcher for 5-field cron expressions, evaluated in a timezone."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, tzinfo

from hachi.core.config import resolve_tzinfo

# day-of-week upper bound is 7 because cron allows both 0 and 7 for Sunday.
_FIELD_BOUNDS = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]  # min hr dom mon dow


def _parse_cron_field(field_expr: str, lo: int, hi: int) -> set[int]:
    """Expand a single cron field into the concrete set of values it matches."""
    values: set[int] = set()
    for raw_part in field_expr.split(","):
        part = raw_part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            base, _, step_str = part.partition("/")
            step = int(step_str)
            if step <= 0:
                raise ValueError(f"cron step must be >= 1, got {step} in {part!r}")
        else:
            base = part
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            start_str, _, end_str = base.partition("-")
            start, end = int(start_str), int(end_str)
        else:
            start = end = int(base)
        # Reject out-of-range values instead of silently accepting a field that
        # can never match (e.g. minute "99" would otherwise create a dead schedule).
        if start < lo or end > hi or start > end:
            raise ValueError(f"cron field {part!r} out of range [{lo}, {hi}]")
        for v in range(start, end + 1):
            if (v - start) % step == 0:
                values.add(v)
    return values


def _parse_cron(expr: str) -> list[set[int]]:
    """Parse a 5-field cron expression into per-field value sets."""
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError(f"cron expression must have 5 fields, got {len(fields)}: {expr!r}")
    return [_parse_cron_field(f, lo, hi) for f, (lo, hi) in zip(fields, _FIELD_BOUNDS, strict=True)]


def cron_matches(expr: str, dt: datetime) -> bool:
    """Return True if ``dt`` (minute resolution) satisfies the cron expression.

    ``dt`` may be in any timezone (including naive, which is treated as UTC).  The
    match is performed on the *fields* of ``dt`` as-is; callers wanting local-time
    semantics should convert before calling.
    """
    minute, hour, dom, mon, dow = _parse_cron(expr)
    # cron day-of-week: 0/7 = Sunday; Python isoweekday() is Mon=1..Sun=7
    cron_dow = dt.isoweekday() % 7
    if dt.minute not in minute or dt.hour not in hour or dt.month not in mon:
        return False
    # Standard cron OR semantics between day-of-month and day-of-week when both
    # are restricted; if one is a full wildcard it does not constrain.
    dom_full = dom == set(range(1, 32))
    # dow is unrestricted only when it covers every weekday (Sun-Sat); `*` expands
    # to {0..7}, so test superset of {0..6} (a lone {7} is Sunday-only, NOT full).
    dow_full = set(range(7)) <= dow
    dom_ok = dt.day in dom
    dow_ok = cron_dow in dow or (7 in dow and cron_dow == 0)
    if dom_full and dow_full:
        return True
    if dom_full:
        return dow_ok
    if dow_full:
        return dom_ok
    return dom_ok or dow_ok


def _resolve_tz(tz_name: str) -> tzinfo:
    """Resolve a timezone name to a :class:`datetime.timezone` or ``ZoneInfo`` instance.

    Accepts:
    - ``"utc"`` / ``"UTC"`` → :data:`datetime.UTC`
    - ``"local"`` → the user's configured/host timezone, resolved by
      :func:`hachi.core.config.resolve_tzinfo` (the same resolver Google
      Calendar uses, BB-122)
    - Any IANA name understood by :mod:`zoneinfo` (Python 3.9+), e.g.
      ``"America/New_York"``

    Args:
        tz_name: Timezone designator string.

    Returns:
        A :class:`tzinfo` subclass.

    Raises:
        ValueError: If the name is not recognized.
    """
    if tz_name.lower() in ("utc", "z"):
        return UTC
    if tz_name.strip().lower() == "local":
        # One resolver for the whole engine (BB-122): HACHI_TIMEZONE →
        # [locale] timezone → /etc/localtime → /etc/timezone → offset match.
        return resolve_tzinfo()
    try:
        from zoneinfo import ZoneInfo  # Python 3.9+

        return ZoneInfo(tz_name)
    except Exception as exc:
        raise ValueError(f"Unknown timezone {tz_name!r}: {exc}") from exc


def cron_next(expr: str, after: datetime, tz_name: str = "utc") -> datetime:
    """Return the next datetime strictly after ``after`` that matches ``expr``.

    The cron expression is evaluated in the timezone given by ``tz_name``
    (default ``"utc"`` for backwards-compatibility).  The returned datetime is
    always **timezone-aware UTC**.

    When ``tz_name`` is ``"local"`` or a named IANA zone the *fields* are matched
    against local wall-clock time, but the search itself steps through **UTC
    instants** and converts each one.  Stepping in local time instead would apply
    wall-clock arithmetic to a zone-aware datetime, which walks over the repeated
    hour when DST ends (01:59 EDT + 1 min = 02:00 EST, so a daily ``0 1 * * *``
    never fires the second 01:00) and into the nonexistent hour when DST starts.
    Stepping in UTC visits every real instant exactly once: an ambiguous local
    time is therefore returned once per offset (``fold`` 0 and 1), and a local
    time that does not exist is skipped rather than firing at a mismatched hour.

    Args:
        expr:    5-field cron expression.
        after:   Lower bound (exclusive).  Must be timezone-aware.
        tz_name: Timezone in which to evaluate the cron fields.

    Returns:
        Next matching UTC datetime (timezone-aware).

    Raises:
        ValueError: On malformed expression or if no match found within 4 years.
    """
    _parse_cron(expr)  # validate early

    tz = _resolve_tz(tz_name)

    # Normalize ``after`` to UTC and step in UTC, converting each candidate for the
    # field match. See the docstring: local-time stepping silently skips the
    # repeated hour when DST ends (#183) and lands on a nonexistent hour when it
    # starts.
    if after.tzinfo is None:
        after = after.replace(tzinfo=UTC)
    candidate_utc = after.astimezone(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
    # Cap the search at ~4 years to bound pathological/invalid expressions.
    for _ in range(4 * 366 * 24 * 60):
        if cron_matches(expr, candidate_utc.astimezone(tz)):
            return candidate_utc
        candidate_utc += timedelta(minutes=1)
    raise ValueError(f"no cron match found within 4 years for {expr!r}")
