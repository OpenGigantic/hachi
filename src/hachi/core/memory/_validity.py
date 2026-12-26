"""Tells whether a fact in the memory files is still true.

A fact with a ``valid_until`` time is current until then. After it, the fact stays in its
file as history, and nothing presents it as current.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from itertools import zip_longest


def has_ended(valid_until: str) -> bool:
    """Return whether an ISO 8601 date or time has passed.

    Args:
        valid_until: The value from the file. A time without a zone is in UTC. Text that
            isn't a date, or no text, ends nothing.
    """
    try:
        ends = datetime.fromisoformat(valid_until)
    except ValueError:
        return False
    if ends.tzinfo is None:
        ends = ends.replace(tzinfo=UTC)
    return ends < datetime.now(UTC)


_NODE_HEADER = re.compile(r"^::node\[([^\]]+)\]", re.MULTILINE)
_EDGE = re.compile(r"^->\[:(updated|valid_until|evidence|always)=([^\]]+)\]", re.MULTILINE)


def read_node_edges(text: str) -> dict[str, dict[str, str]]:
    """Map each node in an ``.og`` file to the edges that recall and the prompt use.

    The ``.og`` parser keeps no edge attributes, so they are read from the text.
    """
    headers = list(_NODE_HEADER.finditer(text))
    edges: dict[str, dict[str, str]] = {}
    for header, following in zip_longest(headers, headers[1:]):
        block = text[header.end() : following.start() if following else len(text)]
        before_text = block.partition("\n::")[0]
        edges[header.group(1)] = {key: value.strip() for key, value in _EDGE.findall(before_text)}
    return edges
