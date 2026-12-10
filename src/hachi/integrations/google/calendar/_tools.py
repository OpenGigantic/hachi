"""CalendarService: the Calendar scopes and the tools that expose each action."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.integrations.google.calendar._actions import _CalendarActions

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry


class CalendarService(_CalendarActions):
    """Google Calendar: create, list, update, and delete events, and find free time."""

    @property
    def required_scopes(self) -> list[str]:
        # calendar.events: create/update/delete events
        # calendar.readonly: needed for freeBusy queries (/calendar/v3/freeBusy)
        return [
            "https://www.googleapis.com/auth/calendar.events",
            "https://www.googleapis.com/auth/calendar.readonly",
        ]

    def register_tools(self, registry: ToolRegistry) -> None:
        """Register Google Calendar tools into the agent's tool registry."""
        registry.register(
            {
                "name": "google_create_event",
                "description": "Schedule a Google Calendar event. Time must be in ISO 8601 format.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "Title of the event"},
                        "start_time_iso": {
                            "type": "string",
                            "description": "Start time in ISO format. Include the local "
                            "timezone offset (e.g., 2026-05-01T23:30:00+05:30); a value "
                            "with no offset is interpreted in the configured/host timezone.",
                        },
                        "end_time_iso": {
                            "type": "string",
                            "description": "End time in ISO format INCLUDING the local timezone "
                            "offset (e.g., 2026-05-02T00:30:00+05:30)",
                        },
                        "description": {"type": "string"},
                        "create_meet_link": {
                            "type": "boolean",
                            "description": "If true, automatically generates and attaches a "
                            "Google Meet video conference link.",
                        },
                        "attendees": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "List of email addresses to invite",
                        },
                        "timezone": {
                            "type": "string",
                            "description": "IANA timezone name (e.g. 'America/New_York'). "
                            "Defaults to the user's configured or host timezone.",
                        },
                    },
                    "required": ["title", "start_time_iso", "end_time_iso"],
                },
            },
            self.create_calendar_event,
        )

        registry.register(
            {
                "name": "google_list_events",
                "description": "Get the user's upcoming Google Calendar events.",
                "input_schema": {
                    "type": "object",
                    "properties": {"max_results": {"type": "integer"}},
                },
            },
            self.get_upcoming_events,
        )

        registry.register(
            {
                "name": "google_find_free_time",
                "description": "Analyze the calendar to find free time slots. Returns the first "
                "free slot of the requested length in working hours (09:00 to 17:00) and the "
                "busy periods to avoid.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "duration_minutes": {
                            "type": "integer",
                            "description": "Duration of the meeting in minutes",
                        },
                        "days_ahead": {
                            "type": "integer",
                            "description": "How many days ahead to check",
                        },
                        "timezone": {
                            "type": "string",
                            "description": "IANA timezone name for interpreting working hours "
                            "(e.g. 'Europe/London'). Defaults to the user's configured or "
                            "host timezone.",
                        },
                    },
                },
            },
            self.find_free_time,
        )

        registry.register(
            {
                "name": "google_update_event",
                "description": "Reschedule or rename an existing calendar event. You must provide "
                "the exact event_id.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "event_id": {
                            "type": "string",
                            "description": "The ID of the event to update",
                        },
                        "summary": {"type": "string", "description": "New title (optional)"},
                        "start_time_iso": {
                            "type": "string",
                            "description": "New start time in ISO format (optional)",
                        },
                        "end_time_iso": {
                            "type": "string",
                            "description": "New end time in ISO format (optional)",
                        },
                        "timezone": {
                            "type": "string",
                            "description": "IANA timezone name to embed in updated times. "
                            "Defaults to the user's configured or host timezone.",
                        },
                    },
                    "required": ["event_id"],
                },
            },
            self.update_event,
        )

        registry.register(
            {
                "name": "google_delete_event",
                "description": "Cancel/Delete a calendar event. Requires user approval.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "event_id": {
                            "type": "string",
                            "description": "The ID of the event to delete",
                        }
                    },
                    "required": ["event_id"],
                },
            },
            self.delete_event,
        )

        registry.register(
            {
                "name": "google_create_recurring_event",
                "description": (
                    "Create a recurring Google Calendar event using an RFC 5545 RRULE. "
                    "Use this for standing meetings, daily standups, weekly reviews, etc. "
                    "Common recurrence_rule examples — "  # prose: ignore
                    "daily: 'RRULE:FREQ=DAILY', "
                    "every weekday: 'RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR', "
                    "weekly on Monday: 'RRULE:FREQ=WEEKLY;BYDAY=MO', "
                    "10 occurrences: 'RRULE:FREQ=WEEKLY;COUNT=10', "
                    "until a date: 'RRULE:FREQ=DAILY;UNTIL=20261231T235959Z'."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "Event title."},
                        "start_time_iso": {
                            "type": "string",
                            "description": "Start time with timezone offset "
                            "(e.g. 2026-06-09T10:00:00+05:30).",
                        },
                        "end_time_iso": {
                            "type": "string",
                            "description": "End time with timezone offset.",
                        },
                        "recurrence_rule": {
                            "type": "string",
                            "description": "RFC 5545 RRULE string "
                            "(e.g. 'RRULE:FREQ=WEEKLY;BYDAY=MO').",
                        },
                        "description": {
                            "type": "string",
                            "description": "Optional event description / agenda.",
                        },
                        "attendees": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Email addresses to invite.",
                        },
                        "create_meet_link": {
                            "type": "boolean",
                            "description": "Attach a Google Meet link to every occurrence.",
                        },
                        "timezone": {
                            "type": "string",
                            "description": "IANA timezone name (e.g. 'Asia/Kolkata'). "
                            "Defaults to the user's configured or host timezone.",
                        },
                    },
                    "required": ["title", "start_time_iso", "end_time_iso", "recurrence_rule"],
                },
            },
            self.create_recurring_event,
        )

        registry.register(
            {
                "name": "google_get_events_for_date",
                "description": (
                    "Fetch all calendar events on a specific date (YYYY-MM-DD). "
                    "Use this to see what's scheduled before planning a day."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "date_iso": {
                            "type": "string",
                            "description": "The date to query in YYYY-MM-DD format.",
                        },
                        "max_results": {
                            "type": "integer",
                            "description": "Maximum events to return (default 20).",
                        },
                    },
                    "required": ["date_iso"],
                },
            },
            self.get_events_for_date,
        )
