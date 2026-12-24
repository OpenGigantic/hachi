"""ModelRegistry: the authoritative record of what models exist and what they can do.

Seeding precedence (low → high):
    JSON bundled + user override  ←  provider discovery  ←  config overrides

The registry also exposes a ``pricing_for_model`` helper that replicates the
longest-prefix lookup from ``cost.py`` so ``CostTracker`` can fall back to
it when no registry is available.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from hachi.core.llm._routing.capability import Capability
from hachi.core.llm._routing.descriptor import ModelDescriptor, Pricing

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from hachi.core.providers.registry import ProviderRegistry

logger = logging.getLogger(__name__)


class ModelRegistry:
    """Registry of :class:`~hachi.core.llm._routing.descriptor.ModelDescriptor` instances.

    Thread-safe for concurrent reads after initial population; mutations
    (``register``) are not thread-safe once the registry is in active use.
    """

    def __init__(self) -> None:
        self._by_id: dict[str, ModelDescriptor] = {}

    # ------------------------------------------------------------------
    # Mutation
    # ------------------------------------------------------------------

    def register(self, descriptor: ModelDescriptor) -> None:
        """Add or replace a descriptor (last write wins: config overrides bundled).

        Args:
            descriptor: The :class:`ModelDescriptor` to register.
        """
        self._by_id[descriptor.id] = descriptor

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def get(self, model_id: str) -> ModelDescriptor | None:
        """Return the descriptor for *model_id*, or ``None`` if unknown.

        Amendment A11: unknown models should be treated as ``{REASONING}`` callers
        can synthesise a minimal descriptor; this method stays *None*-returning so
        registry-backed code can decide.
        """
        return self._by_id.get(model_id)

    def by_capability(self, cap: Capability) -> list[ModelDescriptor]:
        """Return all registered models that advertise *cap*, in registration order."""
        return [d for d in self._by_id.values() if cap in d.capabilities]

    def all(self) -> list[ModelDescriptor]:
        """Return all registered descriptors (insertion order)."""
        return list(self._by_id.values())

    # ------------------------------------------------------------------
    # Pricing helper (mirrors cost.py longest-prefix logic)
    # ------------------------------------------------------------------

    def pricing_for_model(self, model_id: str) -> Pricing | None:
        """Look up pricing for *model_id* using longest-prefix match.

        Returns ``None`` when no registered descriptor has a matching prefix and
        no exact match is found; the caller decides whether to fall back.
        """
        priced = [found for found in self._by_id.values() if found.pricing is not None]
        found = _closest_to(model_id, priced)
        return found.pricing if found is not None else None

    def context_window_of(self, model_id: str) -> int | None:
        """Return how many tokens a model accepts, or None when the registry doesn't know it.

        Args:
            model_id: The model's id, which can end in a date that the registry leaves out.
        """
        found = _closest_to(model_id, self._by_id.values())
        return found.context_window if found is not None else None

    # ------------------------------------------------------------------
    # Factory
    # ------------------------------------------------------------------

    @classmethod
    def build(
        cls,
        config: object,
        providers: ProviderRegistry | None,
        warn: Callable[[str], None] = logger.warning,
    ) -> ModelRegistry:
        """Seed a registry from bundled defaults, provider discovery, and config overrides.

        Args:
            config: A :class:`~hachi.core.config.ResolvedConfig`-compatible object.
                    Only ``config.routing.model_overrides`` is consumed.
            providers: A :class:`~hachi.core.providers.registry.ProviderRegistry`.
            warn: Takes one line for each mistake in what the user says about models.

        Returns:
            A populated :class:`ModelRegistry`.
        """
        reg = cls()

        # 1. Bundled defaults + user config_dir/model-registry.json (lowest precedence).
        from hachi.core.config import get_hachi_paths
        from hachi.core.llm._routing.overrides import read_overrides
        from hachi.core.llm._routing.registry_data import load_model_registry_json

        try:
            override_path = get_hachi_paths().config_dir / "model-registry.json"
        except Exception:
            override_path = None
        for descriptor in load_model_registry_json(override_path, warn):
            reg.register(descriptor)

        # 2. Provider-advertised models (override bundled).
        try:
            llm_providers = providers.llm_providers() if providers is not None else []
        except Exception:
            llm_providers = []

        for provider in llm_providers:
            try:
                for descriptor in provider.models():
                    reg.register(descriptor)
            except Exception:
                logger.debug(
                    "ModelRegistry.build: failed to get models from provider %s",
                    getattr(provider, "name", provider),
                    exc_info=True,
                )

        # 3. Config overrides (highest precedence).
        routing = getattr(config, "routing", None)
        entries = getattr(routing, "model_overrides", [])
        for descriptor in read_overrides(entries, reg.get, warn):
            reg.register(descriptor)

        return reg


def find_model_mistakes(config: object) -> tuple[str, ...]:
    """Return what Hachi can't use of what the user says about models, a line for each mistake.

    Args:
        config: The settings, as for :meth:`ModelRegistry.build`.
    """
    mistakes: list[str] = []
    ModelRegistry.build(config, None, mistakes.append)
    return tuple(mistakes)


def _closest_to(model_id: str, models: Iterable[ModelDescriptor]) -> ModelDescriptor | None:
    """Return the model whose id is the longest start of *model_id*, which can be all of it."""
    wanted = (model_id or "").lower()
    matches = [found for found in models if wanted.startswith(found.id.lower())]
    return max(matches, key=lambda found: len(found.id), default=None)
