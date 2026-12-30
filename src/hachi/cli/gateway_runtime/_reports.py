"""The gateway's reports about its open sessions: MCP servers, jobs, decisions, and sub-agents.

Each report covers every open session, or every one that the caller may see.
"""

from __future__ import annotations

from dataclasses import asdict
from operator import attrgetter
from typing import TYPE_CHECKING, Any

from hachi.cli.gateway_runtime._base import _RuntimeBase
from hachi.core.events import MCPInventorySnapshot, MCPServerSnapshot

if TYPE_CHECKING:
    from hachi.gateway.orchestrator import AgentSession
    from hachi.gateway.session_view import SessionFilter


class _ReportsMixin(_RuntimeBase):
    """What the open sessions did and use, put together from all of them."""

    def _visible_agents(self, may_see: SessionFilter) -> list[AgentSession]:
        with self._agents_lock:
            sessions = list(self._agents.items())
        return [agent for session_id, agent in sessions if may_see(session_id)]

    def mcp_inventory(self) -> dict[str, Any]:
        """Return each MCP server once. The settings that name them belong to no session."""
        servers: dict[str, MCPServerSnapshot] = {}
        for agent in self._visible_agents(lambda _session_id: True):
            for server in agent.snapshot_mcp_inventory().servers:
                if server.name not in servers or server.status == "ready":
                    servers[server.name] = server
        tool_count = sum(server.tool_count for server in servers.values())
        return asdict(MCPInventorySnapshot(len(servers), tool_count, tuple(servers.values())))

    def active_jobs(self, may_see: SessionFilter) -> list[dict[str, Any]]:
        """Return each running job once."""
        jobs = {
            job.job_id: job
            for agent in self._visible_agents(may_see)
            for job in agent.snapshot_active_jobs()
        }
        return [asdict(job) for job in jobs.values()]

    def failed_jobs(self, limit: int, may_see: SessionFilter) -> list[dict[str, Any]]:
        """Return the last failures, oldest first."""
        failures = [
            failure
            for agent in self._visible_agents(may_see)
            for failure in agent.snapshot_failed_jobs(limit=limit)
        ]
        return [asdict(item) for item in sorted(failures, key=attrgetter("timestamp"))[-limit:]]

    def permission_audit(self, limit: int, may_see: SessionFilter) -> list[dict[str, Any]]:
        """Return the last permission requests and decisions, oldest first."""
        audit = [
            entry
            for agent in self._visible_agents(may_see)
            for entry in agent.snapshot_permission_audit(limit=limit)
        ]
        return [asdict(item) for item in sorted(audit, key=attrgetter("timestamp"))[-limit:]]

    def subagent_reports(
        self, query: str, top_k: int, may_see: SessionFilter
    ) -> list[dict[str, Any]]:
        """Return the last sub-agent reports. All sessions share one log, so each counts once."""
        reports = dict.fromkeys(
            report
            for agent in self._visible_agents(may_see)
            for report in agent.query_subagent_reports(query=query, top_k=top_k)
        )
        return [asdict(report) for report in list(reports)[-top_k:]]
