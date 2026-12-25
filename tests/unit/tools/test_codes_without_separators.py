"""BB-991: texts that a question writes in another way than the file weren't found anymore."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]


def _write(cells: str) -> str:
    return "id;code\n" + "".join(f"{n};{cell}\n" for n, cell in enumerate(cells.split("|")))


@pytest.mark.parametrize(
    ("cells", "asked", "meant"),
    [
        ("114 55|411 03|211 22", "11455", "114 55"),
        ("SW1 2345|SW1 2346", "SW12345", "SW1 2345"),
        ("12-34-56|20-00-31", "123456", "12-34-56"),
        ("AB-12-34|AB-12-35", "AB1234", "AB-12-34"),
        ("AB-12-34|AB-12-35", "ab-1234", "AB-12-34"),
        ("12-345|12-346", "12345", "12-345"),
        ("AB1234|x", "AB 12 34", "AB1234"),
        ("12\u201334\u201356|x", "123456", "12\u201334\u201356"),
        ("Germany*|France", "Germany", "Germany*"),
        ("Disney+|Canal+", "Disney", "Disney+"),
        ("Notepad++|x", "notepad", "Notepad++"),
    ],
)
def test_the_cell_that_is_meant_is_named(ask: Ask, cells: str, asked: str, meant: str) -> None:
    refused = ask(_write(cells), f"SELECT id FROM data WHERE code = '{asked}'")

    assert f"Use code = '{meant}'" in refused
    assert ask(_write(cells), f"SELECT id FROM data WHERE code = '{meant}'") == "0"


@pytest.mark.parametrize(
    ("cells", "asked"),
    [
        ("1-12|11-2|x", "112"),
        ("Room 1-12|Room 11-2", "Room 112"),
        ("12-345|x", "123-45"),
        ("12.34.5|x", "12345"),
        ("A*|B|C", "A"),
        ("O+|A-", "O"),
        ("S24+|S23", "S24"),
        ("C++|C#", "C"),
    ],
)
def test_another_code_is_not_named(ask: Ask, cells: str, asked: str) -> None:
    others = [cell for cell in cells.split("|") if cell != asked]
    answer = ask(_write("|".join(others)), f"SELECT COUNT(*) FROM data WHERE code = '{asked}'")

    assert answer == "0"


_NAMES = "id,first,last\n1,Ann,Lee\n2,Bob,Ray\n3,ANN,LEE\n"


@pytest.mark.parametrize(
    ("condition", "better"),
    [
        ("LOWER(first) || ' ' || LOWER(last) = 'Ann Lee'", "'ann lee'"),
        ("LOWER(last) || ', ' || LOWER(first) IN ('Lee, Ann')", "'lee, ann'"),
        ("LOWER(last) || ', ' || LOWER(first) IN ('ray, bob', 'Lee, Ann')", "'lee, ann'"),
        ("UPPER(first) || UPPER(last) <> 'AnnLee'", "'ANNLEE'"),
        ("LOWER(TRIM(first)) || LOWER(last) = 'AnnLee'", "'annlee'"),
        ("LOWER(TRIM(first)) || ' ' || LOWER(TRIM(last)) = 'Ann Lee'", "'ann lee'"),
        ("'Ann Lee' = LOWER(first) || ' ' || LOWER(last)", "'ann lee'"),
        ("CASE LOWER(first) || ' ' || LOWER(last) WHEN 'Ann Lee' THEN 1 ELSE 0 END", "'ann lee'"),
        ("first || ' ' || LOWER(last) = 'Ann Lee'", "'Ann Lee' COLLATE NOCASE"),
        ("LOWER(first) || ' ' || LOWER(last) = 'Zoe Lee'", ""),
        ("LOWER(first) || ' Mc' || LOWER(last) = 'ann Mclee'", ""),
        ("first || ' ' || LOWER(last) = 'Ann lee'", ""),
        ("first || LOWER(last) || LOWER(last) = 'Annleelee'", ""),
        ("LOWER(first) || ' ' || LOWER(last) = 'ann lee'", ""),
        ("LOWER(first) || ' ' || LOWER(last) = 'ann lee' AND first = 'Ann'", ""),
    ],
)
def test_names_that_are_put_together_in_small_letters(
    ask: Ask, condition: str, better: str
) -> None:
    answer = ask(_NAMES, f"SELECT COUNT(*) FROM data WHERE {condition}")

    assert f"Write {better}." in answer if better else "never gives" not in answer


def test_a_street_in_capitals_is_found(ask: Ask) -> None:
    table = (
        "id,address\n1,Hauptstra\u00dfe 5\n2,HAUPTSTRASSE 17\n3,HAUPTSTRA\u1e9eE 11\n"
        "4,HAUPTSTRA\u00dfE 13\n5,Gasse 1\n"
    )
    found = "SELECT group_concat(id) FROM data WHERE address LIKE '{}'"

    assert ask(table, found.format("%Stra\u00dfe 1%")) == "2,3,4"
    assert ask(table, found.format("%STRA\u1e9eE%")) == "1,2,3,4"
