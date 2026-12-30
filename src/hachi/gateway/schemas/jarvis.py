"""Request and response schemas for the macOS Jarvis companion routes."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# The System Settings panes that the helper can open.
JarvisSettingsPane = Literal["screen", "accessibility", "input_monitoring", "microphone"]


class JarvisPermissionsStatus(BaseModel):
    """Observed macOS privacy grants for the Jarvis companion binary."""

    platform: str
    screen_recording: bool = False
    accessibility: bool = False
    input_monitoring: bool = False
    microphone_available: bool = False
    all_required_granted: bool = False


class JarvisLocalModelStatus(BaseModel):
    """Local MLX vision model cache status reported by Jarvis."""

    model_id: str
    installed: bool = False
    cache_path: str = ""
    size_mb: float = 0.0


class JarvisStatusResponse(BaseModel):
    """Overall availability and setup status for the macOS Jarvis companion."""

    supported: bool
    platform: str
    installed: bool
    binary_path: str | None = None
    helper_installed: bool = False
    version: str | None = None
    permissions: JarvisPermissionsStatus
    local_model: JarvisLocalModelStatus


class JarvisInstallRequest(BaseModel):
    """Request body for installing the signed macOS Jarvis companion bundle."""

    model_config = ConfigDict(extra="forbid")

    archive_url: str | None = None
    version: str | None = None


class JarvisInstallResponse(BaseModel):
    """Result of installing the macOS Jarvis companion binary."""

    ok: bool
    installed: bool
    binary_path: str | None = None
    version: str | None = None
    source: str = ""
    detail: str = ""


class JarvisPermissionsRequest(BaseModel):
    """Request body for probing or opening macOS permission prompts."""

    model_config = ConfigDict(extra="forbid")

    request_prompt: bool = True
    open_settings: JarvisSettingsPane | None = None


class JarvisModelPullRequest(BaseModel):
    """Request body for downloading a local MLX model through Jarvis."""

    model_config = ConfigDict(extra="forbid")

    model_id: str = Field(default="mlx-community/Qwen3.5-9B-4bit", min_length=3, max_length=200)


class JarvisPreviewRequest(BaseModel):
    """Request body for playing a safe Liquid Glass takeover preview."""

    model_config = ConfigDict(extra="forbid")

    seconds: float = Field(default=4.0, ge=1.5, le=10.0)


class JarvisPreviewResponse(BaseModel):
    """Result of running the native macOS Liquid Glass HUD preview."""

    ok: bool
    duration_s: float = 0.0
    detail: str = ""
