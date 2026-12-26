"""Hachi ends its sessions in order when a service manager or a closing terminal stops it.

Each test runs the real command in a process of its own.
"""

from __future__ import annotations

import contextlib
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from hachi.cli.gateway_server import _wait_until_interrupted
from hachi.cli.stop_signals import ignore_repeats, stop_as_with_ctrl_c
from hachi.core.config import get_hachi_paths, save_permission_tier
from hachi.jobs.scheduler import Scheduler, ScheduleStore
from tests.integration.gateway_restarts import sql
from tests.integration.mcp_server import running_mcp_server
from tests.integration.model_server import ModelServer, configure

if sys.platform == "win32":
    pytest.skip("Windows ends a process without a signal", allow_module_level=True)

import pty
import termios

TOKEN = "token-of-the-test"
STOPS = [signal.SIGTERM, signal.SIGHUP]


@pytest.fixture(autouse=True)
def _the_usual_signals() -> Iterator[None]:
    """Programs that a test starts get every signal, even if the tests run in the background.

    `nohup` ignores SIGHUP, and a shell script ignores Ctrl+C for what it starts with `&`.
    """
    closed = signal.signal(signal.SIGHUP, signal.SIG_DFL)
    interrupted = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGHUP, closed)
    signal.signal(signal.SIGINT, interrupted)


@pytest.fixture
def start(
    decoy: ModelServer, chosen: ModelServer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[Callable[..., subprocess.Popen[bytes]]]:
    """Return a function that starts a command of Hachi, which ends with the test.

    If a program without a terminal didn't end, the test's report shows what its threads did.
    """
    configure(chosen, "openai-compatible", "own-model")
    monkeypatch.setenv("HACHI_GATEWAY_API_TOKEN", TOKEN)
    running: list[subprocess.Popen[bytes]] = []
    errors = tmp_path / "errors.txt"

    def _start(*arguments: str, terminal: int | None = None) -> subprocess.Popen[bytes]:
        command = [sys.executable, "-X", "faulthandler", "-m", "hachi.cli.main", *arguments]
        output = subprocess.DEVNULL if terminal is None else terminal
        with errors.open("ab") as file:
            running.append(
                subprocess.Popen(
                    command,
                    stdin=output,
                    stdout=output,
                    stderr=file if terminal is None else terminal,
                    start_new_session=True,
                )
            )
        return running[-1]

    yield _start
    for process in running:
        if process.poll() is None:
            process.send_signal(signal.SIGABRT)  # Python writes what each thread does, and ends.
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=5)
            print(errors.read_text("utf-8", errors="replace"))
        process.kill()
        process.wait()


@pytest.fixture
def slow_tool(
    start: Callable[..., subprocess.Popen[bytes]], chosen: ModelServer
) -> Iterator[threading.Event]:
    """Offer ``shop_read_item``, which answers after the test, and tell when it is called."""
    is_called, is_over = threading.Event(), threading.Event()

    def _wait() -> None:
        is_called.set()
        is_over.wait()

    with running_mcp_server() as server:
        server.during_call = _wait
        shop = f'[mcp_servers.shop]\ntransport = "http"\nurl = "{server.url}"\n'
        allowed = "[permissions.ask_before]\nnetwork_egress = false\n"
        configure(chosen, "openai-compatible", "own-model", shop + allowed)
        yield is_called
        is_over.set()


class _Screen:
    """Reads what a program draws on its terminal, so the program never waits for a reader."""

    def __init__(self, terminal: int) -> None:
        self._terminal = terminal
        self._drawn = b""
        self._is_closing = threading.Event()
        self._reader = threading.Thread(target=self._read)
        self._reader.start()

    def _read(self) -> None:
        while not self._is_closing.is_set():
            if select.select([self._terminal], [], [], 0.05)[0]:
                self._drawn += os.read(self._terminal, 65536)

    def wait_for(self, text: str) -> None:
        _wait_for(lambda: text.encode() in self._drawn)

    def is_as_before(self) -> bool:
        """Return whether the program left the second screen it draws on, if it used one."""
        return self._drawn.count(b"\x1b[?1049h") == self._drawn.count(b"\x1b[?1049l")

    def close(self) -> None:
        if not self._is_closing.is_set():
            self._is_closing.set()
            self._reader.join()
            os.close(self._terminal)


