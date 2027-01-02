"""Stdio MCP server exposing Hachi skills, memory, and durable runs to external IDE agents."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Any, Protocol

from hachi.core.security import redact_secrets

if TYPE_CHECKING:
    from typing import TextIO

MCP_PROTOCOL_VERSION = "2025-03-26"

_JSONRPC_PARSE_ERROR = -32700
_JSONRPC_INVALID_REQUEST = -32600
_JSONRPC_METHOD_NOT_FOUND = -32601
_JSONRPC_INVALID_PARAMS = -32602
_JSONRPC_INTERNAL_ERROR = -32603


class MCPServerBackend(Protocol):
    """Domain backend providing Hachi skills, memory, and runs to ``HachiMCPServer``."""

    def list_skills(self, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
        """Return matching public ``.og`` skill summaries."""

    def read_skill(self, skill_id: str) -> str | None:
        """Return the rendered text of one public ``.og`` skill, or None if not found."""

    def search_memory(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Search Hachi's stored memory for *query*."""

    def list_runs(self, limit: int = 20, status: str | None = None) -> list[dict[str, Any]]:
        """List recent durable runs, optionally filtered by status."""

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        """Return one durable run record by id, or None if not found."""

    def invoke_skill(self, skill_id: str, prompt: str) -> str:
        """Run a prompt against a Hachi skill when invocation is explicitly enabled."""


def _tool_definitions(*, allow_invoke: bool) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {
            "name": "hachi_search_skills",
            "description": "Search Hachi ObjectGraph (.og) skills by keyword or topic.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query (empty lists all)."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                },
            },
        },
        {
            "name": "hachi_read_skill",
            "description": "Read the full instructions and steps of a Hachi .og skill by name.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "skill_id": {"type": "string", "description": "Skill node name."},
                },
                "required": ["skill_id"],
            },
        },
        {
            "name": "hachi_search_memory",
            "description": "Search Hachi persistent memory for relevant facts and notes.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                },
                "required": ["query"],
            },
        },
        {
            "name": "hachi_list_runs",
            "description": "List recent Hachi durable runs with status and wait metadata.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                    "status": {"type": "string", "description": "Optional status filter."},
                },
            },
        },
        {
            "name": "hachi_get_run",
            "description": "Inspect one Hachi durable run by its run_id.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string", "description": "Durable run identifier."},
                },
                "required": ["run_id"],
            },
        },
    ]
    if allow_invoke:
        tools.append(
            {
                "name": "hachi_invoke_skill",
                "description": "Execute a Hachi skill with a prompt in an agent session.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "skill_id": {"type": "string", "description": "Target skill node name."},
                        "prompt": {"type": "string", "description": "Instruction to execute."},
                    },
                    "required": ["skill_id", "prompt"],
                },
            }
        )
    return tools


def _safe_json_text(data: object) -> str:
    raw = json.dumps(data, indent=2, sort_keys=True, default=str)
    redacted, _count = redact_secrets(raw)
    return redacted


def _jsonrpc_result(req_id: object, result: dict[str, Any]) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result})


def _jsonrpc_error(req_id: object, code: int, message: str) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


