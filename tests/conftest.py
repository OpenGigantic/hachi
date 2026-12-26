"""Shared pytest fixtures for the Hachi test suite.

Autouse fixtures here reset process-level singletons between tests so that
tests that boot an in-process gateway (test_cockpit_gaps.py,
test_cockpit_live_refresh.py, test_cockpit_chat_live.py, etc.) do not leave
a stale ProcessSharedServices instance behind for later tests.

``ProcessSharedServices._INSTANCES`` is a module-level dict, and every call to
``ProcessSharedServices.get_or_create()`` stores its singleton there. A
function-scoped fixture calls ``ProcessSharedServices.clear()`` before each test,
so every test that calls ``get_or_create()`` or ``instance()`` starts with a clean
slate, and a session-scoped fixture drains the dict once after the whole run.
"""

from __future__ import annotations

import atexit
import os
import shutil
import signal
import tempfile
import warnings
from collections.abc import Iterator
from pathlib import Path

import keyring
import pytest
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError

from tests.agent_loops import closed_loops
from tests.network import no_outside_connections, stay_on_this_computer

# Test hermeticity: no test may call a real server. One of them sent a message to a model
# provider, and Hachi's own handling of the refusal let it pass (BB-645).
stay_on_this_computer()

# Test hermeticity: hachi.cli.main merges <cwd>/.env and the config-dir .env into
# os.environ at IMPORT time. During a full pytest run that pulls the developer's
# real provider keys (ANTHROPIC_API_KEY, etc.) into the process, which flips
# import-time skipif guards on live-gateway tests (flaky, order-dependent
# failures) and leaks real secrets into the test process. Disable the autoload
# before any test module imports hachi.cli.main. Export
# HACHI_DISABLE_DOTENV_AUTOLOAD=0 to opt back in for a local debugging run.
os.environ.setdefault("HACHI_DISABLE_DOTENV_AUTOLOAD", "1")

# Gateway tests that do not exercise authentication must opt into an unauthenticated
# app explicitly. Tests for the default auth posture clear this value with monkeypatch.
os.environ.setdefault("HACHI_GATEWAY_ALLOW_UNAUTHENTICATED", "1")

# Test hermeticity: HACHI_SECRET_STORE selects the secret-store backend. Pin it to
# the default so a developer who exported it does not change which store the suite
# exercises; a test that wants the .env backend sets it with monkeypatch.setenv.
os.environ["HACHI_SECRET_STORE"] = ""

# Test hermeticity: Rich reads COLUMNS when a module creates its console, and then ignores
# the width that a test sets. The parallel workers in CI start with COLUMNS=80.
for _name in ("COLUMNS", "LINES"):
    os.environ.pop(_name, None)


