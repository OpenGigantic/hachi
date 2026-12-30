"""Write, import, and export ``.og`` skills, and hot-load what is written."""

import contextlib
import logging
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hachi.core import skills as og_history
from hachi.og_engine.engine._base import _EngineBase
from hachi.og_engine.engine._lint import lint_og_file
from hachi.og_engine.engine._tokens import DENSE_TOKEN_BUDGET, estimate_tokens
from hachi.og_engine.parser import (
    OGChangelogEntry,
    OGFile,
    OGFileMeta,
    OGNode,
    parse_og_file,
)
from hachi.og_engine.serializer import index_entry_for_node, serialize_og_file
from hachi.og_engine.skill_md import skill_md_to_og

logger = logging.getLogger(__name__)


def _promote_if_lint_clean(path: Path, serialized: str, slug: str) -> list[str]:
    """Write a skill file atomically, unless it fails lint.

    The text goes to a sibling temp file, which is linted BEFORE it replaces
    ``path``, so "lint bounds what the agent may write" holds for save_skill:
    linting only after the write would let a lint-invalid skill (e.g. no ::dense
    block) land on disk and get hot-loaded. A crash mid-write can't leave a
    truncated or corrupt .og file either.

    Returns:
        The lint errors that rejected the skill, or an empty list once it is written.
    """
    tmp_fd, tmp_path_str = tempfile.mkstemp(prefix=f"_{slug}_", suffix=".og.tmp", dir=path.parent)
    tmp_path = Path(tmp_path_str)
    tmp_fd_closed = False
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
            fh.write(serialized)
            tmp_fd_closed = True  # os.fdopen context manager closed the fd

        pre_report = lint_og_file(tmp_path_str)
        pre_errors = [i for i in pre_report["issues"] if i["level"] == "error"]
        if pre_errors:
            tmp_path.unlink(missing_ok=True)
            return [f"{i['code']}: {i['message']}" for i in pre_errors]

        tmp_path.replace(path)
    except Exception:
        # Ensure the raw fd is closed before we try to unlink on Windows.
        if not tmp_fd_closed:
            with contextlib.suppress(OSError):
                os.close(tmp_fd)
        # Best-effort cleanup: remove the temp file if replace failed.
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    return []


