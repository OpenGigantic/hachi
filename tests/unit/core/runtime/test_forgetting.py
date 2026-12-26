"""Forgetting reaches every store that can hold what a person said."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from hachi.core.config import get_hachi_paths
from hachi.core.llm import BaseLLMClient, LLMResponse, ToolCall
from hachi.core.memory import (
    Delegation,
    FactSource,
    MemoryNode,
    MemoryRecords,
    MemoryWriter,
    build_episode_summary,
    delegation_fact,
    watch_memory,
)
from hachi.core.runtime.forgetting import (
    Stores,
    erase_forgotten,
    find_sources,
    forget_conversations,
    forget_fact,
    open_stores,
)
from hachi.core.runtime.job_handlers import handle_extract_fact
from hachi.core.runtime.state import RunState, RunStatus, WaitCondition, WaitKind
from hachi.core.runtime.store import RunStateStore
from hachi.jobs import Job, JobStatus
from hachi.tools.keyword_memory_tools import delete_fact, search_facts

SECRET = "quixobalt"


@pytest.fixture
def stores(isolated_hachi_home: Path) -> Iterator[Stores]:
    with open_stores() as opened:
        yield opened


def _say(stores: Stores, text: str, answer: str = "Noted.") -> FactSource:
    """Save a message that the user typed in a conversation of its own."""
    session_id = stores.sessions.start_session(model="m")
    stores.sessions.log_message(session_id, "user", text)
    stores.sessions.log_message(session_id, "assistant", answer)
    message_id = stores.sessions.turns.record_origin(session_id, surface="web", tools=[])
    assert message_id is not None
    return FactSource(session_id, message_id)


def _learn(source: FactSource, name: str, text: str, supersedes: str = "") -> None:
    edges = [f"->[:supersedes={supersedes}]"] if supersedes else []
    node = MemoryNode(name=name, role="preference", dense=text, edges=edges, source=source)
    MemoryWriter(get_hachi_paths().memory_dir).write_nodes([node], source.session_id)


def _profile() -> str:
    return (get_hachi_paths().memory_dir / "profile.og").read_text(encoding="utf-8")


def test_the_older_versions_of_a_fact_are_forgotten_with_it(stores: Stores) -> None:
    first, second = _say(stores, f"I live in {SECRET}."), _say(stores, "I moved to Pune.")
    _learn(first, "home-old", f"The user lives in {SECRET}.")
    _learn(second, "home", "The user lives in Pune.", supersedes="home-old")

    forgotten = forget_fact(stores, "profile:home")

    assert forgotten is not None
    assert [message.text for message in forgotten.messages] == [
        f"I live in {SECRET}.",
        "I moved to Pune.",
    ]
    assert "home" not in _profile()
    assert stores.sessions.turns.search(SECRET, limit=5) == []


def test_a_fact_that_another_conversation_replaced_goes_with_its_own_from_the_log(
    stores: Stores,
) -> None:
    """BB-729: the files lost it, but the log of a turn that had recalled it didn't."""
    old = f"The user lives in {SECRET}."
    first, second = _say(stores, f"I live in {SECRET}."), _say(stores, "I moved to Pune.")
    _learn(first, "home-old", old)
    _log_what_was_recalled(stores, second.session_id, ["The user likes tea.", old])
    _learn(second, "home", "The user lives in Pune.", supersedes="home-old")
    ended = _profile().replace(
        "::node[home-old]\n", "::node[home-old]\n->[:valid_until=2020-01-01]\n"
    )
    (get_hachi_paths().memory_dir / "profile.og").write_text(ended, encoding="utf-8")

    forget_conversations(stores, [first.session_id], with_facts=True)

    assert SECRET not in _profile()
    [logged] = stores.sessions.get_interactions(second.session_id)
    assert logged["memory_hits"] == ["The user likes tea."]


def test_a_replaced_fact_that_a_kept_conversation_taught_stays_in_the_log(stores: Stores) -> None:
    old = "The user lives in Goa."
    first, second = _say(stores, "I live in Goa."), _say(stores, "I moved to Pune.")
    _learn(first, "home-old", old)
    _learn(second, "home", "The user lives in Pune.", supersedes="home-old")
    _log_what_was_recalled(stores, first.session_id, [old, "The user lives in Pune."])

    forget_conversations(stores, [second.session_id], with_facts=True)

    assert old in _profile()
    [logged] = stores.sessions.get_interactions(first.session_id)
    assert logged["memory_hits"] == [old]


def test_a_fact_that_only_deleted_conversations_taught_leaves_the_log(stores: Stores) -> None:
    fact = f"The user lives in {SECRET}."
    first, second, kept = (_say(stores, text) for text in ("One.", "Two.", "Three."))
    _learn(first, "home", fact)
    _learn(second, "home", fact)
    _log_what_was_recalled(stores, kept.session_id, [fact, "The user likes tea."])

    forget_conversations(stores, [first.session_id, second.session_id], with_facts=True)

    [logged] = stores.sessions.get_interactions(kept.session_id)
    assert logged["memory_hits"] == ["The user likes tea."]


