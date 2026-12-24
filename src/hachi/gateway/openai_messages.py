"""Read the conversation that an OpenAI client sends into what the agent starts from.

Every message is the client's text, whatever its role says. An app's system message reaches
the model as a message of the user, labeled as the app's instructions, so it can't replace
Hachi's own system prompt. The result of an app's tool is labeled as data.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from hachi.core.llm import Message
from hachi.core.security import guard_untrusted
from hachi.gateway.openai_errors import ChatCompletionError
from hachi.gateway.schemas.openai import OpenAIMessage

_INSTRUCTIONS = "[Instructions from the app that sends this conversation]"
# It comes between them and the first question, which both are the user's messages.
_INSTRUCTIONS_READ = "Understood."
# Model providers expect the user to speak first.
_ASSISTANT_FIRST = "[The conversation starts with the assistant]"
_GO_ON = "Continue your last message."


@dataclass(frozen=True, slots=True)
class Conversation:
    """A client's conversation, split into the past and what to answer now."""

    history: tuple[Message, ...]
    prompt: str


def read_conversation(messages: list[OpenAIMessage]) -> Conversation:
    """Split the messages into the history and the prompt.

    The prompt is the last message. After a message of the assistant, it asks to go on.

    Raises:
        ChatCompletionError: If no user message has text, or a role is unknown.
    """
    if not any(message.role == "user" and _text(message) for message in messages):
        raise ChatCompletionError("no user message content", http_status=400, code="bad_request")
    calls: dict[str, str] = {}
    turns = [turn for message in messages if (turn := _read_message(message, calls)).content]
    prompt = _GO_ON if turns[-1].role == "assistant" else str(turns.pop().content)
    history = _merge(turns)
    if history and _is_instructions(history[-1]):
        history.append(Message(role="assistant", content=_INSTRUCTIONS_READ))
    if history and history[0].role == "assistant":
        history.insert(0, Message(role="user", content=_ASSISTANT_FIRST))
    return Conversation(tuple(history), prompt)


def _read_message(message: OpenAIMessage, calls: dict[str, str]) -> Message:
    """Return the engine's message for one of the client's, without content if it has none.

    Args:
        message: The client's message.
        calls: The calls of the client's tools so far, by id. Calls in *message* are added.
    """
    text = _text(message)
    match message.role:
        case "user":
            return Message(role="user", content=text)
        case "assistant":
            for call in message.tool_calls or []:
                calls[call.id] = f"{call.function.name} with {call.function.arguments}"
            return Message(role="assistant", content=text)
        case "system" | "developer":
            return Message(role="user", content=f"{_INSTRUCTIONS}\n{text}" if text else "")
        case "tool" | "function":
            call_text = calls.get(message.tool_call_id or "", "a tool")
            result, _ = guard_untrusted(text or "(empty)", source="a tool of the app")
            return Message(role="user", content=f"The app ran {call_text}. Its result:\n{result}")
    raise ChatCompletionError(
        f"unknown message role '{message.role}'", http_status=400, code="bad_request"
    )


def _text(message: OpenAIMessage) -> str:
    """Return the text of a message, without its images and other parts."""
    content = message.content
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts = [
        str(part.get("text", ""))
        for part in content
        if isinstance(part, dict) and part.get("type") == "text"
    ]
    return " ".join(parts).strip()


def _is_instructions(turn: Message) -> bool:
    return turn.role == "user" and str(turn.content).startswith(_INSTRUCTIONS)


def _is_question(turn: Message) -> bool:
    return turn.role == "user" and not _is_instructions(turn)


def _merge(turns: Iterable[Message]) -> list[Message]:
    """Join neighbors of the same role, because some model servers reject them.

    Instructions stay a message of their own, so the beginning of the conversation is the same
    in each request, and the provider can cache it.
    """
    merged: list[Message] = []
    for turn in turns:
        if merged and _is_instructions(merged[-1]) and _is_question(turn):
            merged += [Message(role="assistant", content=_INSTRUCTIONS_READ), turn]
        elif merged and merged[-1].role == turn.role:
            text = f"{merged[-1].content}\n\n{turn.content}"
            merged[-1] = Message(role=turn.role, content=text)
        else:
            merged.append(turn)
    return merged
