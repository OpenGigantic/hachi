"""A home folder of its own for the app and the gateway, so that nothing reaches yours."""

from __future__ import annotations

import os
import shutil
import socket
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "benchmark-token"
_DRIVER = Path(__file__).with_name("driver.js")
_FRONTEND = ROOT / "frontend" / "dist"

_LOG_CHARACTERS = 2000

# The app finds this program on PATH, as it would find the Hachi you installed. It serves a copy
# of the web UI that also loads the driver, and is `hachi` in everything else.
_HACHI = """\
#!{python}
import os
from pathlib import Path

import hachi.webui

# The gateway takes this function by name while it is imported, so replace it first.
hachi.webui.resolve_frontend_dist = lambda *_, **__: Path({pages!r})
from hachi.cli.main import app

Path({pid_file!r}).write_text(str(os.getpid()))
app()
"""
_SETTINGS = """\
[provider]
kind = "ollama"
model = "a-model"
base_url = "{model}/v1"
api_key_env = "BENCHMARK_KEY"
"""


@dataclass(frozen=True, slots=True)
class Home:
    """The folder and port that one run of the app or the gateway uses."""

    folder: Path
    port: int

    @property
    def hachi(self) -> Path:
        """The `hachi` command that the app finds."""
        return self.folder / "bin" / "hachi"

    @property
    def log(self) -> Path:
        """The file that gets what the programs print."""
        return self.folder / "output.log"

    @property
    def web_ui(self) -> str:
        """The address that opens the web UI signed in."""
        return f"http://127.0.0.1:{self.port}/#token={TOKEN}"

    def has_gateway(self) -> bool:
        """Say whether a gateway has started in this home."""
        return self._pid_file.exists()

    def wait_for_gateway(self, timeout_s: float) -> None:
        """Wait until the gateway takes connections.

        Raises:
            TimeoutError: If it doesn't in time.
        """
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", self.port)) == 0:
                    return
            time.sleep(0.05)
        raise TimeoutError(f"The gateway didn't start within {timeout_s:.0f} s.")

    def read_gateway_pid(self) -> int:
        """Return the process id that the gateway wrote when it started."""
        return int(self._pid_file.read_text(encoding="utf-8"))

    def read_logs(self) -> str:
        """Return the last lines that the app and the gateway wrote."""
        logs = [self.log, *self.folder.glob("Library/Logs/*/*.log"), *self.folder.glob("state/*/*")]
        texts = [(log.name, log.read_text(errors="replace")) for log in logs if log.is_file()]
        return "\n".join(f"{name}:\n{text[-_LOG_CHARACTERS:]}" for name, text in texts)

    @property
    def _pid_file(self) -> Path:
        return self.folder / "gateway.pid"

    def prepare(self, model: str) -> None:
        """Write the settings, the web UI with its driver, and the `hachi` command.

        Args:
            model: The address of the fake model, which also gives the page its orders.
        """
        for settings in ("config/hachi", "Library/Application Support/hachi"):
            folder = self.folder / settings
            folder.mkdir(parents=True)
            text = _SETTINGS.format(model=model)
            (folder / "settings.toml").write_text(text, encoding="utf-8")
        pages = self.folder / "pages"
        shutil.copytree(_FRONTEND, pages)
        driver = _DRIVER.read_text(encoding="utf-8").replace("__SERVER__", model)
        (pages / "driver.js").write_text(driver, encoding="utf-8")
        index = pages / "index.html"
        script = '<script type="module" src="/driver.js"></script></body>'
        text = index.read_text(encoding="utf-8").replace("</body>", script)
        index.write_text(text, encoding="utf-8")
        self.hachi.parent.mkdir()
        command = _HACHI.format(
            python=sys.executable, pid_file=str(self._pid_file), pages=str(pages)
        )
        self.hachi.write_text(command, encoding="utf-8")
        self.hachi.chmod(0o755)

    def create_environment(self) -> dict[str, str]:
        """Return the whole environment for the programs of this run."""
        home = str(self.folder)
        return {
            "HOME": home,
            # The frameworks of macOS read the home folder from here, not from HOME.
            "CFFIXED_USER_HOME": home,
            "XDG_CONFIG_HOME": f"{home}/config",
            "XDG_DATA_HOME": f"{home}/data",
            "XDG_STATE_HOME": f"{home}/state",
            "XDG_CACHE_HOME": f"{home}/cache",
            "TMPDIR": os.environ["TMPDIR"],
            "USER": os.environ["USER"],
            "PATH": f"{self.hachi.parent}:/usr/bin:/bin",
            # With this set, the app doesn't ask the login shell for a PATH that finds your Hachi.
            "TERM": "dumb",
            "HACHI_DESKTOP_PORT": str(self.port),
            "HACHI_GATEWAY_API_TOKEN": TOKEN,
            "HACHI_SECRET_STORE": "dotenv",
            "HACHI_DISABLE_DOTENV_AUTOLOAD": "1",
            "HACHI_NO_BROWSER": "1",
            "BENCHMARK_KEY": "a-key",
        }


def find_free_port() -> int:
    """Return a port that nothing listens on now."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
