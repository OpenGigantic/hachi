"""Which facts are deleted along as copies, and which are only named."""

from __future__ import annotations

import pytest

from hachi.core.runtime._same_facts import is_copy
from hachi.core.storage import has_same_words


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("The dentist is Dr. Rao.", "Dr. Rao is the dentist."),
        ("User lives in Pune.", "The user currently lives in Pune."),
        ("User\u2019s cat is Tea.", "User's cat is Tea."),
        (
            "User's dentist is Dr. Rao, phone 555-0142.",
            "User's dentist is Dr. Rao (phone: 555-0142)",
        ),
        ("用户的门禁密码是7781。", "用户的门禁密码是7781"),
    ],
)
def test_the_same_words_in_the_same_order_are_a_copy(one: str, other: str) -> None:
    assert is_copy(one, other)
    assert is_copy(other, one)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("User flies from Rome to Paris.", "User flies to Rome from Paris."),
        ("User's blood type is A+.", "User's blood type is A-."),
        ("User's balance is -200.", "User's balance is 200."),
        ("User paid $50 to Ann.", "User paid €50 to Ann."),
        ("User's code is 1-1-2.", "User's code is 1-2-1."),
        ("User's PIN is 1.234.", "User's PIN is 12.34."),
        ("User's email is a.b@x.com.", "User's email is ab@x.com."),
        ("User likes C++.", "User likes C#."),
        ("User was a smoker.", "User is a smoker."),
        ("User has two cats.", "User had two cats."),
        ("User's key is in the box.", "User's key is on the box."),
        ("User can eat nuts.", "User can't eat nuts."),
        ("User's mother is Ann.", "User is Ann's mother."),
        ("The user owes Ann 50 euros.", "Ann owes the user 50 euros."),
        ("Bo is taller than Ann.", "Ann is taller than Bo."),
        ("安娜比波高。", "波比安娜高。"),
    ],
)
def test_a_fact_about_something_else_is_no_copy(one: str, other: str) -> None:
    """BB-899: it was deleted together with the forgotten one."""
    assert not is_copy(one, other)
    assert not is_copy(other, one)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("User is allergic to nuts and milk.", "User is allergic to milk and nuts."),
        ("User's locker code: 7781", "7781 is the user's locker code."),
        ("User's birthday is May 3.", "User's birthday is 3 May."),
        ("User's code is 5550142.", "User's code is 555-0142."),
        ("Der Türcode ist 7781.", "7781 ist der Türcode."),
    ],
)
def test_the_same_words_in_another_order_are_noticed(one: str, other: str) -> None:
    """BB-899: the user heard that the fact was gone, and another message still had it."""
    assert has_same_words(one, other)
    assert has_same_words(other, one)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("User's locker code is 7781.", "User's door code is 7781."),
        ("User is allergic to nuts.", "User is allergic to nuts and milk."),
        ("The user", "The user is here."),
    ],
)
def test_a_fact_with_another_word_is_not_the_same(one: str, other: str) -> None:
    assert not has_same_words(one, other)
    assert not is_copy(one, other)
