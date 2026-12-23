"""Request models for the OpenAI-compatible ``/v1`` routes."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class OpenAIToolFunction(BaseModel):
    """The function that an earlier reply called."""

    model_config = ConfigDict(extra="allow")
    name: str = ""
    arguments: Any = None  # JSON text from most clients


class OpenAIToolCall(BaseModel):
    """A call of one of the client's own tools, in an earlier reply."""

    model_config = ConfigDict(extra="allow")
    id: str = ""
    function: OpenAIToolFunction = Field(default_factory=OpenAIToolFunction)


class OpenAIMessage(BaseModel):
    """One chat message in the OpenAI-compatible format."""

    model_config = ConfigDict(extra="allow")
    role: str
    content: Any = None  # string or list of content blocks
    tool_calls: list[OpenAIToolCall] | None = None
    tool_call_id: str | None = None


class OpenAIStreamOptions(BaseModel):
    """What a stream contains besides the answer."""

    model_config = ConfigDict(extra="allow")
    include_usage: bool = False


class OpenAIChatRequest(BaseModel):
    """A chat completion request in the OpenAI-compatible format."""

    model_config = ConfigDict(extra="allow")
    messages: list[OpenAIMessage]
    model: str | None = None
    stream: bool = False
    stream_options: OpenAIStreamOptions | None = None
