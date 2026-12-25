"""BB-918: dates as programs and people of different countries write them."""

from __future__ import annotations

import pytest

from hachi.tools._table_questions import QueryError, Source, ask

_DAYS = """
28 février 2026 = 2026-02-28
28 févr. 2026 = 2026-02-28
1er mars 2026 = 2026-03-01
le 15 mars 2024 à 14h30 = 2024-03-15 14:30
15/03/2024 14 h 30 = 2024-03-15 14:30
28 de febrero de 2026 = 2026-02-28
28 ene 2026 = 2026-01-28
15/03/2024 2:30 p. m. = 2024-03-15 14:30
quinta-feira, 30 de Novembro de 2023 = 2023-11-30
5 giugno 2026 = 2026-06-05
15-03-2024 14.30 uur = 2024-03-15 14:30
28. März 2026 = 2026-03-28
9/3 2026 = 2026-03-09
12/1-2026 = 2026-01-12
Mi, 28.10.2026 um 9 Uhr = 2026-10-28 09:00
15. 3. 2021 v 14:30 = 2021-03-15 14:30
25 grudnia 2020 = 2020-12-25
1. července 2021 = 2021-07-01
2021. március 15. = 2021-03-15
२५/१२/२०२१ = 2021-12-25
2024年3月15日(金) = 2024-03-15
2024년 3월 5일 = 2024-03-05
02/28/2026 2:30:05 PM EST = 2026-02-28 14:30:05
Feb 28, 2026 5 PM = 2026-02-28 17:00
Feb-28-2026 = 2026-02-28
28/Feb/2026:14:30:00 +0000 = 2026-02-28 14:30:00
[10/Oct/2023:13:55:36 -0700] = 2023-10-10 13:55:36
Sat, 28 Feb 2026 14:30:00 +0100 = 2026-02-28 14:30:00
Tue Mar 5 15:04:11 2024 +0100 = 2024-03-05 15:04:11
Sat Feb 28 2026 14:30:00 GMT+0530 (India Standard Time) = 2026-02-28 14:30:00
2026-02-28T14:30:00Z = 2026-02-28 14:30:00
2026-02-28T14:30:00.123+05:30 = 2026-02-28 14:30:00.123
2026-02-28 14:30:00,123 = 2026-02-28 14:30:00.123
2026-02-28 14:30:00 UTC = 2026-02-28 14:30:00
20260228T143000Z = 2026-02-28 14:30:00
2024:10:14 09:31:07 = 2024-10-14 09:31:07
Feb 2026 = 2026-02-01
Feb-26 = 2026-02-01
02/2026 = 2026-02-01
"""

_NO_DAYS = (
    *("26-02-28", "2.4.9", "24. 3. 15.", "Rev 28.02.2026", "28 abc 2026", "30.02.2026", "jui 2026"),
    *("28.02.2026 25:00", "28.02.2026 14", "INV-2026", "15/2026", "Paris 2026", "12/07/4431"),
    *(
        "28.02.2026 paid",
        "2026-02-28 to 2026-03-01",
        "555-0142",
        "10.0.0.1",
        "3 items 2026",
        "2/28 2026",
    ),
)

_TIMES = {
    "with a T": ("2026-02-28T09:00:00", "2026-02-28T10:30:00", "2026-03-01T14:00:00"),
    "with a Z": ("2026-02-28T09:00:00Z", "2026-02-28T10:30:00Z", "2026-03-01T14:00:00Z"),
    "with UTC": ("2026-02-28 09:00:00 UTC", "2026-02-28 10:30:00 UTC", "2026-03-01 14:00:00 UTC"),
    "in India": ("2026-02-28 09:00:00+0530", "2026-02-28 10:30:00+0530", "2026-03-01 14:00+0530"),
    "of a log": ("2026-02-28 09:00:00,120", "2026-02-28 10:30:00,455", "2026-03-01 14:00:00,007"),
}


def _ask(cells: tuple[str, ...], sql: str) -> list[str]:
    lines = [f'{n},"{cell}"' for n, cell in enumerate(cells, 1)]
    answer = ask(Source("\n".join(["id,at", *lines]), "csv", ("data",)), sql)
    rows = answer.split("\n\n", 1)[1].splitlines()[1:]
    return rows[: next(n for n, row in enumerate(rows) if row.startswith(("(", "No rows")))]


@pytest.mark.parametrize("line", _DAYS.strip().splitlines())
def test_a_date_is_read_as_people_write_it(line: str) -> None:
    written, _, day = line.partition(" = ")

    assert _ask((written,), "SELECT to_date(at) FROM data") == [day]


@pytest.mark.parametrize("text", _NO_DAYS)
def test_a_text_that_only_looks_like_a_date_is_none(text: str) -> None:
    assert _ask((text,), "SELECT to_date(at) IS NULL FROM data") == ["1"]


