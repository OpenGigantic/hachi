"""Start the program of a local tool server.

The folder that Hachi was started in can be a project that somebody else wrote, and ``npx`` or
``python -m`` run a program from their current folder before the real one. So a server gets
another folder, and its program isn't searched in the start folder either (BB-1081).
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.config import get_hachi_paths, read_env
from hachi.core.errors import MCPError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

logger = logging.getLogger(__name__)


def start_server_process(
    command: str, args: Sequence[str], env: Mapping[str, str], cwd: str
) -> subprocess.Popen[bytes]:
    """Start a tool server, with pipes for its input and output.

    Args:
        command: The program, as the user configured it.
        args: Its arguments.
        env: Its whole environment.
        cwd: The folder to start it in. Empty for the one that Hachi keeps for this.

    Raises:
        MCPError: The folder can't be used, or the program is only in the start folder.
        OSError: The program doesn't exist, or can't be started.
    """
    folder = _check_folder(cwd) if cwd else _own_folder(args)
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


def _check_folder(cwd: str) -> Path:
    folder = Path(cwd).expanduser()
    if not folder.is_absolute():
        raise MCPError(f"The cwd of this server is '{cwd}', but it has to be a full path.")
    if not folder.is_dir():
        raise MCPError(f"The cwd of this server is '{cwd}', but that folder doesn't exist.")
    return folder


def _own_folder(args: Sequence[str]) -> Path:
    for arg in args:
        if not Path(arg).is_absolute() and Path(arg).is_file():
            logger.warning(
                "[mcp] The argument '%s' is a file in the folder where you started Hachi, but "
                "tool servers start in another one. Write its full path, or set cwd.",
                arg,
            )
    folder = get_hachi_paths().tool_servers_dir
    folder.mkdir(parents=True, exist_ok=True)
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
