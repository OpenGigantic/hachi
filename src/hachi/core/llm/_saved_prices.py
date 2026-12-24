"""The prices of models, with the ones that the user gave."""

from __future__ import annotations

from functools import cached_property
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.core.llm._routing.descriptor import Pricing
    from hachi.core.llm._routing.registry import ModelRegistry


class SavedPrices:
    """Prices a call outside a session, which has no model registry of its own.

    It reads ``[[routing.model_overrides]]`` and ``model-registry.json`` when it is first
    asked, so a call without them would count as $0 and no cap could stop it (BB-671).
    """

    def pricing_for_model(self, model_id: str) -> Pricing | None:
        """Return the price of *model_id*, or None when nobody has priced it."""
        return self._models.pricing_for_model(model_id)

    @cached_property
    def _models(self) -> ModelRegistry:
        from hachi.core.config import load_effective_config
        from hachi.core.llm._routing.registry import ModelRegistry

        return ModelRegistry.build(load_effective_config(), None)
