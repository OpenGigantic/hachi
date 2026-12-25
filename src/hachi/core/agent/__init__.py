"""The execution loop and what one turn needs.

Code outside this package imports only the names below. The modules inside are
private: ``_loop`` runs the model and tool loop and holds the tool registry,
``_turn_context`` is the frozen per-turn state, ``_prompt_composer`` builds the
system prompt, ``_tool_results`` shapes tool output for the model, ``_sub_agent``
runs delegated tasks, ``_leases`` keeps parallel delegations off each
other's write targets, ``_workflow_composer`` turns a request into a skill and
schedule for the user to approve, ``_model_response`` chooses the post-model
action, ``_decision_backend`` resolves the Python or native chooser, and
``_idempotency`` stops a retried request from acting twice.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.agent._decision_backend import (
        ModelResponseChooser,
        TurnDecisionRuntime,
        default_turn_decision_runtime,
        describe_turn_decision_backend,
        resolve_turn_decision_runtime,
    )
    from hachi.core.agent._idempotency import IdempotencyGuard, make_idempotency_key
    from hachi.core.agent._leases import LeaseManager
    from hachi.core.agent._loop import ExecutionLoop, SuspendWorkflow, ToolRegistry
    from hachi.core.agent._model_response import ModelResponseAction, choose_model_response_action
    from hachi.core.agent._prompt_composer import build_stable_base
    from hachi.core.agent._sub_agent import (
        DEFAULT_SUB_AGENT_MODEL,
        RoleResolver,
        SubAgentMemory,
        SubAgentReport,
        SubAgentRuntime,
        SubAgentStatus,
    )
    from hachi.core.agent._tool_results import ToolResultBlocks
    from hachi.core.agent._turn_boundaries import (
        InterruptAction,
        IterationAction,
        PostModelBudgetAction,
        PreModelBudgetAction,
        PythonTurnBoundaries,
        TurnBoundaries,
        TurnBoundariesFactory,
        TurnBoundaryLimits,
        create_python_turn_boundaries,
    )
    from hachi.core.agent._turn_context import TurnContext

_EXPORTS = {
    "InterruptAction": "_turn_boundaries",
    "IterationAction": "_turn_boundaries",
    "PostModelBudgetAction": "_turn_boundaries",
    "PreModelBudgetAction": "_turn_boundaries",
    "PythonTurnBoundaries": "_turn_boundaries",
    "TurnBoundaries": "_turn_boundaries",
    "TurnBoundariesFactory": "_turn_boundaries",
    "TurnBoundaryLimits": "_turn_boundaries",
    "create_python_turn_boundaries": "_turn_boundaries",
    "ModelResponseChooser": "_decision_backend",
    "TurnDecisionRuntime": "_decision_backend",
    "default_turn_decision_runtime": "_decision_backend",
    "describe_turn_decision_backend": "_decision_backend",
    "resolve_turn_decision_runtime": "_decision_backend",
    "IdempotencyGuard": "_idempotency",
    "make_idempotency_key": "_idempotency",
    "LeaseManager": "_leases",
    "ModelResponseAction": "_model_response",
    "choose_model_response_action": "_model_response",
    "ExecutionLoop": "_loop",
    "SuspendWorkflow": "_loop",
    "ToolRegistry": "_loop",
    "build_stable_base": "_prompt_composer",
    "DEFAULT_SUB_AGENT_MODEL": "_sub_agent",
    "RoleResolver": "_sub_agent",
    "SubAgentMemory": "_sub_agent",
    "SubAgentReport": "_sub_agent",
    "SubAgentRuntime": "_sub_agent",
    "SubAgentStatus": "_sub_agent",
    "ToolResultBlocks": "_tool_results",
    "TurnContext": "_turn_context",
}

__all__ = [
    "DEFAULT_SUB_AGENT_MODEL",
    "ExecutionLoop",
    "IdempotencyGuard",
    "InterruptAction",
    "IterationAction",
    "LeaseManager",
    "ModelResponseAction",
    "ModelResponseChooser",
    "PostModelBudgetAction",
    "PreModelBudgetAction",
    "PythonTurnBoundaries",
    "RoleResolver",
    "SubAgentMemory",
    "SubAgentReport",
    "SubAgentRuntime",
    "SubAgentStatus",
    "SuspendWorkflow",
    "ToolRegistry",
    "ToolResultBlocks",
    "TurnBoundaries",
    "TurnBoundariesFactory",
    "TurnBoundaryLimits",
    "TurnContext",
    "TurnDecisionRuntime",
    "build_stable_base",
    "choose_model_response_action",
    "create_python_turn_boundaries",
    "default_turn_decision_runtime",
    "describe_turn_decision_backend",
    "make_idempotency_key",
    "resolve_turn_decision_runtime",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
