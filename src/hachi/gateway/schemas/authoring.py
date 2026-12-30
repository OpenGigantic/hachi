"""Request models for the ``/authoring`` routes."""

from __future__ import annotations

from pydantic import BaseModel, Field


class AuthoringGenerateRequest(BaseModel):
    """Body for POST /authoring/targets/{name}/generate."""

    prompt: str


class AuthoringSourceSaveRequest(BaseModel):
    """Body for POST /authoring/targets/{name}/source (CONTRACT-AUTHORING-SAVE)."""

    content: str
    original: str | None = Field(
        default=None,
        description=(
            "The text that the editor loaded. If the file has another text by now, nothing is "
            "saved and the answer is 409. Without it, the file is overwritten."
        ),
    )