def test_the_digest_of_an_old_conversation_leaves_the_log_after_the_sweep(stores: Stores) -> None:
    """The sweep removes a conversation's log after 90 days, and keeps its messages."""
    said, kept = _say(stores, f"I live in {SECRET}."), _say(stores, "Hello.")
    digest = f"Episode: 1 turn(s)\n- User: I live in {SECRET}.\n  Agent: Noted."
    _log_what_was_recalled(stores, kept.session_id, [digest, "The user likes tea."])
    assert stores.sessions.get_interactions(said.session_id) == []

    forget_conversations(stores, [said.session_id])

    [logged] = stores.sessions.get_interactions(kept.session_id)
    assert logged["memory_hits"] == ["The user likes tea."]


def test_deletions_at_the_same_time_all_clean_the_log(stores: Stores) -> None:
    """Each wrote the row as it had read it, and so brought back what another one removed."""
    said = [_say(stores, f"My locker word number {number} is {SECRET}.") for number in range(6)]
    kept = _say(stores, "Hello.")
    digests = [
        f"Episode: 1 turn(s)\n- User: My locker word number {number} is {SECRET}.\n  Agent: Ok"
        for number in range(6)
    ]
    for _ in range(300):
        _log_what_was_recalled(stores, kept.session_id, [*digests, "The user likes tea."])
    all_ready = threading.Barrier(len(said))

    def _delete(source: FactSource) -> None:
        with open_stores() as own:
            all_ready.wait(timeout=30)
            forget_conversations(own, [source.session_id])

    with ThreadPoolExecutor(len(said)) as pool:
        list(pool.map(_delete, said))

    logged = stores.sessions.get_interactions(kept.session_id, limit=-1)
    assert [row["memory_hits"] for row in logged] == [["The user likes tea."]] * 300


@pytest.mark.parametrize(
    "said",
    ["", "  \n ", "Look:" + " " * 220 + "my address is Main Street 5." + "x" * 90],
    ids=["empty", "blank", "long gap"],
)
def test_the_digest_of_an_unusual_message_leaves_the_log(stores: Stores, said: str) -> None:
    source, kept = _say(stores, said), _say(stores, "Hello.")
    digest = build_episode_summary([{"user_input": said, "agent_output": f"It is {SECRET}."}])
    _log_what_was_recalled(stores, kept.session_id, [digest, "The user likes tea."])

    forget_conversations(stores, [source.session_id])

    [logged] = stores.sessions.get_interactions(kept.session_id)
    assert logged["memory_hits"] == ["The user likes tea."]


@pytest.mark.parametrize("moment", ["SELECT id, memory_hits", "BEGIN"])
def test_others_can_write_while_a_deletion_looks_through_the_log(
    stores: Stores, moment: str
) -> None:
    """BB-740: a chat couldn't save its answer meanwhile. BB-745: its change got lost."""
    kept = _say(stores, "Hello.")
    _log_what_was_recalled(stores, kept.session_id, [f"The word is {SECRET}.", "One", "Two"])
    changes = []

    def _write(statement: str) -> None:
        if statement.startswith(moment) and not changes:
            with closing(sqlite3.connect(get_hachi_paths().sessions_db, timeout=0)) as other:
                hits = json.dumps([f"The word is {SECRET}.", "Two"])
                changes.append(other.execute("UPDATE interaction_log SET memory_hits = ?", (hits,)))
                other.commit()

    stores.sessions._conn.set_trace_callback(_write)
    stores.sessions.turns.drop_recalled([SECRET])

    assert len(changes) == 1
    [logged] = stores.sessions.get_interactions(kept.session_id)
    assert logged["memory_hits"] == ["Two"]


def test_erasing_the_same_messages_twice_at_once_keeps_the_search_index_right(
    stores: Stores,
) -> None:
    """The second one took words out of the index that weren't in it any more."""
    said = [_say(stores, f"{SECRET} {number} " * 2_000) for number in range(5)]
    others = [_say(stores, "The weather is nice. " * 300) for _ in range(5)]
    for source in said:
        stores.sessions.turns.forget(source.session_id, source.message_id)
    all_ready = threading.Barrier(3)

    def _erase(_number: int) -> None:
        with open_stores() as own:
            all_ready.wait(timeout=30)
            erase_forgotten(own)

    with ThreadPoolExecutor(3) as pool:
        list(pool.map(_erase, range(3)))

    with open_stores() as later:  # As after a restart.
        assert forget_conversations(later, [source.session_id for source in others]) == 5


