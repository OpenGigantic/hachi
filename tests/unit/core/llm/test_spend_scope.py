"""The daily ledger gets each dollar that a session spends once (BB-1368)."""

from __future__ import annotations

import sqlite3
import threading

import pytest

from hachi.core.llm import SpendScope


def test_only_new_spending_is_written() -> None:
    scope, written = SpendScope(), []
    for total in (1.0, 1.0, 1.5):
        scope.record_new_spend(lambda total=total: total, written.append)
    assert written == [1.0, 0.5]
    assert scope.recorded_usd == 1.5


def test_a_failed_write_is_made_up_for_by_the_next_one() -> None:
    def fail(_usd: float) -> None:
        raise sqlite3.OperationalError("database is locked")

    scope, written = SpendScope(), []
    with pytest.raises(sqlite3.OperationalError):
        scope.record_new_spend(lambda: 1.0, fail)
    scope.record_new_spend(lambda: 1.5, written.append)
    assert written == [1.5]


def test_a_turn_and_a_title_that_finish_together_write_each_dollar_once() -> None:
    scope, written = SpendScope(), []
    is_writing, may_finish = threading.Event(), threading.Event()

    def write(usd: float) -> None:
        written.append(usd)
        is_writing.set()
        may_finish.wait(timeout=10)

    turn, title = (
        threading.Thread(target=scope.record_new_spend, args=(lambda: 1.0, write)) for _ in "ab"
    )
    turn.start()
    assert is_writing.wait(timeout=10)
    title.start()
    title.join(timeout=0.2)  # long enough to write too, if nothing held it back
    may_finish.set()
    turn.join()
    title.join()

    assert written == [1.0]
