"""Runtime governance enforcement for ``.ogpack`` manifests.

Enforces declared ``scopes``, symlink-resolved ``fs_paths`` containment, and
``schedule_budget`` ceilings from :class:`~hachi.core.skills._og_pack.OgPackManifest`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.core.skills._og_pack import OgPackManifest, ScheduleBudget


@dataclass(frozen=True, slots=True)
class PackPolicyDecision:
    """Outcome of a pack governance check."""

    allowed: bool
    reason: str = ""


@dataclass(frozen=True, slots=True)
class PackGovernancePolicy:
    """Fail-closed policy derived from an installed ``.ogpack`` manifest.

    Attributes:
        pack_id: Pack identifier for audit messages.
        allowed_scopes: Frozen set of declared scope strings.
        allowed_roots: Resolved filesystem roots this pack may access.
        schedule_budget: Declared per-day run count and per-run cost caps.
    """

    pack_id: str
    allowed_scopes: frozenset[str]
    allowed_roots: tuple[Path, ...]
    schedule_budget: ScheduleBudget

    @classmethod
    def from_manifest(
        cls,
        manifest: OgPackManifest,
        *,
        workspace_dir: Path | None = None,
    ) -> PackGovernancePolicy:
        """Build a :class:`PackGovernancePolicy` from *manifest*.

        Relative ``fs_paths`` entries are resolved against *workspace_dir* (or
        the current working directory when ``None``).
        """
        base = (workspace_dir or Path.cwd()).resolve()
        roots: list[Path] = []
        for raw_path in manifest.fs_paths:
            candidate = Path(raw_path).expanduser()
            resolved = (
                candidate.resolve() if candidate.is_absolute() else (base / candidate).resolve()
            )
            roots.append(resolved)
        return cls(
            pack_id=manifest.id,
            allowed_scopes=manifest.scope_ids(),
            allowed_roots=tuple(roots),
            schedule_budget=manifest.schedule_budget,
        )

    def check_scope(self, required_scope: str) -> PackPolicyDecision:
        """Return whether *required_scope* is declared by the pack manifest."""
        if required_scope in self.allowed_scopes:
            return PackPolicyDecision(allowed=True)
        return PackPolicyDecision(
            allowed=False,
            reason=f"pack '{self.pack_id}' did not declare scope '{required_scope}'",
        )

    def check_fs_path(self, target_path: Path) -> PackPolicyDecision:
        """Return whether *target_path* resolves inside one of the pack's declared ``fs_paths``."""
        if not self.allowed_roots:
            return PackPolicyDecision(
                allowed=False,
                reason=f"pack '{self.pack_id}' declared no fs_paths",
            )
        resolved = target_path.expanduser().resolve()
        for root in self.allowed_roots:
            if resolved == root or resolved.is_relative_to(root):
                return PackPolicyDecision(allowed=True)
        return PackPolicyDecision(
            allowed=False,
            reason=f"path '{target_path}' is outside declared fs_paths for pack '{self.pack_id}'",
        )

    def check_schedule_budget(
        self,
        *,
        runs_today: int,
        estimated_cost_usd: float = 0.0,
    ) -> PackPolicyDecision:
        """Return whether a scheduled run fits within the pack's declared schedule budget."""
        max_runs = self.schedule_budget.max_runs_per_day
        if max_runs > 0 and runs_today >= max_runs:
            return PackPolicyDecision(
                allowed=False,
                reason=(
                    f"pack '{self.pack_id}' reached schedule budget "
                    f"({runs_today}/{max_runs} runs today)"
                ),
            )
        max_cost = self.schedule_budget.max_cost_per_run
        if max_cost > 0.0 and estimated_cost_usd > max_cost:
            return PackPolicyDecision(
                allowed=False,
                reason=(
                    f"pack '{self.pack_id}' estimated run cost ${estimated_cost_usd:.4f} "
                    f"exceeds max_cost_per_run ${max_cost:.4f}"
                ),
            )
        return PackPolicyDecision(allowed=True)
