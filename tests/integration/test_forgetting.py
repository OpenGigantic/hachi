"""What a person makes Hachi forget is gone from every file that Hachi keeps."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.gateway_runtime import set_active_runtime
from hachi.cli.main import app
from hachi.core.config import get_hachi_paths
from hachi.core.runtime.forgetting import Stores, forget_fact, open_stores
from hachi.core.runtime.store import RunStateStore
from hachi.core.sessions import ERASED
from tests.integration.gateway_restarts import OTHER_TOKEN, Gateway, run_gateway
from tests.integration.model_server import ModelServer, configure
from tests.integration.test_background_spending import _finish_jobs

# One word, because a full-text index stores the words of a text one by one.
SECRET = "quixobalt"
MESSAGE = f"My locker word is {SECRET}, please keep it in mind."
FACT = f"The user's locker word is {SECRET}."
OTHER_FACT = "The user has a dog called Bruno."


@pytest.fixture
def model(isolated_hachi_home: Path, decoy: ModelServer, chosen: ModelServer) -> ModelServer:
    """A model that repeats the secret in its answers, titles, and facts."""
    configure(chosen, "openai-compatible", "gpt-4o")
    chosen.answer = f"I will remember {SECRET}."
    chosen.title = f"Locker word {SECRET}"
    chosen.facts = _facts("locker-word", FACT)
    return chosen


@pytest.fixture
def stores(model: ModelServer) -> Iterator[Stores]:
    """What Hachi keeps in the home that the model's gateway uses."""
    with open_stores() as opened:
        yield opened


def _facts(name: str, text: str) -> dict[str, list[dict[str, str]]]:
    return {"nodes": [{"name": name, "role": "preference", "dense": text}]}


def _files_with_the_secret(home: Path) -> list[str]:
    return sorted(
        path.name
        for path in home.rglob("*")
        if path.is_file() and SECRET.encode() in path.read_bytes().lower()
    )


def _tell(gateway: Gateway, message: str = MESSAGE) -> str:
    """Tell Hachi something in a new conversation, and return the conversation's saved id."""
    session_id = gateway.open_session()
    gateway.say(session_id, message)
    _finish_jobs()
    return str(gateway.runtime._agents[session_id]._session_id)


def _fact_id(stores: Stores, text: str = FACT) -> str:
    groups = stores.memory.read_listing().groups
    return next(fact.id for group in groups for fact in group.facts if fact.text == text)


def _run(*args: str) -> str:
    result = CliRunner().invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


def test_a_deleted_conversation_leaves_only_the_facts_it_taught(
    isolated_hachi_home: Path, model: ModelServer
) -> None:
    with run_gateway() as gateway:
        saved = _tell(gateway)
    assert "sessions.db" in _files_with_the_secret(isolated_hachi_home)
    with run_gateway() as gateway:
        gateway.http.delete(f"/sessions/{saved}").raise_for_status()
        assert _files_with_the_secret(isolated_hachi_home) == ["memory_index.db", "profile.og"]
    assert _files_with_the_secret(isolated_hachi_home) == ["memory_index.db", "profile.og"]


def test_a_conversation_deleted_with_its_facts_leaves_nothing(
    isolated_hachi_home: Path, model: ModelServer
) -> None:
    with run_gateway() as gateway:
        saved = _tell(gateway)
        taught = gateway.http.get(f"/sessions/{saved}/facts").json()["items"]
        assert [fact["text"] for fact in taught] == [FACT]
        # The conversation is still open, so its agent ends first and sums it up.
        answer = gateway.http.delete(f"/sessions/{saved}", params={"with_facts": True})
        answer.raise_for_status()
        assert _files_with_the_secret(isolated_hachi_home) == []
    assert _files_with_the_secret(isolated_hachi_home) == []


def test_a_fact_that_two_conversations_taught_outlives_one_of_them(
    model: ModelServer, stores: Stores
) -> None:
    with run_gateway() as gateway:
        first, second = _tell(gateway), _tell(gateway, f"The word is still {SECRET}.")
        for saved, left in ((first, [FACT]), (second, [])):
            gateway.http.delete(f"/sessions/{saved}", params={"with_facts": True})
            groups = stores.memory.read_listing().groups
            assert [fact.text for group in groups for fact in group.facts] == left


