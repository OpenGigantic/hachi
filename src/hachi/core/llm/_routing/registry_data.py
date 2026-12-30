"""Load :class:`~hachi.core.llm._routing.descriptor.ModelDescriptor` objects from JSON.

The bundled registry lives at ``src/hachi/data/model-registry.json``.  A user-local
override file at ``config_dir/model-registry.json`` is merged on top (last entry
for a given ``id`` wins), so operators can add or price-correct models without
touching code.

``status`` filtering:
    * ``"active"``      → included in routing candidates (default when absent).
    * ``"deprecated"``  → included (resolvable) but deprioritized (tier_rank bumped).
    * ``"disabled"``    → excluded from routing; still priced (for cost look-ups).

Adding a new model is a JSON-only edit; no Python change required.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from hachi.core.llm._routing.capability import Capability
from hachi.core.llm._routing.descriptor import ModelDescriptor, Pricing

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

_BUNDLED_JSON = Path(__file__).parents[3] / "data" / "model-registry.json"

_CAPABILITY_MAP: dict[str, Capability] = {c.name: c for c in Capability}

_DEPRECATED_TIER_PENALTY = 200


# What an entry can also hold, for people and for routing.
_OTHER_KEYS = {"status", "display_name", "supports_prompt_caching"}
_MODEL_KEYS = ModelDescriptor.model_fields.keys() - {"pricing"}
_KNOWN_KEYS = _MODEL_KEYS | Pricing.model_fields.keys() | _OTHER_KEYS


def parse_entry(
    entry: dict[str, Any],
    source: str = "model-registry.json",
    warn: Callable[[str], None] = logger.warning,
) -> ModelDescriptor | None:
    """Return the model that an entry describes, or None with a warning if it can't be used.

    Args:
        entry: One entry of the list in ``model-registry.json``.
        source: Where the entry comes from, for the warning.
        warn: Takes one line for each mistake.
    """
    about = f"{source}: the entry for {entry.get('id')!r}"
    if unknown := sorted(entry.keys() - _KNOWN_KEYS):
        warn(f"{about} has keys that Hachi doesn't know: {', '.join(unknown)}")
    try:
        raw_caps: list[str] = entry.get("capabilities", [])
        caps: frozenset[Capability] = frozenset(
            _CAPABILITY_MAP[c] for c in raw_caps if c in _CAPABILITY_MAP
        )
        if len(caps) != len(raw_caps):
            unknown = [c for c in raw_caps if c not in _CAPABILITY_MAP]
            warn(f"{about} has unknown capabilities: {unknown}")

        given = {key: value for key, value in entry.items() if key in _KNOWN_KEYS}
        has_price = "input_per_mtok" in entry and "output_per_mtok" in entry
        described = ModelDescriptor.model_validate(
            {
                "provider": "",
                "context_window": 128_000,
                "max_output": 4_096,
                **given,
                "id": str(entry["id"]),
                "capabilities": caps,
                "pricing": Pricing.model_validate(given) if has_price else None,
            }
        )
    except (KeyError, TypeError, ValueError) as exc:
        warn(f"{about} has no effect. {_explain(exc)}")
        return None
    if str(entry.get("status", "active")).lower() == "deprecated":
        rank = described.tier_rank + _DEPRECATED_TIER_PENALTY
        return described.model_copy(update={"tier_rank": rank})
    return described


def _explain(exc: Exception) -> str:
    """Name each value that Hachi can't use, and say why."""
    if not isinstance(exc, ValidationError):
        return str(exc)
    return ". ".join(
        f"{error['loc'][0]}: {error['msg']}" for error in exc.errors(include_url=False)
    )


def load_model_registry_json(
    override_path: Path | None = None,
    warn: Callable[[str], None] = logger.warning,
) -> list[ModelDescriptor]:
    """Return a list of :class:`ModelDescriptor` objects from the bundled JSON + user override.

    Args:
        override_path: Optional path to a user-local ``model-registry.json``.  When
            ``None``, ``config_dir/model-registry.json`` is NOT loaded (pure bundled).
            Pass ``get_hachi_paths().config_dir / "model-registry.json"`` at call sites
            that want the full merge.
        warn: Takes one line for each mistake in the files.

    Returns:
        A list of descriptors, with ``status="disabled"`` entries excluded.  Within the
        list, later entries (user overrides) shadow bundled entries with the same ``id``,
        unless they can't be used.
    """
    by_id: dict[str, ModelDescriptor] = {}

    def _load(path: Path, source: str) -> None:
        if not path.exists():
            return
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            warn(f"Failed to load model-registry.json from {path}: {exc}")
            return
        if not isinstance(entries, list):
            warn(f"model-registry.json at {path} is not a JSON array; skipped")
            return
        for entry in entries:
            if not isinstance(entry, dict) or "id" not in entry:
                warn(f"{source}: skipping an entry, because it needs an id")
            elif str(entry.get("status", "active")).lower() == "disabled":
                by_id.pop(str(entry["id"]), None)
            elif (described := parse_entry(entry, source, warn)) is not None:
                by_id[described.id] = described

    _load(_BUNDLED_JSON, _BUNDLED_JSON.name)
    if override_path is not None:
        _load(override_path, str(override_path))
    return list(by_id.values())
