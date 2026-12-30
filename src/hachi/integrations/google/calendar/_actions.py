"""The Google Calendar actions, and the timezone helpers they share."""

from __future__ import annotations

import datetime
import zoneinfo

from hachi.core.agent import make_idempotency_key
from hachi.core.config import DEFAULT_TIMEZONE, resolve_timezone_name, resolve_tzinfo
from hachi.integrations.google.service import GoogleService
from hachi.integrations.validators import (
    validate_emails,
    validate_iso_datetime,
    validate_rrule,
    validate_time_range,
)

# Last resort when nothing on the host resolves (see hachi.core.config).
_DEFAULT_TZ = DEFAULT_TIMEZONE
# The working hours google_find_free_time searches, in the user's timezone.
_WORK_START = datetime.time(9)
_WORK_END = datetime.time(17)


def _now(tz: datetime.tzinfo) -> datetime.datetime:
    """Return the current time in ``tz``."""
    return datetime.datetime.now(tz)


def _busy_windows(
    busy_slots: list[dict[str, str]], tz: datetime.tzinfo
) -> list[tuple[datetime.datetime, datetime.datetime]]:
    """Return the freeBusy windows as sorted ``(start, end)`` pairs in ``tz``.

    Raises:
        KeyError, TypeError, ValueError: A window lacks a readable start or end.
    """
    return sorted(
        (
            datetime.datetime.fromisoformat(slot["start"]).astimezone(tz),
            datetime.datetime.fromisoformat(slot["end"]).astimezone(tz),
        )
        for slot in busy_slots
    )


def _first_free_slot(
    busy: list[tuple[datetime.datetime, datetime.datetime]],
    start: datetime.datetime,
    end: datetime.datetime,
    length: datetime.timedelta,
) -> datetime.datetime | None:
    """Return the start of the first gap of ``length`` in working hours, or None.

    Args:
        busy: Busy windows sorted by start, in the same timezone as ``start``.
        start: The earliest the slot may begin.
        end: The latest the slot may end.
        length: How long the slot must be.
    """
    tz = start.tzinfo
    day = start.date()
    while day <= end.date():
        cursor = max(start, datetime.datetime.combine(day, _WORK_START, tzinfo=tz))
        close = min(end, datetime.datetime.combine(day, _WORK_END, tzinfo=tz))
        for busy_start, busy_end in busy:
            if busy_end <= cursor:
                continue
            if busy_start >= close:
                break
            if busy_start - cursor >= length:
                return cursor
            cursor = max(cursor, busy_end)
        if close - cursor >= length:
            return cursor
        day += datetime.timedelta(days=1)
    return None


def _free_slot_text(
    busy_slots: list[dict[str, str]],
    now: datetime.datetime,
    days_ahead: int,
    duration_minutes: int,
    tz_name: str,
) -> str:
    """Describe the first free working-hours slot, or "" when the busy list can't be read."""
    try:
        busy = _busy_windows(busy_slots, now.tzinfo or datetime.UTC)
    except (KeyError, TypeError, ValueError):
        return ""
    length = datetime.timedelta(minutes=duration_minutes)
    hours = f"working hours ({_WORK_START:%H:%M} to {_WORK_END:%H:%M})"
    slot = _first_free_slot(busy, now, now + datetime.timedelta(days=days_ahead), length)
    if slot is None:
        return f" No free {duration_minutes}-minute slot in {hours} in the next {days_ahead} days."
    return (
        f" First free {duration_minutes}-minute slot in {hours}: "
        f"{slot:%Y-%m-%d %H:%M} to {slot + length:%H:%M} ({tz_name})."
    )


def day_bounds(date_iso: str) -> tuple[str, str]:
    """Return the start of a date and of the next one, in the user's timezone.

    Raises:
        ValueError: ``date_iso`` is not a YYYY-MM-DD date.
    """
    day = datetime.date.fromisoformat(date_iso)
    # Both ends are local midnights, so a day with a clock change is 23 or 25 hours long.
    start, end = (
        datetime.datetime.combine(d, datetime.time.min, tzinfo=resolve_tzinfo())
        for d in (day, day + datetime.timedelta(days=1))
    )
    return start.isoformat(), end.isoformat()


def _local_timezone() -> str:
    """Return the user's IANA timezone name (never a bare UTC offset).

    Delegates to :func:`hachi.core.config.resolve_timezone_name`, which walks
    ``HACHI_TIMEZONE`` → ``[locale] timezone`` → ``/etc/localtime`` →
    ``/etc/timezone`` → offset match → UTC.

    BB-122: don't read ``datetime.now().astimezone().tzinfo`` here. It is a
    fixed-offset ``datetime.timezone`` that never exposes ``.key``, so every
    event would be created in UTC no matter what the user's zone is.
    """
    return resolve_timezone_name()