class _MemoryKeyring(KeyringBackend):
    """A keyring that lives in this process, in place of the developer's own.

    Redirecting HOME does not move the OS keyring, so a test that saved a key
    replaced the real one (BB-333).
    """

    priority = 1.0  # type: ignore[assignment]  # keyring types it as a class property

    def __init__(self) -> None:
        super().__init__()
        self.saved: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.saved.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.saved[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if self.saved.pop((service, username), None) is None:
            raise PasswordDeleteError(username)


_MEMORY_KEYRING = _MemoryKeyring()
keyring.set_keyring(_MEMORY_KEYRING)
# A process that a test starts gets no keyring, so it falls back to the .env file.
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"

# Test hermeticity: no test may write to the developer's REAL Hachi config dir.
# Several tests reach get_hachi_paths() / ensure_workspace() without passing
# explicit paths, so a plain `uv run pytest` used to create and mutate
# ~/Library/Application Support/hachi (settings.toml, sessions.db,
# device-permissions.og), so running the suite silently overwrote the
# config of a Hachi the developer had actually installed and set up. Redirect
# HOME (and the XDG dirs platformdirs consults on Linux) to a throwaway tree
# before any hachi module is imported, because module-level constants such as
# permissions._HOME are captured at import time.
# Set HACHI_PYTEST_REAL_HOME=1 to opt out (e.g. to debug against real state).
# Path.home() reads HOME on POSIX and USERPROFILE on Windows, where HOME is often unset.
# One list for the process hermetic home and for tests that need their own home.
_HACHI_HOME_ENV_DIRS: tuple[tuple[str, str | None], ...] = (
    ("HOME", None),
    ("XDG_CONFIG_HOME", ".config"),
    ("XDG_DATA_HOME", ".local/share"),
    ("XDG_CACHE_HOME", ".cache"),
    ("XDG_STATE_HOME", ".local/state"),
)
# Windows ignores HOME: Path.home() reads USERPROFILE, and platformdirs asks the
# shell for the AppData folders. platformdirs honors its WIN_PD_OVERRIDE_*
# variables first, so set those rather than APPDATA and LOCALAPPDATA, which
# tools such as uv also use for their caches.
_HACHI_HOME_WINDOWS_ENV_DIRS: tuple[tuple[str, str | None], ...] = (
    ("USERPROFILE", None),
    ("WIN_PD_OVERRIDE_APPDATA", os.path.join("AppData", "Roaming")),
    ("WIN_PD_OVERRIDE_LOCAL_APPDATA", os.path.join("AppData", "Local")),
)


def pytest_warning_recorded(warning_message: warnings.WarningMessage) -> None:
    """Let go of the object that a warning is about (BB-985).

    pytest keeps every warning until the end. One about a database that nobody closed would keep
    that database too, so its files would stay open during all later tests.
    """
    warning_message.source = None


def _hachi_home_env_pairs(home: str) -> list[tuple[str, str]]:
    """Map a home directory onto the same env vars the suite hermetic home uses."""
    dirs = _HACHI_HOME_ENV_DIRS
    if os.name == "nt":
        dirs = (*dirs, *_HACHI_HOME_WINDOWS_ENV_DIRS)
    pairs: list[tuple[str, str]] = []
    for var, sub in dirs:
        target = home if sub is None else os.path.join(home, sub)
        pairs.append((var, target))
    return pairs


def _hermetic_home_parent() -> str | None:
    """Return where to create the suite's home, or None for the default temp folder.

    Nobody's home is inside /tmp, but on Linux the default temp folder is /tmp. A command
    on /tmp would then also reach the home's blocked folders, and be refused for that.
    """
    in_tmp = Path(tempfile.gettempdir()).resolve().is_relative_to(Path("/tmp").resolve())
    return "/var/tmp" if in_tmp and os.access("/var/tmp", os.W_OK) else None


_REAL_HOME = str(Path.home())
if os.environ.get("HACHI_PYTEST_REAL_HOME") != "1":
    _HERMETIC_HOME = tempfile.mkdtemp(prefix="hachi-pytest-home-", dir=_hermetic_home_parent())
    for _var, _target in _hachi_home_env_pairs(_HERMETIC_HOME):
        os.makedirs(_target, exist_ok=True)
        os.environ[_var] = _target
    # Keep the real home reachable for the regression guard below. atexit runs
    # after pytest's own shutdown, so open file handles are already closed.
    os.environ["HACHI_PYTEST_REAL_HOME"] = _REAL_HOME
    atexit.register(shutil.rmtree, _HERMETIC_HOME, True)

# Cockpit/live-gateway tests boot a real in-process uvicorn + orchestrator and POST
# /sessions, which does heavy synchronous skill-engine and memory init. On a cold
# Windows process (uncached imports) or under full-suite load, that can exceed
# GatewayClient's 15s default and raise a transport timeout: the deterministic-looking
# "cockpit flakiness". Grant a generous client timeout for the test process so session
# creation reliably completes. Production keeps the 15s default (this only sets the
# env override).
os.environ.setdefault("HACHI_GATEWAY_CLIENT_TIMEOUT", "90")


@pytest.fixture
def isolated_hachi_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point this test's Hachi folders at tmp_path, not the suite's process home.

    Tests in one worker share that process home, so a fact one test adds is
    still there for the next unless this fixture runs.
    """
    home = tmp_path / "home"
    home.mkdir()
    for var, target in _hachi_home_env_pairs(str(home)):
        Path(target).mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(var, target)
    return home


@pytest.fixture()
def anthropic_test_key(monkeypatch) -> str:
    """Set a placeholder ``ANTHROPIC_API_KEY`` for tests that must *build* a client.

    The suite deliberately runs without real credentials, and ``AnthropicClient``
    raises ``ValueError`` when no key resolves. Other code depends on that fail-fast (boot uses
    it to fall back to the primary model, and ``_make_boot_client`` uses it to decide
    it must install a placeholder client). Tests that exercise a code path *past*
    credential resolution opt in to this fixture explicitly rather than by default,
    so the keyless path stays the default condition under test.
    """
    key = "sk-ant-test-placeholder-not-a-real-key"
    monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    return key


@pytest.fixture(autouse=True)
def _reset_process_shared_services() -> None:  # type: ignore[return]
    """Clear the shared services and the active gateway of an earlier test before each test.

    Runs before the test body (setup phase). Each test that boots a runtime shuts
    it down in its own teardown (runtime.shutdown() + server.stop()).
    """
    try:
        from hachi.cli.gateway_runtime import set_active_runtime
        from hachi.gateway.shared_services import ProcessSharedServices

        ProcessSharedServices.clear()
        set_active_runtime(None)  # A gateway that is still open would carry on this test's tasks.
    except ImportError:
        # Package not yet importable (e.g. missing dependency in partial CI env).
        pass
    yield  # run the test
    # No post-test cleanup here: _flush_shared_services_at_session_end handles WAL flush.


@pytest.fixture(autouse=True)
def _no_outside_connections() -> Iterator[None]:
    """Fail a test that tries to reach another computer or to open the browser."""
    with no_outside_connections():
        yield


@pytest.fixture(autouse=True)
def _closed_agent_loops() -> Iterator[None]:
    """Close the agent loops that a test leaves open, so no later test finds their threads."""
    with closed_loops():
        yield


@pytest.fixture(autouse=True)
def _empty_keyring() -> None:
    """Start each test with no saved secrets."""
    _MEMORY_KEYRING.saved.clear()


@pytest.fixture(autouse=True)
def _restore_os_environ():  # type: ignore[no-untyped-def]
    """Snapshot os.environ before each test and restore it after.

    Tests occasionally mutate os.environ directly (or trigger production code
    that writes HACHI_* vars), and
    pytest's monkeypatch only undoes vars IT set. Without this, a leaked var
    (e.g. HACHI_SMTP_PORT='value-for-...') pollutes later tests and makes the
    full-suite gate order-dependent. Diff-based restore (no clear()) avoids a
    window where concurrent in-process-gateway threads observe an empty env.
    """
    snapshot = dict(os.environ)
    yield
    # Remove keys the test added that weren't present before.
    for key in list(os.environ.keys()):
        if key not in snapshot:
            del os.environ[key]
    # Restore keys that were changed or deleted during the test.
    for key, value in snapshot.items():
        if os.environ.get(key) != value:
            os.environ[key] = value


@pytest.fixture(autouse=True)
def _restore_stop_signals() -> Iterator[None]:
    """Give Ctrl+C and the other stop signals back to pytest after each test.

    A command that a test runs in this process takes them over (BB-551). Without this, Ctrl+C
    would end the test run at once, without a summary.
    """
    numbers = [getattr(signal, name, None) for name in ("SIGINT", "SIGTERM", "SIGHUP")]
    before = {number: signal.getsignal(number) for number in numbers if number is not None}
    yield
    for number, handler in before.items():
        if handler is not None and signal.getsignal(number) is not handler:
            signal.signal(number, handler)


@pytest.fixture(autouse=True, scope="session")
def _flush_shared_services_at_session_end() -> None:  # type: ignore[return]
    """Drop every ProcessSharedServices singleton once after all tests complete."""
    yield  # run all tests first
    try:
        from hachi.gateway.shared_services import ProcessSharedServices

        ProcessSharedServices.shutdown_all()
    except Exception:
        pass
