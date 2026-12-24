"""The ``/config`` routes: provider, routing, permissions, limits, and memory settings."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import anyio
from fastapi import APIRouter, Depends, HTTPException, params

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.errors import error_response
from hachi.gateway.masked_settings import hide_secrets
from hachi.gateway.readable_settings import require_readable_settings
from hachi.gateway.schemas.config import (
    AllowedCommandRequest,
    AllowedCommandResponse,
    AllowedFolderRequest,
    AllowedFolderResponse,
    LimitsRequest,
    MemoryRequest,
    PermissionsRequest,
    ProviderRequest,
    ProviderUpsertRequest,
    RoutingUpdateRequest,
)


def build_config_router(
    control_plane: GatewayControlPlane, protected_dependencies: Sequence[params.Depends]
) -> APIRouter:
    """Build the config router, with its handlers bound to what create_gateway_app passes in."""
    readable = [*protected_dependencies, Depends(require_readable_settings)]
    config = APIRouter()
    for add_routes, dependencies in (
        (_add_settings_routes, readable),
        # The permissions have a file of their own, so a person can always take access back.
        (_add_permission_list_routes, protected_dependencies),
        (_add_named_provider_routes, readable),
        (_add_provider_check_routes, readable),
        (_add_routing_routes, readable),
    ):
        router = APIRouter(prefix="/config", tags=["config"], dependencies=dependencies)
        add_routes(router, control_plane)
        config.include_router(router)
    return config


def _add_settings_routes(config: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the routes for the whole config, the provider, permissions, memory, and limits."""

    @config.get("")
    async def get_config() -> Any:
        return hide_secrets(control_plane.get_config())

    @config.put("/provider")
    async def put_provider(payload: ProviderRequest) -> Any:
        provider = payload.model_dump(mode="python")
        saved = await anyio.to_thread.run_sync(control_plane.update_provider, provider)
        return hide_secrets(saved)

    @config.post("/provider/validate")
    async def post_provider_validate(payload: ProviderRequest) -> Any:
        return control_plane.validate_provider(payload.model_dump(mode="python"))

    @config.put("/permissions")
    async def put_permissions(payload: PermissionsRequest) -> Any:
        permissions = payload.model_dump(mode="python")
        saved = await anyio.to_thread.run_sync(control_plane.update_permissions, permissions)
        return hide_secrets(saved)

    @config.put("/memory")
    async def put_memory(payload: MemoryRequest) -> Any:
        return hide_secrets(control_plane.update_memory(payload.model_dump(mode="python")))

    # PUT /config/limits (spend caps)
    @config.put("/limits")
    async def put_limits(payload: LimitsRequest) -> Any:
        """Persist per-task and daily spend caps.

        Body: ``{"per_task_cap_usd": 1.0, "daily_cap_usd": 5.0}``
        """
        return hide_secrets(control_plane.update_limits(payload.model_dump(mode="python")))


