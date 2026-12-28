"""Find the optional tool groups that fit what the model looks for."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from hachi.core.storage import find_words, read_words

if TYPE_CHECKING:
    from collections.abc import Collection

    from hachi.core.agent import ToolRegistry

_MAX_GROUPS = 4
_MAX_TOOLS = 10
# A word that more groups than this share, such as "file", tells little.
_MAX_SHARED = 5
# A description begins with the purpose of its tool, and goes on with details.
_PURPOSE_CHARS = 200


def describe_fitting_groups(registry: ToolRegistry, query: str, skills: Collection[str]) -> str:
    """Tell the model which optional tools fit *query*, and how it gets them.

    Args:
        registry: The tools of the session.
        query: What the model looks for.
        skills: The names of the skills. The tools of a skill come with it.

    Returns:
        A text for the model, or an empty string when no tool fits.
    """
    groups = _read_groups(registry, skills)
    words = read_words(query)
    # Each tool's words, with those in its name twice.
    found = {
        group: [find_words(name, words) + find_words(text, words) for name, text in tools.items()]
        for group, tools in groups.items()
    }
    shared = Counter(word for per_tool in found.values() for word in set().union(*per_tool))
    scores = {
        group: max(
            sum(1 / shared[word] for word in held if shared[word] <= _MAX_SHARED)
            for held in per_tool
        )
        for group, per_tool in found.items()
    }
    fitting = sorted(filter(scores.get, scores), key=lambda group: (-scores[group], group))
    if not fitting:
        return ""
    lines = [
        f'- use_tools(group="{group}") gives you: {", ".join(list(groups[group])[:_MAX_TOOLS])}'
        for group in fitting[:_MAX_GROUPS]
    ]
    return "\n".join(["Some of your own tools may fit too. They aren't skills:", *lines])


def _read_groups(registry: ToolRegistry, skills: Collection[str]) -> dict[str, dict[str, str]]:
    """Return the purpose of each tool by its name, for each optional group."""
    always = {schema["name"] for schema in registry.get_schemas(set())}
    return {
        group: {
            schema["name"]: schema.get("description", "")[:_PURPOSE_CHARS]
            for schema in registry.get_schemas({group})
            if schema["name"] not in always
        }
        for group in sorted(registry.available_groups() - {"core", *skills})
    }
