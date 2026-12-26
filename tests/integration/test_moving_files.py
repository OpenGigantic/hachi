"""Moving a file isn't deleting it, in the sessions that ``hachi run`` and the web chat open.

Each test boots a real session on saved settings, and runs commands the way the loop does.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from hachi.core.config import get_hachi_paths, save_permission_tier
from hachi.core.llm import ToolCall
from hachi.core.security import (
    PermissionDecision,
    get_approval_registry,
    person_attached,
    tool_approvals,
    turn_approvals,
)
from hachi.gateway.orchestrator import AgentSession, boot_agent

_CHAT = "moving-files"
_REFUSED = "Permission Denied"


@dataclass
class _Session:
    """An open session, the home of its user, and what that user was asked."""

    agent: AgentSession
    home: Path
    asked: list[dict[str, Any]] = field(default_factory=list)

    def run(self, command: str) -> str:
        """Run *command* on the desktop, where nobody can be asked."""
        with tool_approvals(None):
            return self._execute("run_terminal_command", command=command)

    def ask(self, command: str, tool: str = "run_terminal_command") -> str:
        """Run *command* on the desktop, for a person who refuses everything."""
        name = "script" if tool == "run_shell_script" else "command"
        with person_attached(), turn_approvals(self.agent.action_approver) as approvals:
            with tool_approvals(approvals), self._refusing():
                return self._execute(tool, **{name: command})

    def _execute(self, tool: str, **tool_input: str) -> str:
        call = ToolCall(id="1", name=tool, input={**tool_input, "cwd": str(self.home / "Desktop")})
        return str(self.agent.loop.registry.execute(call))

    @contextmanager
    def _refusing(self) -> Iterator[None]:
        done = threading.Event()

        def refuse_requests() -> None:
            while not done.wait(0.01):
                for request in get_approval_registry().list_pending():
                    self.asked.append(request)
                    refusal = PermissionDecision(action="deny", rationale="said the test")
                    get_approval_registry().resolve(request["request_id"], refusal)

        person = threading.Thread(target=refuse_requests)
        person.start()
        try:
            yield
        finally:
            done.set()
            person.join()

    def files(self) -> dict[str, str]:
        """Return the text of every file of the user, by its path from their home."""
        places = ("Desktop", "Documents", "private", ".Trash")
        return {
            str(path.relative_to(self.home)): path.read_text(encoding="utf-8")
            for place in places
            for path in sorted((self.home / place).rglob("*"))
            if path.is_file()
        }


OpenSession = Callable[..., _Session]


@pytest.fixture
def open_session(isolated_hachi_home: Path) -> Iterator[OpenSession]:
    """Boot sessions with the default switches, for ``hachi run`` unless they get an id."""
    booted: list[AgentSession] = []
    home = isolated_hachi_home
    for name, text in {
        "Desktop/plan.txt": "the plan",
        "Desktop/old.txt": "the old plan",
        "Desktop/trip/one.jpg": "a photo",
        "Desktop/tools/clean.sh": "#!/bin/sh\nrm -rf build\n",
        "Documents/letter.txt": "a letter",
        "private/diary.txt": "a diary",
        ".Trash/thrown away.txt": "a mistake",
    }.items():
        (home / name).parent.mkdir(parents=True, exist_ok=True)
        (home / name).write_text(text, encoding="utf-8")

    def boot(tier: str = "guided", *, session_id: str | None = None) -> _Session:
        get_hachi_paths().global_config_toml.unlink(missing_ok=True)
        save_permission_tier(tier, [str(home / "Desktop"), str(home / "Documents")])
        agent = boot_agent(session_id=session_id)
        booted.append(agent)
        return _Session(agent, home)

    yield boot
    for agent in booted:
        agent.shutdown()


_MOVES = {
    "mv plan.txt 'the plan.txt'": {"Desktop/plan.txt": "Desktop/the plan.txt"},
    "mv plan.txt old.txt trip": {
        "Desktop/plan.txt": "Desktop/trip/plan.txt",
        "Desktop/old.txt": "Desktop/trip/old.txt",
    },
    "move ~/Documents/letter.txt .": {"Documents/letter.txt": "Desktop/letter.txt"},
    "mv ./tools/clean.sh tools/clean-up.sh": {
        "Desktop/tools/clean.sh": "Desktop/tools/clean-up.sh"
    },
}


@pytest.mark.parametrize("command", _MOVES)
@pytest.mark.parametrize("tier", ["guided", "unrestricted"])
def test_hachi_run_moves_files_within_the_allowed_folders(
    open_session: OpenSession, tier: str, command: str
) -> None:
    session = open_session(tier)
    before = session.files()

    answer = session.run(command)

    assert "Exit Code: 0" in answer
    renamed = _MOVES[command]
    assert session.files() == {renamed.get(name, name): text for name, text in before.items()}


@pytest.mark.parametrize("command", _MOVES)
def test_the_web_chat_moves_files_without_a_question(
    open_session: OpenSession, command: str
) -> None:
    session = open_session(session_id=_CHAT)

    assert "Exit Code: 0" in session.ask(command)
    assert session.asked == []


@pytest.mark.parametrize(
    "command",
    [
        "mv -f plan.txt old.txt",
        "mv plan.txt ../private",
        "mv ../private/diary.txt .",
        "mv plan.txt ~/.Trash/",
        "mv ../Documents trip/Documents",
        "ren plan.txt new.txt",
        "bash -c 'mv plan.txt new.txt'",
        "find . -name plan.txt -exec mv {} new.txt +",
        "rm plan.txt",
    ],
)
def test_everything_else_still_needs_a_person(open_session: OpenSession, command: str) -> None:
    unattended, chat = open_session(), open_session(session_id=_CHAT)
    before = chat.files()

    assert _REFUSED in unattended.run(command)
    assert _REFUSED in chat.ask(command)

    assert len(chat.asked) == 1
    assert chat.files() == before
