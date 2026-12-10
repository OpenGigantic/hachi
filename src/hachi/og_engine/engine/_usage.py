"""Record how often each skill is loaded and report on it."""

import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from hachi.core.storage import atomic_write_json
from hachi.og_engine.engine._base import _EngineBase

logger = logging.getLogger(__name__)


class _UsageMixin(_EngineBase):
    """Persist skill usage, debounced, and report stale and popular skills."""

    def _save_usage(self) -> None:
        """Persist the usage database to disk and reset the debounce timer."""
        with self._usage_lock:
            snapshot = dict(self._usage)
            self._usage_last_flush = time.monotonic()
        try:
            atomic_write_json(self._usage_path, snapshot)
        except (OSError, ValueError):
            logger.warning("Failed to persist skill usage DB", exc_info=True)

    def record_use(self, name: str) -> None:
        """Record a skill load event. Called by the execution loop on load_skill.

        Updates use_count, last_used, and first_used timestamps.  Writes are
        debounced: the JSON file is flushed at most once per
        ``_usage_flush_interval`` seconds.  The first call after boot (or after
        the interval expires) always writes immediately so one-shot invocations
        and tests observe the file on disk.  Call ``flush_usage()`` to force an
        immediate sync regardless of the timer (e.g. at process shutdown).

        Args:
            name: The exact skill node name that was loaded.
        """
        now = datetime.now(UTC).isoformat()
        with self._usage_lock:
            entry = self._usage.setdefault(
                name,
                {
                    "use_count": 0,
                    "first_used": now,
                    "last_used": now,
                },
            )
            entry["use_count"] += 1
            entry["last_used"] = now
            elapsed = time.monotonic() - self._usage_last_flush
            should_flush = elapsed >= self._usage_flush_interval
        if should_flush:
            self._save_usage()

    def flush_usage(self) -> None:
        """Force an immediate flush of pending usage writes to disk.

        Call at process shutdown (or in tests) to ensure no writes are lost.
        """
        self._save_usage()

    def get_stale_skills(self, stale_days: int = 30) -> list[dict[str, Any]]:
        """Return skills that haven't been used within the given threshold.

        A skill is "stale" if it has usage records but last_used is older
        than stale_days ago. Skills with no usage records are considered
        "never used" and returned separately.

        Args:
            stale_days: Number of days of inactivity before a skill is stale.

        Returns:
            List of dicts with name, last_used, use_count, and days_inactive.
        """
        cutoff = datetime.now(UTC) - timedelta(days=stale_days)
        stale = []

        for qid, node in self._nodes.items():
            if not self._is_visible(node):
                continue
            # Usage tracking keyed by bare name for backward compat with persisted JSON
            entry = self._usage.get(node.name) or self._usage.get(qid)
            if not entry:
                stale.append(
                    {
                        "name": node.name,
                        "last_used": None,
                        "use_count": 0,
                        "days_inactive": None,
                        "status": "never_used",
                    }
                )
                continue

            try:
                last = datetime.fromisoformat(entry["last_used"])
                if last < cutoff:
                    days = (datetime.now(UTC) - last).days
                    stale.append(
                        {
                            "name": node.name,
                            "last_used": entry["last_used"],
                            "use_count": entry["use_count"],
                            "days_inactive": days,
                            "status": "stale",
                        }
                    )
            except (ValueError, KeyError):
                continue

        return stale

    def get_usage_report(self) -> dict[str, Any]:
        """Generate a full usage analytics report for all loaded skills.

        Returns:
            A dict with total_skills, tracked_skills, top_skills (sorted by use_count),
            stale_skills, and never_used counts.
        """
        tracked = []
        for name, entry in self._usage.items():
            qid = self._resolve_name(name)
            node = self._nodes.get(qid) if qid else None
            if node is not None and self._is_visible(node):
                tracked.append(
                    {
                        "name": node.name,  # always bare name for display
                        "use_count": entry.get("use_count", 0),
                        "first_used": entry.get("first_used"),
                        "last_used": entry.get("last_used"),
                    }
                )

        tracked.sort(key=lambda x: x["use_count"], reverse=True)

        stale = self.get_stale_skills()
        never_used = [s for s in stale if s["status"] == "never_used"]

        return {
            "total_skills": self.node_count,
            "tracked_skills": len(tracked),
            "never_used_count": len(never_used),
            "stale_count": len([s for s in stale if s["status"] == "stale"]),
            "top_skills": tracked[:10],
        }

    def get_skill_inventory(self) -> list[dict[str, Any]]:
        """Return a per-node inventory of every loaded skill with usage stats.

        Unlike ``get_usage_report`` (which only surfaces the top-10 tracked
        skills), this lists ALL nodes, joining each node's metadata with its
        usage record, so a UI can show the full loaded-skills picture. Sorted
        by use_count desc, then name. ``last_used`` is ``None`` for never-used
        skills.
        """
        inventory: list[dict[str, Any]] = []
        for qid, node in self._nodes.items():
            if not self._is_visible(node):
                continue
            entry = (self._usage.get(node.name) or self._usage.get(qid)) or {}
            inventory.append(
                {
                    "name": node.name,
                    "role": node.role,
                    "keyword_count": len(node.keywords),
                    "use_count": int(entry.get("use_count", 0) or 0),
                    "last_used": entry.get("last_used"),
                }
            )
        inventory.sort(key=lambda item: (-item["use_count"], item["name"]))
        # BB-34: deduplicate by name; keep the first (highest use_count) entry.
        # Two .og files can define nodes with the same name but different qids;
        # the UI uses name as the React key so duplicates cause key collisions.
        seen: set[str] = set()
        deduped: list[dict[str, Any]] = []
        for item in inventory:
            if item["name"] not in seen:
                seen.add(item["name"])
                deduped.append(item)
        return deduped
