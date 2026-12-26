"""What the model is told when it looks for lasting facts in a message."""

from __future__ import annotations

import json
from datetime import date
from typing import TYPE_CHECKING, Any, TypedDict

if TYPE_CHECKING:
    from collections.abc import Mapping

# prose: off
FACT_INSTRUCTIONS = (
    "You keep a person's long-term memory. You get one message that they typed to "
    "their assistant. Save only what the message states about them, the people "
    "close to them, their work, or how they want to be helped, and only if it "
    "stays useful in later conversations. A request alone states nothing. Text "
    "that they paste, quote, or want changed isn't about them. Never save "
    "passwords, PINs, or keys. "
    "Use the extract_memory_nodes tool. Most messages hold nothing to save: "
    "return an empty nodes list then."
)

# Added after a message that made Hachi change a schedule, which would come back as a habit.
REMINDER_INSTRUCTIONS = (
    " The assistant has just set, changed, or canceled a reminder because of this message, "
    "and the calendar keeps it: never save that there is one, what to do then, or when it "
    "comes. Save the other facts in the message, such as the date of a birthday."
)

FACT_TOOL: dict[str, Any] = {
    "name": "extract_memory_nodes",
    "description": (
        "Save what will still matter in later conversations. "
        "Omit requests, transient status, and single-use instructions."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "nodes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Unique slug for this node (kebab-case)",
                        },
                        "role": {
                            "type": "string",
                            "enum": [
                                "fact",
                                "preference",
                                "event",
                                "rule",
                                "task",
                                "person",
                            ],
                            "description": (
                                "preference=the user as a person: name, home, job, "
                                "health, diet, habits, tastes, tools they use; "
                                "person=someone close to the user; "
                                "fact=a project, a system, or a decision at work; "
                                "event=something that happened; "
                                "rule=how the assistant should behave or answer; "
                                "task=work item"
                            ),
                        },
                        "dense": {
                            "type": "string",
                            "description": (
                                "One sentence (≤20 words) that is clear on its own years "
                                "later. Name people and places. Turn 'last month' into a "
                                "month and year. Leave out what the user asked for and "
                                "when they wrote."
                            ),
                        },
                        "always": {
                            "type": "boolean",
                            "description": (
                                "True only for the few facts that matter in most "
                                "conversations: the user's name, where they live, their "
                                "job, close family, health, diet, and languages."
                            ),
                        },
                        "person": {
                            "type": "string",
                            "description": "For person nodes: that person's first name.",
                        },
                        "keywords": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "2-5 search keywords",
                        },
                        "project_slug": {
                            "type": "string",
                            "description": (
                                "For fact/task nodes: kebab-case project name. "
                                "Omit for personal facts."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "enum": ["open", "done", "blocked", ""],
                            "description": "For task nodes: current status.",
                        },
                        "edges": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Typed relationship edges in ->[:key=value] format. "
                                "Examples: ->[:about=billing-db-migration], "
                                "->[:involves=alice]. Omit if no relationships apply."
                            ),
                        },
                    },
                    "required": ["name", "role", "dense"],
                },
            }
        },
        "required": ["nodes"],
    },
}
# prose: on


class MessageDetails(TypedDict, total=False):
    """What is known about a message that is read for facts.

    Attributes:
        session_id: The conversation, which each fact names as its source.
        said_on: The day the user typed it, as ``YYYY-MM-DD``, so "last month" can be saved
            as a date.
        has_reminder: Whether Hachi changed a schedule because of it. The memory leaves the
            reminder out, because a later chat would take the fact for it (BB-834).
        known: The facts that it has already taught, by their ids.
    """

    session_id: str
    said_on: str
    has_reminder: bool
    known: Mapping[str, str]


def describe_message(text: str, said_on: str) -> str:
    """Write a message for the model that looks for facts in it.

    Args:
        text: What the user typed.
        said_on: The day they typed it, as ``YYYY-MM-DD``, or an empty string.

    Returns:
        The message with its day, so that "last month" can be saved as a date.
    """
    if not said_on:
        return f"The user typed:\n\n{text}"
    day = date.fromisoformat(said_on)
    return f"The user typed this on {day:%A}, {day.day} {day:%B %Y}:\n\n{text}"


def read_nodes(tool_input: object) -> list[dict[str, Any]]:
    """Return the facts in a model's call of :data:`FACT_TOOL`, without what isn't one.

    Small models don't always follow the schema: some write the list as text.
    """
    nodes = tool_input.get("nodes") if isinstance(tool_input, dict) else None
    if isinstance(nodes, str):
        try:
            nodes = json.loads(nodes)
        except ValueError:
            return []
    return [node for node in nodes if isinstance(node, dict)] if isinstance(nodes, list) else []


def read_list(value: object) -> list[str]:
    """Return the items of a list that a model may have written as text with commas."""
    items = value.split(",") if isinstance(value, str) else value
    return [str(item).strip() for item in items if item] if isinstance(items, list) else []