def test_a_forgotten_fact_takes_its_message_out_of_recall(
    isolated_hachi_home: Path, model: ModelServer, stores: Stores
) -> None:
    with run_gateway() as gateway:
        saved = _tell(gateway)
        fact = gateway.http.get(f"/memory/facts/{_fact_id(stores)}/sources").json()["items"]
        assert [(source["session_id"], source["text"]) for source in fact] == [(saved, MESSAGE)]
        deleted = gateway.http.delete(f"/memory/facts/{_fact_id(stores)}").json()
        assert deleted == {"ok": True, "kept_messages": 1}
        assert stores.sessions.turns.search(SECRET, limit=5) == []
        model.requests.clear()
        _tell(gateway, "What is my locker word?")
        assert SECRET not in model.requests[0]["body"]
        messages = stores.sessions.get_session_messages(saved)
    assert MESSAGE in [message["content"] for message in messages]


def test_an_answer_that_repeated_a_forgotten_fact_does_not_bring_it_back(
    model: ModelServer, stores: Stores
) -> None:
    with run_gateway() as gateway:
        _tell(gateway)
        model.answer, model.title = f"Your locker word is {SECRET}.", "A question"
        model.facts = {"nodes": []}
        later = _tell(gateway, "What do I need to open my locker?")
        fact = f"/memory/facts/{_fact_id(stores)}"
        deleted = gateway.http.delete(fact, params={"erase_messages": True}).json()
        assert deleted == {"ok": True, "kept_messages": 1}
        assert stores.sessions.turns.search(SECRET, limit=5) == []
        model.requests.clear()
        _tell(gateway, "Say my locker word.")
        assert SECRET not in model.requests[0]["body"]
        listed = gateway.http.get("/memory/forgotten").json()["items"]
        assert [(message["session_id"], message["text"]) for message in listed] == [
            (later, "What do I need to open my locker?")
        ]
        assert gateway.http.delete("/memory/forgotten").json() == {"erased": 1}
        assert gateway.http.get("/memory/forgotten").json() == {"items": []}
        contents = [m["content"] for m in stores.sessions.get_session_messages(later)]
        assert contents == [ERASED, ERASED]


def test_a_fact_forgotten_with_its_messages_leaves_nothing(
    isolated_hachi_home: Path, model: ModelServer, stores: Stores
) -> None:
    with run_gateway() as gateway:
        saved = _tell(gateway)
        # The next conversation recalls the secret, so the log holds it once more.
        model.answer, model.title = "Yes.", "A question"
        model.facts = _facts("dog", OTHER_FACT)
        _tell(gateway, "Is my locker still free?")
        answer = gateway.http.delete(
            f"/memory/facts/{_fact_id(stores)}", params={"erase_messages": True}
        )
        assert answer.json() == {"ok": True, "kept_messages": 0}
        assert _files_with_the_secret(isolated_hachi_home) == []
        messages = stores.sessions.get_session_messages(saved)
        assert [message["content"] for message in messages] == [ERASED, ERASED]
        _fact_id(stores, OTHER_FACT)
    assert _files_with_the_secret(isolated_hachi_home) == []


_TASK = {"role": "researcher", "task": f"Find out what {SECRET} means"}


@pytest.mark.parametrize("at_once", [True, False], ids=["at once", "later"])
@pytest.mark.parametrize(
    "call",
    [
        {"name": "delegate_task", "input": _TASK},
        {"name": "delegate_parallel_tasks", "input": {"tasks": [_TASK, _TASK]}},
    ],
    ids=["one", "parallel"],
)
def test_an_erased_message_takes_the_tasks_of_its_sub_agents_with_it(
    isolated_hachi_home: Path,
    model: ModelServer,
    stores: Stores,
    call: dict[str, object],
    at_once: bool,
) -> None:
    """BB-765: `GET /subagents/reports` still said what the sub-agent was asked and answered."""
    model.answer = f"I looked it up, and {SECRET} is the word for the locker in the hall."
    with run_gateway() as gateway:
        chat = gateway.open_session()
        model.calls = [call]
        gateway.say(chat, MESSAGE)
        _finish_jobs()
        model.calls = [{"name": "delegate_task", "input": _TASK | {"task": "Find the weather"}}]
        model.answer, model.facts = "It will be sunny and warm in the whole country.", {"nodes": []}
        gateway.say(chat, "How is the weather?")
        _finish_jobs()
        assert "memory_records.db" in _files_with_the_secret(isolated_hachi_home)

        fact = f"/memory/facts/{_fact_id(stores)}"
        gateway.http.delete(fact, params={"erase_messages": at_once}).raise_for_status()
        gateway.http.delete("/memory/forgotten").raise_for_status()

        reports = gateway.http.get("/subagents/reports").text
        assert SECRET not in reports
        assert "Find the weather" in reports
        assert _files_with_the_secret(isolated_hachi_home) == []
        _fact_id(stores, f"[delegation:researcher] {model.answer}")
    assert _files_with_the_secret(isolated_hachi_home) == []