class HachiMCPServer:
    """JSON-RPC 2.0 MCP server exposing Hachi skills, memory, and runs over stdio."""

    def __init__(
        self,
        backend: MCPServerBackend,
        *,
        allow_invoke: bool = False,
        server_version: str = "0.5.0",
    ) -> None:
        self._backend = backend
        self._allow_invoke = allow_invoke
        self._server_version = server_version

    def handle_message(self, raw_line: str) -> str | None:
        """Process one JSON-RPC line and return a JSON response, or None for notifications."""
        try:
            message = json.loads(raw_line)
        except ValueError as exc:
            return _jsonrpc_error(None, _JSONRPC_PARSE_ERROR, f"Parse error: {exc}")
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _jsonrpc_error(None, _JSONRPC_INVALID_REQUEST, "Invalid JSON-RPC 2.0 request.")

        method = message.get("method")
        if not isinstance(method, str) or not method:
            return _jsonrpc_error(
                message.get("id"), _JSONRPC_INVALID_REQUEST, "Missing JSON-RPC method."
            )
        if "id" not in message:
            return None

        raw_params = message.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
        return self._execute_request(message.get("id"), method, params)

    def _execute_request(self, req_id: object, method: str, params: dict[str, Any]) -> str:
        try:
            result = self._dispatch(method, params)
        except _MethodNotFoundError as exc:
            return _jsonrpc_error(req_id, _JSONRPC_METHOD_NOT_FOUND, str(exc))
        except _InvalidParamsError as exc:
            return _jsonrpc_error(req_id, _JSONRPC_INVALID_PARAMS, str(exc))
        except Exception as exc:  # noqa: BLE001 - JSON-RPC protocol boundary
            return _jsonrpc_error(req_id, _JSONRPC_INTERNAL_ERROR, str(exc))
        return _jsonrpc_result(req_id, result)

    def serve_stdio(
        self,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
    ) -> None:
        """Read newline-delimited JSON-RPC frames from ``stdin`` and write replies to ``stdout``."""
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        for line in in_stream:
            stripped = line.strip()
            if not stripped:
                continue
            reply = self.handle_message(stripped)
            if reply is not None:
                out_stream.write(reply + "\n")
                out_stream.flush()

    def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        handlers = {
            "initialize": self._handle_initialize,
            "ping": self._handle_ping,
            "tools/list": self._handle_tools_list,
            "tools/call": self._handle_tools_call,
            "resources/list": self._handle_resources_list,
            "resources/read": self._handle_resources_read,
            "prompts/list": self._handle_prompts_list,
            "prompts/get": self._handle_prompts_get,
        }
        handler = handlers.get(method)
        if handler is None:
            raise _MethodNotFoundError(f"Unsupported MCP method: {method}")
        return handler(params)

    def _handle_initialize(self, _params: dict[str, Any]) -> dict[str, Any]:
        return {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "serverInfo": {"name": "hachi", "version": self._server_version},
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"subscribe": False, "listChanged": False},
                "prompts": {"listChanged": False},
            },
        }

    def _handle_ping(self, _params: dict[str, Any]) -> dict[str, Any]:
        return {}

    def _handle_tools_list(self, _params: dict[str, Any]) -> dict[str, Any]:
        return {"tools": _tool_definitions(allow_invoke=self._allow_invoke)}

    def _handle_tools_call(self, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or "").strip()
        raw_args = params.get("arguments")
        args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
        text, is_error = self._call_tool(name, args)
        return {
            "content": [{"type": "text", "text": text}],
            "isError": is_error,
        }

    def _call_tool(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        dispatch = {
            "hachi_search_skills": self._tool_search_skills,
            "hachi_read_skill": self._tool_read_skill,
            "hachi_search_memory": self._tool_search_memory,
            "hachi_list_runs": self._tool_list_runs,
            "hachi_get_run": self._tool_get_run,
            "hachi_invoke_skill": self._tool_invoke_skill,
        }
        handler = dispatch.get(name)
        if handler is None:
            raise _InvalidParamsError(f"Unknown tool: {name!r}")
        return handler(args)

    def _tool_search_skills(self, args: dict[str, Any]) -> tuple[str, bool]:
        query = str(args.get("query") or "")
        limit = _bounded_int(args.get("limit"), default=20, maximum=100)
        return _safe_json_text(self._backend.list_skills(query=query, limit=limit)), False

    def _tool_read_skill(self, args: dict[str, Any]) -> tuple[str, bool]:
        skill_id = _require_str(args, "skill_id")
        text = self._backend.read_skill(skill_id)
        if text is None:
            return f"Skill {skill_id!r} not found.", True
        return redact_secrets(text)[0], False

    def _tool_search_memory(self, args: dict[str, Any]) -> tuple[str, bool]:
        query = _require_str(args, "query")
        limit = _bounded_int(args.get("limit"), default=10, maximum=50)
        return _safe_json_text(self._backend.search_memory(query=query, limit=limit)), False

    def _tool_list_runs(self, args: dict[str, Any]) -> tuple[str, bool]:
        limit = _bounded_int(args.get("limit"), default=20, maximum=100)
        raw_status = args.get("status")
        status = str(raw_status).strip() if isinstance(raw_status, str) and raw_status else None
        return _safe_json_text(self._backend.list_runs(limit=limit, status=status)), False

    def _tool_get_run(self, args: dict[str, Any]) -> tuple[str, bool]:
        run_id = _require_str(args, "run_id")
        run = self._backend.get_run(run_id)
        if run is None:
            return f"Run {run_id!r} not found.", True
        return _safe_json_text(run), False

    def _tool_invoke_skill(self, args: dict[str, Any]) -> tuple[str, bool]:
        if not self._allow_invoke:
            return "Skill invocation is disabled; start `hachi mcp serve --allow-invoke`.", True
        skill_id = _require_str(args, "skill_id")
        prompt = _require_str(args, "prompt")
        return redact_secrets(self._backend.invoke_skill(skill_id, prompt))[0], False

    def _handle_resources_list(self, _params: dict[str, Any]) -> dict[str, Any]:
        resources: list[dict[str, Any]] = [
            {
                "uri": f"hachi://skills/{skill['name']}",
                "name": str(skill["name"]),
                "description": str(skill.get("summary") or skill.get("role") or "Hachi .og skill"),
                "mimeType": "text/plain",
            }
            for skill in self._backend.list_skills(query="", limit=50)
            if skill.get("name")
        ]
        resources.extend(
            {
                "uri": f"hachi://runs/{run['run_id']}",
                "name": f"run:{run['run_id']}",
                "description": f"Durable run ({run.get('status', 'unknown')})",
                "mimeType": "application/json",
            }
            for run in self._backend.list_runs(limit=20, status=None)
            if run.get("run_id")
        )
        return {"resources": resources}

    def _handle_resources_read(self, params: dict[str, Any]) -> dict[str, Any]:
        uri = _require_str(params, "uri")
        if uri.startswith("hachi://skills/"):
            skill_id = uri.removeprefix("hachi://skills/")
            text = self._backend.read_skill(skill_id)
            if text is None:
                raise _InvalidParamsError(f"Skill resource not found: {uri}")
            return {
                "contents": [
                    {"uri": uri, "mimeType": "text/plain", "text": redact_secrets(text)[0]}
                ]
            }
        if uri.startswith("hachi://runs/"):
            run_id = uri.removeprefix("hachi://runs/")
            run = self._backend.get_run(run_id)
            if run is None:
                raise _InvalidParamsError(f"Run resource not found: {uri}")
            return {
                "contents": [
                    {"uri": uri, "mimeType": "application/json", "text": _safe_json_text(run)}
                ]
            }
        raise _InvalidParamsError(f"Unsupported resource URI: {uri}")

    def _handle_prompts_list(self, _params: dict[str, Any]) -> dict[str, Any]:
        return {
            "prompts": [
                {
                    "name": "hachi_skill_brief",
                    "description": "Load a Hachi .og skill and frame a task goal for an IDE agent.",
                    "arguments": [
                        {"name": "skill_id", "description": "Skill node name.", "required": True},
                        {
                            "name": "goal",
                            "description": "Task goal to accomplish.",
                            "required": True,
                        },
                    ],
                }
            ]
        }

    def _handle_prompts_get(self, params: dict[str, Any]) -> dict[str, Any]:
        name = _require_str(params, "name")
        if name != "hachi_skill_brief":
            raise _InvalidParamsError(f"Unknown prompt: {name!r}")
        raw_args = params.get("arguments")
        args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
        skill_id = _require_str(args, "skill_id")
        goal = _require_str(args, "goal")
        skill_text = self._backend.read_skill(skill_id)
        if skill_text is None:
            raise _InvalidParamsError(f"Skill {skill_id!r} not found.")
        redacted_skill, _ = redact_secrets(skill_text)
        return {
            "description": f"Hachi skill brief for {skill_id}",
            "messages": [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"Follow Hachi skill `{skill_id}`:\n\n{redacted_skill}\n\nGoal: {goal}"
                        ),
                    },
                }
            ],
        }


class _MethodNotFoundError(Exception):
    pass


class _InvalidParamsError(Exception):
    pass


def _require_str(mapping: dict[str, Any], key: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise _InvalidParamsError(f"Parameter {key!r} must be a non-empty string.")
    return value.strip()


def _bounded_int(value: object, *, default: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(1, min(value, maximum))
