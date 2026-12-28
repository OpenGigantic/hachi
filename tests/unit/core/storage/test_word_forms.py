"""Which words a text holds, in other forms, in other scripts, and as part of a compound."""

from __future__ import annotations

import pytest

from hachi.core.storage import find_words, holds_most, read_words


@pytest.mark.parametrize(
    ("word", "text"),
    [
        ("7781", "我的门禁密码是7781。"),
        ("7781", "รหัสคือ7781ครับ"),
        ("7781", "비밀번호는 7781입니다."),
        ("7781", "The code is 7781."),
        ("7781", "PIN7781"),
        ("rex", "我的狗叫Rex。"),
        ("wifi", "办公室wifi密码"),
        ("باب", "رمز الباب هو 7781"),
        ("كلب", "عندي قطة والكلب كبير"),
        ("code", "Der Türcode ist 7781"),
        ("arzt", "Mein Zahnarzt heißt Rao"),
        ("hund", "Mein Schäferhund heißt Rex"),
        ("allergie", "Ich habe eine Erdnussallergie"),
        ("run", "New running shoes"),
        ("running", "I run every day."),
        ("dog", "Come here, doggy!"),
        ("die", "The plant died."),
        ("baby", "Two babies"),
        ("cities", "Which city?"),
        ("5550142", "Call 555-0142."),
        ("1000", "It costs 1,000 euros."),
    ],
)
def test_a_word_is_found_in_every_script_and_form(word: str, text: str) -> None:
    """BB-898: a code beside Chinese characters or in a German compound wasn't found."""
    assert find_words(text, [word]) == [word]


@pytest.mark.parametrize(
    ("word", "text"),
    [
        ("1204512", "My order is 1204599."),
        ("20240503", "The backup of 20240117"),
        ("120451", "Order 9912045 77"),
        ("7781", "My order 77812 is late."),
        ("555", "Call 5550142."),
        ("interest", "It was cold last winter."),
        ("country", "I have an account."),
        ("राम", "वाक्य में विराम"),
        ("घर", "एक पुराना घराना"),
        ("car", "A red card"),
        ("off", "A good offer"),
        ("king", "I am looking for a book."),
        ("rent", "Two different things"),
        ("pass", "I need a compass."),
    ],
)
def test_a_word_that_only_looks_alike_is_not_found(word: str, text: str) -> None:
    """BB-898: a number with the same first digits counted as the same number."""
    assert find_words(text, [word]) == []


def test_a_number_in_groups_is_found_written_as_one() -> None:
    fact = read_words("User's phone number is 555-0142.")

    assert find_words("My phone is 5550142.", fact) == ["phone", "555", "0142"]
    assert find_words("My phone is 5550199.", fact) == ["phone"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("My locker code is 7781.", True),
        ("Where can I buy a locker?", False),
        ("The code review is on Monday.", False),
    ],
)
def test_a_text_is_about_two_words_if_it_has_both(text: str, *, expected: bool) -> None:
    assert holds_most(text, ["locker", "code"]) is expected


def test_nothing_is_about_no_words() -> None:
    assert not holds_most("Anything", [])
