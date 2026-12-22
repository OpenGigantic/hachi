"""Model clients, model routing, and cost.

Code outside this package imports only the names below. The modules inside are
private: ``_client`` defines the model client interface and its clients,
``_unofficial_providers`` adds clients for web-session providers, ``_routing``
picks a model for each turn by capability and budget, ``_cost`` tracks spend,
``_spend_scope`` holds what a session and its sub-agents share to enforce spending
caps, ``_cache_observability`` breaks one call's usage into cache and cost figures,
``_answer_wait`` limits how long a client waits for its server, and ``_provider_reply``
tells a model's reply from a web page, an error, or other text.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.llm._answer_wait import limit_first_answer
    from hachi.core.llm._broken_reply import keep_what_arrived
    from hachi.core.llm._client import (
        _OPENAI_COMPAT_PRESETS,
        AnthropicClient,
        BaseLLMClient,
        LLMNotConfiguredError,
        LLMResponse,
        Message,
        OpenAICompatibleClient,
        TokenUsage,
        ToolCall,
        UnconfiguredLLMClient,
        create_llm_client,
        resolve_available_models,
    )
    from hachi.core.llm._cost import (
        CostTracker,
        clamp_nonnegative_cost_delta,
        known_pricing,
        record_background_usage,
        record_voice_usage,
        today_utc_str,
    )
    from hachi.core.llm._provider_reply import ProviderReplyError
    from hachi.core.llm._routing.capability import Capability
    from hachi.core.llm._routing.classifier import classify_turn_capability
    from hachi.core.llm._routing.descriptor import BUNDLED_MODEL_DEFAULTS, ModelDescriptor
    from hachi.core.llm._routing.policy import RoutingPolicy
    from hachi.core.llm._routing.registry import ModelRegistry
    from hachi.core.llm._routing.router import ModelRouter, NoRouteError, RouteConstraints
    from hachi.core.llm._routing.snapshot import RoutingSnapshot
    from hachi.core.llm._routing.validate import validate_routing
    from hachi.core.llm._spend_scope import DailyBudget, SpendScope
    from hachi.core.llm._stop_signal import ModelCallStoppedError, pause, stoppable_by
    from hachi.core.llm._tool_call_metadata import tool_use_history_block

_EXPORTS = {
    "limit_first_answer": "_answer_wait",
    "keep_what_arrived": "_broken_reply",
    "ModelCallStoppedError": "_stop_signal",
    "pause": "_stop_signal",
    "stoppable_by": "_stop_signal",
    "AnthropicClient": "_client",
    "BaseLLMClient": "_client",
    "LLMNotConfiguredError": "_client",
    "LLMResponse": "_client",
    "Message": "_client",
    "OpenAICompatibleClient": "_client",
    "TokenUsage": "_client",
    "ToolCall": "_client",
    "UnconfiguredLLMClient": "_client",
    "_OPENAI_COMPAT_PRESETS": "_client",
    "create_llm_client": "_client",
    "resolve_available_models": "_client",
    "CostTracker": "_cost",
    "clamp_nonnegative_cost_delta": "_cost",
    "known_pricing": "_cost",
    "record_background_usage": "_cost",
    "record_voice_usage": "_cost",
    "today_utc_str": "_cost",
    "DailyBudget": "_spend_scope",
    "SpendScope": "_spend_scope",
    "tool_use_history_block": "_tool_call_metadata",
    "ProviderReplyError": "_provider_reply",
    "Capability": "_routing.capability",
    "classify_turn_capability": "_routing.classifier",
    "BUNDLED_MODEL_DEFAULTS": "_routing.descriptor",
    "ModelDescriptor": "_routing.descriptor",
    "RoutingPolicy": "_routing.policy",
    "ModelRegistry": "_routing.registry",
    "ModelRouter": "_routing.router",
    "NoRouteError": "_routing.router",
    "RouteConstraints": "_routing.router",
    "RoutingSnapshot": "_routing.snapshot",
    "validate_routing": "_routing.validate",
}

__all__ = [
    "BUNDLED_MODEL_DEFAULTS",
    "_OPENAI_COMPAT_PRESETS",
    "AnthropicClient",
    "BaseLLMClient",
    "Capability",
    "CostTracker",
    "DailyBudget",
    "LLMNotConfiguredError",
    "LLMResponse",
    "Message",
    "ModelCallStoppedError",
    "ModelDescriptor",
    "ModelRegistry",
    "ModelRouter",
    "NoRouteError",
    "OpenAICompatibleClient",
    "ProviderReplyError",
    "RouteConstraints",
    "RoutingPolicy",
    "RoutingSnapshot",
    "SpendScope",
    "TokenUsage",
    "ToolCall",
    "UnconfiguredLLMClient",
    "clamp_nonnegative_cost_delta",
    "classify_turn_capability",
    "create_llm_client",
    "keep_what_arrived",
    "known_pricing",
    "limit_first_answer",
    "pause",
    "record_background_usage",
    "record_voice_usage",
    "resolve_available_models",
    "stoppable_by",
    "today_utc_str",
    "tool_use_history_block",
    "validate_routing",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
