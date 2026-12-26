"""The execution loop and what one turn needs.

Code outside this package imports only the names below. The modules inside are
private: ``_loop`` runs the model and tool loop and holds the tool registry,
``_turn_context`` is the frozen per-turn state, ``_turn_outcome`` says how a turn
ended, ``_turn_notice`` says it to a person, ``_prompt_composer`` builds the system
prompt, ``_tool_results`` shapes tool output for the model, ``_tool_time`` lets a tool
take longer than the usual limit, ``_sub_agent`` runs delegated tasks,
``_delegation_terms`` holds the limits of one of them, ``_shortened_text`` cuts a long
answer and says so, ``_retry_wait`` chooses the waits between the tries of a model call,
``_background_calls`` keeps titles, summaries, and memory jobs under
the spending caps, ``_direct_calls`` does so for paid calls that tools and routes make,
``_leases`` keeps parallel delegations off each other's write targets,
``_workflow_composer`` turns a request into a skill and schedule for the user to approve,
and ``_idempotency`` stops a retried request from acting twice.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.agent._background_calls import (
        SpendCapReachedError,
        cap_job_client,
        cap_session_client,
        cap_title_client,
    )
    from hachi.core.agent._delegation_terms import (
        DelegationTerms,
        delegate_on,
        delegation_terms,
        seconds_to_work,
    )
    from hachi.core.agent._direct_calls import DirectSpending, SpeechCall, SpendLimits
    from hachi.core.agent._idempotency import IdempotencyGuard, make_idempotency_key
    from hachi.core.agent._leases import LeaseManager
    from hachi.core.agent._loop import ExecutionLoop, SuspendWorkflow, ToolRegistry
    from hachi.core.agent._prompt_composer import build_stable_base
    from hachi.core.agent._retry_wait import outlast_limit
    from hachi.core.agent._shortened_text import fit_in_json
    from hachi.core.agent._sub_agent import (
        DEFAULT_SUB_AGENT_MODEL,
        RoleResolver,
        SubAgentMemory,
        SubAgentReport,
        SubAgentRuntime,
        SubAgentStatus,
        reports_failure,
    )
    from hachi.core.agent._tool_results import (
        TOOL_RESULT_CHARS,
        TOOL_THREAD_PREFIX,
        ToolResultBlocks,
    )
    from hachi.core.agent._tool_time import take_time
    from hachi.core.agent._turn_context import TurnContext
    from hachi.core.agent._turn_notice import TurnEnding, read_ending, what_happened
    from hachi.core.agent._turn_outcome import (
        TurnOutcome,
        turn_outcome,
        unquote_markers,
        without_declined,
    )

_EXPORTS = {
    "SpendCapReachedError": "_background_calls",
    "cap_job_client": "_background_calls",
    "cap_session_client": "_background_calls",
    "cap_title_client": "_background_calls",
    "DelegationTerms": "_delegation_terms",
    "delegate_on": "_delegation_terms",
    "delegation_terms": "_delegation_terms",
    "seconds_to_work": "_delegation_terms",
    "DirectSpending": "_direct_calls",
    "SpeechCall": "_direct_calls",
    "SpendLimits": "_direct_calls",
    "IdempotencyGuard": "_idempotency",
    "make_idempotency_key": "_idempotency",
    "LeaseManager": "_leases",
    "ExecutionLoop": "_loop",
    "SuspendWorkflow": "_loop",
    "ToolRegistry": "_loop",
    "build_stable_base": "_prompt_composer",
    "outlast_limit": "_retry_wait",
    "fit_in_json": "_shortened_text",
    "DEFAULT_SUB_AGENT_MODEL": "_sub_agent",
    "RoleResolver": "_sub_agent",
    "SubAgentMemory": "_sub_agent",
    "SubAgentReport": "_sub_agent",
    "SubAgentRuntime": "_sub_agent",
    "SubAgentStatus": "_sub_agent",
    "reports_failure": "_sub_agent",
    "TOOL_RESULT_CHARS": "_tool_results",
    "TOOL_THREAD_PREFIX": "_tool_results",
    "ToolResultBlocks": "_tool_results",
    "take_time": "_tool_time",
    "TurnContext": "_turn_context",
    "TurnEnding": "_turn_notice",
    "read_ending": "_turn_notice",
    "what_happened": "_turn_notice",
    "TurnOutcome": "_turn_outcome",
    "turn_outcome": "_turn_outcome",
    "unquote_markers": "_turn_outcome",
    "without_declined": "_turn_outcome",
}

__all__ = [
    "DEFAULT_SUB_AGENT_MODEL",
    "TOOL_RESULT_CHARS",
    "TOOL_THREAD_PREFIX",
    "DelegationTerms",
    "DirectSpending",
    "ExecutionLoop",
    "IdempotencyGuard",
    "LeaseManager",
    "RoleResolver",
    "SpeechCall",
    "SpendCapReachedError",
    "SpendLimits",
    "SubAgentMemory",
    "SubAgentReport",
    "SubAgentRuntime",
    "SubAgentStatus",
    "SuspendWorkflow",
    "ToolRegistry",
    "ToolResultBlocks",
    "TurnContext",
    "TurnEnding",
    "TurnOutcome",
    "build_stable_base",
    "cap_job_client",
    "cap_session_client",
    "cap_title_client",
    "delegate_on",
    "delegation_terms",
    "fit_in_json",
    "make_idempotency_key",
    "outlast_limit",
    "read_ending",
    "reports_failure",
    "seconds_to_work",
    "take_time",
    "turn_outcome",
    "unquote_markers",
    "what_happened",
    "without_declined",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
