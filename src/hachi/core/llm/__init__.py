"""Model clients, model routing, and cost.

Code outside this package imports only the names below. The modules inside are
private: ``_client`` defines the model client interface and its clients,
``_ollama`` adds the one that checks a local model's context length,
``_unofficial_providers`` adds clients for web-session providers, ``_background``
builds the client for a call outside a turn, ``_routing`` picks a model for each turn
by capability and budget, ``_cost`` tracks spend, ``_spend_scope`` holds what a session
and its sub-agents share to enforce spending caps, ``_cache_observability`` breaks one
call's usage into cache and cost figures, ``_answer_wait`` limits how long a client waits
for its server, ``_provider_rules`` changes a request to what single providers want,
``_provider_reply`` tells a model's reply from a web page, an error, or other text,
``_model_request`` holds one request for all clients of a fallback chain,
``_broken_reply`` keeps the part of a reply that arrived before the connection
broke, ``_provider_limits`` reads what a failed call says about waiting, ``_request_log``
and ``_unfinished_answer`` tell what an unfinished call used, ``_stop_signal`` lets Stop
end a wait for a model, and ``_well_formed_text`` keeps text that can't be encoded out of
requests and replies.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.llm._answer_end import (
        filled_window,
        is_whole,
        lacked_resources,
        reached_token_limit,
        was_declined,
    )
    from hachi.core.llm._answer_wait import (
        leave_waits_to_caller,
        limit_first_answer,
        waits_belong_to_caller,
    )
    from hachi.core.llm._background import (
        BackgroundModelError,
        ProviderAccess,
        find_provider_access,
        identify_provider,
        load_background_client,
        session_background_client,
        small_model,
    )
    from hachi.core.llm._broken_reply import keep_what_arrived
    from hachi.core.llm._chat_model import chat_model, set_chat_model
    from hachi.core.llm._claude_prompt import count_to_last_question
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
        close_llm_client,
        create_llm_client,
        resolve_available_models,
    )
    from hachi.core.llm._cost import (
        CostSnapshot,
        CostTracker,
        clamp_nonnegative_cost_delta,
        known_pricing,
        known_voice_cost,
        record_background_usage,
        record_voice_usage,
        today_utc_str,
    )
    from hachi.core.llm._model_request import ModelRequest
    from hachi.core.llm._pictures import (
        PictureRefusedError,
        pictures_are_required,
        require_pictures,
    )
    from hachi.core.llm._provider_limits import (
        give_up,
        is_limited_for_a_time,
        is_rate_limit,
        may_pass,
        read_wait,
        was_given_up,
        were_tries_left,
        worth_waiting_for,
    )
    from hachi.core.llm._provider_reply import (
        ProviderReplyError,
        explain_address_mistake,
        read_error,
        server_of,
    )
    from hachi.core.llm._provider_rules import advise_on_refusal
    from hachi.core.llm._request_log import LoggedRequest, has_logged_requests, log_requests
    from hachi.core.llm._routing.capability import Capability
    from hachi.core.llm._routing.classifier import classify_turn_capability
    from hachi.core.llm._routing.descriptor import BUNDLED_MODEL_DEFAULTS, ModelDescriptor
    from hachi.core.llm._routing.policy import RoutingPolicy
    from hachi.core.llm._routing.registry import ModelRegistry, find_model_mistakes
    from hachi.core.llm._routing.router import (
        CLIENT_ERRORS,
        ModelRouter,
        NoRouteError,
        RouteConstraints,
    )
    from hachi.core.llm._routing.snapshot import RoutingSnapshot
    from hachi.core.llm._routing.validate import validate_routing
    from hachi.core.llm._saved_prices import SavedPrices
    from hachi.core.llm._session_spend import (
        record_last_spend,
        record_late_spend,
        record_session_spend,
        save_each_call,
    )
    from hachi.core.llm._spend_scope import DailyBudget, SpendScope
    from hachi.core.llm._stop_signal import (
        ModelCallStoppedError,
        current_stops,
        pause,
        seconds_left,
        stop_requested,
        stoppable_by,
    )
    from hachi.core.llm._tool_call_metadata import tool_use_history_block
    from hachi.core.llm._unfinished_answer import UnfinishedCall, unfinished_calls
    from hachi.core.llm._usage_cost import prompt_tokens
    from hachi.core.llm._well_formed_text import repair_json, repair_text, stream_well_formed

_EXPORTS = {
    "limit_first_answer": "_answer_wait",
    "leave_waits_to_caller": "_answer_wait",
    "waits_belong_to_caller": "_answer_wait",
    "ModelRequest": "_model_request",
    "PictureRefusedError": "_pictures",
    "pictures_are_required": "_pictures",
    "require_pictures": "_pictures",
    "give_up": "_provider_limits",
    "is_limited_for_a_time": "_provider_limits",
    "is_rate_limit": "_provider_limits",
    "may_pass": "_provider_limits",
    "read_wait": "_provider_limits",
    "was_given_up": "_provider_limits",
    "were_tries_left": "_provider_limits",
    "worth_waiting_for": "_provider_limits",
    "BackgroundModelError": "_background",
    "ProviderAccess": "_background",
    "find_provider_access": "_background",
    "identify_provider": "_background",
    "load_background_client": "_background",
    "session_background_client": "_background",
    "small_model": "_background",
    "chat_model": "_chat_model",
    "set_chat_model": "_chat_model",
    "filled_window": "_answer_end",
    "is_whole": "_answer_end",
    "lacked_resources": "_answer_end",
    "reached_token_limit": "_answer_end",
    "was_declined": "_answer_end",
    "keep_what_arrived": "_broken_reply",
    "ModelCallStoppedError": "_stop_signal",
    "pause": "_stop_signal",
    "seconds_left": "_stop_signal",
    "current_stops": "_stop_signal",
    "stop_requested": "_stop_signal",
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
    "close_llm_client": "_client",
    "create_llm_client": "_client",
    "resolve_available_models": "_client",
    "CostSnapshot": "_cost",
    "CostTracker": "_cost",
    "clamp_nonnegative_cost_delta": "_cost",
    "known_pricing": "_cost",
    "known_voice_cost": "_cost",
    "record_background_usage": "_cost",
    "record_voice_usage": "_cost",
    "today_utc_str": "_cost",
    "SavedPrices": "_saved_prices",
    "record_last_spend": "_session_spend",
    "record_late_spend": "_session_spend",
    "record_session_spend": "_session_spend",
    "save_each_call": "_session_spend",
    "DailyBudget": "_spend_scope",
    "SpendScope": "_spend_scope",
    "tool_use_history_block": "_tool_call_metadata",
    "ProviderReplyError": "_provider_reply",
    "explain_address_mistake": "_provider_reply",
    "read_error": "_provider_reply",
    "server_of": "_provider_reply",
    "advise_on_refusal": "_provider_rules",
    "count_to_last_question": "_claude_prompt",
    "LoggedRequest": "_request_log",
    "has_logged_requests": "_request_log",
    "log_requests": "_request_log",
    "Capability": "_routing.capability",
    "classify_turn_capability": "_routing.classifier",
    "BUNDLED_MODEL_DEFAULTS": "_routing.descriptor",
    "ModelDescriptor": "_routing.descriptor",
    "RoutingPolicy": "_routing.policy",
    "ModelRegistry": "_routing.registry",
    "find_model_mistakes": "_routing.registry",
    "CLIENT_ERRORS": "_routing.router",
    "ModelRouter": "_routing.router",
    "NoRouteError": "_routing.router",
    "RouteConstraints": "_routing.router",
    "RoutingSnapshot": "_routing.snapshot",
    "validate_routing": "_routing.validate",
    "UnfinishedCall": "_unfinished_answer",
    "unfinished_calls": "_unfinished_answer",
    "prompt_tokens": "_usage_cost",
    "repair_json": "_well_formed_text",
    "repair_text": "_well_formed_text",
    "stream_well_formed": "_well_formed_text",
}

__all__ = [
    "BUNDLED_MODEL_DEFAULTS",
    "CLIENT_ERRORS",
    "_OPENAI_COMPAT_PRESETS",
    "AnthropicClient",
    "BackgroundModelError",
    "BaseLLMClient",
    "Capability",
    "CostSnapshot",
    "CostTracker",
    "DailyBudget",
    "LLMNotConfiguredError",
    "LLMResponse",
    "LoggedRequest",
    "Message",
    "ModelCallStoppedError",
    "ModelDescriptor",
    "ModelRegistry",
    "ModelRequest",
    "ModelRouter",
    "NoRouteError",
    "OpenAICompatibleClient",
    "PictureRefusedError",
    "ProviderAccess",
    "ProviderReplyError",
    "RouteConstraints",
    "RoutingPolicy",
    "RoutingSnapshot",
    "SavedPrices",
    "SpendScope",
    "TokenUsage",
    "ToolCall",
    "UnconfiguredLLMClient",
    "UnfinishedCall",
    "advise_on_refusal",
    "chat_model",
    "clamp_nonnegative_cost_delta",
    "classify_turn_capability",
    "close_llm_client",
    "count_to_last_question",
    "create_llm_client",
    "current_stops",
    "explain_address_mistake",
    "filled_window",
    "find_model_mistakes",
    "find_provider_access",
    "give_up",
    "has_logged_requests",
    "identify_provider",
    "is_limited_for_a_time",
    "is_rate_limit",
    "is_whole",
    "keep_what_arrived",
    "known_pricing",
    "known_voice_cost",
    "lacked_resources",
    "leave_waits_to_caller",
    "limit_first_answer",
    "load_background_client",
    "log_requests",
    "may_pass",
    "pause",
    "pictures_are_required",
    "prompt_tokens",
    "reached_token_limit",
    "read_error",
    "read_wait",
    "record_background_usage",
    "record_last_spend",
    "record_late_spend",
    "record_session_spend",
    "record_voice_usage",
    "repair_json",
    "repair_text",
    "require_pictures",
    "resolve_available_models",
    "save_each_call",
    "seconds_left",
    "server_of",
    "session_background_client",
    "set_chat_model",
    "small_model",
    "stop_requested",
    "stoppable_by",
    "stream_well_formed",
    "today_utc_str",
    "tool_use_history_block",
    "unfinished_calls",
    "validate_routing",
    "waits_belong_to_caller",
    "was_declined",
    "was_given_up",
    "were_tries_left",
    "worth_waiting_for",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
