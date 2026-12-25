"""Background model calls count toward the daily spend and stay under the caps (BB-1368).

Each test boots a real session or runs a real job against a model server on this machine,
and reads what was spent from the ledger that ``/spend`` and the daily cap use.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

import pytest

from hachi.core.llm import Message, today_utc_str
from hachi.core.runtime.job_handlers import handle_extract_fact
from hachi.core.sessions import SessionStore
from hachi.gateway.orchestrator import AgentSession
from hachi.jobs import JobStatus, SQLiteJobQueue
from tests.integration.model_server import EXCHANGE, SECRET, ModelServer, configure

Boot = Callable[[], AgentSession]
PRICE_OF_A_CALL = 0.0125  # 1,000 tokens each way on gpt-4o
PRICED = ("openai-compatible", "gpt-4o")
UNFINISHED = {JobStatus.PENDING, JobStatus.RUNNING}


def _spent_today() -> float:
    store = SessionStore()
    spent = store.get_daily_spend(today_utc_str())
    store.shutdown()
    return spent


def _spend(usd: float) -> None:
    """Record what other sessions spent today."""
    store = SessionStore()
    store.record_daily_cost(today_utc_str(), usd)
    store.shutdown()


def _finish_jobs() -> None:
    """Wait until every background job has run."""
    queue = SQLiteJobQueue(recover=False)
    deadline = time.monotonic() + 30
    while any(job.status in UNFINISHED for job in queue.get_recent_jobs()):
        assert time.monotonic() < deadline, "the background jobs did not finish"
        time.sleep(0.05)
    queue.shutdown()


def _drop_old_messages(session: AgentSession) -> None:
    """Fill the conversation until its oldest messages are summarized."""
    for n in range(240):
        session.memory.add_message(Message(role=("user", "assistant")[n % 2], content=f"m{n}"))
    session.memory.prepare_for_turn()
    _finish_jobs()


def _kinds(server: ModelServer) -> list[str]:
    """Name what each request to *server* was for."""
    marks = {
        "short, specific title": "title",
        "extract_memory_nodes": "facts",
        "Summarize this dropped": "summary",
    }
    return sorted(
        next((kind for mark, kind in marks.items() if mark in request["body"]), "chat")
        for request in server.requests
    )


@pytest.mark.usefixtures("decoy")
def test_the_title_of_a_one_turn_session_counts_toward_the_daily_spend(
    chosen: ModelServer, boot: Boot
) -> None:
    """BB-1368: the title was counted by the next turn, and a session can have only one."""
    configure(chosen, *PRICED)

    boot().chat(f"Please remember this. {SECRET}")
    _finish_jobs()

    assert _kinds(chosen) == ["chat", "facts", "title"]
    assert _spent_today() == pytest.approx(3 * PRICE_OF_A_CALL)
    store = SessionStore()
    session = store.get_session(store.get_latest_session_id() or "")
    store.shutdown()
    assert session is not None
    assert session["total_cost_usd"] == pytest.approx(2 * PRICE_OF_A_CALL)  # chat and title


@pytest.mark.usefixtures("decoy")
def test_each_call_counts_once(chosen: ModelServer, boot: Boot) -> None:
    """BB-1368: counting the title at once must not count it again with the next turn."""
    configure(chosen, *PRICED)
    session = boot()

    for _turn in range(3):
        session.chat(f"Please remember this. {SECRET}")
        _finish_jobs()

    assert _spent_today() == pytest.approx(len(chosen.requests) * PRICE_OF_A_CALL)


@pytest.mark.usefixtures("decoy")
def test_a_title_whose_answer_breaks_off_is_counted(chosen: ModelServer, boot: Boot) -> None:
    """BB-569: only a title that arrived was counted."""
    configure(chosen, *PRICED)
    chosen.cuts_off = "short, specific title"

    boot().chat(f"Please remember this. {SECRET}")
    _finish_jobs()

    assert _kinds(chosen) == ["chat", "facts", "title"]
    assert 0.0001 < _spent_today() - 2 * PRICE_OF_A_CALL < PRICE_OF_A_CALL


@pytest.mark.usefixtures("decoy")
def test_facts_whose_answer_breaks_off_are_counted(chosen: ModelServer) -> None:
    """BB-569: each try of the job was paid for, and only one that arrived was counted."""
    configure(chosen, *PRICED)
    chosen.cuts_off = "extract_memory_nodes"

    assert handle_extract_fact(session_id="s1", text=EXCHANGE).startswith("error")

    assert _kinds(chosen) == ["facts"]
    assert 0.0001 < _spent_today() < PRICE_OF_A_CALL


@pytest.mark.usefixtures("decoy")
def test_a_summary_counts_toward_the_daily_spend(chosen: ModelServer, boot: Boot) -> None:
    """BB-1368: nothing recorded what a conversation summary cost."""
    configure(chosen, *PRICED)

    _drop_old_messages(boot())

    assert _kinds(chosen) == ["summary"]
    assert _spent_today() == pytest.approx(PRICE_OF_A_CALL)


@pytest.mark.usefixtures("decoy")
@pytest.mark.parametrize("spent", [1.0, 0.99], ids=["reached", "would-be-crossed"])
def test_a_session_sends_nothing_past_the_daily_cap(
    chosen: ModelServer, boot: Boot, caplog: pytest.LogCaptureFixture, spent: float
) -> None:
    """BB-1368: summaries and facts were sent, and paid for, after the cap was reached."""
    configure(chosen, *PRICED, more="[limits]\nmax_daily_cost_usd = 1.0\n")
    _spend(spent)
    session = boot()

    with caplog.at_level(logging.WARNING):
        session.chat(f"Please remember this. {SECRET}")
        _drop_old_messages(session)

    assert chosen.requests == []
    skipped = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Skipped")]
    assert any("summary" in line for line in skipped)
    assert all("limits.max_daily_cost_usd" in line for line in skipped)
    assert SECRET not in "".join(skipped)


@pytest.mark.usefixtures("decoy")
def test_a_title_is_not_sent_past_the_daily_cap(
    chosen: ModelServer, boot: Boot, caplog: pytest.LogCaptureFixture
) -> None:
    """BB-1368: the chat model has no price here, so only the title could cross the cap."""
    configure(
        chosen,
        "openai-compatible",
        "a-model-without-a-price",
        more="[limits]\nmax_daily_cost_usd = 1.0\n"
        '[routing.capabilities]\ntitle_generation = ["gpt-4o"]\n'
        '[providers.second]\nkind = "openai-compatible"\nmodel = "gpt-4o"\n'
        f'base_url = "{chosen.url}/v1"\napi_key_env = "CHOSEN_KEY"\n',
    )
    _spend(0.99)
    session = boot()

    with caplog.at_level(logging.WARNING):
        session.chat(f"Please remember this. {SECRET}")
        _finish_jobs()

    assert _kinds(chosen) == ["chat", "facts"]
    assert any(r.getMessage().startswith("Skipped a session title") for r in caplog.records)


@pytest.mark.usefixtures("decoy")
def test_a_summary_is_not_sent_past_the_session_cap(chosen: ModelServer, boot: Boot) -> None:
    configure(chosen, *PRICED, more="[limits]\nmax_session_tokens = 4000\n")

    _drop_old_messages(boot())  # the call may use 8,192 tokens of output

    assert chosen.requests == []


@pytest.mark.usefixtures("decoy")
@pytest.mark.parametrize("spent", [1.0, 0.99], ids=["reached", "would-be-crossed"])
@pytest.mark.parametrize("source", ["settings", "environment"])
def test_facts_are_not_extracted_past_the_daily_cap(
    chosen: ModelServer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    source: str,
    spent: float,
) -> None:
    """BB-1368: extraction runs in a job of its own, which knew nothing about the caps."""
    limits = "[limits]\nmax_daily_cost_usd = 1.0\n"
    configure(chosen, *PRICED, more=limits if source == "settings" else "")
    if source == "environment":
        monkeypatch.setenv("HACHI_MAX_DAILY_COST_USD", "1.0")
    _spend(spent)

    with caplog.at_level(logging.WARNING):
        result = handle_extract_fact(session_id="s1", text=EXCHANGE)

    assert result == "skipped:spend_cap"
    assert chosen.requests == []
    [line] = [r.getMessage() for r in caplog.records]
    assert "limits.max_daily_cost_usd" in line
    assert SECRET not in line


@pytest.mark.usefixtures("decoy")
def test_no_facts_are_extracted_while_a_cap_in_the_environment_is_unreadable(
    chosen: ModelServer, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """BB-373: the job read a cap that isn't a number as no cap, and sent the call."""
    configure(chosen, *PRICED)
    monkeypatch.setenv("HACHI_MAX_DAILY_COST_USD", "five")

    with caplog.at_level(logging.WARNING):
        result = handle_extract_fact(session_id="s1", text=EXCHANGE)

    assert not result.startswith("extracted")
    assert chosen.requests == []
    [line] = [r.getMessage() for r in caplog.records]
    assert "HACHI_MAX_DAILY_COST_USD" in line


@pytest.mark.usefixtures("decoy")
@pytest.mark.parametrize("limit", ["max_session_cost_usd = 0.5", "max_session_tokens = 9000"])
def test_facts_are_not_extracted_past_the_sessions_cap(chosen: ModelServer, limit: str) -> None:
    configure(chosen, *PRICED, more=f"[limits]\n{limit}\n")
    store = SessionStore()
    full, fresh = store.start_session("gpt-4o"), store.start_session("gpt-4o")
    store.record_session_cost(full, 9_000, 0.5)
    store.shutdown()

    assert handle_extract_fact(session_id=full, text=EXCHANGE) == "skipped:spend_cap"
    assert chosen.requests == []
    assert handle_extract_fact(session_id=fresh, text=EXCHANGE) == "extracted_typed:1"


@pytest.mark.usefixtures("decoy")
def test_background_calls_run_while_the_caps_have_room(chosen: ModelServer, boot: Boot) -> None:
    configure(chosen, *PRICED, more="[limits]\nmax_daily_cost_usd = 5\nmax_session_cost_usd = 5\n")
    session = boot()

    session.chat(f"Please remember this. {SECRET}")
    _drop_old_messages(session)

    assert _kinds(chosen) == ["chat", "facts", "summary", "title"]
