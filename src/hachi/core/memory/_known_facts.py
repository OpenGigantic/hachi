"""Keep the search for facts from saving again what a message has already taught.

The model that answers often saves what the user says with a tool, and the search for facts
reads the same message afterwards. Each words a fact in its own way, so the memory held both,
and forgetting one left the other (BB-916).

The search itself hears nothing of the saved facts: a model that knew them left other facts of
the message out too.
"""

from __future__ import annotations

import logging
import re
from functools import partial
from typing import TYPE_CHECKING, Any

from hachi.core.memory._writer import _find_block, _with_edge
from hachi.core.storage import find_words, has_same_words, read_names

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from hachi.core.llm import ToolCall
    from hachi.core.memory._writer import MemoryNode, MemoryWriter

logger = logging.getLogger(__name__)

_KEYWORDS = re.compile(r"^->\[:keywords=([^\]\n]*)\]", re.MULTILINE)

# prose: off
_INSTRUCTIONS = (
    "You keep a person's long-term memory tidy. You get notes that are saved and new notes "
    "from the same message. Find each new note that one saved note already covers: the saved "
    "note says everything that the new one says, maybe in other words, so deleting the new "
    "one would lose nothing. A new note that adds any detail isn't covered. Use the "
    "report_covered_notes tool, with an empty list if none is covered."
)
_NUMBER = {"type": "integer"}
_TOOL: dict[str, Any] = {
    "name": "report_covered_notes",
    "description": "Report the new notes that a saved note covers completely.",
    "input_schema": {
        "type": "object",
        "properties": {
            "covered": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "new_note": {**_NUMBER, "description": "The number of the new note."},
                        "saved_note": {
                            **_NUMBER,
                            "description": "The number of the saved note that says all of it.",
                        },
                    },
                    "required": ["new_note", "saved_note"],
                },
            }
        },
        "required": ["covered"],
    },
}
# prose: on


def leave_out_known(
    nodes: Sequence[MemoryNode],
    known: Mapping[str, str],
    writer: MemoryWriter,
    ask: Callable[[str, str, dict[str, Any]], ToolCall | None],
) -> list[MemoryNode]:
    """Return the new facts that the known ones don't cover.

    A known fact gets the keywords and the mark of each new one that it covers.

    Args:
        nodes: What the search found in a message.
        known: The facts that the message has already taught, by their ids.
        writer: Where the known facts are.
        ask: Sends a text and instructions to the model, and returns its call of a tool.
    """
    covered = {
        n: fact_id
        for n, node in enumerate(nodes)
        for fact_id, text in known.items()
        if has_same_words(node.dense, text)
    }
    left = [n for n in range(len(nodes)) if n not in covered]
    if known and left:
        asked = _ask_for_covered([nodes[n].dense for n in left], known, ask)
        covered |= {left[n]: fact_id for n, fact_id in asked.items()}
    for n, fact_id in covered.items():
        writer.edit_node(fact_id, partial(_with_details, node=nodes[n]))
    return [node for n, node in enumerate(nodes) if n not in covered]


def _ask_for_covered(
    found: Sequence[str],
    known: Mapping[str, str],
    ask: Callable[[str, str, dict[str, Any]], ToolCall | None],
) -> dict[int, str]:
    """Return which new facts a model finds in a known one, each with that one's id.

    A new fact with a name or a number that the known one lacks isn't covered, whatever the
    model says.
    """
    text = f"Saved notes:\n{_number(known.values())}\n\nNew notes:\n{_number(found)}"
    try:
        call = ask(text, _INSTRUCTIONS, _TOOL)
    except Exception:
        # Boundary: without an answer, a fact is saved twice, which is better than never.
        logger.warning("Couldn't compare new facts with the saved ones", exc_info=True)
        return {}
    pairs = call.input.get("covered") if call else None
    covered = {}
    for new, saved in map(_read_pair, pairs if isinstance(pairs, list) else []):
        if 0 < new <= len(found) and 0 < saved <= len(known):
            fact_id = list(known)[saved - 1]
            names = read_names(found[new - 1])
            if find_words(known[fact_id], names) == names:
                covered[new - 1] = fact_id
    return covered


def _number(texts: Iterable[str]) -> str:
    return "\n".join(f"{n}. {text}" for n, text in enumerate(texts, 1))


def _read_pair(pair: object) -> tuple[int, int]:
    """Return the numbers of a new and a saved note, or zeros if a model wrote none."""
    if not isinstance(pair, dict):
        return 0, 0
    new, saved = pair.get("new_note"), pair.get("saved_note")
    return (new, saved) if isinstance(new, int) and isinstance(saved, int) else (0, 0)


def _with_details(text: str, name: str, *, node: MemoryNode) -> str:
    """Return a file's text with the keywords and the mark of *node* on the fact *name*."""
    place = _find_block(text, name)
    if place is None:
        return text
    written = _KEYWORDS.search(text, *place)
    known = [word.strip() for word in written[1].split(",")] if written else []
    keywords = dict.fromkeys(word for word in [*known, *node.keywords] if word)
    if keywords:
        text = _with_edge(text, name, key="keywords", value=", ".join(keywords))
    return _with_edge(text, name, key="always", value="true") if node.always else text