def _wait_for(ready: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 60
    while not ready():
        assert time.monotonic() < deadline, "it never happened"
        time.sleep(0.05)


def _ends() -> list[object]:
    """Return when each session ended, or None for one that is still open."""
    return [ended for (ended,) in sql("SELECT ended_at FROM sessions")]


def _digests() -> list[Path]:
    return list((get_hachi_paths().memory_dir / "journal").glob("*.og"))


def _free_port() -> int:
    server = ModelServer()  # It asks the system for a free port.
    server.server_close()
    return server.server_port


@contextlib.contextmanager
def _service(
    start: Callable[..., subprocess.Popen[bytes]], *command: str
) -> Iterator[tuple[subprocess.Popen[bytes], Callable[[], httpx.Response]]]:
    """Start a service of Hachi, and give a function that sends it a message."""
    port = _free_port()
    process = start(*command, "--port", str(port))
    gateway = httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        headers={"Authorization": f"Bearer {TOKEN}"},
        timeout=60,
        trust_env=False,
    )

    def _is_up() -> bool:
        try:
            return gateway.get("/health").status_code == 200
        except httpx.HTTPError:
            return False

    with gateway:
        _wait_for(_is_up)
        opened = gateway.post(
            "/sessions", json={"client_id": "t", "surface": "web", "protocol_version": "1.0"}
        )
        assert opened.is_success, opened.text
        messages = f"/sessions/{opened.json()['session_id']}/messages"
        yield process, lambda: gateway.post(messages, json={"prompt": "Deploy on Thursdays."})


def _serve_one_message(
    start: Callable[..., subprocess.Popen[bytes]], *command: str
) -> subprocess.Popen[bytes]:
    """Start a service of Hachi, and return it after it answered one message."""
    with _service(start, *command) as (process, send):
        send()
    return process


@pytest.mark.parametrize("stop", STOPS)
@pytest.mark.parametrize("command", [["serve", "--no-frontend"], ["gateway", "--runtime"]])
def test_a_service_that_is_stopped_ends_its_sessions(
    start: Callable[..., subprocess.Popen[bytes]], command: list[str], stop: signal.Signals
) -> None:
    """BB-539: the process died at once, so the conversation got no digest."""
    process = _serve_one_message(start, *command)

    process.send_signal(stop)

    assert process.wait(timeout=30) == 0
    _assert_ended_with_a_digest()


@pytest.mark.parametrize("seconds_between", [0.0005, 0.02])
@pytest.mark.parametrize(
    ("first", "second"),
    [
        (signal.SIGINT, signal.SIGTERM),
        (signal.SIGINT, signal.SIGINT),
        (signal.SIGTERM, signal.SIGINT),
    ],
)
def test_ctrl_c_with_another_stop_does_not_cut_the_end_short(
    start: Callable[..., subprocess.Popen[bytes]],
    first: signal.Signals,
    second: signal.Signals,
    seconds_between: float,
) -> None:
    """BB-551: a process manager passes Ctrl+C on, and sends SIGTERM right behind it."""
    process = _serve_one_message(start, "serve", "--no-frontend")

    process.send_signal(first)
    time.sleep(seconds_between)
    process.send_signal(second)

    assert process.wait(timeout=30) == 0
    _assert_ended_with_a_digest()


def _has_logged_a_turn() -> bool:
    return bool(sql("SELECT 1 FROM interaction_log"))


class _Chat:
    """A program of Hachi on a terminal of its own, after it got one message."""

    def __init__(
        self,
        start: Callable[..., subprocess.Popen[bytes]],
        prompt: str,
        *arguments: str,
        ready: Callable[[], bool] = _has_logged_a_turn,
    ) -> None:
        self.terminal, theirs = pty.openpty()
        termios.tcsetwinsize(theirs, (40, 120))
        self.screen = _Screen(self.terminal)
        self.process = start("run", *arguments, terminal=theirs)
        os.close(theirs)
        self.screen.wait_for(prompt)
        os.write(self.terminal, b"Deploy on Thursdays.\r")
        _wait_for(ready)


