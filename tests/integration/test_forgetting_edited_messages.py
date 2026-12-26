"""Forgetting a fact also reaches the message that taught it, if the person edited it since.

An edit takes the message out of its conversation, and the interaction log keeps its turn.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from hachi.cli.gateway_runtime import set_active_runtime
from hachi.core.config import get_hachi_paths
from hachi.core.runtime.forgetting import Stores
from hachi.core.sessions import ERASED
from tests.integration.gateway_restarts import OTHER_TOKEN, Gateway, run_gateway
from tests.integration.model_server import ModelServer
from tests.integration.test_background_spending import _finish_jobs
from tests.integration.test_forgetting import (
    MESSAGE,
    SECRET,
    _fact_id,
    _files_with_the_secret,
    _run,
    model,
    stores,
)

__all__ = ["model", "stores"]

NEWER = "What is on for Tuesday?"


def _send(
    gateway: Gateway, chat: str, prompt: str, rewind_to: str | None = None, key: str = ""
) -> str:
    """Send a message, as an edit of an earlier one if asked, and return its turn's id."""
    body = {"prompt": prompt} | ({"rewind_to_turn_id": rewind_to} if rewind_to else {})
    headers = {"Idempotency-Key": key} if key else {}
    response = gateway.http.post(f"/sessions/{chat}/messages", json=body, headers=headers)
    response.raise_for_status()
    _finish_jobs()
    return str(response.json()["turn_id"])


def _learns_nothing_more(model: ModelServer) -> None:
    model.answer, model.title, model.facts = "Nothing yet.", "Tuesday", {"nodes": []}


def _logged(gateway: Gateway) -> list[tuple[str, str]]:
    """Return what the interaction log says was asked and answered, oldest first."""
    rows = gateway.http.get("/interactions").json()["interactions"]
    return [(row["user_input"], row["agent_output"]) for row in reversed(rows)]


def _said(stores: Stores) -> list[str]:
    saved = stores.sessions.get_latest_session_id()
    assert saved
    return [message["content"] for message in stores.sessions.get_session_messages(saved)]


def _forget(gateway: Gateway, fact: str, *, erase: bool) -> dict[str, object]:
    answer = gateway.http.delete(f"/memory/facts/{fact}", params={"erase_messages": erase})
    answer.raise_for_status()
    return dict(answer.json())


@pytest.mark.parametrize("at_once", [True, False], ids=["at once", "later"])
def test_an_erased_fact_takes_the_message_that_was_edited_away(
    isolated_hachi_home: Path, model: ModelServer, stores: Stores, at_once: bool
) -> None:
    """BB-1095: the first text stayed in the interaction log."""
    with run_gateway() as gateway:
        chat = gateway.open_session()
        first = _send(gateway, chat, MESSAGE, key="first")
        fact = _fact_id(stores)
        _learns_nothing_more(model)
        _send(gateway, chat, NEWER, rewind_to=first)

        answer = _forget(gateway, fact, erase=at_once)

        if not at_once:
            assert answer == {"ok": True, "kept_messages": 1}
            listed = gateway.http.get("/memory/forgotten").json()["items"]
            assert [message["text"] for message in listed] == [MESSAGE]
            assert gateway.http.delete("/memory/forgotten").json() == {"erased": 1}
        assert gateway.http.get("/memory/forgotten").json() == {"items": []}
        assert _logged(gateway) == [(ERASED, ERASED), (NEWER, "Nothing yet.")]
        assert _said(stores) == [NEWER, "Nothing yet."]
        assert _files_with_the_secret(isolated_hachi_home) == []
    assert _files_with_the_secret(isolated_hachi_home) == []


def test_a_message_forgotten_before_its_edit_can_still_be_erased(
    isolated_hachi_home: Path, model: ModelServer, stores: Stores
) -> None:
    with run_gateway() as gateway:
        chat = gateway.open_session()
        first = _send(gateway, chat, MESSAGE)
        _forget(gateway, _fact_id(stores), erase=False)
        _learns_nothing_more(model)
        _send(gateway, chat, NEWER, rewind_to=first)

        assert gateway.http.delete("/memory/forgotten").json() == {"erased": 1}

        assert _logged(gateway) == [(ERASED, ERASED), (NEWER, "Nothing yet.")]
        assert _files_with_the_secret(isolated_hachi_home) == []