@pytest.mark.parametrize("at_once", [True, False], ids=["at once", "later"])
def test_an_erased_message_takes_the_reason_of_its_waiting_task_with_it(
    isolated_hachi_home: Path, model: ModelServer, stores: Stores, at_once: bool
) -> None:
    """BB-766: `runs.db` kept the sentence that the model wrote from the message."""

    def _wait_for(reason: str, message: str) -> None:
        model.calls = [{"name": "core_suspend_workflow", "input": {"reason": reason}}]
        gateway.say(chat, message)
        _finish_jobs()

    with run_gateway() as gateway:
        set_active_runtime(gateway.runtime)
        chat = gateway.open_session()
        _wait_for(f"Clara confirms the word {SECRET}", MESSAGE)
        model.facts = {"nodes": []}
        _wait_for("Clara is back", "Tell me when Clara is back.")
        assert any(
            name.startswith("runs.db") for name in _files_with_the_secret(isolated_hachi_home)
        )
        later, first = gateway.http.get("/runs").json()["runs"]

        fact = f"/memory/facts/{_fact_id(stores)}"
        gateway.http.delete(fact, params={"erase_messages": at_once}).raise_for_status()
        gateway.http.delete("/memory/forgotten").raise_for_status()

        assert _files_with_the_secret(isolated_hachi_home) == []
        with closing(RunStateStore()) as runs:
            reasons = {run.run_id: run.payload["reason"] for run in runs.waiting()}
        assert reasons == {first["run_id"]: "", later["run_id"]: "Clara is back"}

        # The person asked to erase a text, and not to stop the task.
        gateway.http.post(f"/runs/{first['run_id']}/wake").raise_for_status()
        _finish_jobs()
        [woken] = [
            run
            for run in gateway.http.get("/runs").json()["runs"]
            if run["run_id"] == first["run_id"]
        ]
        assert woken["status"] == "completed"
        set_active_runtime(None)


def test_the_turn_that_forgets_a_fact_does_not_teach_it_again(
    isolated_hachi_home: Path, model: ModelServer, stores: Stores
) -> None:
    with run_gateway() as gateway:
        _tell(gateway)
        call = {"name": "core_delete_user_profile", "input": {"fact_id": _fact_id(stores)}}
        model.calls = [call]
        _tell(gateway, f"Forget that my locker word is {SECRET}.")
        assert any("erase-forgotten" in request["body"] for request in model.requests)
        assert stores.memory.search(SECRET) == []
        assert stores.sessions.turns.search(SECRET, limit=5) == []
        # The turn itself names the secret, and so does the title of its conversation.
        assert gateway.http.delete("/memory/forgotten").json() == {"erased": 2}
    assert _files_with_the_secret(isolated_hachi_home) == []


def test_a_message_taken_back_while_the_model_reads_it_teaches_nothing(
    model: ModelServer, stores: Stores
) -> None:
    def _delete_the_conversation() -> None:
        newest = stores.sessions.get_recent_sessions(1)[0]
        stores.sessions.delete_session(str(newest["id"]))

    model.before_facts = _delete_the_conversation
    with run_gateway() as gateway:
        _tell(gateway)
    assert stores.memory.search(SECRET) == []


