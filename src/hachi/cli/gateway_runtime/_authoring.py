"""Writing and reverting skills from the web UI's authoring view."""

from __future__ import annotations

import stat
import tomllib
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hachi.cli.gateway_runtime._base import _RuntimeBase
from hachi.cli.gateway_runtime._reload import reload_for_access
from hachi.core.config import (
    SettingsFileError,
    check_settings_text,
    get_hachi_paths,
    load_usable_config,
    lock_settings,
)
from hachi.core.security import (
    GrantError,
    create_default_secret_store,
    lock_permissions,
    write_permissions,
)
from hachi.core.storage import atomic_write_text
from hachi.gateway.control_plane import (
    GatewayProtocolError,
    GatewayUnavailableError,
    SourceChangedError,
)

if TYPE_CHECKING:
    from hachi.core.llm import LLMResponse


def _read_whole_file(response: LLMResponse) -> str:
    """Return the new text of a file, which takes the place of the old one.

    Raises:
        GatewayUnavailableError: The model wrote nothing, or stopped before the end.
    """
    from hachi.core.llm import is_whole

    if not is_whole(response):
        raise GatewayUnavailableError(
            f"The model didn't write the whole file (reason: {response.stop_reason}). "
            "Ask for a smaller change, raise agent.max_tokens, or choose another model."
        )
    written = response.content.strip()
    if not written:
        raise GatewayUnavailableError("LLM returned an empty response; cannot produce a diff.")
    return written


def _replace_source(file_path: Path, text: str, expected: str | None) -> str:
    """Replace a target's text, and return the text that it had.

    The permissions and the settings change under their locks, so that this can't undo a
    change that another program is making (BB-664).

    Args:
        file_path: The target.
        text: The new text.
        expected: The text that *text* was made from, or None to overwrite any text.

    Raises:
        SourceChangedError: If the file has another text than the expected one (BB-763).
        GatewayProtocolError: If the file can't be changed.
    """
    paths = get_hachi_paths()
    try:
        if file_path == paths.permissions_file:
            with lock_permissions(file_path):
                prior = _read_expected(file_path, expected, text)
                write_permissions(file_path, text)
            return prior
        if file_path == paths.global_config_toml:
            _require_usable_settings(text)
        with lock_settings(paths) if file_path == paths.global_config_toml else nullcontext():
            prior = _read_expected(file_path, expected, text)
            atomic_write_text(file_path, text, mode=stat.S_IMODE(file_path.stat().st_mode))
        return prior
    except (GrantError, SettingsFileError) as exc:
        raise GatewayProtocolError(exc.detail) from exc


def _require_usable_settings(text: str) -> None:
    """Refuse a settings file that would keep every chat from starting."""
    try:
        check_settings_text(text)
    except SettingsFileError as exc:
        raise GatewayProtocolError(
            f"Hachi can't use these settings, so nothing was saved. {exc.detail}"
        ) from exc


def _read_expected(file_path: Path, expected: str | None, text: str) -> str:
    """Return a target's text, if it is the expected one or already has the new one."""
    source = file_path.read_text(encoding="utf-8")
    if expected is not None and source not in (_as_read(expected), _as_read(text)):
        raise SourceChangedError
    return source


