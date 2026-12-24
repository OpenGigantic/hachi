"""Read ``[[routing.model_overrides]]``: what the user says about a model in the settings."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from hachi.core.llm._routing.capability import Capability
from hachi.core.llm._routing.descriptor import ModelDescriptor
from hachi.core.llm._routing.registry_data import parse_entry

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

logger = logging.getLogger(__name__)

SETTING = "routing.model_overrides"

# What Hachi assumes about a model that it doesn't know. Its provider is found later.
_UNKNOWN = ModelDescriptor(
    id="",
    provider="",
    capabilities=frozenset({Capability.REASONING}),
    context_window=200_000,
    max_output=8_192,
)


def read_overrides(
    entries: Iterable[object],
    find: Callable[[str], ModelDescriptor | None],
    warn: Callable[[str], None] = logger.warning,
) -> Iterator[ModelDescriptor]:
    """Yield the model that each entry describes, and warn about an entry with a mistake.

    An entry has the keys of ``model-registry.json``. What it leaves out stays as Hachi
    knows it.

    Args:
        entries: The tables in the settings file.
        find: Returns what Hachi knows about a model, by its id.
        warn: Takes one line for each mistake.
    """
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("id"):
            warn(f"{SETTING}: skipping an entry, because it needs an id")
            continue
        merged = {**_as_entry(find(str(entry["id"])) or _UNKNOWN), **entry}
        if ("input_per_mtok" in merged) != ("output_per_mtok" in merged):
            warn(
                f"{SETTING}: the price for {entry['id']!r} has no effect. It needs both "
                "input_per_mtok and output_per_mtok"
            )
        described = parse_entry(merged, SETTING, warn)
        if described is not None:
            yield described


def _as_entry(model: ModelDescriptor) -> dict[str, Any]:
    """Return *model* as an entry of ``model-registry.json``."""
    entry = model.model_dump(exclude={"pricing", "capabilities"})
    price = model.pricing.model_dump() if model.pricing is not None else {}
    return {**entry, **price, "capabilities": [each.name for each in model.capabilities]}
