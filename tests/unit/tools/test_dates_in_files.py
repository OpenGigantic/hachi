"""BB-912: dates such as 28.02.2026, which SQLite compares letter by letter."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_PAYMENTS = "invoice,date,amount\n1,9/17/2025,10\n2,2/25/2026,20\n3,2/7/2026,40\n4,3/9/2026,80\n"
_BILLS = "invoice,date\n1113,1 Apr 2026\n1000,7 Apr 2026\n1200,12 Dec 2024\n1300,3 Feb 2025\n"
_GERMAN = "invoice,date\n1,31.12.2025\n2,09.06.2025\n3,02.03.2026\n"
_OPEN = "invoice,date\n1,3/4/2026\n2,5/3/2026\n3,1/12/2025\n"
_LETTERS = "compares them letter by letter, and that changes the answer here. Use "


@pytest.mark.parametrize(
    ("text", "sql", "advice"),
    [
        (
            _PAYMENTS,
            "SELECT SUM(amount) AS total FROM payments WHERE date >= '2/15/2026' "
            "AND date <= '3/10/2026'",
            "to_date(date), which is '2025-09-17' for '9/17/2025', and write '2026-02-15' "
            "instead of '2/15/2026'.",
        ),
        (
            _PAYMENTS,
            "SELECT SUM(amount) AS total FROM payments WHERE date >= '2026-02-15' "
            "AND date <= '2026-03-10'",
            "to_date(date), which is '2025-09-17' for '9/17/2025'.",
        ),
        (
            _BILLS,
            "SELECT * FROM bills.csv ORDER BY date ASC LIMIT 1",
            "to_date(date), which is '2026-04-01' for '1 Apr 2026'.",
        ),
        (
            _BILLS,
            "SELECT MIN(date) AS oldest_date, invoice FROM bills",
            "to_date(date), which is '2026-04-01' for '1 Apr 2026'.",
        ),
        (
            _GERMAN,
            "SELECT * FROM invoices.csv ORDER BY date DESC LIMIT 1",
            "to_date(date), which is '2025-12-31' for '31.12.2025'.",
        ),
        (
            _GERMAN,
            "SELECT * FROM orders.csv ORDER BY strftime('%Y-%m-%d', date) DESC LIMIT 5",
            "to_date(date), which is '2025-12-31' for '31.12.2025'.",
        ),
    ],
)
def test_a_wrong_answer_by_letters_is_refused(ask: Ask, text: str, sql: str, advice: str) -> None:
    """The oldest bill was the one of 1 April 2026, and the payments of a month were 4563."""
    for name in ("payments", "bills.csv", "bills", "invoices.csv", "orders.csv"):
        sql = sql.replace(f"FROM {name}", "FROM data")
    assert _LETTERS + advice in ask(text, sql)


@pytest.mark.parametrize(
    ("text", "sql", "answer"),
    [
        (
            _PAYMENTS,
            "SELECT SUM(amount) FROM data WHERE to_date(date) >= '2026-02-15' "
            "AND to_date(date) <= '2026-03-10'",
            "100",
        ),
        (_BILLS, "SELECT invoice FROM data ORDER BY to_date(date) LIMIT 1", "1200"),
        (_BILLS, "SELECT MIN(to_date(date)) FROM data", "2024-12-12"),
        (_GERMAN, "SELECT invoice FROM data ORDER BY to_date(date) DESC LIMIT 1", "3"),
        (
            _GERMAN,
            "SELECT strftime('%Y-%m', to_date(date)) AS m FROM data ORDER BY m",
            "2025-06 / 2025-12 / 2026-03",
        ),
        (
            _GERMAN,
            "SELECT julianday(MAX(to_date(date))) - julianday(MIN(to_date(date))) FROM data",
            "266",
        ),
    ],
)
def test_the_advice_gives_the_right_answer(ask: Ask, text: str, sql: str, answer: str) -> None:
    """What a refusal tells the model to write has to work."""
    assert ask(text, sql) == answer


@pytest.mark.parametrize(
    ("text", "sql", "answer"),
    [
        (
            _GERMAN,
            "SELECT invoice FROM data ORDER BY substr(date, 7, 4) DESC, substr(date, 4, 2) DESC, "
            "substr(date, 1, 2) DESC",
            "3 / 1 / 2",
        ),
        (
            _PAYMENTS,
            "SELECT SUM(amount) FROM data WHERE split_part(date, '/', 1) = '2' "
            "AND split_part(date, '/', 3) = '2026'",
            "60",
        ),
        (_PAYMENTS, "SELECT invoice FROM data WHERE date = '2/7/2026'", "3"),
        (_PAYMENTS, "SELECT COUNT(DISTINCT date) FROM data", "4"),
        (_BILLS, "SELECT COUNT(*) FROM data WHERE date LIKE '%2026'", "2"),
        (_BILLS, "SELECT date FROM data WHERE invoice = 1200", "12 Dec 2024"),
        (_OPEN, "SELECT date FROM data ORDER BY invoice LIMIT 1", "3/4/2026"),
    ],
)
def test_a_question_that_the_letters_do_not_change_is_answered(
    ask: Ask, text: str, sql: str, answer: str
) -> None:
    """Most chats took the date apart themselves, and were right."""
    assert ask(text, sql) == answer


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT invoice FROM data ORDER BY date",
        "SELECT MAX(date) FROM data WHERE date > '2026-01-01'",
        "SELECT to_date(date) FROM data",
    ],
)
def test_nobody_knows_which_day_3_4_2026_is(ask: Ask, sql: str) -> None:
    """Neither the day nor the month is above 12 in the whole column."""
    answer = ask(_OPEN, sql)
    assert "'DMY') if '3/4/2026' is 2026-04-03, or " in answer
    assert "'MDY') if it is 2026-03-04" in answer


@pytest.mark.parametrize(
    ("form", "answer"),
    [
        ("DMY", "3 / 2 / 1"),
        ("dd/mm/yyyy", "3 / 2 / 1"),
        ("%d/%m/%Y", "3 / 2 / 1"),
        ("MDY", "3 / 1 / 2"),
        ("%m/%d/%Y", "3 / 1 / 2"),
    ],
)
def test_the_second_value_says_what_comes_first(ask: Ask, form: str, answer: str) -> None:
    """The user, or another column, can tell it."""
    assert ask(_OPEN, f"SELECT invoice FROM data ORDER BY to_date(date, '{form}')") == answer


def test_a_form_that_the_column_contradicts_is_refused(ask: Ask) -> None:
    """9/17/2025 shows that 3/9/2026 is in March."""
    answer = ask(_PAYMENTS, "SELECT to_date(date, 'DMY') FROM data")
    assert "The other dates in the files show that '2/7/2026' is 2026-02-07." in answer


def test_a_date_in_another_form_beside_to_date_is_refused(ask: Ask) -> None:
    """2026-02-07 is before 2/15/2026 letter by letter, whatever the dates are."""
    answer = ask(_PAYMENTS, "SELECT SUM(amount) FROM data WHERE to_date(date) >= '2/15/2026'")
    assert "so write '2026-02-15' instead of '2/15/2026'." in answer


def test_a_date_beside_to_date_is_checked_if_most_cells_have_none(ask: Ask) -> None:
    """All dates were after 13.12.2025, because 2 is above 1."""
    text = "v,due\n1,TBD\n2,TBD\n4,15.11.2025\n8,19.12.2025\n16,TBD\n"
    answer = ask(text, "SELECT SUM(v) FROM data WHERE to_date(due) >= '13.12.2025'")
    assert "write '2025-12-13' instead of '13.12.2025'." in answer


def test_the_same_word_in_most_cells_is_no_reason_to_compare_letters(ask: Ask) -> None:
    """Only a column with many different texts is one of texts."""
    dates = ("28.3.2026", "29.9.2025", "28.10.2025")
    sql = "SELECT id FROM data WHERE due > '2026-01-05' ORDER BY id"
    rows = "".join(f"{n},{cell}\n" for n, cell in enumerate(("TBD",) * 7 + dates))
    assert _LETTERS + "to_date(due)" in ask("id,due\n" + rows, sql)
    notes = "".join(f"{n},{cell}\n" for n, cell in enumerate(("a", "b", "c", "d", *dates)))
    assert ask("id,due\n" + notes, sql) == "0 / 1 / 2 / 3 / 4 / 5 / 6"


def test_the_texts_without_a_date_dont_come_first(ask: Ask) -> None:
    """The oldest bill isn't the one whose date is still open."""
    text = "id,due\n1,28.02.2026\n2,TBD\n3,01.02.2026\n"
    answer = ask(text, "SELECT id FROM data ORDER BY to_date(due) LIMIT 1")
    assert "Write to_date(due) NULLS LAST" in answer
    last = ask(text, "SELECT id FROM data ORDER BY to_date(due) NULLS LAST LIMIT 1")
    assert last == "3 / to_date found no date in 'TBD'."


