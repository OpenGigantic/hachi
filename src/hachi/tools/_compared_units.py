"""Find where a question subtracts or compares amounts that have different units."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, NamedTuple

from hachi.tools._compared_values import find_comparisons
from hachi.tools._operands import find_operations
from hachi.tools._select_items import read_new_names, unquote
from hachi.tools._units import are_of_one_kind, find_unit

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from hachi.tools._table_questions import Finding
    from hachi.tools._units import Unit

    _Span = tuple[int, int]

_FUNCTIONS = frozenset({"to_number", "sum", "total", "avg", "min", "max", "round", "abs"})
_FUNCTIONS |= {"coalesce", "ifnull", "cast"}
_CALL = re.compile(rf"\s*({'|'.join(sorted(_FUNCTIONS))})\s*\((.*)\)\s*", re.IGNORECASE | re.S)
_REST = re.compile(r"(?:,\s*[-+]?[0-9.]+|\sas\s+(?:real|integer|float|numeric))\s*$", re.IGNORECASE)
_READ = re.compile(
    r"\s*(?:[\w$]+\s*\.\s*)?([\w$]+|\"[^\"]+\"|`[^`]+`|\[[^\]]+\])\s*((?:,\s*'[^']*'\s*)*)", re.S
)
_QUOTED = re.compile(r"'([^']*)'")
_SIGNS = frozenset({".", ","})
_NO_NAMES = frozenset("().,") | {"0", "as", "real", "integer", "float", "numeric"}


class Measured(NamedTuple):
    """A value in a question whose unit is known.

    Attributes:
        column: The column that it comes from, or an empty text for one such as ``'2 kg'``.
        unit: The unit of its number.
    """

    column: str
    unit: Unit


def find_unlike_units(finding: Finding) -> list[dict[_Span, Measured]]:
    """Return the values that a question adds, subtracts, or compares in different units.

    A value that is multiplied or divided isn't among them, because that can be the conversion.
    Neither are units that have nothing to do with each other, such as those of 2 kg and 3 pieces.

    Returns:
        For each such calculation or comparison where its values are, in their order, without
        those that have no known unit.
    """
    known = _find_units(finding)
    unlike = []
    for spans in _find_groups(finding.sql) if known else ():
        values = {span: _read_value(finding, span, known) for span in sorted(spans)}
        found = {span: value for span, value in values.items() if value}
        units = {value.unit for value in found.values()}
        columns = [value for value in found.values() if value.column]
        # The question can say '$5' and mean the number, but not in another column.
        are_prices = len(columns) == len(found) and all(unit.is_money for unit in units)
        if columns and len(units) > 1 and (are_prices or are_of_one_kind(units)):
            unlike.append(found)
    return unlike


def _find_units(finding: Finding) -> Mapping[str, Measured]:
    """Return the names in a question that stand for amounts in only one unit."""
    given: dict[str, set[Measured | None]] = {}
    for column in (column for table in finding.used_tables for column in table.columns):
        unit = column.writing.only_unit
        value = Measured(column.name, unit) if unit else None
        given.setdefault(column.name.lower(), set()).add(value)
    known = {name: found for name, (found, *more) in given.items() if found and not more}
    named = dict(known)
    for name, meaning in read_new_names(finding.sql).items():
        inside = {meaning.column} if meaning.column else set(meaning.inside)
        columns = inside & known.keys()
        ways = {word for word in inside if word[:1] == "'"}
        others = inside - columns - ways - _FUNCTIONS - _NO_NAMES
        is_plain = not others or ("." in inside and len(others) == 1)  # The name of a table.
        value = known[columns.pop()] if len(columns) == 1 and is_plain else None
        value = _convert(value, " ".join(ways)) if value else None
        if value is None or named.get(name, value) != value:
            named.pop(name, None)
        else:
            named[name] = value
    return named


def _find_groups(sql: str) -> Iterable[set[_Span]]:
    """Return the values that have to be in one unit, such as a, b, and c in ``a - b < c - d``."""
    operations = [*find_operations(sql)]
    scaled = {span for each in operations if each.sign in "*/%" for span in (each.left, each.right)}
    pairs = [(each.left, each.right) for each in operations if each.sign in "+-"]
    groups: list[set[_Span]] = []
    for pair in (*pairs, *find_comparisons(sql)):
        spans = {span for span in pair if span and span not in scaled}
        together = [group for group in groups if group & spans]
        groups = [group for group in groups if not group & spans]
        groups.append(spans.union(*together))
    return groups


def _read_value(finding: Finding, span: _Span, known: Mapping[str, Measured]) -> Measured | None:
    """Return the column and the unit of a value such as ``SUM(to_number(net))`` or ``'2 kg'``."""
    text = finding.sql[slice(*span)]
    if quoted := _QUOTED.fullmatch(text):
        unit = finding.amounts.find_unit_of(quoted[1])
        return Measured("", unit) if unit else None
    while call := _CALL.fullmatch(text):
        text = _REST.sub("", call[2])
    found = _READ.fullmatch(text)
    value = known.get(unquote(found[1]).lower()) if found else None
    return _convert(value, found[2]) if found and value else None


def _convert(value: Measured, ways: str) -> Measured | None:
    """Return a value after ``to_number(..., 'kg')``, or None if nobody knows its unit."""
    wanted = [text for text in _QUOTED.findall(ways) if text not in _SIGNS]
    if not wanted:
        return value
    unit = find_unit(wanted[0]) if len(wanted) == 1 else None
    return value._replace(unit=unit) if unit else None