def test_a_fact_forgotten_while_the_model_reads_leaves_the_others(
    model: ModelServer, stores: Stores
) -> None:
    """BB-851: everything else that a tool had saved from the message went too."""
    facts = [MESSAGE, "The user's sister Tara plays chess in Goa."]
    saved = [{"content": fact, "category": "preference"} for fact in facts]
    model.calls = [{"name": "core_save_memory", "input": {"facts": saved}}]

    def _forget_one() -> None:
        [found] = stores.memory.search(SECRET)
        assert forget_fact(stores, str(found["id"])) is not None

    model.before_facts = _forget_one
    with run_gateway() as gateway:
        _tell(gateway, " ".join(facts))
    assert stores.memory.search(SECRET) == []
    assert stores.memory.search("sister Tara chess")


def test_a_fact_that_is_told_again_is_learned_again(model: ModelServer, stores: Stores) -> None:
    with run_gateway() as gateway:
        _tell(gateway)
        gateway.http.delete(f"/memory/facts/{_fact_id(stores)}").raise_for_status()
        _tell(gateway)
        assert _fact_id(stores)


def test_the_answer_kept_for_a_repeated_request_goes_with_the_conversation(
    isolated_hachi_home: Path, model: ModelServer
) -> None:
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        gateway.http.post(
            f"/sessions/{session_id}/messages",
            json={"prompt": MESSAGE, "idempotency_key": "once"},
        ).raise_for_status()
        _finish_jobs()
        saved = str(gateway.runtime._agents[session_id]._session_id)
        gateway.http.delete(f"/sessions/{saved}", params={"with_facts": True})
        assert _files_with_the_secret(isolated_hachi_home) == []


def test_a_conversation_deleted_while_hachi_answers_leaves_nothing(
    isolated_hachi_home: Path, model: ModelServer
) -> None:
    """BB-471: The end of the turn wrote the message and the answer down again."""
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        saved = str(gateway.runtime._agents[session_id]._session_id)

        def _delete_the_conversation() -> None:
            while SECRET not in str(gateway.events(session_id)[-1]["payload"]):
                time.sleep(0.01)
            gateway.http.delete(f"/sessions/{saved}").raise_for_status()

        model.during_answer = _delete_the_conversation
        gateway.http.post(
            f"/sessions/{session_id}/messages",
            json={"prompt": MESSAGE, "idempotency_key": "once"},
        ).raise_for_status()
        _finish_jobs()
        assert _files_with_the_secret(isolated_hachi_home) == []
    assert _files_with_the_secret(isolated_hachi_home) == []


