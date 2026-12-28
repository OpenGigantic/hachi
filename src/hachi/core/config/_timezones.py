"""IANA timezone resolution: one resolver for the whole engine (BB-122).

Two consumers need to know "what is the user's timezone?":

* :mod:`hachi.integrations.google.calendar` must send a **named** IANA zone
  alongside every event time (Google resolves naive/offset-only datetimes in the
  event's ``timeZone``),
* :mod:`hachi.jobs.scheduler` evaluates ``timezone = "local"`` cron schedules.

Both use this resolver instead of guessing on their own. A local guess is
unreliable: ``datetime.now().astimezone().tzinfo`` is a fixed-offset
``datetime.timezone`` that never exposes ``.key``, so a ``hasattr(tz, "key")``
check never matches and the result falls back to ``"UTC"`` on every host, which
sends IST meetings 5h30m into the future (BB-122).

Resolution precedence (highest first):

1. ``HACHI_TIMEZONE`` environment variable
2. ``[locale] timezone`` in ``settings.toml``
3. ``TZ`` environment variable, the zone of this process or its container. It can
   name a zone, a zone file or a link to one, or hold a rule
4. the ``/etc/localtime`` symlink target (Linux and macOS)
5. the ``/etc/timezone`` file (Debian / Ubuntu)
6. a match of the offsets of the next year against
   :func:`zoneinfo.available_timezones` (Windows)
7. ``"UTC"`` as the last resort

``"local"`` (and an empty value) means "ask the host", so it falls through to
steps 3-7.  Every candidate is validated with :class:`zoneinfo.ZoneInfo` and
dropped on failure, so a typo in ``HACHI_TIMEZONE`` degrades to the host zone
instead of embedding a name no API will accept.
"""

from __future__ import annotations

import datetime
import logging
import os
import time
import zoneinfo
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

#: Last-resort zone when the host cannot be determined.
DEFAULT_TIMEZONE = "UTC"

#: Environment variable that overrides the settings file (highest precedence).
TIMEZONE_ENV_VAR = "HACHI_TIMEZONE"

#: ``/etc/localtime`` is a symlink into the zoneinfo database on Linux and macOS
#: (macOS: ``/etc/localtime -> /var/db/timezone/zoneinfo/Asia/Kolkata``).
LOCALTIME_SYMLINK = Path("/etc/localtime")

#: Debian-family hosts store the zone name as plain text here.
ETC_TIMEZONE_FILE = Path("/etc/timezone")

#: Component that precedes the zone name in a zoneinfo database path.
_ZONEINFO_COMPONENT = "zoneinfo"

#: Values that mean "not configured; ask the host instead".
_UNSET_VALUES = frozenset({"", "local"})


def _valid(name: str | None) -> str | None:
    """Return *name* when it is a real IANA zone, otherwise ``None``.

    ``None``, an empty string and ``"local"`` all mean "nothing usable here",
    so they return ``None`` and the caller falls through to the next source.
    """
    if name is None:
        return None
    candidate = name.strip()
    if candidate.lower() in _UNSET_VALUES:
        return None
    if candidate.lower() in ("utc", "z"):
        return DEFAULT_TIMEZONE
    try:
        zoneinfo.ZoneInfo(candidate)
    except Exception:
        # Unknown / malformed / missing tzdata: fall through rather than emit a
        # name the Calendar API would reject with a 400.
        logger.debug("Ignoring invalid timezone %r", candidate)
        return None
    return candidate


def _name_from_zoneinfo_path(path: str) -> str | None:
    """Extract the IANA name from a zoneinfo database path.

    ``/var/db/timezone/zoneinfo/Asia/Kolkata`` and
    ``/usr/share/zoneinfo/Asia/Kolkata`` both yield ``Asia/Kolkata``; a path with
    no ``zoneinfo`` component (or one naming a zone that does not exist) yields
    ``None``.
    """
    marker = f"/{_ZONEINFO_COMPONENT}/"
    if marker in path:
        candidate = path.rsplit(marker, 1)[1]
    elif path.startswith(f"{_ZONEINFO_COMPONENT}/"):
        candidate = path[len(_ZONEINFO_COMPONENT) + 1 :]
    else:
        return None
    return _valid(candidate)


def _process_timezone() -> str | None:
    """Resolve the zone from ``TZ``, which names a zone, a file of one, or a rule."""
    from hachi.core.config._loader import read_env

    value = (read_env("TZ") or "").strip().removeprefix(":")
    if not value:
        return None
    named = _name_from_zoneinfo_path(value) or _name_from_link(Path(value)) or _valid(value)
    if named is None and Path(value) == LOCALTIME_SYMLINK:
        return None  # The zone of the host, which the next sources can name.
    # The clock of this process follows a rule such as ``JST-9``.
    return named or _offset_matched_timezone()


