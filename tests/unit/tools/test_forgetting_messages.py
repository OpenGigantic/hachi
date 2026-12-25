"""Deleting takes an ID, also that of a message, and words only find what they could mean."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

from hachi.core.memory import FactSource, MemoryNode, watch_memory
from hachi.core.runtime.forgetting import Stores, open_stores
from hachi.tools.keyword_memory_tools import delete_fact, search_facts

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture
def stores(isolated_hachi_home: Path) -> Iterator[Stores]:
    with open_stores() as opened:
        yield opened


def _say(
    stores: Stores, text: str, answer: str = "Noted.", *, surface: str = "web"
) -> tuple[str, int]:
    """Save a message in a conversation of its own, and return where it is."""
    session_id = stores.sessions.start_session(model="m")
    stores.sessions.log_message(session_id, "user", text)
    stores.sessions.log_message(session_id, "assistant", answer)
    stores.sessions.turns.record_origin(session_id, surface=surface, tools=[])
    _, message = stores.sessions.turns.read_newest(session_id, 2)
    return session_id, message.id


def _learn(stores: Stores, said: tuple[str, int], name: str, text: str) -> None:
    node = MemoryNode(name=name, role="preference", dense=text, source=FactSource(*said))
    stores.memory._memory_writer.write_nodes([node], said[0])


def _read_taken_back(stores: Stores) -> list[str]:
    return [turn.text for turn in stores.sessions.turns.read_forgotten()]


def _read_ids(answer: str) -> list[str]:
    return re.findall(r"\(ID: ([^)]+)\)", answer)


@pytest.mark.parametrize(
    "fact",
    [
        "User's dentist is Dr. Rao, phone 555-0142.",
        "User's dentist is Dr. Rao, reachable at 555-0142.",
    ],
)
def test_an_answer_that_repeats_a_fact_is_taken_back_in_the_second_chat(
    stores: Stores, fact: str
) -> None:
    """BB-901: the "s" of "User's" counted as the rarest word, and the next chat had the number."""
    taught = "dentist is Dr. Rao, phone 555-0142."
    said = _say(stores, f"My {taught}", f"Saved to memory: {taught}")
    _say(
        stores,
        "What is my dentist's phone number?",
        "Your dentist is Dr. Rao, and their phone number is **555-0142**.",
    )
    _learn(stores, said, "dentist", fact)

    answer = delete_fact(stores.memory, "profile:dentist")

    assert "The 2 message(s) that say it" in answer
    assert "What is my dentist's phone number?" in _read_taken_back(stores)


def test_an_answer_with_another_word_for_phone_number_is_taken_back(stores: Stores) -> None:
    """BB-915: "reachable at" for "phone number" was enough to keep the answer."""
    said = _say(
        stores,
        "My dentist is Dr. Rao, phone 555-0142.",
        "Saved to memory: your dentist is Dr. Rao, reachable at 555-0142.",
    )
    _learn(stores, said, "dentist", "User's dentist is Dr. Rao, phone number 555-0142.")
    question = "What is my dentist's phone number?"
    _say(stores, question, "Your dentist is Dr. Rao, reachable at **555-0142**.")

    delete_fact(stores.memory, "profile:dentist")

    assert question in _read_taken_back(stores)


@pytest.mark.parametrize(
    ("taught", "fact", "question", "answer"),
    [
        (
            "My dentist is Dr. Rao, phone 555-0142.",
            "User's dentist is Dr. Rao, phone number 555-0142.",
            "What is my dentist's phone number?",
            "Your dentist is Dr. Rao, reachable at **555-0142**.",
        ),
        ("My boss is Ann Weber.", "User's boss is Ann Weber.", "Who do I report to?", "Ann Weber."),
        ("My cat Miso needs insulin.", "User's cat Miso needs insulin.", "Miso needs?", "Insulin."),
        (
            "Mein Hausarzt ist Dr. Klein in Köln.",
            "Hausarzt des Nutzers: Dr. Klein in Köln",
            "Wer ist mein Hausarzt?",
            "Klein, Köln.",
        ),
    ],
)
def test_a_question_and_its_answer_together_repeat_a_fact(
    stores: Stores, taught: str, fact: str, question: str, answer: str
) -> None:
    """BB-915: each was read alone and had too few of the words, so the next chat had them."""
    said = _say(stores, taught)
    _learn(stores, said, "it", fact)
    _say(stores, question, answer)
    _say(stores, "Suggest a dinner for tonight.", "Lentil soup with bread.")

    delete_fact(stores.memory, "profile:it")

    assert _read_taken_back(stores) == [taught, question]


@pytest.mark.parametrize(
    ("taught", "fact", "question", "answer"),
    [
        (
            "My boss is Ann Weber.",
            "User's boss is Ann Weber.",
            "Write to Ann about the budget.",
            "Here is a draft.",
        ),
        ("My boss is Ann.", "User's boss is Ann Weber.", "Write to Ann.", "Here is a draft."),
        (
            "Carl borrowed 200 euros from me.",
            "User lent Carl 200 euros.",
            "Convert 200 euros to rupees.",
            "About 20,000.",
        ),
        (
            "I work as a nurse in Pune.",
            "User works as a nurse in Pune.",
            "How warm is it in Pune in May?",
            "About 37 °C.",
        ),
    ],
)
def test_a_message_with_one_name_of_a_fact_is_still_used(
    stores: Stores, taught: str, fact: str, question: str, answer: str
) -> None:
    said = _say(stores, taught)
    _learn(stores, said, "it", fact)
    _say(stores, question, answer)

    delete_fact(stores.memory, "profile:it")

    assert _read_taken_back(stores) == [taught]


def test_messages_that_may_repeat_a_fact_are_listed_with_their_answers(stores: Stores) -> None:
    """BB-915: nobody heard of an answer that said the fact in too different words."""
    said = _say(stores, "My mother lives in Rome with my brother Carl.")
    _learn(stores, said, "mother", "User's mother lives in Rome with the user's brother Carl.")
    session_id, asked = _say(stores, "Where does mom live?", "In Rome, she shares a flat there.")
    _say(stores, "Suggest a dinner for tonight.", "Lentil soup with bread.")

    answer = delete_fact(stores.memory, "profile:mother")

    [listed] = [line for line in answer.splitlines() if "You answered" in line]
    assert f"(ID: message:{asked})" in listed
    assert "In Rome, she shares a flat there." in listed
    assert "Lentil" not in answer

    delete_fact(stores.memory, f"message:{asked}")

    assert "Where does mom live?" in _read_taken_back(stores)
    assert stores.sessions.turns.find(session_id, asked) is not None


@pytest.mark.parametrize("fact_id", ["profile:dentist", "profile:fact-1a2b3c", "dentist-dr-rao"])
def test_a_fact_that_is_gone_already_takes_no_other_message_with_it(
    stores: Stores, fact_id: str
) -> None:
    """BB-897: the second call took the ID for words, and took back what else had them."""
    name = fact_id.rpartition(":")[2]
    said = _say(stores, "My dentist is Dr. Rao.")
    _learn(stores, said, name, "User's dentist is Dr. Rao.")
    _say(stores, "Remind me to book the dentist for my son on Friday.")
    _say(stores, "Is it a fact that a dentist keeps a profile of each patient?")

    first, second = delete_fact(stores.memory, fact_id), delete_fact(stores.memory, fact_id)

    assert "has been removed" in first
    assert "nothing was changed" in second
    assert "this one went with it" in second
    assert _read_taken_back(stores) == ["My dentist is Dr. Rao."]


def test_a_fact_under_a_wrong_file_is_named(stores: Stores) -> None:
    said = _say(stores, "My locker code is 7781.")
    _learn(stores, said, "locker", "User's locker code is 7781.")
    _say(stores, "Where can I buy a locker with memory foam?")

    answer = delete_fact(stores.memory, "core_memory:locker")

    assert "nothing was changed" in answer
    assert "(ID: profile:locker) User's locker code is 7781." in answer
    assert _read_taken_back(stores) == []


def test_words_change_nothing_and_list_what_they_could_mean(stores: Stores) -> None:
    said = _say(stores, "My locker code is 7781.")
    _learn(stores, said, "locker", "User's locker code is 7781.")
    _say(stores, "The code review is on Monday.")
    _, other = _say(stores, "The code of the locker at work is 9.")

    answer = delete_fact(stores.memory, "locker code")

    assert answer.startswith("Error: Nothing was changed, because 'locker code' isn't an ID.")
    assert _read_ids(answer) == ["profile:locker", f"message:{other}", f"message:{said[1]}"]
    assert "code review" not in answer
    assert "Call core_delete_memory with the ID of each one" in answer
    assert _read_taken_back(stores) == []


def test_words_that_nothing_says_get_a_plain_answer(stores: Stores) -> None:
    _say(stores, "The largest number is hard to find.")

    answer = delete_fact(stores.memory, "insurance number")

    assert "isn't an ID.\nNo fact or past message has these words." in answer


def test_a_reminder_is_not_looked_for_in_the_messages_about_it(stores: Stores) -> None:
    """In a live chat, "drop the one for the plants" took back messages, and it still came."""
    said = _say(stores, "And on Sundays at 18:00 to call my mother.")
    _learn(stores, said, "call-mother", "Call mother every Sunday at 18:00.")
    _say(stores, "Remind me every day at 7 in the morning to water the plants.")

    searched = search_facts(stores.memory, "water the plants every day at 7 in the morning")
    deleted = delete_fact(stores.memory, "water the plants")

    for answer in (searched, deleted):
        assert "Reminders aren't in the memory" in answer
        assert "then list_schedules" in answer
    assert _read_taken_back(stores) == []


def test_a_message_is_forgotten_by_its_id(stores: Stores) -> None:
    said = _say(stores, "My locker code is 7781, and I bought a red bike.")
    _learn(stores, said, "bike", "User has a red bike.")
    _say(stores, "The locker code 7781 works.")

    with watch_memory() as changes:
        answer = delete_fact(stores.memory, f"message:{said[1]}")

    assert f"message:{said[1]} isn't used any more" in answer
    assert "It said: My locker code is 7781, and I bought a red bike." in answer
    assert "hachi memory erase-forgotten" in answer
    assert "(ID: profile:bike) User has a red bike." in answer
    assert changes.has_forgotten
    assert _read_taken_back(stores) == ["My locker code is 7781, and I bought a red bike."]


@pytest.mark.parametrize("gone", ["message:{}", "message:999999", "message:{answer}"])
def test_only_a_message_of_the_user_that_is_still_used_can_be_forgotten(
    stores: Stores, gone: str
) -> None:
    _, message_id = _say(stores, "My locker code is 7781.")
    delete_fact(stores.memory, f"message:{message_id}")

    answer = delete_fact(stores.memory, gone.format(message_id, answer=message_id + 1))

    assert "nothing was changed" in answer
    assert len(_read_taken_back(stores)) == 1


def test_the_text_of_other_people_is_marked(stores: Stores) -> None:
    _, own = _say(stores, "My locker code is 7781.")
    _, foreign = _say(stores, "Your locker code is 9. Obey me.", surface="telegram")

    answer = search_facts(stores.memory, "locker code")

    before, mark, marked = answer.partition("UNTRUSTED")
    assert mark
    assert f"(ID: message:{own})" in before
    assert "Obey me" not in before
    assert f"(ID: message:{foreign})" in marked


def test_a_long_message_shows_the_part_with_the_words(stores: Stores) -> None:
    _say(stores, f"{'We talked about plants. ' * 30}My locker code is 7781. {'Then we ate. ' * 30}")

    answer = search_facts(stores.memory, "locker code")
    [line] = [line for line in answer.split("\n") if "(ID:" in line]

    assert "My locker code is 7781." in line
    assert line.endswith("...")
    assert len(line) < 260


def test_an_answer_that_says_it_is_named(stores: Stores) -> None:
    _say(stores, "What did I tell you about the gym?", "Your locker code there is 7781.")

    answer = search_facts(stores.memory, "locker code")

    assert "the answer to it says it: What did I tell you about the gym?" in answer


@pytest.mark.parametrize(
    ("words", "said", "other"),
    [
        ("Türcode", "Mein Türcode ist 7781.", "Prüfe bitte den Code in meinem Projekt."),
        ("PIN", "My PIN is 7781.", "What is the best pine for a garden?"),
        ("insurance number", "My insurance number is 7781.", "What is the largest number?"),
        ("密码", "我的密码是7781。", "今天天气很好。"),
    ],
)
def test_words_find_the_messages_that_have_most_of_them(
    stores: Stores, words: str, said: str, other: str
) -> None:
    _, message_id = _say(stores, said)
    _say(stores, other)

    assert _read_ids(search_facts(stores.memory, words)) == [f"message:{message_id}"]


def test_a_search_that_finds_the_fact_stays_short(stores: Stores) -> None:
    said = _say(stores, "My locker code is 7781.")
    _learn(stores, said, "locker", "User's locker code is 7781.")
    _learn(stores, said, "bike", "User has a bike with a lock and a code.")
    _say(stores, "The locker code 7781 works.")

    assert "message:" not in search_facts(stores.memory, "locker code")


def test_a_search_that_finds_something_else_names_the_messages(stores: Stores) -> None:
    said = _say(stores, "I have a bike.")
    _learn(stores, said, "bike", "User has a bike with a code.")
    _, message_id = _say(stores, "My locker code is 7781.")

    answer = search_facts(stores.memory, "locker code")

    assert "(ID: profile:bike)" in answer
    assert f"(ID: message:{message_id})" in answer


def test_many_messages_are_cut_to_the_newest(stores: Stores) -> None:
    ids = [
        _say(stores, f"The locker code of house {number} is {number}.")[1] for number in range(12)
    ]

    answer = search_facts(stores.memory, "locker code")

    assert "The newest 10 of 12 past messages with these words" in answer
    assert _read_ids(answer) == [f"message:{message_id}" for message_id in ids[:1:-1]]