@pytest.mark.parametrize("kind", _TIMES)
def test_sqlite_can_take_each_time_apart(kind: str) -> None:
    """``to_date`` left them as they are, and the month of ``... UTC`` was empty."""
    months = "SELECT strftime('%Y-%m', to_date(at)) AS m, COUNT(*) FROM data GROUP BY m ORDER BY m"

    assert _ask(_TIMES[kind], months) == ["2026-02 | 2", "2026-03 | 1"]


@pytest.mark.parametrize("kind", _TIMES)
def test_a_time_in_the_question_is_compared_with_each_form(kind: str) -> None:
    """A ``T`` is above a space letter by letter, so nothing was between nine and noon."""
    between = "SELECT id FROM data WHERE {} BETWEEN '2026-02-28 09:00' AND '2026-02-28 12:00'"

    assert _ask(_TIMES[kind], between.format("to_date(at)")) == ["1", "2"]


def test_a_time_with_a_t_is_not_compared_letter_by_letter() -> None:
    before_ten = "SELECT id FROM data WHERE at <= '2026-02-28 10:00'"

    with pytest.raises(QueryError, match=r"Use to_date\(at\), which is '2026-02-28 09:00:00'"):
        _ask(_TIMES["with a T"], before_ten)


def test_times_with_a_t_need_no_other_question_if_the_answer_is_right() -> None:
    in_february = "SELECT id FROM data WHERE at >= '2026-02-28' AND at < '2026-03-01' ORDER BY at"

    assert _ask(_TIMES["with a T"], in_february) == ["1", "2"]
    assert _ask(_TIMES["with a T"], "SELECT MAX(date(at)) FROM data") == ["2026-03-01"]


def test_a_day_is_the_one_in_the_file() -> None:
    """SQLite turns 02:00+05:30 into the evening before in UTC."""
    early = ("2026-02-28T02:00:00+05:30", "2026-02-28T23:00:00+05:30")

    assert _ask(early, "SELECT DISTINCT date(to_date(at)) FROM data") == ["2026-02-28"]


def test_times_in_different_zones_keep_them() -> None:
    """A flight from London to Delhi takes nine hours, not fourteen and a half."""
    flight = ("2026-02-28T10:00:00+00:00", "2026-03-01T00:30:00+05:30")
    hours = (
        "SELECT ROUND(24 * (julianday(MAX(to_date(at))) - julianday(MIN(to_date(at))))) FROM data"
    )
    answer = ask(Source(f"id,at\n1,{flight[0]}\n2,{flight[1]}\n", "csv", ("data",)), hours)

    assert "\n9\n" in answer
    assert "which is '2026-02-28 10:00:00+00:00' for" in answer
    assert "different zones (+00:00, +05:30)" in answer


def test_a_date_in_a_number_is_read() -> None:
    """``to_date(20260228)`` was empty, without a remark."""
    text = "id,at\n1,20260228\n2,20271231\n"

    answer = ask(Source(text, "csv", ("data",)), "SELECT to_date(at) FROM data ORDER BY at")

    assert "2026-02-28\n2027-12-31" in answer


_MOSTLY_GERMAN = (
    *("28.02.2026", "15.01.2026", "20.03.2026", "02.28.2026", "30.11.2025", "17.05.2026"),
    *("25.12.2025", "19.04.2026", "22.07.2026", "13.08.2026", "31.01.2026", "14.06.2026"),
    "03.09.2026",
)


def test_one_date_in_another_order_changes_no_other() -> None:
    """BB-924: with 02.28.2026 among them, no date was one, and 31.01.2026 was the last."""
    last = "SELECT at FROM data ORDER BY {} DESC LIMIT 1"

    with pytest.raises(QueryError, match=r"Use to_date\(at\)"):
        _ask(_MOSTLY_GERMAN, last.format("at"))
    assert _ask(_MOSTLY_GERMAN, last.format("to_date(at)")) == ["03.09.2026"]


def test_dates_in_both_orders_are_asked_about() -> None:
    both = ("02/28/2026", "03/04/2026", "28/01/2026", "13/02/2026", "01/31/2026")
    first = "SELECT at FROM data ORDER BY {} LIMIT 1"

    for column in ("at", "to_date(at)"):
        with pytest.raises(QueryError, match="'DMY'.* if .*03/04/2026' is 2026-04-03"):
            _ask(both, first.format(column))
    assert _ask(both, first.format("to_date(at, 'DMY')")) == ["28/01/2026"]


def test_numbers_with_slashes_are_no_dates_in_both_orders() -> None:
    parts = ("14/27/2019", "3/19/2021", "27/30/2024", "22/7/2018", "9/28/2020")

    assert _ask(parts, "SELECT MAX(at) FROM data") == ["9/28/2020"]