def _add_permission_list_routes(config: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the routes that add and remove allowed folders and commands."""

    # POST /config/permissions/folders (add allowed folder)
    @config.post("/permissions/folders", response_model=AllowedFolderResponse)
    async def post_allowed_folder(payload: AllowedFolderRequest) -> Any:
        """Append a folder path to the allowed_paths list and persist to device-permissions.og."""
        return await anyio.to_thread.run_sync(
            lambda: control_plane.add_allowed_folder(payload.path)
        )

    # POST /config/permissions/commands (add allowed command)
    @config.post("/permissions/commands", response_model=AllowedCommandResponse)
    async def post_allowed_command(payload: AllowedCommandRequest) -> Any:
        """Append a command to the allowed_commands list and persist to device-permissions.og."""
        return await anyio.to_thread.run_sync(
            lambda: control_plane.add_allowed_command(payload.command)
        )

    # DELETE /config/permissions/folders (remove allowed folder)
    @config.delete("/permissions/folders", response_model=AllowedFolderResponse)
    async def delete_allowed_folder(payload: AllowedFolderRequest) -> Any:
        """Remove a folder path from the allowed_paths list and persist to device-permissions.og."""
        return await anyio.to_thread.run_sync(
            lambda: control_plane.remove_allowed_folder(payload.path)
        )

    # DELETE /config/permissions/commands (remove allowed command)
    @config.delete("/permissions/commands", response_model=AllowedCommandResponse)
    async def delete_allowed_command(payload: AllowedCommandRequest) -> Any:
        """Remove a command from the allowed_commands list and persist to device-permissions.og."""
        return await anyio.to_thread.run_sync(
            lambda: control_plane.remove_allowed_command(payload.command)
        )


def _add_named_provider_routes(config: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the routes that list, add, update, and remove named providers."""

    @config.get("/providers")
    async def get_providers() -> Any:
        """Return all configured providers (secrets masked)."""
        return await anyio.to_thread.run_sync(lambda: control_plane.list_providers())

    @config.post("/providers")
    async def post_provider(payload: ProviderUpsertRequest) -> Any:
        """Add a new named provider. Answers 409 if the name is taken."""
        name = (payload.name or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="name is required")
        import re as _re

        if not _re.match(r"^[A-Za-z0-9_-]+$", name):
            raise HTTPException(status_code=422, detail="invalid provider name")
        saved = await anyio.to_thread.run_sync(control_plane.list_providers)
        if name in {entry["name"] for entry in saved["providers"]}:
            message = f"There is already a provider named {name}. Choose another name, or edit it."
            return error_response(409, "provider_exists", message)
        spec = payload.model_dump(mode="python", exclude={"name"}, exclude_none=True)
        return await anyio.to_thread.run_sync(
            lambda: control_plane.add_or_update_provider(name, spec)
        )

    @config.put("/providers/{name}")
    async def put_provider_named(name: str, payload: ProviderUpsertRequest) -> Any:
        """Update (or create) a named provider."""
        import re as _re

        if not _re.match(r"^[A-Za-z0-9_-]+$", name):
            raise HTTPException(status_code=422, detail="invalid provider name")
        spec = payload.model_dump(mode="python", exclude={"name"}, exclude_none=True)
        return await anyio.to_thread.run_sync(
            lambda: control_plane.add_or_update_provider(name, spec)
        )

    @config.delete("/providers/{name}")
    async def delete_provider(name: str) -> Any:
        """Remove a named provider."""
        import re as _re

        if not _re.match(r"^[A-Za-z0-9_-]+$", name):
            raise HTTPException(status_code=422, detail="invalid provider name")
        return await anyio.to_thread.run_sync(lambda: control_plane.remove_provider(name))


def _add_provider_check_routes(config: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the routes that test a named provider's connection and probe a new one."""

    @config.post("/providers/{name}/test-connection")
    async def post_provider_test(name: str) -> Any:
        """Best-effort connectivity test for a provider."""
        import re as _re

        if not _re.match(r"^[A-Za-z0-9_-]+$", name):
            raise HTTPException(status_code=422, detail="invalid provider name")
        return await anyio.to_thread.run_sync(lambda: control_plane.test_provider_connection(name))

    @config.post("/providers/probe")
    async def post_provider_probe(payload: ProviderUpsertRequest) -> Any:
        """Probe an unsaved provider spec: connectivity + available models.

        Returns ``{ok, detail, models}`` so the add/edit dialog can verify a key
        and populate a model picker before the provider is saved.
        """
        spec = payload.model_dump(mode="python", exclude_none=True)
        return await anyio.to_thread.run_sync(lambda: control_plane.probe_provider(spec))


def _add_routing_routes(config: APIRouter, control_plane: GatewayControlPlane) -> None:
    """Add the routes for model routing, its audit log, and the list of all models."""

    @config.get("/routing")
    async def get_routing() -> Any:
        """Return the capability routing matrix (synthesized when absent)."""
        return await anyio.to_thread.run_sync(lambda: control_plane.get_routing())

    @config.put("/routing")
    async def put_routing(payload: RoutingUpdateRequest) -> Any:
        """Persist the capability routing matrix (hot reload, no restart)."""
        return await anyio.to_thread.run_sync(
            lambda: control_plane.set_routing(payload.default_model, payload.capabilities)
        )

    @config.post("/routing/validate")
    async def post_routing_validate(payload: RoutingUpdateRequest) -> Any:
        """Validate a routing config without persisting it.

        Returns ``{"ok": true, "issues": [], "warnings": []}`` on success or
        ``{"ok": false, "issues": [...], "warnings": [...]}`` on failure.
        Always returns HTTP 200; the ``ok`` field signals validity.
        """
        return await anyio.to_thread.run_sync(
            lambda: control_plane.validate_routing(payload.default_model, payload.capabilities)
        )

    @config.post("/routing/rollback")
    async def post_routing_rollback() -> Any:
        """Restore the last-known-good routing config."""
        return await anyio.to_thread.run_sync(lambda: control_plane.rollback_routing())

    @config.get("/routing/audit")
    async def get_routing_audit(limit: int = 50) -> Any:
        """Return recent routing-change audit records (newest first)."""
        return await anyio.to_thread.run_sync(lambda: control_plane.get_routing_audit(limit=limit))

    @config.get("/models/all")
    async def get_models_all() -> Any:
        """Return model ids per configured provider."""
        return await anyio.to_thread.run_sync(lambda: control_plane.list_all_models())