class _AuthoringMixin(_EngineBase):
    """Create, refine, import, and export skills."""

    @staticmethod
    def _slugify(name: str) -> str:
        r"""Turn an arbitrary skill name into a safe snake_case identifier.

        Also doubles as path-traversal defense: every non-alphanumeric character
        (including ``/``, ``\`` and ``.``) is collapsed to ``_``, so the result
        can never escape the target directory when used as a filename.
        """
        slug = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")
        return slug or "skill"

    @staticmethod
    def validate_dense(dense: str) -> tuple[bool, int]:
        """Check a dense block against the token budget.

        Returns ``(ok, token_count)``. A dense block is the compressed Pass-2
        summary; oversized ones are rejected so authored skills stay efficient.
        """
        count = estimate_tokens(dense)
        return count <= DENSE_TOKEN_BUDGET, count

    def upsert_skill(  # noqa: PLR0913 - one keyword per skill field, which save_skill passes by name
        self,
        *,
        name: str,
        keywords: list[str],
        dense: str,
        full: str = "",
        steps: list[str] | None = None,
        code: str = "",
        code_language: str = "text",
        warning: str = "",
        assertions: list[str] | None = None,
        requires: list[str] | None = None,
        role: str = "skill",
        scope: str = "all",
        domain: str = "",
        reason: str = "",
        skills_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Create or refine an .og skill and hot-load it into the live index.

        Writes a single-node ObjectGraph file to ``<skills_dir>/learned/<slug>.og``,
        then immediately parses and indexes it so the skill is usable in the same
        session. If the file already exists, this is treated as a refinement: the
        changelog gains an ``updated`` entry and the version's patch number is
        bumped. The ``dense`` block is validated against the token budget first;
        an oversized block is rejected without writing anything.

        Args:
            name: Human/skill name; slugified into the node id and filename.
            keywords: Routing keywords for Pass-1 search.
            dense: Compressed Pass-2 summary (must fit the token budget).
            full: Full Pass-3 prose.
            steps: Ordered execution steps.
            code: A single code block body (optional).
            code_language: Language tag for the code block.
            warning: Critical callout.
            assertions: Validation conditions to run before proceeding.
            requires: Names of skills this one depends on.
            role: Node role (default "skill").
            scope: Access scope (default "all").
            domain: Pipe-separated domain tags for the file meta.
            reason: Short description recorded in the changelog.
            skills_dir: Override the target dir (defaults to the loaded skills dir).

        Returns:
            A status dict: ``status`` is ``created``/``updated``/``rejected``/``error``.
        """
        ok, dense_tokens = self.validate_dense(dense)
        if not ok:
            return {
                "status": "rejected",
                "reason": (
                    f"dense block is ~{dense_tokens} tokens; budget is {DENSE_TOKEN_BUDGET}. "
                    "Compress it to a few pipe-separated keywords (no full sentences)."
                ),
                "dense_tokens": dense_tokens,
            }

        target_dir = skills_dir or self._skills_dir
        if target_dir is None:
            return {"status": "error", "reason": "no skills directory configured"}

        learned_dir = target_dir / "learned"
        learned_dir.mkdir(parents=True, exist_ok=True)
        slug = self._slugify(name)
        path = learned_dir / f"{slug}.og"
        is_update = path.exists()

        node = OGNode(
            name=slug,
            source_file=str(path),
            role=role,
            scope=scope,
            keywords=[kw.strip() for kw in keywords if kw.strip()],
            requires=[r.strip() for r in (requires or []) if r.strip()],
            dense=dense,
            full=full,
            steps=list(steps or []),
            code_blocks={code_language: code} if code else {},
            warning=warning,
            assertions=list(assertions or []),
        )

        today = datetime.now(UTC).date().isoformat()
        changelog, version, created = self._revision(
            path, is_update=is_update, slug=slug, reason=reason, today=today
        )

        meta = OGFileMeta(
            title=name,
            version=version,
            author="hachi-agent",
            created=created,
            updated=today,
            domain=domain,
            scope=scope,
        )
        og = OGFile(
            source_file=str(path),
            meta=meta,
            index=[index_entry_for_node(node)],
            changelog=changelog,
            nodes=[node],
        )

        serialized = serialize_og_file(og)
        lint_errors = _promote_if_lint_clean(path, serialized, slug)
        if lint_errors:
            return {
                "status": "rejected",
                "reason": "skill failed lint validation",
                "lint_errors": lint_errors,
            }

        self.load_file(path, replace_existing=True)  # hot-load so the skill is usable immediately

        # Record this revision in the append-only version history sidecar.
        # history_dir sits at <skills_dir>/.og-history/, outside agent-writable paths.
        try:
            og_history.record_version(
                slug,
                serialized,
                author="agent",
                summary=reason or ("updated" if is_update else "created"),
                skills_dir=target_dir,
            )
        except Exception as exc:  # noqa: BLE001 - history is best-effort; the skill is saved
            logger.warning("og_history: failed to record version for %r: %s", slug, exc)

        # Lint the just-written skill and surface advisory feedback so the agent
        # can self-correct on its next refinement (the quality side of the
        # self-improvement loop). Dense budget + index are already guaranteed
        # above, so what remains is searchability/content/dependency hygiene.
        report = lint_og_file(path)
        advisories = [
            f"{issue['code']}: {issue['message']}"
            for issue in report["issues"]
            if issue["level"] in ("warning", "info")
        ]

        result: dict[str, Any] = {
            "status": "updated" if is_update else "created",
            "name": slug,
            "path": str(path),
            "version": version,
            "dense_tokens": dense_tokens,
        }
        if advisories:
            result["lint_advisories"] = advisories
        return result

    def _revision(
        self, path: Path, *, is_update: bool, slug: str, reason: str, today: str
    ) -> tuple[list[OGChangelogEntry], str, str]:
        """Return the changelog, version, and created date for a skill being written.

        A refinement appends an ``updated`` entry to the existing changelog and bumps
        the patch version; a new skill starts at 1.0.0 with an ``added`` entry.
        """
        if is_update:
            existing = parse_og_file(str(path))
            changelog = list(existing.changelog)
            changelog.append(
                OGChangelogEntry(
                    date=today,
                    action="updated",
                    target=f"node[{slug}]",
                    description=reason or "refined by agent",
                )
            )
            return (
                changelog,
                self._bump_patch(existing.meta.version or "1.0.0"),
                existing.meta.created or today,
            )
        changelog = [
            OGChangelogEntry(
                date=today,
                action="added",
                target=f"node[{slug}]",
                description=reason or "authored by agent",
            )
        ]
        return changelog, "1.0.0", today

    @staticmethod
    def _bump_patch(version: str) -> str:
        """Increment the patch component of a semver string (best-effort)."""
        parts = version.split(".")
        try:
            parts[-1] = str(int(parts[-1]) + 1)
            return ".".join(parts)
        except (ValueError, IndexError):
            return version

    def import_skill_md(self, path: Path, skills_dir: Path | None = None) -> dict[str, Any]:
        """Import a SKILL.md (Agent Skills) file as an .og skill and hot-load it.

        Bridges the community SKILL.md ecosystem into Hachi's token-efficient
        format: the frontmatter + markdown body are converted to an ObjectGraph
        node, written to ``<skills_dir>/imported/<slug>.og``, and indexed so the
        skill is immediately usable via search/peek/load.

        Args:
            path: Path to the SKILL.md (or any .md skill) file.
            skills_dir: Override the target dir (defaults to the loaded skills dir).

        Returns:
            A status dict: ``status`` is ``imported`` or ``error``.
        """
        path = Path(path)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as e:
            return {"status": "error", "reason": str(e)}

        target_dir = skills_dir or self._skills_dir
        if target_dir is None:
            return {"status": "error", "reason": "no skills directory configured"}

        og = skill_md_to_og(text, fallback_name=path.stem)
        node = og.nodes[0]
        imported_dir = Path(target_dir) / "imported"
        imported_dir.mkdir(parents=True, exist_ok=True)
        out_path = imported_dir / f"{node.name}.og"
        out_path.write_text(serialize_og_file(og), encoding="utf-8")
        self.load_file(
            out_path, replace_existing=True
        )  # hot-load so the skill is usable immediately

        return {
            "status": "imported",
            "name": node.name,
            "path": str(out_path),
            "keywords": node.keywords,
        }

    def export_skill(self, name: str) -> str | None:
        """Serialize a single loaded skill node back to ``.og`` text (or None)."""
        qid = self._resolve_name(name)
        node = self._nodes.get(qid) if qid else None
        if not node:
            return None
        og = OGFile(
            meta=OGFileMeta(title=name, version="1.0.0", author="hachi-export"),
            index=[index_entry_for_node(node)],
            nodes=[node],
        )
        return serialize_og_file(og)