def test_a_message_that_was_edited_twice_is_erased_and_its_replacements_stay(
    isolated_hachi_home: Path, model: ModelServer, stores: Stores
) -> None:
    with run_gateway() as gateway:
        chat = gateway.open_session()
        first = _send(gateway, chat, MESSAGE)
        fact = _fact_id(stores)
        _learns_nothing_more(model)
        second = _send(gateway, chat, "What is on for Monday?", rewind_to=first)
        _send(gateway, chat, NEWER, rewind_to=second)

        _forget(gateway, fact, erase=True)

        assert _logged(gateway) == [
            (ERASED, ERASED),
            ("What is on for Monday?", "Nothing yet."),
            (NEWER, "Nothing yet."),
        ]
        assert _said(stores) == [NEWER, "Nothing yet."]
        assert _files_with_the_secret(isolated_hachi_home) == []


def test_erasing_an_edited_message_leaves_another_turn_with_the_same_words(
    model: ModelServer, stores: Stores
) -> None:
    with run_gateway() as gateway:
        chat = gateway.open_session()
        _learns_nothing_more(model)
        _send(gateway, chat, "yes")
        second = _send(gateway, chat, "yes")
        found = stores.sessions.turns.search("yes", limit=5)
        newest = max((turn for turn in found if turn.role == "user"), key=lambda turn: turn.id)
        _send(gateway, chat, NEWER, rewind_to=second)

        assert stores.sessions.turns.forget(newest.session_id, newest.id, erase=True)

        assert _logged(gateway) == [
            ("yes", "Nothing yet."),
            (ERASED, ERASED),
            (NEWER, "Nothing yet."),
        ]


def test_a_retried_message_is_erased_in_both_places(
    isolated_hachi_home: Path, model: ModelServer, stores: Stores
) -> None:
    """Retry sends the same text again, and the fact still names the first one."""
    with run_gateway() as gateway:
        chat = gateway.open_session()
        first = _send(gateway, chat, MESSAGE)
        fact = _fact_id(stores)
        model.facts = {"nodes": []}
        _send(gateway, chat, MESSAGE, rewind_to=first)

        _forget(gateway, fact, erase=True)

        assert _logged(gateway) == [(ERASED, ERASED), (ERASED, ERASED)]
        assert _said(stores) == [ERASED, ERASED]
        assert _files_with_the_secret(isolated_hachi_home) == []


_CALLS = [
    (
        {"name": "delegate_task", "input": {"role": "researcher", "task": SECRET}},
        "memory_records.db",
    ),
    ({"name": "core_suspend_workflow", "input": {"reason": f"Ask about {SECRET}"}}, "runs.db"),
]


@pytest.mark.parametrize(("call", "store"), _CALLS, ids=["sub-agent", "waiting task"])
def test_an_edited_message_takes_what_its_turn_left_in_other_stores(
    isolated_hachi_home: Path,
    model: ModelServer,
    stores: Stores,
    call: dict[str, object],
    store: str,
) -> None:
    with run_gateway() as gateway:
        set_active_runtime(gateway.runtime)
        chat = gateway.open_session()
        model.calls = [call]
        first = _send(gateway, chat, MESSAGE)
        fact = _fact_id(stores)
        _learns_nothing_more(model)
        _send(gateway, chat, NEWER, rewind_to=first)
        held = _files_with_the_secret(isolated_hachi_home)
        assert any(name.startswith(store) for name in held)

        _forget(gateway, fact, erase=True)

        assert _files_with_the_secret(isolated_hachi_home) == []
        set_active_runtime(None)


def test_a_log_that_does_not_name_the_edited_message_is_left_and_reported(
    isolated_hachi_home: Path, model: ModelServer, stores: Stores
) -> None:
    """A version without ``message_id`` rewound this turn, so nothing says which row it is."""
    with run_gateway() as gateway:
        chat = gateway.open_session()
        first = _send(gateway, chat, MESSAGE)
        fact = _fact_id(stores)
        _learns_nothing_more(model)
        _send(gateway, chat, NEWER, rewind_to=first)
    with closing(sqlite3.connect(get_hachi_paths().state_dir / "sessions.db")) as db:
        db.execute("ALTER TABLE interaction_log DROP COLUMN message_id")

    with run_gateway() as gateway:
        answer = _forget(gateway, fact, erase=True)

        assert answer == {"ok": True, "kept_messages": 0, "unfound_messages": 1}
        assert [asked for asked, _ in _logged(gateway)] == [MESSAGE, NEWER]
        assert _said(stores) == [NEWER, "Nothing yet."]


