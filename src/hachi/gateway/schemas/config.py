"""Request and response models for the ``/config`` routes."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ProviderRequest(BaseModel):
    """The model provider settings to apply or validate."""

    provider: dict[str, Any]


class ProviderUpsertRequest(BaseModel):
    """Body for POST /config/providers (add) and PUT /config/providers/{name} (update)."""

    model_config = ConfigDict(extra="ignore")

    name: str | None = None  # present for POST; absent for PUT (name in path)
    kind: str = "anthropic"
    model: str = ""
    base_url: str | None = None
    allowed_models: list[str] = Field(default_factory=list)
    headers: dict[str, str] = Field(default_factory=dict)
    api_key: str | None = None


class RoutingUpdateRequest(BaseModel):
    """Body for PUT /config/routing."""

    model_config = ConfigDict(extra="ignore")

    default_model: str
    capabilities: dict[str, list[str]] = Field(default_factory=dict)


class PermissionsRequest(BaseModel):
    """The permission settings to apply."""

    permissions: dict[str, Any]


class MemoryRequest(BaseModel):
    """The memory settings to apply."""

    memory: dict[str, Any]


class LimitsRequest(BaseModel):
    """Body for PUT /config/limits (G1-T3)."""

    per_task_cap_usd: float | None = None
    daily_cap_usd: float | None = None


class AllowedFolderRequest(BaseModel):
    """Body for POST /config/permissions/folders (G1-T3)."""

    path: str


class AllowedCommandRequest(BaseModel):
    """Body for POST /config/permissions/commands (G1-T3)."""

    command: str


class GrantedAccessResponse(BaseModel):
    """What Hachi may use without asking, at the safety level in force.

    Attributes:
        folders: The allowed folders. Empty when *all_folders* is true.
        commands: The allowed commands. Empty when *all_commands* is true.
        all_folders: Whether every folder is allowed that isn't blocked.
        all_commands: Whether every command is allowed that isn't blocked.
        runs_commands: Whether Hachi may run commands at all.
    """

    folders: list[str]
    commands: list[str]
    all_folders: bool
    all_commands: bool
    runs_commands: bool


class AllowedFolderResponse(BaseModel):
    """The folder that was added or removed, and what is granted after that."""

    ok: bool
    path: str
    modified: bool
    granted: GrantedAccessResponse | None = None


class AllowedCommandResponse(BaseModel):
    """The command that was added or removed, and what is granted after that."""

    ok: bool
    command: str
    modified: bool
    granted: GrantedAccessResponse | None = None
