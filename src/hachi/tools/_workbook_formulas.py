"""Check that a formula calculates inside its workbook, and write it as Excel stores it.

Only what is known to stay inside is allowed: functions by their names, and cells of this
workbook. Anything else is refused, so a new function that fetches or sends something doesn't
get through because nobody has listed it.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.core.errors import ToolError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from openpyxl.formula.tokenizer import Token

_MOST_CHARACTERS = 8_192
_MOST_TEXT_CHARACTERS = 255
_TEXT = re.compile(r'"[^"]*"')
_NUMBER = re.compile(r"(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:E[+-]?[0-9]+)?", re.IGNORECASE)
_REFERENCE = re.compile(
    r"(?:(?P<sheet>'(?:[^']|'')+'|[^'!\[\]]+)!)?"
    r"(?P<cells>\$?[A-Z]{1,3}\$?[1-9][0-9]{0,6}(?::\$?[A-Z]{1,3}\$?[1-9][0-9]{0,6})?"
    r"|\$?[A-Z]{1,3}:\$?[A-Z]{1,3}|\$?[1-9][0-9]{0,6}:\$?[1-9][0-9]{0,6})",
    re.IGNORECASE | re.ASCII,
)
# These send, fetch, or start something, in Excel, LibreOffice, or Google Sheets. INDIRECT can
# name another file in a text.
_REACH_OUTSIDE = frozenset(
    {
        "CALL",
        "COPILOT",
        "CUBEKPIMEMBER",
        "CUBEMEMBER",
        "CUBEMEMBERPROPERTY",
        "CUBERANKEDMEMBER",
        "CUBESET",
        "CUBESETCOUNT",
        "CUBEVALUE",
        "DDE",
        "DETECTLANGUAGE",
        "EXEC",
        "GOOGLEFINANCE",
        "GOOGLETRANSLATE",
        "IMAGE",
        "IMPORTDATA",
        "IMPORTFEED",
        "IMPORTHTML",
        "IMPORTRANGE",
        "IMPORTXML",
        "INDIRECT",
        "PY",
        "REGISTER",
        "REGISTER.ID",
        "RTD",
        "SQL.REQUEST",
        "STOCKHISTORY",
        "TRANSLATE",
        "WEBSERVICE",
    }
)
_LINK = "HYPERLINK"
_LINK_INSIDE = '"#'
# Excel shows #NAME? for these functions, which are newer than the format, without the prefix.
_PREFIX = "_xlfn."
_NEWER = frozenset(
    {
        "AGGREGATE",
        "CEILING.MATH",
        "CONCAT",
        "DAYS",
        "FLOOR.MATH",
        "FORECAST.LINEAR",
        "IFNA",
        "IFS",
        "ISOWEEKNUM",
        "MAXIFS",
        "MINIFS",
        "MODE.SNGL",
        "NORM.DIST",
        "NORM.INV",
        "NORM.S.DIST",
        "NORM.S.INV",
        "NUMBERVALUE",
        "PERCENTILE.EXC",
        "PERCENTILE.INC",
        "QUARTILE.EXC",
        "QUARTILE.INC",
        "RANK.AVG",
        "RANK.EQ",
        "STDEV.P",
        "STDEV.S",
        "SWITCH",
        "TEXTJOIN",
        "VAR.P",
        "VAR.S",
        "XLOOKUP",
        "XMATCH",
        "XOR",
    }
)


class FormulaError(ToolError):
    """A formula can't be saved. The message is the rest of a sentence about it."""


def write_formula(formula: str, sheets: Mapping[str, str]) -> str:
    """Return *formula* as Excel stores it, put together from the parts that were checked.

    Args:
        formula: The formula, with or without the equals sign before it.
        sheets: The name of each sheet in the workbook, by the same name in lower case.

    Raises:
        FormulaError: If it reaches outside the workbook, or if Excel couldn't read it.
    """
    from openpyxl.formula.tokenizer import Token

    body = formula.strip().removeprefix("=").strip()
    if not body:
        raise FormulaError("has an empty formula.")
    if len(body) >= _MOST_CHARACTERS:
        raise FormulaError(f"has a formula with more than {_MOST_CHARACTERS:,} characters.")
    tokens = _read_tokens(body)
    _check_order(tokens)
    parts = []
    for at, token in enumerate(tokens):
        if token.type == Token.FUNC and token.subtype == Token.OPEN:
            _check_link(token, tokens[at + 1 : at + 3], sheets)
            parts.append(_write_function(token.value))
        elif token.subtype == Token.RANGE or _is_strange_number(token):
            parts.append(_write_reference(token.value, sheets))
        elif token.subtype == Token.TEXT and len(token.value) > _MOST_TEXT_CHARACTERS + 2:
            raise FormulaError(
                f"has a formula with a text of more than {_MOST_TEXT_CHARACTERS} characters. Put "
                "the text into a cell of its own."
            )
        else:
            parts.append(token.value)
    return f"={''.join(parts)}"