def _as_read(text: str) -> str:
    """Return a text as a file gives it back, where each line ends in the same way."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _changes_access(file_path: Path, prior: str, text: str) -> bool:
    """Return whether the new text of a target changes what Hachi may do."""
    paths = get_hachi_paths()
    if file_path == paths.global_config_toml:
        return _read_access(prior) != _read_access(text)
    return file_path == paths.permissions_file and prior != _as_read(text)


def _read_access(settings: str) -> object:
    """Return the permissions in the text of ``settings.toml``, or the text if it has a mistake."""
    try:
        return tomllib.loads(settings).get("permissions")
    except tomllib.TOMLDecodeError:
        return settings


class _AuthoringMixin(_RuntimeBase):
    """Writing and reverting skills from the web UI's authoring view."""

    def get_authoring_targets(self) -> list[dict[str, Any]]:
        """List editable .og and config targets from the workspace (route: GET /authoring/targets).

        Reads config-dir files independently of a live agent session.
        """
        paths = get_hachi_paths()
        targets: list[dict[str, Any]] = []

        # Collect .og skill files from the skills directory.
        skills_dir = paths.skills_dir
        if skills_dir.exists():
            for og_file in sorted(skills_dir.glob("*.og")):
                kind = "brain" if og_file.name.startswith("brain-") else "skill"
                rel = og_file.relative_to(skills_dir).as_posix()
                targets.append({"name": og_file.name, "path": rel, "kind": kind, "dirty": False})

        # Include the permissions file (device-permissions.og).
        perm_file = paths.permissions_file
        if perm_file.exists():
            targets.append(
                {
                    "name": perm_file.name,
                    "path": perm_file.name,
                    "kind": "config",
                    "dirty": False,
                }
            )

        # Include the global config toml.
        config_toml = paths.global_config_toml
        if config_toml.exists():
            targets.append(
                {
                    "name": config_toml.name,
                    "path": config_toml.name,
                    "kind": "config",
                    "dirty": False,
                }
            )

        return targets

    def _resolve_authoring_target_path(self, name: str) -> Path:
        r"""Resolve a target name to a filesystem path, enforcing security constraints.

        SECURITY: reject any name containing ``/``, ``\``, or ``..`` to prevent
        path-traversal attacks. Only names present in the allowed target list are
        accepted.

        Args:
            name: The target name (e.g. ``"brain-core.og"``).

        Returns:
            Absolute :class:`~pathlib.Path` to the file.

        Raises:
            GatewayProtocolError: When the name is unsafe or not in the allowed set.
        """
        if "/" in name or "\\" in name or ".." in name:
            raise GatewayProtocolError(f"Invalid target name '{name}'")

        allowed_targets = self.get_authoring_targets()
        allowed_names = {t["name"] for t in allowed_targets}
        if name not in allowed_names:
            raise GatewayProtocolError(f"Target '{name}' not found in allowed set")

        # Re-derive the actual path from the known safe locations.
        paths = get_hachi_paths()
        skill_path = paths.skills_dir / name
        if skill_path.exists():
            return skill_path
        perm_path = paths.permissions_file
        if perm_path.name == name:
            return perm_path
        config_path = paths.global_config_toml
        if config_path.name == name:
            return config_path
        raise GatewayProtocolError(f"Target '{name}' could not be resolved")

    def get_authoring_target(self, name: str) -> dict[str, Any]:
        """Return the source text for a single authoring target (GET /authoring/targets/{name})."""
        file_path = self._resolve_authoring_target_path(name)
        source = file_path.read_text(encoding="utf-8")
        return {"name": name, "source": source}

    def authoring_generate(self, name: str, prompt: str) -> dict[str, Any]:
        """Generate a proposed patch for the named target via the configured LLM.

        Calls the LLM with the current file content + user prompt and returns a
        real unified diff (``[["" | "add" | "del", line], ...]``).  The proposed
        content is stored in ``_pending_proposals`` so that a subsequent
        ``authoring_apply`` can write it without the client re-sending it.

        The LLM call is synchronous and should be run off the event loop by the
        FastAPI route via ``anyio.to_thread.run_sync``.

        Args:
            name: Validated target name (path-traversal already rejected by
                  ``_resolve_authoring_target_path``).
            prompt: Natural-language description of the desired change.

        Returns:
            ``{"diff": [["" | "add" | "del", line], ...]}``

        Raises:
            GatewayProtocolError: If the target cannot be resolved.
            GatewayUnavailableError: If no API key / LLM is available, or the call could
                cross the daily spending cap.
        """
        import difflib

        from hachi.core.agent import SpendCapReachedError, cap_job_client
        from hachi.core.llm import Message, create_llm_client

        file_path = self._resolve_authoring_target_path(name)
        original = file_path.read_text(encoding="utf-8")

        # Build provider config from current effective config.
        config = load_usable_config()
        provider_config = config.provider.model_dump()

        try:
            store = create_default_secret_store()
            client = cap_job_client(
                create_llm_client(provider_config, secret_store=store),
                None,
                "a skill change",
                ledger_feature="authoring",
            )
        except ValueError as exc:
            raise GatewayUnavailableError(
                f"Cannot generate patch: LLM client unavailable ({exc}). "
                "Check your API key configuration."
            ) from exc

        # prose: off
        system = (
            "You are a precise code editor for Hachi .og skill files. "
            "The user will give you the current file content and a description of the change "
            "they want. Respond with ONLY the complete revised file content — no markdown fences, "
            "no explanations, no diff markers. Output the full file verbatim with only the "
            "requested modifications applied."
        )
        user_msg = (
            f"File: {name}\n\n"
            f"Current content:\n{original}\n\n"
            f"Requested change: {prompt}\n\n"
            "Output the complete revised file content only."
        )
        # prose: on

        try:
            response = client.generate(
                messages=[Message(role="user", content=user_msg)],
                system_prompt=system,
            )
        except SpendCapReachedError as exc:
            raise GatewayUnavailableError(f"Cannot generate patch: {exc}") from exc
        except Exception as exc:
            raise GatewayUnavailableError(
                f"LLM generate call failed: {exc}. Check your API key and model configuration."
            ) from exc
        finally:
            client.close()

        proposed = _read_whole_file(response)

        # Store pending proposal so apply() can write it.
        with self._authoring_lock:
            self._pending_proposals[name] = proposed
            self._patched_sources[name] = original

        # Build unified diff as list of ["" | "add" | "del", line] pairs.
        # splitlines() also splits at characters that aren't line feeds, and drops them.
        orig_lines = original.removesuffix("\n").split("\n")
        prop_lines = proposed.removesuffix("\n").split("\n")
        diff_lines: list[tuple[str, str]] = []
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
            None, orig_lines, prop_lines, autojunk=False
        ).get_opcodes():
            if tag == "equal":
                for line in orig_lines[i1:i2]:
                    diff_lines.append(("", line))
            elif tag in ("replace", "delete"):
                for line in orig_lines[i1:i2]:
                    diff_lines.append(("del", line))
                if tag == "replace":
                    for line in prop_lines[j1:j2]:
                        diff_lines.append(("add", line))
            elif tag == "insert":
                for line in prop_lines[j1:j2]:
                    diff_lines.append(("add", line))

        return {"diff": diff_lines}

    def authoring_apply(self, name: str) -> dict[str, Any]:
        """Apply the pending proposed content for the named target to disk.

        Performs an atomic write (temp file → replace) inside the skills root and
        saves the prior content as a revert snapshot.  Triggers a skill-engine
        re-index when the target is a ``.og`` file.

        Args:
            name: Validated target name.

        Returns:
            ``{"ok": True, "reindexed_ms": <elapsed_ms>}``

        Raises:
            SourceChangedError: If the file changed since the proposal was generated.
            GatewayProtocolError: If there is no pending proposal for this target.
        """
        import time

        with self._authoring_lock:
            proposed = self._pending_proposals.get(name)
            original = self._patched_sources.get(name)

        if proposed is None:
            raise GatewayProtocolError(f"No pending proposal for '{name}'. Call /generate first.")

        file_path = self._resolve_authoring_target_path(name)
        try:
            prior = _replace_source(file_path, proposed, original)
        except SourceChangedError as exc:
            raise SourceChangedError(
                "This file changed since the change was generated. Generate it again."
            ) from exc

        # Store revert snapshot AFTER successful write. The second try after a chat couldn't
        # restart changes nothing, so it must not replace the snapshot (BB-764).
        with self._authoring_lock:
            is_second_try = (
                self._applied_sources.get(name) == proposed and _as_read(proposed) == prior
            )
            if not is_second_try or name not in self._revert_snapshots:
                self._revert_snapshots[name] = prior
            self._applied_sources[name] = proposed
        self._reach_open_chats(file_path, prior, proposed)
        with self._authoring_lock:
            self._pending_proposals.pop(name, None)

        # Trigger skill-engine re-index for .og files.
        reindexed_ms = 0
        if name.endswith(".og"):
            t0 = time.monotonic()
            try:
                with self._agents_lock:
                    agent = next(iter(self._agents.values()), None)
                if agent is not None:
                    reindex = getattr(agent, "reindex_skills", None)
                    if callable(reindex):
                        reindex()
            except Exception:
                pass
            reindexed_ms = int((time.monotonic() - t0) * 1000)

        return {"ok": True, "reindexed_ms": reindexed_ms}

    def authoring_save_source(
        self, name: str, content: str, original: str | None = None
    ) -> dict[str, Any]:
        """Persist manually edited .og content for the named target (CONTRACT-AUTHORING-SAVE).

        Validates ``name`` (path-traversal guard), optionally parses the content as
        a valid ObjectGraph (.og files only), and writes it atomically.

        Args:
            name:    Validated target name (e.g. ``"brain-core.og"``).
            content: Full file content to persist.
            original: The text that the editor loaded, or None to overwrite any text.

        Returns:
            ``{"ok": True, "name": name}``

        Raises:
            SourceChangedError: When the file has another text than *original* by now.
            GatewayProtocolError: When the name is invalid/unknown, or the content
                is empty.
            GatewayUnavailableError: When the content fails OG parsing for .og files.
        """
        if not content.strip():
            raise GatewayProtocolError("content cannot be empty")

        file_path = self._resolve_authoring_target_path(name)

        # For .og files, validate that the content parses before overwriting.
        if name.endswith(".og"):
            import tempfile as _tempfile

            from hachi.gateway.control_plane import GatewayUnavailableError as _Unavail
            from hachi.og_engine.parser import parse_og_file as _parse_og

            _tmp_path: str | None = None
            try:
                with _tempfile.NamedTemporaryFile(
                    mode="w", suffix=".og", delete=False, encoding="utf-8"
                ) as _tmp:
                    _tmp_path = _tmp.name
                    _tmp.write(content)
                _parse_og(_tmp_path)
            except _Unavail:
                raise  # re-raise without wrapping
            except Exception as exc:
                raise _Unavail(
                    f"Content does not parse as a valid ObjectGraph (.og) file: {exc}. "
                    "Fix the syntax and try again."
                ) from exc
            finally:
                if _tmp_path is not None:
                    try:
                        Path(_tmp_path).unlink(missing_ok=True)
                    except Exception:
                        pass

        prior = _replace_source(file_path, content, original)

        # Trigger skill-engine re-index for .og files.
        if name.endswith(".og"):
            try:
                with self._agents_lock:
                    agent = next(iter(self._agents.values()), None)
                if agent is not None:
                    reindex = getattr(agent, "reindex_skills", None)
                    if callable(reindex):
                        reindex()
            except Exception:
                pass

        self._reach_open_chats(file_path, prior, content)
        return {"ok": True, "name": name}

    def authoring_revert(self, name: str) -> dict[str, Any]:
        """Restore the revert snapshot for the named target (undoes the last apply).

        Also discards any pending un-applied proposal for this target.

        Args:
            name: Validated target name.

        Returns:
            ``{"ok": True}``

        Raises:
            SourceChangedError: If the file changed since the patch was applied.
            GatewayProtocolError: If there is nothing to revert.
        """
        with self._authoring_lock:
            snapshot = self._revert_snapshots.get(name)
            applied = self._applied_sources.get(name)
            # Also discard any un-applied pending proposal.
            self._pending_proposals.pop(name, None)

        if snapshot is None:
            raise GatewayProtocolError(
                f"Nothing to revert for '{name}'. No prior apply snapshot exists."
            )

        file_path = self._resolve_authoring_target_path(name)
        try:
            prior = _replace_source(file_path, snapshot, applied)
        except SourceChangedError as exc:
            raise SourceChangedError(
                "This file changed since the change was applied, so Hachi can't undo only that. "
                "Edit the file instead."
            ) from exc

        self._reach_open_chats(file_path, prior, snapshot)
        with self._authoring_lock:
            self._revert_snapshots.pop(name, None)
        return {"ok": True}

    def _reach_open_chats(self, file_path: Path, prior: str, text: str) -> None:
        """Let a change of the permissions count in the open chats too (BB-764, BB-770).

        If the text changes nothing, only a chat that couldn't restart after an earlier change
        needs the reload.

        Raises:
            GatewayUnavailableError: If a chat can still do what was allowed before.
        """
        paths = get_hachi_paths()
        if file_path not in (paths.permissions_file, paths.global_config_toml):
            return
        if self.outdated_agents or _changes_access(file_path, prior, text):
            reload_for_access(self)