def _normalise_datetime(iso: str, tz: datetime.tzinfo) -> str:
    """Attach *tz*'s offset to a naive ISO datetime; leave aware values alone.

    Google resolves a datetime with no offset in the event's ``timeZone``, so
    ``2026-03-02T10:00:00`` on an IST host used to land at 15:30 IST.  Values
    that already carry an offset (``Z``, ``+05:30``) pin an instant and are
    passed through unchanged.
    """
    text = iso.strip()
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        return iso
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return parsed.isoformat()


class _CalendarActions(GoogleService):
    """The Calendar operations each tool calls; CalendarService adds the tools."""

    @staticmethod
    def _dt_field(iso: str, timezone: str = "") -> dict[str, str]:
        """Build a Calendar API dateTime object with an explicit timeZone.

        Google requires a named timeZone for recurring events even when the dateTime
        string already contains an offset or trailing 'Z'.  Including it for all
        event types is safe and avoids 400s on RRULE requests.

        A naive ``iso`` (no UTC offset) is interpreted in the resolved zone before
        it is sent, so Google cannot fall back to UTC for it (BB-122).

        Args:
            iso:      ISO-8601 datetime string.
            timezone: IANA timezone name to embed.  Falls back to the user's
                      configured/host timezone (see hachi.core.config).
        """
        tz_name = timezone if timezone else _local_timezone()
        return {
            "dateTime": _normalise_datetime(iso, resolve_tzinfo(tz_name)),
            "timeZone": tz_name,
        }

    def create_calendar_event(  # noqa: PLR0913 - one parameter per field of the tool schema
        self,
        title: str,
        start_time_iso: str,
        end_time_iso: str,
        *,
        description: str = "",
        create_meet_link: bool = False,
        attendees: list[str] | None = None,
        timezone: str = "",
    ) -> str:
        """Creates a Google Calendar event, optionally attaching a Google Meet link.

        Args:
            title:           Event title.
            start_time_iso:  Start time in ISO-8601 format.
            end_time_iso:    End time in ISO-8601 format.
            description:     Optional event description.
            create_meet_link: Attach a Google Meet link if True.
            attendees:       Optional list of attendee email addresses.
            timezone:        IANA timezone name (e.g. "America/New_York").  Defaults
                             to the user's configured/host timezone.
        """
        from typing import Any as _Any

        # UC-CAL-002: validate start/end datetimes and the range.
        ok_range, range_or_err = validate_time_range(start_time_iso, end_time_iso)
        if not ok_range:
            return f"❌ Invalid time range: {range_or_err}"

        # UC-CAL-001: validate attendee emails.
        normalized_attendees: list[str] | None = None
        if attendees:
            ok_emails, emails_or_err = validate_emails(attendees)
            if not ok_emails:
                return f"❌ {emails_or_err}"
            normalized_attendees = emails_or_err  # type: ignore[assignment]

        tz = timezone if timezone else _local_timezone()

        event: dict[str, _Any] = {
            "summary": title,
            "description": description,
            "start": self._dt_field(start_time_iso, tz),
            "end": self._dt_field(end_time_iso, tz),
        }

        if normalized_attendees:
            event["attendees"] = [{"email": email} for email in normalized_attendees]

        params: dict[str, _Any] = {}
        if create_meet_link:
            import uuid

            event["conferenceData"] = {
                "createRequest": {
                    "requestId": str(uuid.uuid4()),
                    "conferenceSolutionKey": {"type": "hangoutsMeet"},
                }
            }
            params["conferenceDataVersion"] = 1

        response = self.client.post(
            "/calendar/v3/calendars/primary/events",
            params=params,
            json_data=event,
            # Key on the logical event, not the body (a Meet requestId is a random uuid),
            # so a retried create does not produce a duplicate event/invite.
            idempotency_key=make_idempotency_key(
                "calendar.create_event", title, f"{start_time_iso}\x00{end_time_iso}"
            ),
        )
        link = response.get("htmlLink", "")
        meet_link = response.get("hangoutLink", "")

        result = f"Event created successfully! Link: {link}"
        if meet_link:
            result += f"\nGoogle Meet Link: {meet_link}"

        return result

    def get_upcoming_events(self, max_results: int = 5) -> str:
        """Gets the next upcoming calendar events."""
        now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None).isoformat() + "Z"

        response = self.client.get(
            "/calendar/v3/calendars/primary/events",
            params={
                "timeMin": now,
                "maxResults": max_results,
                "singleEvents": "true",
                "orderBy": "startTime",
            },
        )
        events = response.get("items", [])

        if not events:
            return "No upcoming events found."

        result = []
        for e in events:
            start = e["start"].get("dateTime", e["start"].get("date"))
            result.append(f"[{start}] {e.get('summary', 'Busy')}")

        return "\n".join(result)

    def find_free_time(
        self,
        duration_minutes: int = 60,
        days_ahead: int = 3,
        timezone: str = "",
    ) -> str:
        """Scans the calendar to find the next available time slot.

        The slot is the first gap of ``duration_minutes`` within working hours
        (09:00 to 17:00 in ``timezone``) over the next ``days_ahead`` days; the
        reply also lists the busy windows (BB-196).

        Args:
            duration_minutes: Desired meeting length in minutes.
            days_ahead:       How many calendar days to look ahead.
            timezone:         IANA timezone for interpreting working hours.  Defaults
                              to the user's configured/host timezone.
        """
        if duration_minutes < 1:
            return "❌ duration_minutes must be at least 1."
        # UC-CAL-004: use the caller's timezone rather than blind UTC.
        tz_name = timezone if timezone else _local_timezone()
        try:
            tz: datetime.tzinfo = zoneinfo.ZoneInfo(tz_name)
        except (zoneinfo.ZoneInfoNotFoundError, KeyError):
            tz_name = _DEFAULT_TZ
            tz = datetime.UTC

        now_local = _now(tz)
        time_min = now_local.isoformat()
        time_max = (now_local + datetime.timedelta(days=days_ahead)).isoformat()

        response = self.client.post(
            "/calendar/v3/freeBusy",
            json_data={
                "timeMin": time_min,
                "timeMax": time_max,
                "items": [{"id": "primary"}],
                "timeZone": tz_name,
            },
        )

        calendars = response.get("calendars", {})
        primary = calendars.get("primary", {})
        busy_slots = primary.get("busy", [])

        slot_text = _free_slot_text(busy_slots, now_local, days_ahead, duration_minutes, tz_name)
        if not busy_slots:
            return (
                f"The calendar is completely free for the next {days_ahead} days "
                f"starting from {time_min} ({tz_name}).{slot_text}"
            )

        return (
            f"Busy slots found ({tz_name}): {busy_slots}. "
            f"Please pick a time outside these windows.{slot_text}"
        )

    def update_event(
        self,
        event_id: str,
        summary: str | None = None,
        start_time_iso: str | None = None,
        end_time_iso: str | None = None,
        timezone: str = "",
    ) -> str:
        """Updates an existing calendar event.

        Args:
            event_id:       ID of the event to update.
            summary:        New event title (optional).
            start_time_iso: New start time in ISO-8601 format (optional).
            end_time_iso:   New end time in ISO-8601 format (optional).
            timezone:       IANA timezone name to embed in updated times (optional).
        """
        # UC-CAL-002: validate datetimes if provided.
        if start_time_iso:
            ok, result_or_err = validate_iso_datetime(start_time_iso)
            if not ok:
                return f"❌ Invalid start_time_iso: {result_or_err}"
        if end_time_iso:
            ok, result_or_err = validate_iso_datetime(end_time_iso)
            if not ok:
                return f"❌ Invalid end_time_iso: {result_or_err}"
        if start_time_iso and end_time_iso:
            ok_range, range_or_err = validate_time_range(start_time_iso, end_time_iso)
            if not ok_range:
                return f"❌ Invalid time range: {range_or_err}"

        tz = timezone if timezone else _local_timezone()

        # First, fetch the existing event
        event = self.client.get(f"/calendar/v3/calendars/primary/events/{event_id}")

        if summary:
            event["summary"] = summary
        if start_time_iso:
            event["start"] = self._dt_field(start_time_iso, tz)
        if end_time_iso:
            event["end"] = self._dt_field(end_time_iso, tz)

        response = self.client.patch(
            f"/calendar/v3/calendars/primary/events/{event_id}", json_data=event
        )
        link = response.get("htmlLink", "")
        return f"Event updated successfully! Link: {link}"

    def delete_event(self, event_id: str) -> str:
        """Deletes a calendar event (requires approval).

        Args:
            event_id: ID of the event to delete.
        """
        # UC-CAL-005: gate behind approval before deleting.
        ok, reason = self.require_approval(
            action="delete_event",
            summary=f"Delete calendar event {event_id}",
            detail=f"This will permanently remove event id={event_id} from Google Calendar.",
        )
        if not ok:
            return f"⛔ Action not approved: {reason}"

        self.client.delete(f"/calendar/v3/calendars/primary/events/{event_id}")
        return f"Event {event_id} has been deleted."

    def create_recurring_event(  # noqa: PLR0913 - one parameter per field of the tool schema
        self,
        title: str,
        start_time_iso: str,
        end_time_iso: str,
        recurrence_rule: str,
        *,
        description: str = "",
        attendees: list[str] | None = None,
        create_meet_link: bool = False,
        timezone: str = "",
    ) -> str:
        """Creates a recurring Google Calendar event using an RFC 5545 RRULE.

        Common recurrence_rule examples:
          - Daily:         RRULE:FREQ=DAILY
          - Every weekday: RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR
          - Weekly Monday: RRULE:FREQ=WEEKLY;BYDAY=MO
          - Monthly 1st:   RRULE:FREQ=MONTHLY;BYDAY=1MO
          - Until a date:  RRULE:FREQ=DAILY;UNTIL=20261231T235959Z
          - N occurrences: RRULE:FREQ=WEEKLY;COUNT=10

        Args:
            title:            Event title.
            start_time_iso:   Start time in ISO-8601 format.
            end_time_iso:     End time in ISO-8601 format.
            recurrence_rule:  RFC 5545 RRULE string.
            description:      Optional event description.
            attendees:        Optional attendee email addresses.
            create_meet_link: Attach a Google Meet link if True.
            timezone:         IANA timezone name (e.g. "America/New_York").
        """
        from typing import Any as _Any

        # UC-CAL-002: validate start/end range.
        ok_range, range_or_err = validate_time_range(start_time_iso, end_time_iso)
        if not ok_range:
            return f"❌ Invalid time range: {range_or_err}"

        # UC-CAL-003: validate RRULE.
        ok_rrule, rrule_or_err = validate_rrule(recurrence_rule)
        if not ok_rrule:
            return f"❌ Invalid recurrence rule: {rrule_or_err}"

        # Normalize: ensure RRULE: prefix is present for the API.
        normalized_rule = recurrence_rule
        if not normalized_rule.startswith("RRULE:"):
            normalized_rule = f"RRULE:{normalized_rule}"

        # UC-CAL-001: validate attendee emails.
        normalized_attendees: list[str] | None = None
        if attendees:
            ok_emails, emails_or_err = validate_emails(attendees)
            if not ok_emails:
                return f"❌ {emails_or_err}"
            normalized_attendees = emails_or_err  # type: ignore[assignment]

        tz = timezone if timezone else _local_timezone()

        event: dict[str, _Any] = {
            "summary": title,
            "description": description,
            "start": self._dt_field(start_time_iso, tz),
            "end": self._dt_field(end_time_iso, tz),
            "recurrence": [normalized_rule],
        }

        if normalized_attendees:
            event["attendees"] = [{"email": e} for e in normalized_attendees]

        params: dict[str, _Any] = {}
        if create_meet_link:
            import uuid

            event["conferenceData"] = {
                "createRequest": {
                    "requestId": str(uuid.uuid4()),
                    "conferenceSolutionKey": {"type": "hangoutsMeet"},
                }
            }
            params["conferenceDataVersion"] = 1

        response = self.client.post(
            "/calendar/v3/calendars/primary/events",
            params=params,
            json_data=event,
            # Key includes the RRULE so a retried create can't duplicate the series.
            idempotency_key=make_idempotency_key(
                "calendar.create_recurring",
                title,
                f"{start_time_iso}\x00{end_time_iso}\x00{normalized_rule}",
            ),
        )
        link = response.get("htmlLink", "")
        meet_link = response.get("hangoutLink", "")
        result = f"Recurring event created! Rule: {normalized_rule}  Link: {link}"
        if meet_link:
            result += f"\nMeet: {meet_link}"
        return result

    def get_events_for_date(self, date_iso: str, max_results: int = 20) -> str:
        """Return all calendar events that fall on a given date (YYYY-MM-DD).

        Used by the day-planning tool to fetch what's scheduled on a specific day.
        """
        try:
            time_min, time_max = day_bounds(date_iso)
        except ValueError:
            return f"❌ Invalid date (expected YYYY-MM-DD): {date_iso}"

        response = self.client.get(
            "/calendar/v3/calendars/primary/events",
            params={
                "timeMin": time_min,
                "timeMax": time_max,
                "maxResults": max_results,
                "singleEvents": "true",
                "orderBy": "startTime",
            },
        )
        events = response.get("items", [])
        if not events:
            return f"No events scheduled for {date_iso}."

        lines = []
        for e in events:
            start = e["start"].get("dateTime", e["start"].get("date", ""))
            end = e["end"].get("dateTime", e["end"].get("date", ""))
            # Show only the time portion for readability.
            start_t = start[11:16] if len(start) > 10 else start
            end_t = end[11:16] if len(end) > 10 else end
            attendee_count = len(e.get("attendees", []))
            attend_note = f" ({attendee_count} attendees)" if attendee_count else ""
            meet = " 📹" if e.get("hangoutLink") else ""
            lines.append(
                f"{start_t}–{end_t}  {e.get('summary', 'Busy')}{attend_note}{meet}"  # noqa: RUF001 - a time range
                f"  [id={e.get('id', '')}]"
            )
        return "\n".join(lines)