def _symlinked_localtime() -> str | None:
    """Resolve the zone from the ``/etc/localtime`` symlink (Linux, macOS)."""
    return _name_from_link(LOCALTIME_SYMLINK)


def _name_from_link(link: Path) -> str | None:
    """Return the zone whose file *link* leads to."""
    try:
        target = os.readlink(link)
    except (OSError, ValueError):
        # Not a symlink (some distros copy the file) or not readable.
        return None
    return _name_from_zoneinfo_path(target)


def _etc_timezone() -> str | None:
    """Resolve the zone from ``/etc/timezone`` (Debian / Ubuntu)."""
    try:
        text = ETC_TIMEZONE_FILE.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return _valid(text)


def _settings_timezone() -> str | None:
    """Return ``[locale] timezone`` from the resolved config, if it is set.

    Imported lazily: ``_loader`` pulls in platformdirs/tomlkit, and this
    module is imported from the calendar tool path.
    """
    try:
        from hachi.core.config._loader import load_effective_config

        configured: object = load_effective_config().locale.timezone
        # ResolvedConfig is pydantic-typed, but load_effective_config is annotated
        # Any at this seam; narrow explicitly so mypy --strict checks the real type.
        return configured if isinstance(configured, str) else None
    except Exception:
        # A broken/unreadable config must never take down calendar or schedules.
        logger.debug("Could not read [locale] timezone from settings", exc_info=True)
        return None


def _env_timezone() -> str | None:
    """Return the raw ``HACHI_TIMEZONE`` value (validated by the caller)."""
    from hachi.core.config._loader import read_env

    return read_env(TIMEZONE_ENV_VAR)


def _offset_matched_timezone() -> str | None:
    """Find a canonical zone whose offset matches the host's now and for the next year.

    Used when neither ``/etc/localtime`` nor ``/etc/timezone`` is available
    (containers, Windows).  Abbreviations are ambiguous (``IST`` is Ireland,
    Israel and India), so a candidate whose abbreviation matches
    :data:`time.tzname` wins; otherwise the first offset match in sorted order
    is used so the result is deterministic.  Today's offset alone would give
    Berlin a zone without summer time in winter (BB-790).  When no zone has the
    same offset all year, the one that differs on the fewest days wins (BB-814).
    """
    try:
        now = datetime.datetime.now()
        local_offset = now.astimezone().utcoffset()
        available = zoneinfo.available_timezones()
        coming = _read_coming_offsets(now)
    except Exception:
        logger.debug("Offset matching unavailable", exc_info=True)
        return None
    if local_offset is None:
        return None

    abbreviations = {name for name in time.tzname if name}
    closest: str | None = None
    fewest = len(coming) + 1
    for name in sorted(available):
        # posix/right are duplicates of the canonical zones (right/ adds a
        # leap-second table); never return them.
        if name.startswith(("posix/", "right/")):
            continue
        try:
            zone = zoneinfo.ZoneInfo(name)
            localised = now.astimezone(zone)
        except Exception:
            continue
        if localised.utcoffset() != local_offset:
            continue
        differing = sum(moment.astimezone(zone).utcoffset() != offset for moment, offset in coming)
        if not differing and localised.tzname() in abbreviations:
            return name
        if differing < fewest:
            closest, fewest = name, differing
    return closest


def _read_coming_offsets(
    now: datetime.datetime,
) -> list[tuple[datetime.datetime, datetime.timedelta | None]]:
    """Return the offset of the host's clock on each day of the next year."""
    days = (now.timestamp() + day * 86_400 for day in range(366))
    moments = [datetime.datetime.fromtimestamp(day).astimezone() for day in days]
    return [(moment, moment.utcoffset()) for moment in moments]


def resolve_timezone_name() -> str:
    """Return the user's IANA timezone name (never raises, never ``None``).

    Walks the precedence chain documented at module level and always returns a
    name that :class:`zoneinfo.ZoneInfo` accepts.
    """
    sources: tuple[Callable[[], str | None], ...] = (
        _env_timezone,
        _settings_timezone,
        _process_timezone,
        _symlinked_localtime,
        _etc_timezone,
        _offset_matched_timezone,
    )
    for read in sources:
        resolved = _valid(read())
        if resolved is not None:
            return resolved
    return DEFAULT_TIMEZONE


def resolve_tzinfo(name: str | None = None) -> datetime.tzinfo:
    """Return a ``tzinfo`` for *name*, falling back to the host zone.

    ``None``, an empty string, ``"local"`` and invalid names all resolve to the
    host zone via :func:`resolve_timezone_name`; the returned object is always
    usable (``datetime.UTC`` in the pathological case where even ``"UTC"`` is
    unavailable).
    """
    validated = _valid(name)
    if validated is not None:
        return zoneinfo.ZoneInfo(validated)
    try:
        return zoneinfo.ZoneInfo(resolve_timezone_name())
    except Exception:  # pragma: no cover - only if the tz database vanished
        return datetime.UTC
