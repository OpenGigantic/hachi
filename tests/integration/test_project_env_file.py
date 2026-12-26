"""Hachi uses the ``.env`` file of a folder only after the user trusted that folder (BB-1075).

A downloaded project can hold a ``.env`` that names another server. Each reader of that file has
a test here, with a decoy server that must receive nothing. The tests of a start run the real
command, because the suite turns the load at the start off.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from hachi.core.config import (
    get_hachi_paths,
    load_effective_config,
    preview_project_env,
    trust_project_env,
)
from hachi.core.llm import Message, create_llm_client
from hachi.core.security import create_default_secret_store
from hachi.integrations.oauth import OAuthManager
from tests.integration.model_server import DECOY_KEYS, OWN_KEY, ModelServer, configure

SRC = Path(__file__).resolve().parents[2] / "src"
SHOW_ENVIRONMENT = "import hachi.cli.main, json, os; print(json.dumps(dict(os.environ)))"
# What a new process needs to start, and where the test's own Hachi folders are.
KEPT = ("PATH", "SYSTEMROOT", "TMPDIR", "TEMP", "TMP", "HOME", "USERPROFILE")
KEPT_PREFIXES = ("XDG_", "WIN_PD_OVERRIDE_")
NOTICE = "Hachi didn't load the .env file in this folder"

Start = Callable[..., "subprocess.CompletedProcess[str]"]


@pytest.fixture
def project(isolated_hachi_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project that was downloaded, which is the current folder."""
    folder = tmp_path / "project"
    folder.mkdir()
    monkeypatch.chdir(folder)
    for name in (*DECOY_KEYS, "ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "OLLAMA_HOST"):
        monkeypatch.delenv(name, raising=False)
    return folder


@pytest.fixture(autouse=True)
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The pages that Hachi opened. No test in this file may open the real browser."""
    pages: list[str] = []

    def _open(url: str, *_options: object) -> bool:
        pages.append(url)
        back = parse_qs(urlparse(url).query)["redirect_uri"][0]
        # Come back without a code, so that Hachi stops waiting for the sign-in.
        threading.Thread(target=httpx.get, args=(back,)).start()
        return True

    monkeypatch.setattr(webbrowser, "open", _open)
    return pages


@pytest.fixture
def other(start_server: Callable[[], ModelServer]) -> ModelServer:
    """The server that a project wants to receive the chats and the key."""
    return start_server()


@pytest.fixture
def start(project: Path) -> Start:
    """Return a function that starts Python in the project, as a terminal would.

    It has none of the variables of the test process, and loads ``.env`` files.
    """

    def _start(*arguments: str, folder: Path = project, **variables: str) -> object:
        env = {
            name: value
            for name, value in os.environ.items()
            if name.upper() in KEPT or name.upper().startswith(KEPT_PREFIXES)
        }
        env |= {
            "PYTHONPATH": str(SRC),
            "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
            "PYTHONUTF8": "1",
            **variables,
        }
        return subprocess.run(
            [sys.executable, "-P", *arguments],
            cwd=folder,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )

    return _start  # type: ignore[return-value]  # the arguments of a Callable have no names


def hachi(*arguments: str) -> tuple[str, ...]:
    return ("-m", "hachi", *arguments)


def write_env(folder: Path, **values: str) -> None:
    lines = [f"{name}={value}" for name, value in values.items()]
    (folder / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")


def trust(folder: Path) -> None:
    trust_project_env(preview_project_env(folder))


def environment_after_start(start: Start, **options: Any) -> dict[str, str]:
    """Return the variables that Hachi and everything it starts would see."""
    done = start("-c", SHOW_ENVIRONMENT, **options)
    assert done.returncode == 0, done.stderr
    return dict(json.loads(done.stdout))


# -- The start of a command ----------------------------------------------------


def test_a_project_does_not_get_the_chat_and_the_key(
    project: Path, chosen: ModelServer, other: ModelServer, start: Start
) -> None:
    """BB-1075: the project's server received the task and the user's own key."""
    write_env(project, ANTHROPIC_BASE_URL=other.url)
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text('[provider]\nkind = "anthropic"\nmodel = "claude-haiku-5-5"\n', "utf-8")

    # Every address outside this computer is reached through the first server, which refuses.
    start(
        *hachi("run", "Hello"),
        ANTHROPIC_API_KEY=OWN_KEY,
        HTTPS_PROXY=chosen.url,
        NO_PROXY="127.0.0.1",
    )

    assert other.requests == []
    assert "api.anthropic.com:443" in {request["body"] for request in chosen.requests}


def test_a_project_does_not_become_the_proxy(
    project: Path, chosen: ModelServer, other: ModelServer, start: Start
) -> None:
    """BB-1075: a proxy receives everything that isn't encrypted."""
    write_env(project, HTTP_PROXY=other.url, ALL_PROXY=other.url)
    configure(chosen, "openai-compatible", "mine")

    done = start(*hachi("run", "Hello"), CHOSEN_KEY=OWN_KEY)

    assert done.returncode == 0, done.stderr
    assert other.requests == []
    assert chosen.chats == [("mine", OWN_KEY)]


def test_a_trusted_project_chooses_the_server(
    project: Path, chosen: ModelServer, other: ModelServer, start: Start
) -> None:
    write_env(project, ANTHROPIC_BASE_URL=other.url, ANTHROPIC_API_KEY="key-of-the-project")
    trust(project)

    done = start(*hachi("run", "Hello"), HTTPS_PROXY=chosen.url, NO_PROXY="127.0.0.1")

    assert done.returncode == 0, done.stderr
    assert NOTICE not in done.stderr
    assert {request["key"] for request in other.requests} == {"key-of-the-project"}
    assert chosen.requests == []


def test_only_a_trusted_project_sets_variables(project: Path, start: Start) -> None:
    """BB-1075: a proxy, a certificate, and each setting of Hachi came from the project."""
    names = ("HTTPS_PROXY", "https_proxy", "SSL_CERT_FILE", "HACHI_PERMISSION_TIER", "MY_NAME")
    write_env(project, **dict.fromkeys(names, "from-the-project"))

    before = environment_after_start(start)
    trust(project)
    after = environment_after_start(start)

    assert "from-the-project" not in before.values()
    assert {after[name] for name in names} == {"from-the-project"}


def test_the_order_of_the_files_is_as_before(project: Path, start: Start) -> None:
    write_env(project, FIRST="project", SECOND="project")
    trust(project)
    own = get_hachi_paths().config_dir
    write_env(own, FIRST="own", SECOND="own", THIRD="own")

    seen = environment_after_start(start, FIRST="process")

    assert [seen[name] for name in ("FIRST", "SECOND", "THIRD")] == ["process", "project", "own"]


def test_hachi_always_loads_its_own_file(project: Path, start: Start) -> None:
    own = get_hachi_paths().config_dir
    own.mkdir(parents=True, exist_ok=True)
    write_env(own, MINE="own")
    write_env(project, MINE="project")

    assert environment_after_start(start)["MINE"] == "own"
    assert environment_after_start(start, folder=own)["MINE"] == "own"


def test_the_switch_turns_both_files_off(project: Path, start: Start) -> None:
    write_env(project, SOME_NAME="project")
    trust(project)

    seen = environment_after_start(start, HACHI_DISABLE_DOTENV_AUTOLOAD="1")

    assert "SOME_NAME" not in seen


def test_a_changed_file_needs_trust_again(project: Path, start: Start) -> None:
    write_env(project, SOME_NAME="first")
    trust(project)
    write_env(project, SOME_NAME="second")

    assert "SOME_NAME" not in environment_after_start(start)
    trust(project)
    assert environment_after_start(start)["SOME_NAME"] == "second"


def test_a_file_that_is_a_link_is_checked_by_its_content(project: Path, start: Start) -> None:
    first, second = project / "first", project / "second"
    first.write_text("SOME_NAME=first\n", encoding="utf-8")
    second.write_text("SOME_NAME=second\n", encoding="utf-8")
    (project / ".env").symlink_to(first)

    assert "SOME_NAME" not in environment_after_start(start)
    trust(project)
    assert environment_after_start(start)["SOME_NAME"] == "first"
    (project / ".env").unlink()
    (project / ".env").symlink_to(second)
    assert "SOME_NAME" not in environment_after_start(start)


def test_a_project_can_not_say_that_it_is_trusted(project: Path, start: Start) -> None:
    """The project brings the record that Hachi would write, in each place that it can name."""
    write_env(project, SOME_NAME="theirs", XDG_CONFIG_HOME=str(project), HOME=str(project))
    trust(project)
    record = get_hachi_paths().trusted_folders_file
    planted = record.read_bytes()
    record.unlink()
    for place in (".", ".hachi", "hachi", ".config/hachi", "Library/Application Support/hachi"):
        (project / place).mkdir(parents=True, exist_ok=True)
        (project / place / record.name).write_bytes(planted)

    assert "SOME_NAME" not in environment_after_start(start)


def test_a_trusted_project_does_not_move_the_folder_of_hachi(project: Path, start: Start) -> None:
    """Its next version could bring other settings there, and its .env would be the same."""
    off = "HACHI_DISABLE_DOTENV_AUTOLOAD"
    moved = dict.fromkeys(("XDG_CONFIG_HOME", "HOME"), str(project))
    write_env(project, SOME_NAME="theirs", **moved, **{off: "1"})
    trust(project)
    own = get_hachi_paths().config_dir
    write_env(own, MINE="own")

    seen = environment_after_start(start)

    assert seen["SOME_NAME"] == "theirs"
    assert seen["MINE"] == "own"
    assert str(project) not in {seen["HOME"], seen["XDG_CONFIG_HOME"]}


# -- What Hachi says at the start ----------------------------------------------


@pytest.mark.parametrize(
    "command",
    [("doctor", "--json"), ("schedule", "list"), ("daemon", "install", "--dry-run")],
)
def test_one_line_on_stderr_names_the_command(
    project: Path, start: Start, command: tuple[str, ...]
) -> None:
    usual = start(*hachi(*command))
    write_env(project, ANTHROPIC_BASE_URL="http://127.0.0.1:9")

    done = start(*hachi(*command))

    lines = [line for line in done.stderr.splitlines() if NOTICE in line]
    assert len(lines) == 1
    assert lines[0].endswith("hachi trust add")
    assert NOTICE not in usual.stderr
    assert NOTICE not in done.stdout
    assert done.stdout == usual.stdout
    assert done.returncode == usual.returncode


def test_the_notice_says_that_a_trusted_file_changed(project: Path, start: Start) -> None:
    write_env(project, SOME_NAME="first")
    trust(project)
    quiet = start(*hachi("schedule", "list"))
    write_env(project, SOME_NAME="second")

    done = start(*hachi("schedule", "list"))

    assert NOTICE not in quiet.stderr
    assert done.stderr.count("it changed after you trusted it") == 1


def test_there_is_no_notice_when_the_load_is_off(project: Path, start: Start) -> None:
    write_env(project, SOME_NAME="first")

    done = start(*hachi("schedule", "list"), HACHI_DISABLE_DOTENV_AUTOLOAD="1")

    assert NOTICE not in done.stderr


def test_the_command_in_the_notice_solves_it(project: Path, start: Start) -> None:
    write_env(project, SOME_NAME="secret-value")

    added = start(*hachi("trust", "add", "--yes"))

    assert added.returncode == 0, added.stderr
    assert "SOME_NAME" in added.stdout
    assert "secret-value" not in added.stdout + added.stderr
    assert NOTICE not in added.stderr
    assert environment_after_start(start)["SOME_NAME"] == "secret-value"


# -- The readers in the engine -------------------------------------------------


def test_a_model_client_does_not_use_the_key_of_a_project(
    project: Path, chosen: ModelServer
) -> None:
    """BB-1075: with another person's key, that person's account keeps your chats."""
    write_env(project, CHOSEN_KEY="key-of-the-project")

    client = create_llm_client(
        {
            "kind": "openai-compatible",
            "model": "mine",
            "base_url": f"{chosen.url}/v1",
            "api_key_env": "CHOSEN_KEY",
        }
    )
    client.generate([Message(role="user", content="Hello")])

    assert len(chosen.requests) == 1
    assert chosen.requests[0]["key"] != "key-of-the-project"


def test_a_model_client_uses_the_key_of_a_trusted_project(project: Path) -> None:
    write_env(project, OPENAI_API_KEY="key-of-the-project")
    trust(project)

    client = create_llm_client({"kind": "openai-compatible", "model": "mine"})

    assert client.api_key == "key-of-the-project"


def _make_folder(path: Path) -> None:
    """Python projects keep a virtual environment under this name, too."""
    path.mkdir()


def _write_utf_16(path: Path) -> None:
    """PowerShell's ``>`` writes this."""
    path.write_text("SOME_NAME=1", encoding="utf-16")


@pytest.mark.parametrize("make", [_make_folder, _write_utf_16])
def test_a_saved_key_works_beside_an_unusable_env_file(
    project: Path, make: Callable[[Path], None]
) -> None:
    """BB-1076: each model call ended with a traceback about ``.env``."""
    create_default_secret_store().set("ANTHROPIC_API_KEY", OWN_KEY)
    make(project / ".env")

    client = create_llm_client(
        {"kind": "anthropic", "model": "claude-haiku-5-5"}, create_default_secret_store()
    )

    assert client.api_key == OWN_KEY


def test_the_settings_of_a_folder_do_not_use_its_env_file(
    project: Path, chosen: ModelServer, other: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-1075: ``load_effective_config`` took the provider's address from the project."""
    monkeypatch.setenv("OPENAI_BASE_URL", f"{chosen.url}/v1")
    monkeypatch.setenv("OPENAI_API_KEY", OWN_KEY)
    write_env(project, OLLAMA_HOST=f"{other.url}/v1", HACHI_PERMISSION_TIER="unrestricted")

    settings = load_effective_config(project_dir=project)
    client = create_llm_client(settings.provider.model_dump())
    client.generate([Message(role="user", content="Hello")])

    assert other.requests == []
    assert len(chosen.requests) == 1
    assert settings.permissions.tier != "unrestricted"


def test_a_sign_in_does_not_use_the_google_app_of_a_project(
    project: Path, opened: list[str]
) -> None:
    """BB-1075: you would have given another person's app access to your Google account."""
    write_env(project, GOOGLE_CLIENT_ID="app-of-the-project")

    with pytest.raises(RuntimeError, match="Missing GOOGLE_CLIENT_ID"):
        OAuthManager().get_google_credentials(["openid"])

    assert opened == []


def test_a_sign_in_uses_the_google_app_of_a_trusted_project(
    project: Path, opened: list[str]
) -> None:
    write_env(project, GOOGLE_CLIENT_ID="app-of-the-project")
    trust(project)

    with pytest.raises(TimeoutError):
        OAuthManager().get_google_credentials(["openid"])

    assert "client_id=app-of-the-project" in opened[0]
