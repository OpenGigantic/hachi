"""An answer in Markdown becomes styled text, cut where a reader would cut it."""

from __future__ import annotations

import pytest

from hachi.integrations.messaging.chat_text import (
    WHATSAPP,
    parse_markdown,
    split_plain,
    split_with_symbols,
    utf16_length,
)


@pytest.mark.parametrize(
    ("markdown", "shown"),
    [
        ("***both***", "*_both_*"),
        ("~~gone~~ and _so_", "~gone~ and _so_"),
        ("## The **plan** ##", "*The plan*"),
        ("- one\n  * two\n+ three", "• one\n  • two\n• three"),
        ("```python\nx = '**y**'\n```", "```\nx = '**y**'\n```"),
        ("```ls -la``` lists", "`ls -la` lists"),
        ("| a | b |\n|---|---|\n| 1 | 2 |", "```\n| a | b |\n|---|---|\n| 1 | 2 |\n```"),
        ("[https://a.example](https://a.example)", "https://a.example"),
        (r"\*not bold\*", "*not bold*"),
    ],
)
def test_markdown_is_shown_with_symbols(markdown: str, shown: str) -> None:
    assert split_with_symbols(markdown, 4096, WHATSAPP) == [shown]


@pytest.mark.parametrize(
    "text",
    [
        "snake_case_name and __init__.py",
        "2 * 3 * 4, a*b*c, 5*3 and 4*2",
        "a ** b, and |x| is absolute",
        "see [the notes](docs/notes.md)",
        "> quoted\n1. first",
        "```\n```",
    ],
)
def test_text_that_only_looks_like_markdown_stays_as_it_is(text: str) -> None:
    assert split_with_symbols(text, 4096, WHATSAPP) == [text]


def test_a_text_is_cut_at_a_paragraph_then_a_line_then_a_word() -> None:
    assert split_plain("hello world foo\n\nbar baz qux", 16) == ["hello world foo", "bar baz qux"]
    assert split_plain("hello there\nworld and more", 16) == ["hello there", "world and more"]
    assert split_plain("hello there world", 14) == ["hello there", "world"]
    assert split_plain("a" * 25, 10) == ["a" * 10, "a" * 10, "a" * 5]


def test_blank_text_has_no_parts() -> None:
    assert split_plain("", 10) == []
    assert split_plain(" \n\n  ", 10) == []


def test_a_character_outside_the_basic_plane_counts_twice_and_is_never_split() -> None:
    parts = split_plain("😀" * 7, 5)

    assert parts == ["😀😀", "😀😀", "😀😀", "😀"]
    assert utf16_length(parts[0]) == 4


def test_styles_that_a_cut_goes_through_continue_in_the_next_part() -> None:
    code = "\n".join(f"line {number}" for number in range(12))

    parts = split_with_symbols(f"**{'word ' * 12}end**\n```\n{code}\n```", 60, WHATSAPP)

    assert all(len(part) <= 60 for part in parts)
    assert parts[0].startswith("*word") and parts[0].endswith("word*")
    assert all(part.count("```") in (0, 2) and part.count("*") in (0, 2) for part in parts)
    assert [line for part in parts for line in part.split("\n") if line.startswith("line")] == (
        code.split("\n")
    )


def test_symbols_never_push_a_part_over_the_limit() -> None:
    markdown = " ".join(f"**{letter}**" for letter in "abcdefghij" * 5)

    parts = split_with_symbols(markdown, 20, WHATSAPP)

    assert max(len(part) for part in parts) <= 20
    assert "".join(parts).replace("*", "").replace(" ", "") == "abcdefghij" * 5


def test_a_link_longer_than_a_part_still_ends() -> None:
    url = "https://example.com/" + "a" * 200

    parts = split_with_symbols(f"[go]({url})", 50, WHATSAPP)

    assert "go" in "".join(part[0] for part in parts)


def test_a_cut_keeps_the_target_of_a_link() -> None:
    styled = parse_markdown("see [the long list](https://example.com) now")

    assert styled.cut(8, 12).spans[0].url == "https://example.com"
