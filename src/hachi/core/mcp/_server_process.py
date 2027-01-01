"""Start the program of a local tool server.

The folder that Hachi was started in can be a project that somebody else wrote, and ``npx`` or
``python -m`` run a program from their current folder before the real one. So a server gets
another folder, and its program isn't searched in the start folder either (BB-1081).
Each server has a folder of its own, because a file that one of them saves could otherwise be
the program that starts as the next one.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.config import get_hachi_paths, read_env
from hachi.core.errors import MCPError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

logger = logging.getLogger(__name__)

# What is said about a server that failed for a reason that Hachi doesn't know.
UNKNOWN_FAILURE = "server failed to start (check command/url and server logs)"
_LONGEST_FOLDER_NAME = 60


def start_server_process(
    name: str, command: str, args: Sequence[str], env: Mapping[str, str], cwd: str
) -> subprocess.Popen[bytes]:
    """Start a tool server, with pipes for its input and output.

    Args:
        name: The server's name, which names its folder too.
        command: The program, as the user configured it.
        args: Its arguments.
        env: Its whole environment.
        cwd: The folder to start it in. Empty for the one that Hachi keeps for this server.

    Raises:
        MCPError: The folder can't be used, or the program is only in the start folder.
        OSError: The program doesn't exist, or can't be started.
    """
    folder = _check_folder(cwd) if cwd else _make_own_folder(name)
    if not cwd and (hint := _explain_arguments(args)):
        logger.warning("[mcp] %s: %s", name, hint)
    return subprocess.Popen(
        [_find_program(command, folder), *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=folder,
        env=env,
        shell=False,
        bufsize=0,
    )


def explain_failure(args: Sequence[str], cwd: str) -> str:
    """Return why a server didn't start, as far as its arguments tell."""
    return ("" if cwd else _explain_arguments(args)) or UNKNOWN_FAILURE


def _explain_arguments(args: Sequence[str]) -> str:
    """Return what to do about arguments that only work in the start folder, or an empty text."""
    named = [
        f"'{arg}'"
        for before, arg in zip(["", *args], args, strict=False)
        if _is_in_start_folder(arg, is_module=before == "-m")
    ]
    if not named:
        return ""
    return (
        f"The server needs a cwd, or {' and '.join(named)} a full path, because tool servers "
        "don't start in the folder where you started Hachi"
    )


def _is_in_start_folder(arg: str, *, is_module: bool) -> bool:
    value = arg.partition("=")[2] if arg.startswith("-") else arg
    module = value.partition(".")[0]
    paths = [module, f"{module}.py"] if is_module else [value]
    # os.path answers "no" for a name that is too long. Path raises before Python 3.14.
    return any(not os.path.isabs(path) and os.path.exists(path) for path in paths)  # noqa: PTH110, PTH117


def _check_folder(cwd: str) -> Path:
    folder = Path(cwd).expanduser()
    if not folder.is_absolute():
        raise MCPError(f"The cwd of this server is '{cwd}', but it has to be a full path.")
    if not folder.is_dir():
        raise MCPError(f"The cwd of this server is '{cwd}', but that folder doesn't exist.")
    return folder


def _make_own_folder(server: str) -> Path:
    name = re.sub(r"[^a-z0-9_-]", "_", server.lower())[:_LONGEST_FOLDER_NAME]
    if name != server or not name:  # Another server can have the same letters.
        name += f"-{hashlib.sha256(server.encode()).hexdigest()[:8]}"
    folder = get_hachi_paths().tool_servers_dir / name
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MCPError(f"Hachi can't make the folder '{folder}' for this server: {exc}") from exc
    return folder


def _find_program(command: str, folder: Path) -> str:
    """Return the path of a program, or *command* if only the system can find it."""
    if Path(command).name != command:
        return str(folder / command)
    found = shutil.which(command, path=read_env("PATH", ""))
    if found is not None and not Path(found).is_absolute():
        raise MCPError(
            f"The program '{command}' is in the folder where you started Hachi, and Hachi "
            "doesn't run tool servers from there. Start Hachi in another folder, or write the "
            "full path of the program."
        )
    return found or command