def test_a_date_that_two_files_read_in_two_ways_is_not_guessed(ask: Ask) -> None:
    """The day comes first in one file and the month in the other one, so all bills were found."""
    bills = "nr,due\n1,30/01/2026\n2,07/08/2026\n"
    sql = "SELECT id FROM data JOIN \"bills.csv\" ON id = nr WHERE paid >= '1/10/2027' ORDER BY id"
    table = "id,paid\n1,1/16/2026\n2,1/12/2027\n"
    answer = ask(table, sql, bills=bills)
    assert "and write '2027-10-01' or '2027-01-10' instead of '1/10/2027'." in answer
    right = sql.replace("paid >= '1/10/2027'", "to_date(paid) >= '2027-01-10'")
    assert ask(table, right, bills=bills) == "2"


def test_a_function_of_another_database_is_told_apart(ask: Ask) -> None:
    """A chat ran out of tokens after ``no such function: strptime``."""
    sql = "SELECT strftime('%Y-%m-%d', strptime(date, '%d %b %Y')) FROM data"
    assert "no such function: strptime. to_date(x) reads a date in any form" in ask(_BILLS, sql)


def test_a_word_among_the_dates_does_not_come_last(ask: Ask) -> None:
    """TBD is above each date letter by letter, so it was the newest one."""
    text = "id,due\n1,2026-02-28\n2,TBD\n3,2026-03-05\n"
    answer = ask(text, "SELECT id FROM data ORDER BY due DESC LIMIT 1")
    assert "'TBD' in due is no date, but SQLite puts it after each date" in answer
    answer = ask(text, "SELECT id FROM data ORDER BY to_date(due) DESC LIMIT 1")
    assert answer == "3 / to_date found no date in 'TBD'."