@pytest.mark.parametrize("erased", ["one message", "all forgotten"])
def test_erasing_a_long_message_removes_the_digest_that_shortens_it(
    stores: Stores, erased: str
) -> None:
    text = f"My locker word is {SECRET}. " + "I use it every day. " * 20
    said, kept = _say(stores, text), _say(stores, "Hello.")
    digest = build_episode_summary([{"user_input": text, "agent_output": "Noted."}])
    _log_what_was_recalled(stores, kept.session_id, [digest, "The user likes tea."])

    if erased == "one message":
        _learn(said, "word", f"The locker word is {SECRET}.")
        forget_fact(stores, "profile:word", erase=True)
    else:
        stores.sessions.turns.forget(said.session_id, said.message_id)
        erase_forgotten(stores)

    [logged] = stores.sessions.get_interactions(kept.session_id)
    assert logged["memory_hits"] == ["The user likes tea."]


def test_half_an_emoji_in_the_log_does_not_stop_a_deletion(stores: Stores) -> None:
    """0.4.0 logged such texts, and SQLite can't give them to Python."""
    said, kept = _say(stores, f"I live in {SECRET}."), _say(stores, "Hello.")
    digest = f"Episode: 1 turn(s)\n- User: I live in {SECRET}.\n  Agent: Noted."
    odd = "Episode: 1 turn(s)\n- User: bad \ud800 text\n  Agent: Ok"
    _log_what_was_recalled(stores, kept.session_id, [digest, odd, "The user likes tea."])

    forget_conversations(stores, [said.session_id], with_facts=True)

    [logged] = stores.sessions.get_interactions(kept.session_id)
    assert logged["memory_hits"] == [odd, "The user likes tea."]


def test_deleting_many_conversations_goes_through_the_log_once(stores: Stores) -> None:
    """Each digest had a pass of its own, which kept the database locked for seconds."""
    said = [_say(stores, f"My locker word number {number} is quixobalt.") for number in range(40)]
    kept = _say(stores, "Hello.")
    digests = [
        f"Episode: 1 turn(s)\n- User: My locker word number {number} is quixobalt.\n  Agent: Ok"
        for number in range(40)
    ]
    for digest in digests:
        _log_what_was_recalled(stores, kept.session_id, [digest, "The user likes tea."])
    statements: list[str] = []
    stores.sessions._conn.set_trace_callback(statements.append)

    forget_conversations(stores, [source.session_id for source in said])

    logged = stores.sessions.get_interactions(kept.session_id)
    assert [row["memory_hits"] for row in logged] == [["The user likes tea."]] * 40
    passes = [one for one in statements if "SELECT" in one and "memory_hits" in one]
    assert len(passes) == 2  # One finds the digests, and one takes them out.


def _log_what_was_recalled(stores: Stores, session_id: str, hits: list[str]) -> None:
    stores.sessions.log_interaction(
        session_id=session_id,
        turn_id="t",
        user_input="Where do I live?",
        agent_output="I looked it up.",
        memory_hits=hits,
    )


def test_messages_that_share_only_a_few_words_with_a_fact_stay_in_recall(stores: Stores) -> None:
    said = _say(stores, "My dog Bruno sleeps in the kitchen.")
    for text in ("The kitchen needs paint.", "Is a dog a good idea for a small flat?"):
        _say(stores, text)
    filler = "Here is a long list of paint. " * 40
    answer = f"Bruno, your dog, can sleep in the kitchen. {filler}"
    repeated = _say(stores, "Any advice?", answer)
    _say(stores, "Which one?", f"A dog. {filler} The kitchen.")
    _learn(said, "dog", "The user's dog Bruno sleeps in the kitchen.")

    forgotten = forget_fact(stores, "profile:dog")

    assert forgotten is not None
    assert [message.session_id for message in forgotten.repeats] == [repeated.session_id]
    assert forgotten.kept == 2
    assert len(stores.sessions.turns.search("kitchen dog", limit=9)) == 3


def test_text_without_spaces_is_forgotten_and_erased_too(stores: Stores) -> None:
    """It is in a search index of its own (BB-401)."""
    said = _say(stores, "我的女儿安娜在杭州上学。")
    repeated = _say(stores, "你好", "你的女儿安娜在杭州上学。")
    _say(stores, "杭州今天下雨吗?")
    _learn(said, "daughter", "用户的女儿安娜在杭州上学。")

    forgotten = forget_fact(stores, "profile:daughter", erase=True)

    assert forgotten is not None
    assert [message.session_id for message in forgotten.repeats] == [repeated.session_id]
    assert [turn.text for turn in stores.sessions.turns.search("杭州", 9)] == ["杭州今天下雨吗?"]
    assert erase_forgotten(stores) == 1
    stored = get_hachi_paths().sessions_db.read_bytes()
    assert all(piece.encode() not in stored for piece in ("安娜", "女儿"))