@pytest.fixture(params=[("ready when you are",), ("You", "--repl")], ids=["whole screen", "lines"])
def chat(
    request: pytest.FixtureRequest,
    start: Callable[..., subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[_Chat]:
    monkeypatch.setenv("TERM", "xterm-256color")
    chat = _Chat(start, *request.param)
    yield chat
    chat.screen.close()


def _assert_ended_with_a_digest() -> None:
    assert "Deploy on Thursdays." in _digests()[0].read_text(encoding="utf-8")
    [ended] = _ends()
    assert ended


# After a moment, Textual has more to draw than a closed terminal takes.
@pytest.mark.parametrize("seconds_later", [0, 2])
def test_a_terminal_that_closes_ends_the_session(chat: _Chat, seconds_later: int) -> None:
    """BB-539: closing the window left the conversation open, and without a digest."""
    chat.screen.close()
    with contextlib.suppress(subprocess.TimeoutExpired):
        chat.process.wait(timeout=seconds_later)
    chat.process.send_signal(signal.SIGHUP)

    chat.process.wait(timeout=30)

    _assert_ended_with_a_digest()


@pytest.mark.parametrize("stop", STOPS)
@pytest.mark.parametrize("seconds_between", [0.0005, 0.02, 0.1])
def test_a_second_signal_does_not_cut_the_end_short(
    chat: _Chat, stop: signal.Signals, seconds_between: float
) -> None:
    """BB-547: zsh sends SIGHUP twice, and the second one ended Hachi before the digest."""
    chat.process.send_signal(stop)
    time.sleep(seconds_between)
    chat.process.send_signal(stop)

    chat.process.wait(timeout=30)

    _assert_ended_with_a_digest()


def test_a_terminal_that_stays_open_is_usable_after_a_stop(chat: _Chat) -> None:
    chat.process.send_signal(signal.SIGTERM)

    chat.process.wait(timeout=30)

    _assert_ended_with_a_digest()
    assert chat.screen.is_as_before()


@pytest.mark.parametrize("chat", [("You", "--repl")], indirect=True, ids=["lines"])
def test_the_end_of_the_input_ends_the_session(chat: _Chat) -> None:
    """BB-540: Ctrl+D printed the same error without end."""
    os.write(chat.terminal, b"\x04")

    assert chat.process.wait(timeout=30) == 0

    _assert_ended_with_a_digest()


@pytest.mark.parametrize("stop", [*STOPS, signal.SIGINT])
def test_a_window_that_closes_after_the_exit_does_not_cut_it_short(
    start: Callable[..., subprocess.Popen[bytes]], chosen: ModelServer, stop: signal.Signals
) -> None:
    """BB-551: the digest was lost if the window closed while Hachi was already ending."""
    is_saving = threading.Event()

    def _save_slowly() -> None:
        is_saving.set()
        time.sleep(3)  # Hachi waits for it at the end.

    chosen.before_facts = _save_slowly
    chat = _Chat(start, "You", "--repl")
    assert is_saving.wait(30)
    os.write(chat.terminal, b"exit\r")
    chat.screen.wait_for("Shutting down")
    time.sleep(0.3)

    chat.process.send_signal(stop)

    chat.process.wait(timeout=30)
    chat.screen.close()
    _assert_ended_with_a_digest()


def test_a_single_task_that_runs_out_of_time_ends_its_session(
    start: Callable[..., subprocess.Popen[bytes]], chosen: ModelServer
) -> None:
    """BB-539: ``timeout 60 hachi run "..."`` sends SIGTERM."""
    asked, release = threading.Event(), threading.Event()

    def _keep_waiting() -> None:
        asked.set()
        release.wait(60)

    chosen.during_answer = _keep_waiting
    process = start("run", "Deploy on Thursdays.")
    assert asked.wait(60)

    process.send_signal(signal.SIGTERM)

    try:
        assert process.wait(timeout=30) != 0
    finally:
        release.set()
    [ended] = _ends()
    assert ended


@pytest.fixture
def has_begun(chosen: ModelServer) -> Iterator[threading.Event]:
    """The model sends the start of its answer, sets this event, and never sends the rest."""
    begun, released = threading.Event(), threading.Event()

    def _keep_waiting() -> None:
        begun.set()
        released.wait(60)

    chosen.during_answer = _keep_waiting
    yield begun
    released.set()


def _assert_kept_the_unfinished_turn() -> None:
    [ended] = _ends()
    assert ended
    [question, answer] = sql("SELECT role, content FROM messages ORDER BY rowid")
    assert question == ("user", "Deploy on Thursdays.")
    assert answer == ("assistant", "[CANCELLED] Noted.")
    [(tokens,)] = sql("SELECT total_tokens FROM sessions")
    assert tokens > 0


@pytest.mark.parametrize("stop", [*STOPS, signal.SIGINT])
def test_a_single_task_that_is_stopped_keeps_what_it_has(
    start: Callable[..., subprocess.Popen[bytes]], has_begun: threading.Event, stop: signal.Signals
) -> None:
    """BB-560: the question, the start of the answer, and the cost of the call were lost."""
    process = start("run", "Deploy on Thursdays.")
    assert has_begun.wait(60)
    time.sleep(0.3)  # The start of the answer arrives.

    process.send_signal(stop)

    assert process.wait(timeout=30) == 130
    _assert_kept_the_unfinished_turn()
    _assert_ended_with_a_digest()


@pytest.mark.parametrize("stop", [*STOPS, signal.SIGINT])
@pytest.mark.parametrize("arguments", [("ready when you are",), ("You", "--repl")])
def test_a_chat_that_is_stopped_during_an_answer_keeps_what_it_has(
    start: Callable[..., subprocess.Popen[bytes]],
    has_begun: threading.Event,
    monkeypatch: pytest.MonkeyPatch,
    arguments: tuple[str, ...],
    stop: signal.Signals,
) -> None:
    """BB-560: after a restart, "continue" knew nothing about the answer on the screen."""
    monkeypatch.setenv("TERM", "xterm-256color")
    chat = _Chat(start, *arguments, ready=has_begun.is_set)
    with contextlib.closing(chat.screen) as screen:
        screen.wait_for("Noted.")

        chat.process.send_signal(stop)

        chat.process.wait(timeout=30)
    _assert_kept_the_unfinished_turn()
    _assert_ended_with_a_digest()


@pytest.mark.parametrize("stop", [*STOPS, signal.SIGINT])
@pytest.mark.parametrize("command", [["serve", "--no-frontend"], ["gateway", "--runtime"]])
def test_a_service_that_is_stopped_during_an_answer_keeps_what_it_has(
    start: Callable[..., subprocess.Popen[bytes]],
    has_begun: threading.Event,
    command: list[str],
    stop: signal.Signals,
) -> None:
    """BB-560: the turn was lost, and the program that waited for it got an error."""
    replies: list[httpx.Response] = []
    with _service(start, *command) as (process, send):
        sender = threading.Thread(target=lambda: replies.append(send()))
        sender.start()
        assert has_begun.wait(60)
        time.sleep(0.3)  # The start of the answer arrives.

        process.send_signal(stop)

        assert process.wait(timeout=30) == 0
        sender.join(timeout=30)
    [reply] = replies
    assert (reply.status_code, reply.json()["response"]) == (200, "[CANCELLED] Noted.")
    _assert_kept_the_unfinished_turn()
    _assert_ended_with_a_digest()


def test_a_stop_during_a_command_keeps_the_question_and_what_it_cost(
    start: Callable[..., subprocess.Popen[bytes]], chosen: ModelServer
) -> None:
    """BB-560: the turn waits for the tool there, not for the model."""
    save_permission_tier("unrestricted")
    chosen.calls = [{"name": "run_terminal_command", "input": {"command": "sleep 5"}}]
    process = start("run", "Deploy on Thursdays.")
    chosen.wait_for("Deploy on Thursdays.")
    time.sleep(2)  # The command starts.

    process.send_signal(signal.SIGTERM)

    assert process.wait(timeout=30) == 130
    _assert_ended_with_a_digest()
    [question, answer] = sql("SELECT role, content FROM messages ORDER BY rowid")
    assert question == ("user", "Deploy on Thursdays.")
    assert answer == ("assistant", "[CANCELLED]")
    assert sql("SELECT total_tokens FROM sessions") == [(2_000,)]


def test_a_stop_during_a_scheduled_run_keeps_the_run(
    start: Callable[..., subprocess.Popen[bytes]], has_begun: threading.Event
) -> None:
    """BB-561: the run's conversation stayed open and empty, and its record named no cause."""
    past = datetime.now(UTC) - timedelta(hours=1)
    schedules = Scheduler(ScheduleStore(get_hachi_paths().schedules_file))
    names = ("first", "second")
    for name in names:
        schedules.add(
            name=name, task="Deploy on Thursdays.", kind="interval", interval_seconds=60, now=past
        )
    process = start("schedule", "run-due")
    assert has_begun.wait(60)
    time.sleep(0.3)  # The start of the answer arrives.

    process.send_signal(signal.SIGTERM)

    assert process.wait(timeout=30) == 130
    _assert_kept_the_unfinished_turn()
    records = Scheduler(ScheduleStore(get_hachi_paths().schedules_file))
    runs = {item.name: records.runs(item.schedule_id) for item in records.list_schedules()}
    [run] = runs["first"]
    assert (run.outcome, run.cost_usd is not None) == ("interrupted", True)
    assert runs["second"] == []


@pytest.mark.parametrize("stop", [*STOPS, signal.SIGINT])
@pytest.mark.parametrize("command", [["serve", "--no-frontend"], ["gateway", "--runtime"]])
def test_a_service_that_is_stopped_while_it_starts_stops(
    start: Callable[..., subprocess.Popen[bytes]], command: list[str], stop: signal.Signals
) -> None:
    """BB-563: the signal ended it at once, or left it running without anything to do."""
    port = _free_port()
    process = start(*command, "--port", str(port))

    def _is_listening() -> bool:
        with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), 1):
            return True
        return False

    _wait_for(_is_listening)  # It prints where it runs after this.

    process.send_signal(stop)

    assert process.wait(timeout=30) == 0


