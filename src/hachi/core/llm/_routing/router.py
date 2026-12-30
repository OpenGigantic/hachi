"""ModelRouter: deterministic capability-based model selection.

Design doc 15 §3.  Given a health snapshot, ``select()`` is pure: same inputs
yield the same route.  Results are sticky per capability per turn (amendment A12).

Algorithm:
  1. candidates ← policy.candidates(cap)  # explicit config order
     if empty: candidates ← default_model for text, else registry.by_capability(cap)
  2. resolve each id → ModelDescriptor via registry
     (A11: unknown ids get a synthetic REASONING descriptor so they're usable);
     drop models that no configured provider serves (BB-1421)
  3. hard-filter: context_window, supports_tools, VISION capability, cost cap
  4. drop models whose provider breaker is OPEN
  5. order survivors: explicit config order wins; else by ``prefer``
  6. build a client for each survivor in turn, and drop models that can't have one (BB-566);
     the first is the primary, and the next K are the fallbacks
  7. build ResilientClient(primary + fallback chain) → ResolvedModel
  8. NoRouteError if no survivors
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

if TYPE_CHECKING:
    from hachi.core.llm._routing.snapshot import RoutingSnapshot

import httpx
from pydantic import BaseModel, ConfigDict

from hachi.core.llm._client import BaseLLMClient
from hachi.core.llm._pictures import PictureMemory
from hachi.core.llm._routing._client_pool import RouterClientPool
from hachi.core.llm._routing.capability import Capability
from hachi.core.llm._routing.descriptor import ModelDescriptor
from hachi.core.llm._routing.policy import RoutingPolicy
from hachi.core.llm._routing.registry import ModelRegistry
from hachi.core.llm._routing.serving import (
    ConfiguredProvider,
    find_serving_provider,
    infer_provider,
)
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy

logger = logging.getLogger(__name__)

_MAX_FALLBACKS = 2  # Maximum number of fallback candidates behind the primary.

# What building a client raises when a key is missing or the server's address is broken.
CLIENT_ERRORS = (ValueError, httpx.InvalidURL)

# What any chat model can do, so ``default_model`` serves these when no list names a model.
_TEXT_CAPABILITIES = frozenset(
    {
        Capability.REASONING,
        Capability.CODING,
        Capability.SUMMARIZATION,
        Capability.TITLE_GENERATION,
        Capability.COMPACTION,
        Capability.LONG_CONTEXT,
    }
)


class NoRouteError(Exception):
    """Raised when no model survives the routing algorithm.

    Args:
        capability: The capability that was requested.
        reason: Human-readable explanation (surfaced in logs and events).
    """

    def __init__(self, capability: Capability, reason: str = "") -> None:
        self.capability = capability
        self.reason = reason
        super().__init__(f"No route for {capability!r}: {reason}")


class RouteConstraints(BaseModel):
    """Hard constraints applied during routing step 3.

    Args:
        min_context: Minimum context window in tokens the model must support.
        needs_tools: Model must support tool/function calling.
        needs_vision: Model must have the VISION capability.
        max_input_cost_per_mtok: Hard cost ceiling (USD / 1M input tokens).
            Models with ``pricing=None`` are allowed through unless this is set.
        prefer: Ordering strategy when multiple models survive:
            ``"cost"`` cheapest first; ``"quality"`` highest tier first;
            ``"balanced"`` (default) cheapest among those meeting a quality floor.
    """

    model_config = ConfigDict(extra="ignore")

    min_context: int | None = None
    needs_tools: bool = False
    needs_vision: bool = False
    max_input_cost_per_mtok: float | None = None
    prefer: Literal["cost", "quality", "balanced"] = "balanced"


class ResolvedModel(NamedTuple):
    """Result of a successful ``ModelRouter.select()`` call.

    Attributes:
        client: A :class:`~hachi.core.resilience.ResilientClient` wrapping the
            primary model with the fallback chain wired in.
        descriptor: The :class:`~hachi.core.llm._routing.descriptor.ModelDescriptor` of
            the primary model.
        provider_kind: The kind of the primary model's provider, which decides the message
            format. ``descriptor.provider`` is the provider's name in the registry.
    """

    client: BaseLLMClient
    descriptor: ModelDescriptor
    provider_kind: str = ""


class ModelRouter:
    """Routes capability requests to the best available model.

    Stickiness (amendment A12): each ``select()`` call caches its result by
    ``(capability, constraints_fingerprint)`` within a single turn.  Call
    ``new_turn()`` at the start of each turn to clear the sticky cache.

    Args:
        registry: The :class:`~hachi.core.llm._routing.registry.ModelRegistry`.
        policy: The :class:`~hachi.core.llm._routing.policy.RoutingPolicy`.
        providers: The :class:`~hachi.core.providers.registry.ProviderRegistry`.
        resilience: The :class:`~hachi.core.resilience.RetryPolicy` for wrapping clients.
    """

    def __init__(
        self,
        registry: ModelRegistry,
        policy: RoutingPolicy,
        providers: Any,  # ProviderRegistry (Any avoids a circular import)
        resilience: RetryPolicy,
        *,
        max_tokens: int | None = None,
    ) -> None:
        self._registry = registry
        self._policy = policy
        self._providers = providers
        self._resilience = resilience
        # BB-117: configured agent.max_tokens; None keeps provider defaults (4096).
        self._max_tokens = max_tokens
        # Per-turn sticky cache: (Capability, constraints_key) → ResolvedModel
        self._sticky: dict[tuple[Capability, str], ResolvedModel] = {}
        # Persistent client pool across turns with credential-aware eviction (BB-1458, BB-634).
        self._client_pool = RouterClientPool()
        # Health recorders keyed by provider name.
        self._recorders: dict[str, HealthRecorder] = {}
        # A client lives for one turn, but the pictures stay in the chat.
        self._pictures: defaultdict[str, PictureMemory] = defaultdict(PictureMemory)

    # ------------------------------------------------------------------
    # Turn lifecycle
    # ------------------------------------------------------------------

    def new_turn(self) -> None:
        """Clear the sticky route cache.  Call at the start of each turn."""
        self._sticky.clear()

    def close(self) -> None:
        """Close and clear every pooled HTTP client held by this router."""
        self._sticky.clear()
        self._client_pool.clear()

    def apply_snapshot(self, snap: RoutingSnapshot) -> None:
        """Adopt a new routing config at the turn boundary.

        Safe to call from the session's own turn thread only. No lock is needed
        because each router is single-threaded-per-session (calls within a session
        serialize on _chat_lock upstream). Clears _sticky so the new config takes
        effect from the very next select() call in this turn.

        Args:
            snap: The new :class:`~hachi.core.llm._routing.snapshot.RoutingSnapshot`.
        """
        self._registry = snap.registry
        self._policy = snap.policy
        self._resilience = snap.resilience
        self._sticky.clear()
        self._client_pool.clear()
        logger.debug(
            "ModelRouter.apply_snapshot: v%d (source=%s default=%s)",
            snap.version,
            snap.source,
            snap.policy.default_model,
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def select(
        self,
        capability: Capability,
        constraints: RouteConstraints | None = None,
    ) -> ResolvedModel:
        """Pick the best available model for *capability* and return a resilient client.

        Pure / deterministic given a fixed health snapshot.  Results are sticky
        per ``(capability, constraints)`` within a turn (amendment A12).

        Args:
            capability: The :class:`~hachi.core.llm._routing.capability.Capability` to route.
            constraints: Optional :class:`RouteConstraints` for hard filtering.

        Returns:
            A :class:`ResolvedModel` wrapping the primary client and descriptor.

        Raises:
            :class:`NoRouteError`: When no model survives all filters.
        """
        if constraints is None:
            constraints = RouteConstraints()

        sticky_key = (capability, _constraints_key(constraints))
        if sticky_key in self._sticky:
            return self._sticky[sticky_key]

        resolved = self._resolve(capability, constraints)
        self._sticky[sticky_key] = resolved
        from hachi.core.obs.metrics import record_route_selection

        record_route_selection(capability.value, resolved.descriptor.id)
        return resolved

    def default_client(self) -> BaseLLMClient:
        """Return a resilient client for the configured default_model.

        Preserves today's single-client path: the execution loop calls this
        as its primary LLM client when no per-turn routing is needed.
        Returns a :class:`~hachi.core.resilience.ResilientClient` wrapping the
        raw provider client.

        Raises:
            NoRouteError: When no configured provider serves the default model.
        """
        desc = self._place(self._policy.default_model)
        if desc is None:
            self._report_unserved([self._policy.default_model], "routing.default_model")
            raise NoRouteError(
                Capability.REASONING, "no configured provider serves routing.default_model"
            )

        raw_client = self._build_client(desc)
        recorder = self._get_recorder(desc.provider)
        return ResilientClient(
            inner=raw_client,
            policy=self._resilience,
            recorder=recorder,
            on_close=self._client_pool.remove,
        )

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _resolve(self, capability: Capability, constraints: RouteConstraints) -> ResolvedModel:
        """Full routing algorithm (doc 15 §3)."""
        # Step 1: candidate model ids.
        # Track whether the order came from explicit policy (wins over prefer) or
        # from registry derivation (prefer-order applies).
        explicit_policy_ids = self._policy.candidates(capability)
        has_explicit_order = bool(explicit_policy_ids)
        candidate_ids = explicit_policy_ids or self._derive_candidates(capability, constraints)

        # Step 2: resolve to ModelDescriptor, and keep what a configured provider serves.
        placed = [(mid, self._place(mid)) for mid in candidate_ids]
        descriptors = [desc for _mid, desc in placed if desc is not None]
        # Automatic routing lists every vendor's models, so only the user's own list matters.
        if has_explicit_order and not self._policy.auto:
            unserved = [mid for mid, desc in placed if desc is None]
            self._report_unserved(unserved, f"routing.capabilities.{capability.value}")
        if not descriptors:
            raise NoRouteError(
                capability,
                f"no configured provider serves a model for it. Name one in "
                f"routing.capabilities.{capability.value}, and set up its provider under "
                "[providers]",
            )

        # Step 3: hard-filter by constraints.
        filtered = [d for d in descriptors if _passes_hard_filter(d, constraints)]

        # Step 4: drop models whose provider breaker is OPEN.
        health_map = self._providers.health() if self._providers is not None else {}
        usable = [d for d in filtered if _provider_usable(d.provider, health_map)]

        if not usable:
            reason = (
                f"all {len(descriptors)} candidates filtered out "
                f"(hard_filter={len(filtered)}, breaker_check={len(usable)})"
            )
            raise NoRouteError(capability, reason)

        # Step 5: order survivors.
        if has_explicit_order:
            # Explicit policy order wins; preserve original relative order of survivors.
            id_order = {mid: idx for idx, mid in enumerate(candidate_ids)}
            ordered = sorted(usable, key=lambda d: id_order.get(d.id, len(candidate_ids)))
        else:
            ordered = _order_by_prefer(usable, constraints.prefer)

        # Step 6: primary + bounded fallbacks.
        built = self._build_first_clients(ordered)
        if not built:
            names = ", ".join(desc.id for desc in ordered)
            raise NoRouteError(capability, f"no client can be built for {names}")
        primary_desc, primary_client = built[0]

        # Step 7: build ResilientClient with fallback chain.
        resilient = ResilientClient(
            inner=primary_client,
            policy=self._resilience,
            recorder=self._get_recorder(primary_desc.provider),
            fallbacks=[(client, self._get_recorder(desc.provider)) for desc, client in built[1:]],
            on_close=self._client_pool.remove,
        )

        logger.debug(
            "ModelRouter.select(%s): primary=%s fallbacks=%s",
            capability,
            primary_desc.id,
            [desc.id for desc, _client in built[1:]],
        )

        kinds = {provider.name: provider.kind for provider in self._configured_providers()}
        kind = kinds.get(primary_desc.provider, primary_desc.provider)
        return ResolvedModel(client=resilient, descriptor=primary_desc, provider_kind=kind)

    def _build_first_clients(
        self, ordered: list[ModelDescriptor]
    ) -> list[tuple[ModelDescriptor, BaseLLMClient]]:
        """Build the clients of the primary and its fallbacks.

        A model without a client is left out, so the next one takes its place (BB-566).
        """
        built: list[tuple[ModelDescriptor, BaseLLMClient]] = []
        for desc in ordered:
            try:
                built.append((desc, self._build_client(desc)))
            except CLIENT_ERRORS as error:
                logger.warning("%s is not used, because it has no client: %s", desc.id, error)
            if len(built) > _MAX_FALLBACKS:
                break
        return built

    def _build_client(self, desc: ModelDescriptor) -> BaseLLMClient:
        """Build or reuse a pooled raw client for *desc* via its provider adapter."""
        # BB-117: providers default max_tokens to 4096 when no option is passed, so
        # forward the configured cap (clamped to the model's own output limit).
        opts: dict[str, Any] = {}
        timeout_opt: float | None = None
        if self._resilience.timeout_s != RetryPolicy().timeout_s:
            timeout_opt = self._resilience.timeout_s
            opts["timeout"] = timeout_opt
        max_tokens_opt: int | None = None
        if self._max_tokens is not None:
            max_tokens_opt = (
                min(self._max_tokens, desc.max_output) if desc.max_output else self._max_tokens
            )
            opts["max_tokens"] = max_tokens_opt

        provider = (
            self._providers.get_by_name(desc.provider) if self._providers is not None else None
        )
        pool_key = (desc.provider, desc.id, max_tokens_opt, timeout_opt)

        def _create() -> BaseLLMClient:
            if provider is not None:
                client: BaseLLMClient = provider.build_llm_client(desc.id, **opts)
                client.pictures = self._pictures[f"{desc.provider}/{desc.id}"]
                return client

            # Only a router without any provider gets here, because _place drops the rest.
            from hachi.core.llm._client import create_llm_client

            fallback_opts = dict(opts)
            fallback_timeout = fallback_opts.pop("timeout", None)
            provider_cfg: dict[str, Any] = {"kind": desc.provider, "model": desc.id}
            if fallback_timeout is not None:
                provider_cfg["timeout"] = fallback_timeout
            return create_llm_client(provider_cfg, **fallback_opts)

        return self._client_pool.get_or_build(pool_key, provider, _create)

    def _derive_candidates(
        self, capability: Capability, constraints: RouteConstraints
    ) -> list[str]:
        """Return the models to try for a capability that the policy has no list for."""
        if capability in _TEXT_CAPABILITIES and constraints.prefer == "balanced":
            default = self._place(self._policy.default_model)
            if default is None:
                return []  # The caller then keeps the user's own model.
            if _passes_hard_filter(default, constraints):
                return [default.id]
        return [d.id for d in self._registry.by_capability(capability)]

    def _place(self, model_id: str) -> ModelDescriptor | None:
        """Return the model's descriptor with the configured provider that serves it.

        Returns:
            The descriptor, or None when no configured provider serves the model.
        """
        configured = self._configured_providers()
        primary = configured[0].kind if configured else None
        desc = self._registry.get(model_id)
        if desc is None:
            # A11: unknown model → synthesise a REASONING descriptor.
            desc = _synthetic_descriptor(model_id, default_provider=primary)
        if not configured:
            return desc
        provider = find_serving_provider(model_id, configured, self._registry)
        return desc.model_copy(update={"provider": provider.name}) if provider else None

    def _report_unserved(self, models: list[str], setting: str) -> None:
        """Tell the user which models a setting names that none of their providers serve."""
        if not models:
            return
        logger.warning(
            "%s names %s, which no configured provider serves, so it is not used. Add its "
            "provider under [providers] with the model in allowed_models, or name a model "
            "of a provider that you set up.",
            setting,
            ", ".join(models),
            extra={"activity": f"{setting} names a model that no configured provider serves"},
        )

    def _configured_providers(self) -> list[ConfiguredProvider]:
        """Return the LLM providers from the settings, with ``[provider]`` first."""
        if self._providers is None or not hasattr(self._providers, "llm_providers"):
            return []
        return [
            ConfiguredProvider(
                name=str(provider.name),
                kind=str(getattr(provider, "kind", provider.name)),
                models=tuple(getattr(provider, "configured_models", ())),
            )
            for provider in self._providers.llm_providers()
        ]

    def _get_recorder(self, provider_name: str) -> HealthRecorder:
        """Return (or create) the HealthRecorder for *provider_name*.

        H7: wires the recorder's ``on_update`` sink to the real provider
        adapter's ``update_health`` when one is available, so the breaker
        filter in ``_resolve`` reflects actual call outcomes instead of the
        permanent boot-time default (``available=True``, breaker "closed").
        """
        if provider_name not in self._recorders:
            on_update = None
            if self._providers is not None:
                provider = self._providers.get_by_name(provider_name)
                if provider is not None and hasattr(provider, "update_health"):
                    on_update = provider.update_health
            self._recorders[provider_name] = HealthRecorder(
                provider_name, self._resilience, on_update=on_update
            )
        return self._recorders[provider_name]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _synthetic_descriptor(model_id: str, *, default_provider: str | None = None) -> ModelDescriptor:
    """Create a minimal descriptor for an undeclared model (amendment A11)."""
    from hachi.core.llm._routing.descriptor import ModelDescriptor

    return ModelDescriptor(
        id=model_id,
        provider=infer_provider(model_id, default_provider=default_provider),
        capabilities=frozenset({Capability.REASONING}),
        context_window=200_000,
        max_output=8_192,
        pricing=None,
    )


def _passes_hard_filter(desc: ModelDescriptor, constraints: RouteConstraints) -> bool:
    """Return ``True`` when *desc* satisfies all hard constraints."""
    if constraints.min_context is not None and desc.context_window < constraints.min_context:
        return False
    if constraints.needs_tools and not desc.supports_tools:
        return False
    if constraints.needs_vision and Capability.VISION not in desc.capabilities:
        return False
    if constraints.max_input_cost_per_mtok is not None:
        if desc.pricing is None:
            # Unknown pricing: allow through (cost-unknown models are not blocked).
            pass
        elif desc.pricing.input_per_mtok > constraints.max_input_cost_per_mtok:
            return False
    return True


def _provider_usable(provider_name: str, health_map: dict[str, Any]) -> bool:
    """Return ``True`` when the provider's breaker is not fully open."""
    health = health_map.get(provider_name)
    if health is None:
        return True  # Unknown provider → assume available.
    return bool(health.is_usable())