def test_other_facts_that_say_the_same_are_forgotten_too(stores: Stores) -> None:
    """BB-836: a tool and the background had both saved it, and the next chat still knew it."""
    said = _say(stores, "My dentist is Dr. Rao, phone 555-0142. I live in Pune, and I love Pune.")
    _learn(said, "dentist", "User's dentist is Dr. Rao, phone number 555-0142.")
    _learn(said, "dr-rao", "The user's dentist now is Dr. Rao (phone number: 555-0142).")
    _learn(said, "home", "The user lives in Pune.")
    _learn(said, "likes", "The user loves Pune.")

    first = forget_fact(stores, "profile:dentist")
    second = forget_fact(stores, "profile:home")

    assert first is not None
    assert first.copies == ("The user's dentist now is Dr. Rao (phone number: 555-0142).",)
    assert first.left == {
        "profile:home": "The user lives in Pune.",
        "profile:likes": "The user loves Pune.",
    }
    assert second is not None
    assert second.copies == ()
    assert "dentist" not in _profile()
    assert "loves Pune" in _profile()


def test_the_model_learns_what_is_left_of_the_message(stores: Stores) -> None:
    said = _say(stores, "My dentist is Dr. Rao, phone 555-0142. I live in Pune.")
    _learn(said, "dentist", "The user's dentist is Dr. Rao.")
    _learn(said, "dr-rao", "Dr. Rao is the user's dentist.")
    _learn(said, "phone", "Dr. Rao's phone number is 555-0142.")

    answer = delete_fact(stores.memory, "dentist")

    assert "This fact said the same and is gone too: Dr. Rao is the user's dentist." in answer
    assert "(ID: profile:phone) Dr. Rao's phone number is 555-0142." in answer


def test_a_fact_with_more_from_the_message_stays(stores: Stores) -> None:
    said = _say(stores, "My daughter Anna goes to school in Goa, and my son Ben in Pune.")
    also = _say(stores, "I like tea.")
    _learn(said, "anna", "The user's daughter Anna goes to school in Goa.")
    _learn(said, "ben", "The user's son Ben goes to school in Pune.")
    _learn(said, "both", "The user's daughter Anna goes to school in Goa, her brother in Pune.")
    _learn(also, "tea", "The user's daughter Anna goes to school in Goa.")

    forgotten = forget_fact(stores, "profile:anna")

    assert forgotten is not None
    assert forgotten.copies == ()
    assert list(forgotten.left) == ["profile:ben", "profile:both"]


@pytest.mark.parametrize(
    ("message", "forgotten", "other"),
    [
        (
            "Ich habe eine Allergie gegen Nüsse und eine Allergie gegen Bienenstiche.",
            "User has a severe allergy to bee stings",
            "User has a severe allergy to nuts",
        ),
        (
            "I can't have dairy at all, and shellfish makes me sick.",
            "User has a food allergy to shellfish",
            "User has a food allergy to milk",
        ),
        (
            "My daughters are Christina and Christine.",
            "User has a daughter named Christina",
            "User has a daughter named Christine",
        ),
        (
            "My lockers are 1204512 and 1204599.",
            "User has locker 1204512",
            "User has locker 1204599",
        ),
        (
            "I live in Pune and work as a nurse.",
            "User lives in Pune and works as a nurse",
            "User works as a nurse",
        ),
        (
            "My dentist is Dr. Rao, phone 555-0142",
            "User's dentist Dr. Rao has the phone number 555-0142",
            "User's dentist is Dr. Rao",
        ),
    ],
)
def test_another_fact_of_the_message_stays_and_is_named(
    stores: Stores, message: str, forgotten: str, other: str
) -> None:
    """BB-848: such a fact went too, and the answer didn't say which one."""
    said = _say(stores, message)
    _learn(said, "gone", forgotten)
    _learn(said, "kept", other)

    answer = delete_fact(stores.memory, "gone")

    assert other in _profile()
    assert forgotten not in _profile()
    assert f"(ID: profile:kept) {other}" in answer
    assert "said the same" not in answer


def test_a_fact_about_something_else_is_not_offered_for_deletion(stores: Stores) -> None:
    """BB-854: a model deleted the allergy too when only a phone number was to be forgotten."""
    said = _say(stores, "My dentist is Dr. Rao, phone 555-0142. My daughter is allergic to nuts.")
    _learn(said, "dentist", "User's dentist is Dr. Rao, phone 555-0142.")
    _learn(said, "rao", "User can reach Dr. Rao at 555-0142.")
    _learn(said, "nuts", "User's daughter is allergic to nuts.")

    similar, _, others = delete_fact(stores.memory, "dentist").partition("something else. Keep")

    assert "- (ID: profile:rao) User can reach Dr. Rao at 555-0142." in similar
    assert "allergic" not in similar
    assert "- User's daughter is allergic to nuts." in others
    assert "profile:nuts" not in others


@pytest.mark.parametrize(
    ("forgotten", "other"),
    [
        ("User is allergic to nuts.", "User has a nut allergy."),
        ("User has a nut allergy.", "User is allergic to nuts."),
        ("User works as a teacher.", "User teaches chemistry."),
    ],
)
def test_a_fact_in_other_words_can_be_forgotten_too(
    stores: Stores, forgotten: str, other: str
) -> None:
    """BB-868: the answer called it something else and didn't give its id."""
    said = _say(stores, "I'm allergic to nuts, and I teach chemistry.")
    _learn(said, "gone", forgotten)
    _learn(said, "kept", other)

    answer = delete_fact(stores.memory, "gone")

    assert f"- (ID: profile:kept) {other}" in answer
    assert "something else" not in answer


