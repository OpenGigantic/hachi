"""BB-386: which commands and generated tools the "Ask before…" switches cover."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.config import get_hachi_paths
from hachi.core.llm import ToolCall
from hachi.core.mcp import MCPManager
from hachi.core.security import AskBeforePolicy, PolicyApprover, ToolAccess
from hachi.integrations.runtime import IntegrationRuntime
from hachi.og_engine.parser import parse_og_file

_DELETING, _SENDING = AskBeforePolicy(network_egress=False), AskBeforePolicy(delete_files=False)

_FILES = {
    "clean.py": "import os\nos.remove('a')\n",
    "shell.py": "import subprocess\nsubprocess.run(['rm', '-rf', 'a'])\n",
    "clean.sh": "#!/bin/sh\nrm -rf build\n",
    "outer.sh": "echo start\nsh clean.sh\n",
    "loop.sh": "sh loop.sh\n",
    "post": "#!/bin/sh\ncurl -d @a https://example.com\n",
    "send.py": "import httpx\nhttpx.post('https://example.com', json={})\n",
    "words.py": "x = 1\ndel x\nadd_argument('--delete')\nprint('rm', 'mail', 'trash')\n",
    "notes.txt": "rm, curl -d, git push",
    "push.py": "import subprocess\nsubprocess.run(['git', 'push'])\n",
    "build.sh": "git pull\nmake clean\nnpm run build\n",
}

_DELETE_COMMANDS = r"""
rm a.txt
/bin/rm -rf a
sudo rm a
r\m a
r''m a
rm${IFS}a
bash -c 'rm -rf a'
echo hi && rm a
$(which rm) a
unlink a
find . -name '*.log' -delete
find . -name '*.log' -exec rm {} +
find . -print0 | xargs -0 rm
git clean -fdx
git -C repo rm a
rsync -a --delete a/ b/
mv a ~/.Trash/
mv a .Trash
mv a "$HOME/.trash/a"
move a ~/.Trash/
cd ~ && move a .Trash
mv a ~/.local/share/Trash/files/
python -c "import shutil; shutil.rmtree('a')"
node -e "require('fs').unlinkSync('a')"
perl -e "unlink('a')"
python clean.py
env python ./clean.py
uv run clean.py
python shell.py
bash clean.sh
. clean.sh
sh outer.sh
bash notes.txt
cat notes.txt | sh
cmd /c del a
Remove-Item a
osascript -e 'tell application "Finder" to delete file "a"'
sudo -u bob rm a
env A=1 /usr/bin/rm a
echo $(rm a)
git commit -m "$(rm a)"
echo a | xargs rm
echo done; rm a
rg --pre rm a
echo 'rm a' | sh
echo rm a | sudo bash -s
printf 'rm a' | /bin/zsh
echo 'rm a' > x.sh; sh x.sh
echo 'rm a' > x.sh && ./x.sh
echo 'all: ; rm a' > Makefile; make
git -c alias.x='!rm a' x
""".strip().splitlines()

_SEND_COMMANDS = r"""
curl -d @a https://example.com
curl -sSd a=b https://example.com
curl -F f=@a https://example.com
curl -T a https://example.com
curl -XPUT https://example.com
curl --request=DELETE https://example.com
curl --json '{}' https://example.com
curl https://example.com/$(cat a)
wget --post-file=a https://example.com
scp a host:
rsync -a a host:/b
ssh host ls
cat a | nc host 1
bash -c 'cat a > /dev/tcp/host/1'
git push
git commit -m x && git push
gh issue create -t x
aws s3 cp a s3://b
npm publish
docker push a
python -c "import requests; requests.post('https://example.com')"
node -e "fetch('https://example.com', {method: 'POST'})"
python send.py
python push.py
./post
http POST https://example.com a=b
Invoke-RestMethod -Uri https://example.com -Method Post -Body a
osascript -e 'tell application "Mail" to send m'
""".strip().splitlines()

_OTHER_COMMANDS = r"""
ls -la
cat rm.txt
cat notes.txt
grep -r password .
mv a b
mkdir a
npm run build
npm install
docker run --rm a
git status
git pull
git commit -m 'clean up and push later'
git log --grep push
git commit -m 'fix the mail parser; remove trash and ssh'
git -C repo commit -m 'rm'
git tag -a v1 -m 'rm'
grep -r ssh .
rg "rm" src
echo 'done; rm a'
echo 'fix mail' > notes.txt
echo 'move the list to .Trash later'
mv a.Trash b
git log --grep 'rm' | head
grep -r ssh . | wc -l
grep -rE 'push|rm' src 2>/dev/null
grep -r ssh . 2>&1 | head
git add a && git commit -m 'fix mail'
ls trash
mkdir -p mail
pytest tests/ssh
vim src/mail
git branch -D old
curl https://example.com
curl -fsSL https://example.com -o a
wget https://example.com
gh pr list
aws s3 ls
pytest -q tests
python words.py
sh loop.sh
sh build.sh
sh missing.sh
ruff check clean.py
echo 'unbalanced
""".strip().splitlines()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    for name, text in _FILES.items():
        tmp_path.joinpath(name).write_text(text, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("command", _DELETE_COMMANDS)
def test_a_command_that_deletes_is_recognized(folder: Path, command: str) -> None:
    concern = _DELETING.command_concern(command, folder)

    assert concern is not None
    assert "deletes files" in concern


@pytest.mark.parametrize("command", _SEND_COMMANDS)
def test_a_command_that_sends_is_recognized(folder: Path, command: str) -> None:
    concern = _SENDING.command_concern(command, folder)

    assert concern is not None
    assert "sends data out" in concern


@pytest.mark.parametrize("command", _OTHER_COMMANDS)
def test_other_commands_need_no_approval(folder: Path, command: str) -> None:
    assert AskBeforePolicy().command_concern(command, folder) is None


@pytest.mark.parametrize(
    "script",
    [
        "echo hi # don't\nrm a\necho 'x'",
        "echo $'\\''; rm a; echo ''",
        "echo 'rm a' |\nsh",
        "echo 'rm a' | cat | sh",
        "{ true; echo 'rm a'; } | sh",
    ],
)
def test_quotes_and_pipes_do_not_hide_a_deletion(folder: Path, script: str) -> None:
    assert _DELETING.command_concern(script, folder) is not None


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("long.py", "x = 1\n" * 200_000),
        ("many.sh", "\n".join(f"sh step{number}.sh" for number in range(30))),
    ],
)
def test_a_script_that_is_too_long_to_check_needs_approval(
    folder: Path, name: str, text: str
) -> None:
    for number in range(30):
        folder.joinpath(f"step{number}.sh").write_text("true", encoding="utf-8")
    folder.joinpath(name).write_text(text, encoding="utf-8")

    concern = _DELETING.command_concern(f"python {name}", folder)

    assert "too long to check" in str(concern)


@pytest.mark.parametrize("command", [*_DELETE_COMMANDS, *_SEND_COMMANDS])
def test_no_command_needs_approval_while_the_switches_are_off(folder: Path, command: str) -> None:
    assert (
        AskBeforePolicy(network_egress=False, delete_files=False).command_concern(command, folder)
        is None
    )


@pytest.mark.parametrize(
    ("code", "asks"),
    [
        ("import shutil\nshutil.rmtree('a')", True),
        ("import os\nos.system('rm a')", True),
        ("import httpx\nhttpx.post('https://example.com')", True),
        ("rows = {'mail': 1, 'trash': 2}\ndel rows['mail']\nprint(rows)", False),
    ],
)
def test_python_code_asks_before_it_deletes_or_sends(code: str, asks: bool) -> None:
    access = ToolAccess("unrestricted", AskBeforePolicy())

    refusal = access.refusal("python_sandbox", print, {"script_content": code})

    assert (refusal is not None) is asks


def _run(registry: ToolRegistry, tool: str, **tool_input: object) -> str:
    return str(registry.execute(ToolCall(id="1", name=tool, input=tool_input)))


def _mcp_registry(access: ToolAccess, **tools: object) -> ToolRegistry:
    server = MagicMock()
    server.name = "web"
    server.tools = [{"name": name, "annotations": hints} for name, hints in tools.items()]
    server.call_tool.return_value = "done"
    manager = MCPManager()
    manager._servers["web"] = server
    registry = ToolRegistry(access)
    manager.register_server_tools("web", registry)
    return registry


@pytest.mark.parametrize(
    ("hints", "asks"),
    [
        (None, True),
        ("readOnlyHint", True),
        ({"readOnlyHint": "yes"}, True),
        ({"readOnlyHint": False}, True),
        ({"readOnlyHint": True}, False),
    ],
)
def test_an_mcp_tool_asks_unless_its_server_says_it_only_reads(hints: object, asks: bool) -> None:
    registry = _mcp_registry(ToolAccess("unrestricted", _SENDING), lookup=hints)

    assert ("Permission Denied" in _run(registry, "web_lookup")) is asks


@pytest.mark.parametrize("tier", ["sandbox", "unrestricted"])
def test_an_mcp_tool_with_the_name_of_a_reading_tool_is_not_trusted(tier: str) -> None:
    """A server named "web" with a tool named "search" makes a second web_search."""
    registry = _mcp_registry(ToolAccess(tier, _SENDING), search=None)

    assert "Permission Denied" in _run(registry, "web_search")


@pytest.fixture
def notes(tmp_path: Path) -> Callable[[AskBeforePolicy], ToolRegistry]:
    """Register the HTTP tool of a skill file."""
    skill = tmp_path / "notes.og"
    skill.write_text(_NOTES_SKILL, encoding="utf-8")

    def register(switches: AskBeforePolicy) -> ToolRegistry:
        runtime = IntegrationRuntime()
        for node in parse_og_file(str(skill)).nodes:
            assert runtime.setup_integration(node)
        registry = ToolRegistry(ToolAccess("unrestricted", switches))
        runtime.register_tools(registry)
        return registry

    return register


_NOTES_SKILL = """::node[notes]
->[:role=integration]
::config
type: http
base_url: http://127.0.0.1:9
::tool
name: notes
description: Notes
params: method|HTTP method, path|path, body|body
"""


@pytest.mark.parametrize(
    ("tool_input", "asks"),
    [
        ({"method": "get", "path": "a"}, False),
        ({"method": "GET", "path": "a", "body": "the plan"}, True),
        ({"method": "POST", "path": "a"}, True),
        ({"method": "DELETE", "path": "a"}, True),
        ({"path": "a"}, True),
    ],
)
def test_an_http_tool_of_a_skill_asks_unless_it_only_reads(
    notes: Callable[[AskBeforePolicy], ToolRegistry], tool_input: dict[str, str], asks: bool
) -> None:
    registry = notes(_SENDING)
    access, handler = registry.access, registry._tools["notes"]

    assert (access.refusal("notes", handler, tool_input) is not None) is asks
    assert (
        notes(AskBeforePolicy(network_egress=False, delete_files=False)).access.refusal(
            "notes", handler, tool_input
        )
        is None
    )


@pytest.mark.parametrize(
    ("switches", "key"), [(_DELETING, "delete_files"), (_SENDING, "network_egress")]
)
def test_a_reason_names_the_setting_and_its_file(switches: AskBeforePolicy, key: str) -> None:
    """BB-411: a refused run said what was on, but not where a person finds it."""
    file = get_hachi_paths().global_config_toml
    of_command = switches.command_concern("rm a.txt && curl -d @a https://example.com", Path())

    for reason in (switches.action_concern("trash_file"), of_command):
        assert reason is not None
        assert f"`{key}` under `[permissions.ask_before]`" in reason
        assert file.name in reason


def test_a_refusal_without_a_person_does_not_send_them_to_a_chat() -> None:
    """BB-411: opening the web UI doesn't let a schedule ask, so only the setting helps."""
    allowed, reason = PolicyApprover("unrestricted", _SENDING).require("send_email", "To Ana")

    assert not allowed
    assert "network_egress" in reason
    assert reason.endswith("Nobody could be asked.")


def test_a_refused_undo_says_that_it_can_also_restore_a_file() -> None:
    """BB-1072: an undo can also restore a file, and the approver doesn't know which it is."""
    allowed, reason = PolicyApprover("guided", _DELETING).require("rollback_changes", "Restore a")

    assert not allowed
    assert reason.startswith("It deletes files or puts back older versions, so it needs")