@pytest.mark.parametrize(
    ("column", "cells"),
    [
        ("d", ("28/02/2026", "2/28/2026", "3/4/2026")),
        ("d", ("2026-02-28", "2026-03-05", "2025-12-17")),
    ],
)
def test_what_is_no_column_of_other_dates_is_sorted_as_text(
    ask: Ask, column: str, cells: tuple[str, ...]
) -> None:
    """Contradicting dates and sorted dates keep the order of their letters."""
    text = f"{column}\n" + "".join(f"{cell}\n" for cell in cells)
    assert ask(text, f"SELECT {column} FROM data ORDER BY {column}") == " / ".join(sorted(cells))


@pytest.mark.parametrize(
    ("column", "rows"),
    [("release", "3.9.8 / 3.10.2 / 3.10.12"), ("version", "9.4.10 / 13.1.12 / 13.2.24")],
)
def test_versions_are_not_sorted_as_dates(ask: Ask, column: str, rows: str) -> None:
    """They go by their parts. As dates, 9.4.10 would be a day in 2010."""
    text = "\n".join([column, *reversed(rows.split(" / "))]) + "\n"

    assert ask(text, f"SELECT {column} FROM data ORDER BY {column}") == rows


@pytest.mark.parametrize(
    ("cell", "day"),
    [
        ("28.2.2026", "2026-02-28"),
        ("28/02/26", "2026-02-28"),
        ("28-Feb-2026", "2026-02-28"),
        ("28. Februar 2026", "2026-02-28"),
        ("February 28, 2026", "2026-02-28"),
        ("Sat, 28 Feb 2026", "2026-02-28"),
        ("2026/2/28", "2026-02-28"),
        ("2/28/2026 2:30 PM", "2026-02-28 14:30"),
        ("28.02.2026 9:05", "2026-02-28 09:05"),
        ("2026-02-28T14:30:00Z", "2026-02-28 14:30:00"),
        ("2026-02-28 14:30:15.123 +05:30", "2026-02-28 14:30:15.123"),
        ("2026-02-28 12:55 AM", "2026-02-28 00:55"),
        ("2026-02-28 11:05:09 pm", "2026-02-28 23:05:09"),
    ],
)
def test_the_forms_that_to_date_reads(ask: Ask, cell: str, day: str) -> None:
    """People and programs write the same day in many forms."""
    assert ask("id\n1\n", f"SELECT to_date('{cell}') FROM data") == day