@pytest.mark.parametrize(
    ("forgotten", "other"),
    [
        ("User flies from Rome to Paris.", "User flies from Paris to Rome."),
        ("Ann is the boss of Ben.", "Ben is the boss of Ann."),
        ("Ann owes Ben money.", "Ben owes Ann money."),
    ],
)
def test_the_opposite_in_the_same_words_stays(stores: Stores, forgotten: str, other: str) -> None:
    """BB-876: it counted as the same fact, and went with the forgotten one."""
    said = _say(stores, "Rome to Paris, and Paris to Rome. Ann, Ben, and money.")
    _learn(said, "gone", forgotten)
    _learn(said, "kept", other)

    gone = forget_fact(stores, "profile:gone")

    assert gone is not None
    assert gone.copies == ()
    assert gone.left == {"profile:kept": other}


def test_a_message_with_a_longer_word_is_not_taken_back(stores: Stores) -> None:
    """BB-875: "cat" is in "vacation", so the message about it was forgotten too."""
    said = _say(stores, "My cat is called Tea.")
    _learn(said, "cat", "User's cat is called Tea.")
    _say(stores, "On vacation, someone called the team.")
    for number in range(8):
        _say(stores, f"Note number {number} about the garden.")

    gone = forget_fact(stores, "profile:cat")

    assert gone is not None
    assert gone.repeats == ()


def test_the_same_fact_from_another_message_is_named(stores: Stores) -> None:
    """BB-868: it stayed, and nobody was told."""
    first = _say(stores, "My locker code is 7781.")
    second = _say(stores, "I opened it again, thanks.")
    _learn(first, "locker", "User's locker code is 7781.")
    _learn(second, "code", "The user's locker code is 7781.")

    forgotten = forget_fact(stores, "profile:locker")

    assert forgotten is not None
    assert forgotten.same == {"profile:code": "The user's locker code is 7781."}
    assert forgotten.left == {}
    _learn(first, "locker", "User's locker code is 7781.")
    answer = delete_fact(stores.memory, "locker")
    assert "another message: - (ID: profile:code)" in answer.replace("\n", " ")


def test_the_same_words_from_another_message_are_named_in_any_order(stores: Stores) -> None:
    """BB-899: it stayed, and nobody was told. The opposite is only named, never deleted."""
    first, second = _say(stores, "Ann and Bo, side by side."), _say(stores, "They stood there.")
    _learn(first, "taller", "Ann is taller than Bo.")
    _learn(second, "opposite", "Bo is taller than Ann.")

    answer = delete_fact(stores.memory, "profile:taller")

    assert "same words are still saved from another message" in answer
    assert "(ID: profile:opposite) Bo is taller than Ann." in answer
    assert "Delete each one that says what the user wants forgotten." in answer
    assert "opposite" in _profile()