def _read_tokens(body: str) -> list[Token]:
    """Return the parts of a formula. Links to other files and programs get their own reason."""
    from openpyxl.formula.tokenizer import Tokenizer, TokenizerError

    without_texts = _TEXT.sub("", body)
    if "|" in without_texts:
        raise _refuse_reach("starts another program (DDE)")
    if re.search(r"\[[^\]]*\][^!\[\]]*!", without_texts):
        raise _refuse_reach("reads another workbook")
    try:
        tokens: list[Token] = Tokenizer(f"={body}").items
    except (TokenizerError, IndexError) as exc:  # IndexError: a bracket that nothing opened.
        raise FormulaError("has a formula that Excel can't read. Check its brackets.") from exc
    return tokens


def _is_strange_number(token: Token) -> bool:
    """Return whether only Python takes *token* for a number, such as ``1_000`` or ``inf``."""
    return token.subtype == "NUMBER" and _NUMBER.fullmatch(token.value) is None


def _refuse_reach(what: str) -> FormulaError:
    return FormulaError(
        f"has a formula that {what}, so it reaches outside the workbook. It could send data out "
        "or fetch something when somebody opens the file. Write the result as a value, or an "
        "address as a text."
    )


def _check_order(tokens: Sequence[Token]) -> None:
    """Refuse a formula with a missing part, because Excel calls the whole workbook damaged."""
    from openpyxl.formula.tokenizer import Token

    opened: list[Token] = []
    before: Token | None = None
    for token in tokens:
        if token.type == Token.WSPACE:
            continue
        _check_neighbors(before, token)
        if token.subtype == Token.OPEN:
            opened.append(token)
        elif token.subtype == Token.CLOSE:
            opened.pop()
        elif token.subtype == Token.ROW and (not opened or opened[-1].type != Token.ARRAY):
            raise FormulaError("has a formula with a semicolon. Separate its values with commas.")
        before = token
    if opened:
        raise FormulaError("has a formula with a bracket that isn't closed.")
    if before is not None and before.type in {Token.OP_IN, Token.OP_PRE}:
        raise FormulaError(f"has a formula with nothing after '{before.value}'.")


def _check_neighbors(before: Token | None, token: Token) -> None:
    from openpyxl.formula.tokenizer import Token as Kind

    follows_value = before is not None and (
        before.type in {Kind.OPERAND, Kind.OP_POST} or before.subtype == Kind.CLOSE
    )
    begins_value = token.type in {Kind.OPERAND, Kind.OP_PRE} or token.subtype == Kind.OPEN
    if begins_value and follows_value and before is not None:
        raise FormulaError(
            f"has a formula with nothing between '{before.value}' and '{token.value}'. A function "
            "has its bracket right after its name, and a sheet name with a space needs single "
            "quotes."
        )
    if token.type in {Kind.OP_IN, Kind.OP_POST} and not follows_value:
        raise FormulaError(f"has a formula with nothing before '{token.value}'.")
    is_operator = before is not None and before.type in {Kind.OP_IN, Kind.OP_PRE}
    if is_operator and not begins_value and before is not None:
        raise FormulaError(f"has a formula with nothing after '{before.value}'.")


def _read_name(opener: str) -> str:
    return opener.removesuffix("(").upper().removeprefix(_PREFIX.upper()).removeprefix("_XLWS.")


def _check_link(opener: Token, following: Sequence[Token], sheets: Mapping[str, str]) -> None:
    """Allow HYPERLINK only with a cell of the workbook that is written out, such as "#A!B1"."""
    from openpyxl.formula.tokenizer import Token

    if _read_name(opener.value) != _LINK:
        return
    target, end = [*following, None, None][:2]
    is_inside = (
        target is not None
        and end is not None
        and target.value.startswith(_LINK_INSIDE)
        and _REFERENCE.fullmatch(target.value[len(_LINK_INSIDE) : -1]) is not None
        and (end.type == Token.SEP or end.subtype == Token.CLOSE)
    )
    if target is None or not is_inside:
        raise _refuse_reach("opens an address with HYPERLINK")
    _write_reference(target.value[len(_LINK_INSIDE) : -1], sheets)


def _write_function(opener: str) -> str:
    from openpyxl.utils import FORMULAE

    name = _read_name(opener)
    if name in _REACH_OUTSIDE:
        raise _refuse_reach(f"uses {name}")
    if name in _NEWER:
        return f"{_PREFIX}{name}("
    if name in FORMULAE:
        return f"{name}("
    raise FormulaError(
        f"has a formula with {name}, which isn't a function that Hachi knows. Use the English "
        "name of a common Excel function, or write the result as a value."
    )


def _write_reference(reference: str, sheets: Mapping[str, str]) -> str:
    found = _REFERENCE.fullmatch(reference)
    if found is None:
        raise FormulaError(
            f"has a formula with {reference}, which isn't a cell or a range such as B2:B9. Put a "
            'text in double quotes, as in "yes".'
        )
    given = found["sheet"]
    if given is None:
        return reference
    name = given[1:-1].replace("''", "'") if given.startswith("'") else given
    sheet = sheets.get(name.casefold())
    if sheet is None:
        raise FormulaError(f"has a formula with the sheet '{name}', which isn't in this workbook.")
    # Excel needs the quotes for some names, such as Q1, and allows them for all.
    quoted = sheet.replace("'", "''")
    return f"'{quoted}'!{found['cells']}"
