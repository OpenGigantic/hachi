"""The setup wizard's API-key prompt reads keys itself instead of through getpass (BB-178)."""

from __future__ import annotations

import getpass
import io
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console

from hachi.cli.wizard import _menu as wizard_menu
from hachi.cli.wizard import run_guided_setup
from hachi.core.config import HachiPaths, ProviderProbeResult

posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="the masked reader is for POSIX terminals"
)


def _paths(tmp_path: Path) -> HachiPaths:
    return HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )


def _memory_secret_store(monkeypatch: pytest.MonkeyPatch, stored: dict[str, str]) -> None:
    """Point Hachi's secret store at *stored*, so no test touches the OS keyring."""
    monkeypatch.setattr(
        "hachi.core.security._secret_store.create_default_secret_store",
        lambda *_a, **_kw: SimpleNamespace(
            set=stored.__setitem__,
            get=stored.get,
            delete=lambda name: stored.pop(name, None),
        ),
    )


def _refuse_getpass(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if anything reaches getpass, which puts macOS Terminal in password mode."""

    def _no_getpass(*_a: object, **_kw: object) -> str:
        raise AssertionError("the key prompt went through getpass on an interactive terminal")

    monkeypatch.setattr(getpass, "getpass", _no_getpass)


def _run_on_pty(
    monkeypatch: pytest.MonkeyPatch, typed: bytes | None, action: Callable[[], object]
) -> tuple[dict[str, object], list[object], list[object]]:
    """Run *action* with a pseudo-terminal standing in for stdin.

    Once the reader has turned off canonical mode, a helper thread types
    *typed*, or, when *typed* is None, interrupts the action the way Ctrl+C
    does on a terminal: as SIGINT, because cbreak mode keeps `ISIG` on.
    Returns the action's outcome and the terminal attributes before and after.
    """
    import signal
    import termios

    master, slave = os.openpty()
    monkeypatch.setattr(wizard_menu, "_stdin_fd", lambda: slave)
    monkeypatch.setattr(wizard_menu, "_supports_arrow_nav", lambda: True)
    before = termios.tcgetattr(slave)
    outcome: dict[str, object] = {}
    done = threading.Event()

    def _type_when_reading() -> None:
        deadline = time.monotonic() + 10.0
        while termios.tcgetattr(slave)[3] & termios.ICANON:
            if done.is_set() or time.monotonic() > deadline:
                return
            time.sleep(0.01)
        if typed is None:
            os.kill(os.getpid(), signal.SIGINT)
        else:
            os.write(master, typed)

    typist = threading.Thread(target=_type_when_reading, daemon=True)
    typist.start()
    try:
        outcome["result"] = action()
    except BaseException as exc:  # noqa: BLE001 - the test inspects what was raised
        outcome["error"] = exc
    finally:
        done.set()
        typist.join(timeout=5.0)
        after = termios.tcgetattr(slave)
        os.close(master)
        os.close(slave)
    return outcome, before, after


def _guided_setup(tmp_path: Path, console: Console) -> Callable[[], object]:
    return lambda: run_guided_setup(
        console=console,
        paths=_paths(tmp_path),
        provider="anthropic",
        tier="guided",
        probe_fn=lambda **_kw: ProviderProbeResult(
            ok=True, status_code=200, latency_ms=120, message="Connected to anthropic (120ms)."
        ),
        interactive_arrows=True,
    )


@posix_only
def test_a_pasted_key_is_read_without_getpass_and_masked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-178: on a terminal, the key prompt must not put the TTY into getpass's password mode.

    The typed input holds a bracketed paste, a backspace that removes one
    character, and Enter.
    """
    _refuse_getpass(monkeypatch)
    stored: dict[str, str] = {}
    _memory_secret_store(monkeypatch, stored)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    # Step 3's allowed folders and budget cap still use ordinary visible prompts.
    answers = iter(["", ""])
    monkeypatch.setattr("rich.prompt.Prompt.ask", lambda *_a, **_kw: next(answers))
    out = io.StringIO()
    console = Console(file=out, force_terminal=False, width=100)

    typed = b"\x1b[200~sk-ant-pasted-keyX\x1b[201~\x7f\r"
    outcome, before, after = _run_on_pty(monkeypatch, typed, _guided_setup(tmp_path, console))

    assert "error" not in outcome, f"setup raised {outcome.get('error')!r}"
    assert stored.get("ANTHROPIC_API_KEY") == "sk-ant-pasted-key"
    output = out.getvalue()
    assert "*" * len("sk-ant-pasted-key") in output, "each character must echo as '*'"
    assert "sk-ant-pasted-key" not in output, "the raw key must never be echoed"
    assert "Received" in output and "17 characters" in output
    assert after == before, "the terminal attributes must be restored"


@posix_only
def test_ctrl_c_at_the_key_prompt_cancels_and_restores_the_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse_getpass(monkeypatch)
    _memory_secret_store(monkeypatch, {})
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    console = Console(file=io.StringIO(), force_terminal=False, width=100)

    outcome, before, after = _run_on_pty(monkeypatch, None, _guided_setup(tmp_path, console))

    assert isinstance(outcome.get("error"), KeyboardInterrupt)
    assert after == before, "the terminal attributes must be restored after Ctrl+C"


def test_without_a_terminal_the_key_prompt_falls_back_to_a_hidden_rich_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Piped input and Windows keep the hidden `Prompt.ask` the wizard used before."""
    stored: dict[str, str] = {}
    _memory_secret_store(monkeypatch, stored)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(wizard_menu, "_supports_arrow_nav", lambda: False)
    answers = iter(["sk-ant-piped", "", ""])
    asked: list[tuple[str, bool]] = []

    def _ask(prompt: str = "", *_a: object, **kwargs: object) -> str:
        asked.append((str(prompt), bool(kwargs.get("password"))))
        return next(answers)

    monkeypatch.setattr("rich.prompt.Prompt.ask", _ask)
    console = Console(file=io.StringIO(), force_terminal=False, width=100)

    run_guided_setup(
        console=console,
        paths=_paths(tmp_path),
        provider="anthropic",
        tier="guided",
        probe_fn=lambda **_kw: ProviderProbeResult(
            ok=True, status_code=200, latency_ms=120, message="Connected to anthropic (120ms)."
        ),
    )

    assert [hidden for prompt, hidden in asked if "Paste" in prompt] == [True]
    assert stored.get("ANTHROPIC_API_KEY") == "sk-ant-piped"