def test_two_copies_that_are_deleted_at_once_are_both_forgotten(
    stores: Stores, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-871: each call removed the other's fact first, and both said that nothing was removed."""
    said = _say(stores, f"I am allergic to {SECRET}.")
    _learn(said, "allergy", f"The user is allergic to {SECRET}.")
    _learn(said, "health", f"User is allergic to {SECRET}.")
    forget, answers = stores.memory.forget_fact, []

    def _forget(fact_id: str) -> object:
        monkeypatch.setattr(stores.memory, "forget_fact", forget)
        answers.append(delete_fact(stores.memory, "profile:health"))
        return forget(fact_id)

    monkeypatch.setattr(stores.memory, "forget_fact", _forget)
    with watch_memory() as changes:
        answers.append(delete_fact(stores.memory, "profile:allergy"))

    assert ["has been removed" in answer for answer in answers] == [True, True]
    assert changes.has_forgotten
    assert SECRET not in _profile()
    late = delete_fact(stores.memory, "profile:health")
    assert "If you have just deleted one that said the same, this one went with it" in late


def test_what_only_messages_say_can_be_forgotten_too(stores: Stores) -> None:
    """BB-872: no fact held the code, so nothing could be deleted, and the next chat named it."""
    _say(stores, "My locker code is 7781.", "I'll remember the locker code 7781.")
    _say(stores, "The code of my locker is 7781. I also bought a red bike.")
    _say(stores, "The code review is on Monday.")
    searched = search_facts(stores.memory, "locker code")

    ids = re.findall(r"\(ID: (message:\d+)\)", searched)
    with watch_memory() as changes:
        answers = "\n".join(delete_fact(stores.memory, message_id) for message_id in ids)

    assert len(ids) == 2
    assert "core_delete_memory can make Hachi forget these by their IDs" in searched
    assert "It said: My locker code is 7781." in answers
    assert "If it also says something that the user wants kept, save that" in answers
    assert "hachi memory erase-forgotten" in answers
    assert changes.has_forgotten
    left = stores.sessions.turns.search("locker code 7781", limit=9)
    assert [turn.text for turn in left] == ["The code review is on Monday."]
    assert "message:" not in search_facts(stores.memory, "locker code")


def test_messages_are_not_forgotten_for_a_vague_reason(stores: Stores) -> None:
    for number in range(11):
        _say(stores, f"The code review number {number} is done.")

    one_word = delete_fact(stores.memory, "code")
    too_many = delete_fact(stores.memory, "code review")

    assert "Nothing was changed" in one_word
    assert "Nothing was changed" in too_many
    assert "The newest 10 of 11 past messages" in too_many
    assert len(stores.sessions.turns.search("code review", limit=20)) == 11


def test_a_fact_is_found_by_its_name_alone(stores: Stores) -> None:
    """BB-836: the recalled facts name it without its file, so the model does too."""
    said = _say(stores, "I like tea.")
    _learn(said, "tea", "The user likes tea.")
    _learn(said, "double", "The user has two of these.")
    twin = get_hachi_paths().memory_dir / "people" / "twin.og"
    twin.parent.mkdir(parents=True, exist_ok=True)
    twin.write_text(_profile(), encoding="utf-8")

    assert forget_fact(stores, "double") is None
    twin.unlink()
    assert forget_fact(stores, "double") is not None
    assert forget_fact(stores, "nothing") is None


def test_a_fact_keeps_each_message_that_taught_it(stores: Stores) -> None:
    first, second = _say(stores, "I like tea."), _say(stores, "Tea again, please.")
    _learn(first, "drink", "The user likes tea.")
    _learn(second, "drink", "The user likes tea.")

    found = find_sources(stores, "profile:drink")

    assert [source.text for source in found] == ["I like tea.", "Tea again, please."]


def test_the_file_about_a_person_goes_with_its_last_fact(stores: Stores) -> None:
    said = _say(stores, "Meera is my therapist.")
    node = MemoryNode(
        name="therapist", role="person", dense="Meera is the user's therapist.", source=said
    )
    MemoryWriter(get_hachi_paths().memory_dir).write_nodes([node], said.session_id)
    (file,) = (get_hachi_paths().memory_dir / "people").iterdir()

    forget_fact(stores, f"people/{file.stem}:therapist")

    assert not file.exists()


def test_a_model_cannot_claim_a_source(stores: Stores) -> None:
    said = _say(stores, "I like tea.")
    claim = f"->[:said_in={said.session_id}/{said.message_id}]"
    node = MemoryNode(name="drink", role="preference", dense="The user likes tea.", edges=[claim])
    MemoryWriter(get_hachi_paths().memory_dir).write_nodes([node], "another")

    assert find_sources(stores, "profile:drink") == []


def test_a_fact_without_a_known_message_can_be_forgotten(stores: Stores) -> None:
    fact_id = stores.memory.upsert("The office is in Pune.")

    forgotten = forget_fact(stores, fact_id)

    assert forgotten is not None
    assert forgotten.messages == ()
    assert forget_fact(stores, fact_id) is None


def test_a_deleted_conversation_takes_its_sub_agents_tasks_with_it(stores: Stores) -> None:
    said, other = _say(stores, "Look it up."), _say(stores, "And this.")
    for source, task in ((said, SECRET), (other, "the weather")):
        stores.memory.log_delegation(
            Delegation("analyst", task, "success", "Done.", session_id=source.session_id)
        )

    forget_conversations(stores, [said.session_id])

    records = get_hachi_paths().memory_records_db
    assert [entry.text for entry in MemoryRecords(records).read_delegations(10)] == [
        "[analyst] [success] the weather\nResult: Done."
    ]
    assert SECRET.encode() not in records.read_bytes()


def test_erasing_finds_a_sub_agents_task_of_an_older_version_by_its_time(stores: Stores) -> None:
    """BB-765: until then, a delegation didn't name the turn that asked for it."""
    first = _say(stores, "Look up the weather.")
    second = _say_more(stores, first, "Look it up.")
    third = _say_more(stores, second, "And this.")
    records = get_hachi_paths().memory_records_db
    during = {"the weather": first, SECRET: second, "the news": third}
    for task, source in during.items():
        stores.memory.log_delegation(
            Delegation("analyst", task, "success", "Done.", session_id=first.session_id)
        )
        _set_time(records, "delegations", "created_at", ("task", task), _said_at(stores, source))
    _learn(second, "word", "The user has a word.")

    forget_fact(stores, "profile:word", erase=True)

    left = [entry.text for entry in MemoryRecords(records).read_delegations(10)]
    assert [text.split("\n")[0] for text in left] == [
        "[analyst] [success] the news",
        "[analyst] [success] the weather",
    ]
    assert SECRET.encode() not in records.read_bytes()


def _delegate_in_0_4_0(stores: Stores, task: str, ended_at: datetime) -> str:
    """Save what 0.4.0 kept of a sub-agent's work, and return the id of the fact."""
    text = f"{task}. That is all there is to know about it."
    stores.memory.log_delegation(Delegation("analyst", task, "success", text))
    records = get_hachi_paths().memory_records_db
    _set_time(records, "delegations", "created_at", ("task", task), ended_at)
    return stores.memory.upsert(delegation_fact("analyst", text), category="delegation_result")


def _tasks_in_the_log() -> list[str]:
    log = MemoryRecords(get_hachi_paths().memory_records_db).read_delegations(10)
    return [entry.text.split("\n")[0].removeprefix("[analyst] [success] ") for entry in log]


def test_erasing_finds_a_sub_agents_task_of_0_4_0(stores: Stores) -> None:
    """BB-765: 0.4.0 didn't save the conversation either, so the next turn to end has it."""
    others = _say(stores, "Look up the weather.")
    said = _say(stores, "Look it up.")
    later = _say(stores, "Look up the news.")
    sessions_db, now = get_hachi_paths().sessions_db, _said_at(stores, others)
    for minutes, source in enumerate((others, said, later)):
        where = ("session_id", source.session_id)
        _set_time(sessions_db, "messages", "timestamp", where, now + timedelta(minutes=minutes))
    facts = [
        _delegate_in_0_4_0(stores, task, _said_at(stores, source))
        for task, source in (("the weather", others), (SECRET, said), ("the news", later))
    ]
    _learn(said, "word", "The user has a word.")

    forget_fact(stores, "profile:word", erase=True)

    assert _tasks_in_the_log() == ["the news", "the weather"]
    # Nobody knows which conversation taught a fact of 0.4.0, so only a person deletes one.
    assert all(stores.memory.read_fact(fact_id) for fact_id in facts)


@pytest.mark.parametrize("turn_id", ["", "turn"], ids=["message of 0.4.0", "newer message"])
def test_erasing_leaves_the_sub_agents_tasks_of_deleted_conversations(
    stores: Stores, turn_id: str
) -> None:
    """The first message after them took all that 0.4.0 had logged until then."""
    deleted = _say(stores, "Look up the weather.")
    said = _say(stores, "Look it up.")
    hours = timedelta(hours=2) if not turn_id else timedelta(minutes=1)
    fact_id = _delegate_in_0_4_0(stores, "the weather", _said_at(stores, said) - hours)
    forget_conversations(stores, [deleted.session_id])
    if turn_id:
        with closing(sqlite3.connect(get_hachi_paths().sessions_db)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO message_turns (id, turn_id) VALUES (?, ?)",
                (said.message_id, turn_id),
            )
            conn.commit()
    _learn(said, "word", "The user has a word.")

    forget_fact(stores, "profile:word", erase=True)

    assert _tasks_in_the_log() == ["the weather"]
    assert stores.memory.read_fact(fact_id) is not None


def test_a_fact_that_another_sub_agent_found_too_stays(stores: Stores) -> None:
    answer = "The office is open from nine to five on weekdays."
    first = _say(stores, "Look up when the office is open.")
    second = _say_more(stores, first, "When is the office open?")
    records = get_hachi_paths().memory_records_db
    for task, source in (("first", first), ("second", second)):
        stores.memory.log_delegation(
            Delegation("analyst", task, "success", answer, session_id=first.session_id)
        )
        _set_time(records, "delegations", "created_at", ("task", task), _said_at(stores, source))
    fact_id = stores.memory.upsert(delegation_fact("analyst", answer), category="delegation_result")
    stores.memory.add_fact_source(fact_id, FactSource(first.session_id, 0))
    _learn(first, "word", "The user has a word.")

    forget_fact(stores, "profile:word", erase=True)

    assert stores.memory.read_fact(fact_id) is not None


def test_erasing_finds_a_waiting_task_of_an_older_version_by_its_time(stores: Stores) -> None:
    """BB-766: until then, a run didn't name the turn that began to wait."""
    first = _say(stores, "Wait for the mail.")
    second = _say_more(stores, first, "Wait for this too.")
    runs = RunStateStore()
    for run_id, source in (("mail", first), (SECRET, second)):
        runs.upsert(
            RunState(
                run_id=f"run-{source.message_id}",
                session_id=first.session_id,
                status=RunStatus.WAITING,
                wait=WaitCondition(kind=WaitKind.USER, key=run_id, created_at=""),
                payload={"reason": run_id},
                updated_at=(_said_at(stores, source) - timedelta(seconds=1)).isoformat(),
            )
        )
    _learn(second, "word", "The user has a word.")

    forget_fact(stores, "profile:word", erase=True)

    assert {run.payload["reason"] for run in runs.waiting()} == {"mail", ""}
    assert {run.wait.key for run in runs.waiting() if run.wait} == {"mail", ""}
    folder = get_hachi_paths().data_dir
    assert not [file for file in folder.glob("runs.db*") if SECRET.encode() in file.read_bytes()]
    runs.close()


def _say_more(stores: Stores, earlier: FactSource, text: str) -> FactSource:
    """Save the next message of a conversation, one minute after the one before it."""
    session_id = earlier.session_id
    stores.sessions.log_message(session_id, "user", text)
    stores.sessions.log_message(session_id, "assistant", "Noted.")
    message_id = stores.sessions.turns.record_origin(session_id, surface="web", tools=[])
    assert message_id is not None
    with closing(sqlite3.connect(get_hachi_paths().sessions_db)) as conn:
        conn.execute(
            "UPDATE messages SET timestamp = ? WHERE id >= ?",
            ((_said_at(stores, earlier) + timedelta(minutes=1)).isoformat(), message_id),
        )
        conn.commit()
    return FactSource(session_id, message_id)


def _said_at(stores: Stores, source: FactSource) -> datetime:
    said = stores.sessions.turns.find(source.session_id, source.message_id)
    assert said is not None
    return said.said_at


def _set_time(
    database: Path, table: str, column: str, where: tuple[str, str], ended_at: datetime
) -> None:
    """Let a record be from shortly before a turn ended."""
    time, (key, value) = (ended_at - timedelta(seconds=5)).isoformat(), where
    with closing(sqlite3.connect(database)) as conn:
        conn.execute(f"UPDATE {table} SET {column} = ? WHERE {key} = ?", (time, value))  # noqa: S608
        conn.commit()


def test_a_deleted_conversation_takes_its_paused_runs_with_it(stores: Stores) -> None:
    said = _say(stores, "Wait for the mail.")
    runs = RunStateStore()
    for run_id, session_id in (("mine", said.session_id), ("other", "elsewhere")):
        runs.upsert(
            RunState(
                run_id=run_id,
                session_id=session_id,
                status=RunStatus.WAITING,
                payload={"reason": SECRET if run_id == "mine" else "mail"},
                updated_at="2026-01-01T00:00:00+00:00",
            )
        )

    forget_conversations(stores, [said.session_id])

    assert [run.run_id for run in runs.list_all()] == ["other"]
    runs.close()


@pytest.mark.parametrize("about_the_message", [True, False])
def test_only_the_jobs_about_a_forgotten_message_are_dropped(
    stores: Stores, about_the_message: bool
) -> None:
    said = _say(stores, "I like tea.")
    _learn(said, "drink", "The user likes tea.")
    waiting = Job(
        job_id="waiting",
        name="extract_fact",
        status=JobStatus.PENDING,
        payload={
            "session_id": said.session_id,
            "message_id": said.message_id + (0 if about_the_message else 5),
        },
    )
    stores.jobs.enqueue(waiting)

    forget_fact(stores, "profile:drink")

    assert (stores.jobs.get_job("waiting") is None) == about_the_message


class _TwoFacts(BaseLLMClient):
    """A model that finds a new fact in a message, and one that is known already."""

    model = "facts"

    def generate(self, *_args: object, **_kwargs: object) -> LLMResponse:
        nodes = [
            {"name": "code", "role": "preference", "dense": f"The user's code is {SECRET}."},
            {"name": "tea", "role": "preference", "dense": "The user loves tea."},
        ]
        call = ToolCall(id="c1", name="extract_memory_nodes", input={"nodes": nodes})
        return LLMResponse(content="", stop_reason="tool_use", tool_calls=[call])


def test_a_message_taken_back_during_the_save_takes_only_its_own_facts(stores: Stores) -> None:
    """BB-861: the facts of the other messages in the conversation went too."""
    first = _say(stores, "I love tea.")
    _learn(first, "tea", "The user loves tea.")
    session_id = first.session_id
    ids = []
    for text in (f"My code is {SECRET}, and I love tea.", "My sister plays chess."):
        stores.sessions.log_message(session_id, "user", text)
        stores.sessions.log_message(session_id, "assistant", "Noted.")
        ids.append(stores.sessions.turns.record_origin(session_id, surface="web", tools=[]))
    second, third = ids

    class _Writer(MemoryWriter):
        """The third message is read, and the second taken back, right after the save."""

        def write_nodes(self, nodes: list[MemoryNode], session_id: str = "") -> int:
            written = super().write_nodes(nodes, session_id=session_id)
            _learn(FactSource(session_id, third), "chess", "The user's sister plays chess.")
            stores.sessions.turns.forget(session_id, second)
            return written

    done = handle_extract_fact(
        text=f"My code is {SECRET}, and I love tea.",
        session_id=session_id,
        message_id=second,
        _llm_client_factory=_TwoFacts,
        _memory_writer_factory=lambda: _Writer(get_hachi_paths().memory_dir),
    )

    assert done == "skipped:forgotten"
    assert SECRET not in _profile()
    assert "loves tea" in _profile()
    assert "plays chess" in _profile()
    forgotten = forget_fact(stores, "profile:tea")  # It has the message as a source too.
    assert forgotten is not None
    assert "loves tea" not in _profile()
    assert "plays chess" in _profile()