def test_the_command_line_says_what_it_could_not_erase(model: ModelServer, stores: Stores) -> None:
    with run_gateway() as gateway:
        chat = gateway.open_session()
        first = _send(gateway, chat, MESSAGE)
        fact = _fact_id(stores)
        _learns_nothing_more(model)
        _send(gateway, chat, NEWER, rewind_to=first)
    with closing(sqlite3.connect(get_hachi_paths().state_dir / "sessions.db")) as db, db:
        db.execute("UPDATE interaction_log SET message_id = NULL")

    said = _run("memory", "forget", fact, "--erase")

    assert "1 message(s) that taught it were edited, and Hachi can't tell" in said


def test_a_caller_cannot_erase_anothers_edited_message(model: ModelServer, stores: Stores) -> None:
    with run_gateway(OTHER_TOKEN) as gateway:
        chat = gateway.open_session()
        first = _send(gateway, chat, MESSAGE)
        fact = _fact_id(stores)
        _learns_nothing_more(model)
        _send(gateway, chat, NEWER, rewind_to=first)

    with run_gateway() as gateway:
        refused = gateway.http.delete(f"/memory/facts/{fact}", params={"erase_messages": True})

    assert refused.status_code == 403
    assert _fact_id(stores) == fact
    assert MESSAGE in [row["user_input"] for row in stores.sessions.get_interactions()]


QUESTION = "What did I just say?"
REPEAT = f"Your locker word is {SECRET}."


def _say_it_back_and_edit(gateway: Gateway, model: ModelServer, stores: Stores, answer: str) -> str:
    """Tell the fact, hear it back, then edit the first message, which removes both turns."""
    chat = gateway.open_session()
    first = _send(gateway, chat, MESSAGE)
    fact = _fact_id(stores)
    model.answer, model.facts = answer, {"nodes": []}
    _send(gateway, chat, QUESTION)
    _learns_nothing_more(model)
    _send(gateway, chat, NEWER, rewind_to=first)
    return fact


def test_a_removed_turn_that_repeats_the_fact_is_hidden_and_can_be_erased(
    isolated_hachi_home: Path, model: ModelServer, stores: Stores
) -> None:
    """BB-1095: the turns that the same edit removed were never searched."""
    with run_gateway() as gateway:
        fact = _say_it_back_and_edit(gateway, model, stores, REPEAT)

        assert _forget(gateway, fact, erase=True) == {"ok": True, "kept_messages": 1}

        listed = gateway.http.get("/memory/forgotten").json()["items"]
        assert [message["text"] for message in listed] == [QUESTION]
        assert gateway.http.delete("/memory/forgotten").json() == {"erased": 1}
        assert _logged(gateway) == [(ERASED, ERASED), (ERASED, ERASED), (NEWER, "Nothing yet.")]
        assert _files_with_the_secret(isolated_hachi_home) == []


def test_a_removed_turn_that_may_repeat_the_fact_is_offered_to_the_assistant(
    isolated_hachi_home: Path, model: ModelServer, stores: Stores
) -> None:
    with run_gateway() as gateway:
        set_active_runtime(gateway.runtime)
        fact = _say_it_back_and_edit(gateway, model, stores, f"It is {SECRET}.")
        asked = gateway.open_session()
        # Other talk of lockers, so that these words of the fact count for less.
        _send(gateway, asked, "Is the locker by the gym free?")
        _send(gateway, asked, "Is a word needed for that locker?")
        model.calls = [{"name": "core_delete_memory", "input": {"fact_id": fact}}]
        model.requests.clear()
        _send(gateway, asked, "Forget my locker word.")
        [offered] = [r["body"] for r in model.requests if "in other words" in r["body"]]
        number = re.search(r"\(ID: message:(\d+)\)[^\\]*You answered: It is", offered)
        assert number, offered

        model.calls = [{"name": "core_delete_memory", "input": {"fact_id": f"message:{number[1]}"}}]
        _send(gateway, asked, "That one too.")

        listed = gateway.http.get("/memory/forgotten").json()["items"]
        assert QUESTION in [message["text"] for message in listed]
        gateway.http.delete("/memory/forgotten").raise_for_status()
        assert (ERASED, ERASED) == _logged(gateway)[1]
        set_active_runtime(None)