def test_a_deleted_conversation_is_not_in_what_another_one_recalled(
    isolated_hachi_home: Path, model: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-725: the log of the other conversation's turn kept the digest of the deleted one."""
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", "1")  # So the first one rests.
    model.facts = _facts("dog", OTHER_FACT)
    with run_gateway() as gateway:
        saved = _tell(gateway)
        model.answer, model.title = "I don't know.", "A question"
        _tell(gateway, "Which locker word should you please keep in mind?")
        assert f"episode-{saved}" in _recalled()[-1]

        gateway.http.delete(f"/sessions/{saved}").raise_for_status()

    assert _files_with_the_secret(isolated_hachi_home) == []


def test_a_deletion_removes_the_digest_that_an_older_version_logged(
    isolated_hachi_home: Path, model: ModelServer, stores: Stores
) -> None:
    """BB-725: 0.4.0 logged the text of each digest that a turn recalled."""
    model.facts = _facts("dog", OTHER_FACT)
    with run_gateway() as gateway:
        saved = _tell(gateway)
        model.answer, model.title = "I don't know.", "A question"
        other = _tell(gateway, "How are you?")
        fact = "Episode: 12 of the podcast is recorded on Friday."
        kept = [
            OTHER_FACT,
            fact,
            "Episode: 1 turn(s)\n- User: How are you?\n  Agent: Fine",
            "turn:1",
        ]
        digest = (
            f"Episode: 2 turn(s)\n- User: {MESSAGE}\n  Agent: Noted.\n- User: Bye\n  Agent: Bye"
        )
        stores.sessions.log_interaction(
            session_id=other,
            turn_id="t",
            user_input="Hi",
            agent_output="Hi",
            memory_hits=[digest, *kept],
        )

        gateway.http.delete(f"/sessions/{saved}").raise_for_status()

    assert json.loads(_recalled()[-1]) == kept
    assert _files_with_the_secret(isolated_hachi_home) == []


def test_a_conversation_deleted_with_its_facts_is_not_in_what_another_one_recalled(
    isolated_hachi_home: Path, model: ModelServer, stores: Stores
) -> None:
    """BB-729: the log of the other conversation's turn kept the text of the fact."""
    with run_gateway() as gateway:
        saved = _tell(gateway)
        model.answer, model.title, model.facts = "I don't know.", "A question", {}
        other = _tell(gateway, "Which locker word should you please keep in mind?")
        stores.sessions.log_interaction(
            session_id=other,
            turn_id="t",
            user_input="Hi",
            agent_output="Hi",
            memory_hits=[OTHER_FACT, FACT],
        )

        answer = gateway.http.delete(f"/sessions/{saved}", params={"with_facts": True})
        answer.raise_for_status()

    assert json.loads(_recalled()[-1]) == [OTHER_FACT]
    assert _files_with_the_secret(isolated_hachi_home) == []


def _recalled() -> list[str]:
    """Return what each logged turn recalled, oldest first."""
    with closing(sqlite3.connect(get_hachi_paths().sessions_db)) as database:
        rows = database.execute("SELECT memory_hits FROM interaction_log ORDER BY rowid")
        return [str(hits) for (hits,) in rows]


@pytest.mark.parametrize("refused", ["DELETE ON sessions", "UPDATE OF closed_at ON sessions"])
def test_a_conversation_that_could_not_be_deleted_can_be_carried_on(
    model: ModelServer, stores: Stores, refused: str
) -> None:
    """BB-473: It stayed in the list, and every message to it was refused."""
    with run_gateway() as gateway:
        saved = _tell(gateway)
        with sqlite3.connect(get_hachi_paths().sessions_db) as database:
            database.execute(
                f"CREATE TRIGGER full BEFORE {refused}"
                " BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END"
            )
        failed = gateway.http.delete(f"/sessions/{saved}")
        with sqlite3.connect(get_hachi_paths().sessions_db) as database:
            database.execute("DROP TRIGGER full")

        assert failed.status_code == 503
        assert "disk is full" in failed.text
        gateway.say(saved, "Which word was it?")
        (request,) = [r for r in model.requests if r["stream"] and "Which word" in r["body"]]
        assert MESSAGE in request["body"]


def test_the_command_line_forgets_and_erases(
    isolated_hachi_home: Path, model: ModelServer, stores: Stores
) -> None:
    with run_gateway() as gateway:
        _tell(gateway)
    forgotten = _run("memory", "forget", _fact_id(stores), "--from", "user")
    assert "hachi memory erase-forgotten" in forgotten
    assert _files_with_the_secret(isolated_hachi_home) == ["sessions.db"]
    assert "My locker word is" in _run("memory", "erase-forgotten", "--yes")
    assert _files_with_the_secret(isolated_hachi_home) == []
    assert "No forgotten message" in _run("memory", "erase-forgotten", "--yes")


@pytest.mark.parametrize("command", ["delete", "clean"])
def test_the_command_line_deletes_what_a_conversation_left(
    command: str, isolated_hachi_home: Path, model: ModelServer
) -> None:
    with run_gateway() as gateway:
        saved = _tell(gateway)
    if command == "delete":
        assert "1 fact(s)" in _run("session", "delete", saved, "--yes", "--with-facts")
        assert _files_with_the_secret(isolated_hachi_home) == []
    else:
        _run("session", "clean", "--older-than", "0", "--yes")
        assert _files_with_the_secret(isolated_hachi_home) == ["memory_index.db", "profile.og"]


def test_a_caller_cannot_read_or_erase_anothers_messages(
    model: ModelServer, stores: Stores
) -> None:
    with run_gateway(OTHER_TOKEN) as gateway:
        saved = _tell(gateway)
    fact = f"/memory/facts/{_fact_id(stores)}"
    with run_gateway() as gateway:
        source = gateway.http.get(f"{fact}/sources").json()["items"][0]
        assert source["text"] is None
        erased = gateway.http.delete(fact, params={"erase_messages": True})
        assert erased.status_code == 403
        assert gateway.http.get(f"/sessions/{saved}/facts").status_code == 403
    messages = stores.sessions.get_session_messages(saved)
    assert messages[0]["content"] == MESSAGE
    assert _fact_id(stores)