@pytest.mark.parametrize(
    "cell", ["30.02.2026", "2026-02-30", "28 Feb", "28.02.", "26-02-28", "soon"]
)
def test_a_text_without_a_whole_date_is_named(ask: Ask, cell: str) -> None:
    """A day that doesn't exist, and half a date, have no value."""
    answer = ask("id\n1\n", f"SELECT to_date('{cell}') FROM data")
    assert answer == f" / to_date found no date in '{cell}'."


@pytest.mark.parametrize(
    "order",
    ["COUNT(date)", "n", "2", "COUNT(DISTINCT date)", "COUNT(date) DESC LIMIT 5 --"],
)
def test_days_with_as_many_payments_can_be_in_any_order(ask: Ask, order: str) -> None:
    """BB-922: ``COUNT(date)`` counted as an order by the date, so a right answer was refused."""
    payments = "invoice,date\n1,2.3.2026\n2,10.2.2026\n3,28.1.2026\n4,28.1.2026\n5,2.3.2026\n"

    per_day = "SELECT date, COUNT(date) AS n FROM data GROUP BY date ORDER BY"

    assert "28.1.2026 | 2" in ask(payments, f"{per_day} {order} DESC")
    assert _LETTERS in ask(payments, f"{per_day} n DESC, date")


_VISITS = "id,at\n1,2026-02-28 09:00\n2,2026-02-28 10:30\n3,2026-03-01 14:00\n"


@pytest.mark.parametrize(
    ("cast", "advice", "better", "rows"),
    [
        ("CAST(at AS DATE)", "Use date(to_date(...))", "date(to_date(at))", "2026-02-28 | 2"),
        ("cast(to_date(at) as timestamp)", "Use to_date(...)", "to_date(at)", "09:00 | 1"),
        ("CAST(trim(at) AS TIME)", "Use time(to_date(...))", "time(to_date(at))", "09:00:00 | 1"),
    ],
)
def test_a_cast_to_a_date_is_refused(
    ask: Ask, cast: str, advice: str, better: str, rows: str
) -> None:
    """BB-923: all visits of a year were one group, which was called 2026."""
    per_day = "SELECT {0} AS day, COUNT(*) FROM data GROUP BY {0}"

    assert f"{advice} instead." in ask(_VISITS, per_day.format(cast))
    assert rows in ask(_VISITS, per_day.format(better))


def test_a_column_that_is_called_date_is_no_cast(ask: Ask) -> None:
    codes = "SELECT CAST((SELECT MAX(id) AS date FROM data) AS TEXT) AS date"

    assert ask(_VISITS, codes) == "3"
