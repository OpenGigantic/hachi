"""Choose the next turn action from a normalized model response."""

from enum import StrEnum


class ModelResponseAction(StrEnum):
    """The next action the execution loop takes after a model response."""

    FINISH_EMPTY = "finish_empty"
    FINISH = "finish"
    FINISH_TRUNCATED = "finish_truncated"
    DISPATCH_TOOLS = "dispatch_tools"


def choose_model_response_action(
    *, has_text: bool, has_tool_calls: bool, stop_reason: str | None
) -> ModelResponseAction:
    """Choose how to continue without running tools or changing history.

    Args:
        has_text: Whether the model returned nonempty text.
        has_tool_calls: Whether the model response contains any tool calls.
        stop_reason: The provider's stop reason, if present.

    Returns:
        The action for the loop to take. Tool calls still need host validation.
    """
    if has_tool_calls:
        return ModelResponseAction.DISPATCH_TOOLS
    if not has_text:
        return ModelResponseAction.FINISH_EMPTY
    if stop_reason in {"max_tokens", "length"}:
        return ModelResponseAction.FINISH_TRUNCATED
    return ModelResponseAction.FINISH