def _order_by_prefer(
    descriptors: list[ModelDescriptor],
    prefer: Literal["cost", "quality", "balanced"],
) -> list[ModelDescriptor]:
    """Sort *descriptors* by the ``prefer`` strategy."""
    if prefer == "cost":

        def _cost_key(d: ModelDescriptor) -> tuple[float, float]:
            if d.pricing is None:
                return (float("inf"), float("inf"))
            return (d.pricing.input_per_mtok, d.pricing.output_per_mtok)

        return sorted(descriptors, key=_cost_key)

    if prefer == "quality":
        return sorted(descriptors, key=lambda d: d.tier_rank)

    # "balanced": cheapest among those with acceptable quality (tier_rank ≤ median).
    ranks = sorted(d.tier_rank for d in descriptors)
    quality_floor = ranks[len(ranks) // 2] if ranks else 0

    def _balanced_key(d: ModelDescriptor) -> tuple[int, float, float]:
        in_floor = 0 if d.tier_rank <= quality_floor else 1
        if d.pricing is None:
            return (in_floor, float("inf"), float("inf"))
        return (in_floor, d.pricing.input_per_mtok, d.pricing.output_per_mtok)

    return sorted(descriptors, key=_balanced_key)


def _constraints_key(c: RouteConstraints) -> str:
    """Stable string fingerprint of *c* for the sticky-route cache key."""
    return (
        f"{c.min_context}:{c.needs_tools}:{c.needs_vision}:{c.max_input_cost_per_mtok}:{c.prefer}"
    )