def test_a_running_command_ends_with_the_first_signal(
    start: Callable[..., subprocess.Popen[bytes]], chosen: ModelServer
) -> None:
    """BB-640: Hachi waited until the command had finished by itself."""
    save_permission_tier("unrestricted")
    chosen.calls = [{"name": "run_terminal_command", "input": {"command": "sleep 20"}}]
    process = start("run", "Deploy on Thursdays.")
    chosen.wait_for("Deploy on Thursdays.")
    time.sleep(2)  # The command starts.

    process.send_signal(signal.SIGTERM)

    assert process.wait(timeout=5) == 130
    _assert_ended_with_a_digest()


def test_a_running_tool_is_named_and_a_later_signal_ends_it_all(
    start: Callable[..., subprocess.Popen[bytes]], chosen: ModelServer, slow_tool: threading.Event
) -> None:
    """BB-547: Hachi waited for the tool without a word, and nothing but SIGKILL helped."""
    save_permission_tier("unrestricted")
    chosen.calls = [{"name": "shop_read_item", "input": {}}]
    terminal, theirs = pty.openpty()
    screen = _Screen(terminal)
    process = start("run", "Wait.", terminal=theirs)
    os.close(theirs)
    assert slow_tool.wait(60)

    process.send_signal(signal.SIGTERM)
    screen.wait_for("still running")
    [ended] = _ends()
    with pytest.raises(subprocess.TimeoutExpired):
        process.wait(timeout=5)
    process.send_signal(signal.SIGTERM)

    process.wait(timeout=5)
    screen.close()
    assert ended


