"""Words of any script in a query and in an excerpt."""

from __future__ import annotations

import pytest

from hachi.core.storage import find_excerpt, find_words, match_any_word

_FILLER = {"zh": "今天天气很好，我们去公园散步。", "th": "วันนี้อากาศดีมากเราไปเดินเล่น "}


@pytest.mark.parametrize(
    ("language", "said", "asked", "shown"),
    [
        ("zh", "我女儿住在北京。", "谁住在北京？", "住在北京"),
        ("th", "ลูกสาวของฉันอยู่ที่กรุงเทพมหานคร", "กรุงเทพอยู่ไหน", "กรุงเทพ"),
    ],
)
def test_an_excerpt_holds_the_matching_part_of_unspaced_text(
    language: str, said: str, asked: str, shown: str
) -> None:
    """BB-401: the excerpt showed the start of the text, not the part that matched."""
    text = _FILLER[language] * 40 + said + _FILLER[language] * 40

    assert shown in find_excerpt(text, asked, 200)


def test_a_query_in_english_keeps_whole_words() -> None:
    assert match_any_word("Where does Meera live now?") == '"meera" OR "live" OR "now"'


@pytest.mark.parametrize(
    ("word", "text"),
    [
        ("cat", "User is on vacation in May."),
        ("tea", "User's wife is a teacher in the design team."),
        ("son", "User has a personal trainer."),
        ("team", "The steam engine is old."),
        ("4711", "The order number is 147110."),
    ],
)
def test_a_short_word_is_not_found_inside_another_one(word: str, text: str) -> None:
    """BB-875: facts about something else were offered for deletion as similar ones."""
    assert find_words(text, [word]) == []


@pytest.mark.parametrize(
    ("word", "text"),
    [
        ("cat", "Two cats."),
        ("team", "The teams met."),
        ("allergic", "She has an allergy."),
        ("allergy", "Meine Nussallergie ist schlimm."),
        ("memory", "core_save_memory"),
        ("save", "core_save_memory"),
        ("北京", "我住在北京。"),
    ],
)
def test_a_word_is_found_in_another_form(word: str, text: str) -> None:
    assert find_words(text, [word]) == [word]
