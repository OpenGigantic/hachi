"""Which messages a fact in the memory files comes from.

Each message that taught Hachi a fact is an edge of the fact's node,
``->[:said_in=<session>/<message id>]``. Forgetting a fact follows these edges, and so does
an answer to "why do you know this?".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.memory._validity import has_ended, read_node_edges

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

_EDGE = re.compile(r"^->\[:said_in=([^/\]\n]+)/(\d+)\][ \t]*\n?", re.MULTILINE)
_NODE = re.compile(r"^::node\[([^\]]+)\][^\n]*\n(?:(?!::node\[)[^\n]*(?:\n|\Z))*", re.MULTILINE)
_SUPERSEDES = re.compile(r"^->\[:supersedes=([^\]\n]+)\]", re.MULTILINE)
_EVIDENCE = re.compile(r"^->\[:evidence=session:([^\]\n]+)\]", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class FactSource:
    """A message of the user that a fact comes from.

    Attributes:
        session_id: The conversation, by its id in ``sessions.db``.
        message_id: The message, or 0 if only the conversation is known.
    """

    session_id: str
    message_id: int

    def as_edge(self) -> str:
        """Return the edge that names this message in a memory file."""
        return f"->[:said_in={self.session_id}/{self.message_id}]"


@dataclass(frozen=True, slots=True)
class FactHistory:
    """What the memory files say about one fact.

    Attributes:
        texts: The fact's text, and that of each older version of it.
        sources: The messages that they came from.
    """

    texts: tuple[str, ...]
    sources: tuple[FactSource, ...]


def is_source_edge(edge: str) -> bool:
    """Return whether an edge claims a source. Only the writer may add one."""
    return "said_in=" in edge


def _edges(block: str) -> str:
    """Return the part of a node's block before its text."""
    return block.partition("\n::")[0]


def read_sources(block: str) -> list[FactSource]:
    """Return the messages that one node's block names."""
    return [FactSource(session, int(message)) for session, message in _EDGE.findall(_edges(block))]


def with_source(text: str, name: str, source: FactSource) -> str:
    """Return a file's text with one more source on the node called *name*."""
    for node in _NODE.finditer(text):
        if node[1] == name and source not in read_sources(node[0]):
            header, line_end, rest = node[0].partition("\n")
            block = f"{header}{line_end}{source.as_edge()}\n{rest}"
            return text[: node.start()] + block + text[node.end() :]
    return text


def without_fact(text: str, name: str) -> tuple[str, FactHistory | None]:
    """Take a fact and its older versions out of a file's text.

    Args:
        text: The file's text.
        name: The fact's node.

    Returns:
        The text that is left, and what was removed, or None if there is no such node.
    """
    blocks = {node[1]: node[0] for node in _NODE.finditer(text)}
    removed: list[str] = []
    wanted = [name]
    while wanted:
        block = blocks.pop(wanted.pop(), None)
        if block is not None:
            removed.append(block)
            wanted += _SUPERSEDES.findall(_edges(block))
    if not removed:
        return text, None
    for block in removed:
        text = text.replace(block, "", 1)
    sources = dict.fromkeys(source for block in removed for source in read_sources(block))
    return text, FactHistory(tuple(map(_read_dense, removed)), tuple(sources))


def without_sessions(
    text: str, session_ids: Collection[str], *, with_facts: bool
) -> tuple[str, list[str]]:
    """Take the digests of conversations out of a file's text.

    Args:
        text: The file's text.
        session_ids: The conversations.
        with_facts: Also take out the facts that only these conversations taught. A fact that
            another one taught too stays, without these as a source.

    Returns:
        The text that is left, and the names of the facts that were removed.
    """
    digests = {f"episode-{session_id}" for session_id in session_ids}
    text = _NODE.sub(lambda node: "" if node[1] in digests else node[0], text)
    if not with_facts:
        return text, []
    return _without(text, lambda source: source.session_id in session_ids, session_ids)


def without_message(text: str, message: FactSource) -> str:
    """Take what only one message taught out of a file's text."""
    return _without(text, lambda source: source == message)[0]


def _without(
    text: str, is_gone: Callable[[FactSource], bool], session_ids: Collection[str] = ()
) -> tuple[str, list[str]]:
    removed: list[str] = []

    def _keep(node: re.Match[str]) -> str:
        block, sources = node[0], read_sources(node[0])
        gone = [source for source in sources if is_gone(source)]
        if len(gone) < len(sources):
            for source in gone:
                block = block.replace(f"{source.as_edge()}\n", "", 1)
            return block
        if not sources and session_ids_of(block).isdisjoint(session_ids):
            return block
        removed.append(node[1])
        return ""

    return _NODE.sub(_keep, text), removed


def read_facts_of(
    text: str, session_ids: Collection[str], *, with_ended: bool = False
) -> dict[str, str]:
    """Return the facts that only some conversations taught, by name, in a file's text.

    Args:
        text: The file's text.
        session_ids: The conversations.
        with_ended: Also return those that a newer version replaced.
    """
    taught = set(without_sessions(text, session_ids, with_facts=True)[1])
    edges = read_node_edges(text)
    return {
        node[1]: _read_dense(node[0])
        for node in _NODE.finditer(text)
        if node[1] in taught
        and (with_ended or not has_ended(edges[node[1]].get("valid_until", "")))
    }


def session_ids_of(block: str) -> set[str]:
    """Return the conversations that a node's block names as its origin."""
    named = set(_EVIDENCE.findall(_edges(block)))
    return named | {source.session_id for source in read_sources(block)}


def _read_dense(block: str) -> str:
    return block.partition("\n::dense\n")[2].strip()