def test_a_signal_that_the_caller_ignores_stays_ignored() -> None:
    """``nohup hachi serve`` keeps running when its terminal closes."""
    before = signal.signal(signal.SIGHUP, signal.SIG_IGN), signal.getsignal(signal.SIGTERM)
    try:
        stop_as_with_ctrl_c()
        assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, before[0])
        signal.signal(signal.SIGTERM, before[1])


@pytest.mark.parametrize("stop", [*STOPS, signal.SIGINT])
def test_a_signal_that_comes_as_the_end_begins_does_not_cut_it_short(
    stop: signal.Signals, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-1130: a chat that noticed first that its terminal had closed ended without a digest."""
    stop_as_with_ctrl_c()

    def _read_clock_as_the_signal_comes() -> float:
        monkeypatch.undo()
        signal.raise_signal(stop)
        return time.monotonic()

    monkeypatch.setattr(time, "monotonic", _read_clock_as_the_signal_comes)
    try:
        ignore_repeats()  # A command calls it first when it ends, and then saves its sessions.
    except KeyboardInterrupt:
        pytest.fail("the signal skipped the rest of the end")

    signal.raise_signal(stop)  # Any further signal is a repeat.


def test_signals_that_another_thread_gets_end_the_wait_soon() -> None:
    """BB-1131: Linux can give two signals at once to a thread that isn't the main one."""
    stop_as_with_ctrl_c()
    came: list[float] = []

    def _take_both() -> None:
        time.sleep(0.2)  # The main thread sleeps by now.
        came.append(time.monotonic())
        signal.pthread_kill(threading.get_ident(), signal.SIGINT)
        signal.pthread_kill(threading.get_ident(), signal.SIGTERM)

    main = threading.get_ident()
    rescue = threading.Timer(15, signal.pthread_kill, (main, signal.SIGINT))
    rescue.start()
    threading.Thread(target=_take_both).start()
    with pytest.raises(KeyboardInterrupt):
        _wait_until_interrupted()

    rescue.cancel()
    assert time.monotonic() - came[0] < 5
