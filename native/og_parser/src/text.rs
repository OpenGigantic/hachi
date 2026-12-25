//! Python-compatible string and line helpers for ObjectGraph parsing.

use std::borrow::Cow;

/// Normalize CR and CRLF line endings to LF, matching Python universal newlines.
pub fn normalize_newlines(text: &str) -> Cow<'_, str> {
    if !text.as_bytes().contains(&b'\r') {
        return Cow::Borrowed(text);
    }
    let mut out = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    while let Some(ch) = chars.next() {
        if ch == '\r' {
            if chars.peek() == Some(&'\n') {
                chars.next();
            }
            out.push('\n');
        } else {
            out.push(ch);
        }
    }
    Cow::Owned(out)
}

/// Return true if `ch` is whitespace under Python's `str.strip()` and `\s`.
pub fn py_is_whitespace(ch: char) -> bool {
    ch.is_whitespace() || matches!(ch, '\u{001c}'..='\u{001f}')
}

/// Trim leading and trailing Python whitespace.
pub fn py_strip(text: &str) -> &str {
    text.trim_matches(py_is_whitespace)
}

/// Return true if `ch` is a Python `re` Unicode word character (`\w`).
pub fn py_is_word_char(ch: char) -> bool {
    ch == '_' || ch.is_alphanumeric()
}

/// Return true if `ch` is a Unicode decimal digit (matches Python `re`'s `\d`).
pub fn py_is_decimal_digit(ch: char) -> bool {
    if ch.is_ascii_digit() {
        return true;
    }
    if !ch.is_numeric() {
        return false;
    }
    // Unicode Nd (Decimal_Number) ranges beyond ASCII.
    let cp = ch as u32;
    matches!(
        cp,
        0x0660..=0x0669
            | 0x06F0..=0x06F9
            | 0x07C0..=0x07C9
            | 0x0966..=0x096F
            | 0x09E6..=0x09EF
            | 0x0A66..=0x0A6F
            | 0x0AE6..=0x0AEF
            | 0x0B66..=0x0B6F
            | 0x0BE6..=0x0BEF
            | 0x0C66..=0x0C6F
            | 0x0CE6..=0x0CEF
            | 0x0D66..=0x0D6F
            | 0x0DE6..=0x0DEF
            | 0x0E50..=0x0E59
            | 0x0ED0..=0x0ED9
            | 0x0F20..=0x0F29
            | 0x1040..=0x1049
            | 0x1090..=0x1099
            | 0x17E0..=0x17E9
            | 0x1810..=0x1819
            | 0x1946..=0x194F
            | 0x19D0..=0x19D9
            | 0x1A80..=0x1A89
            | 0x1A90..=0x1A99
            | 0x1B50..=0x1B59
            | 0x1BB0..=0x1BB9
            | 0x1C40..=0x1C49
            | 0x1C50..=0x1C59
            | 0xA620..=0xA629
            | 0xA8D0..=0xA8D9
            | 0xA900..=0xA909
            | 0xA9D0..=0xA9D9
            | 0xA9F0..=0xA9F9
            | 0xAA50..=0xAA59
            | 0xABF0..=0xABF9
            | 0xFF10..=0xFF19
            | 0x104A0..=0x104A9
            | 0x10D30..=0x10D39
            | 0x11066..=0x1106F
            | 0x110F0..=0x110F9
            | 0x11136..=0x1113F
            | 0x111D0..=0x111D9
            | 0x112F0..=0x112F9
            | 0x11450..=0x11459
            | 0x114D0..=0x114D9
            | 0x11650..=0x11659
            | 0x116C0..=0x116C9
            | 0x11730..=0x11739
            | 0x118E0..=0x118E9
            | 0x11950..=0x11959
            | 0x11C50..=0x11C59
            | 0x11D50..=0x11D59
            | 0x11DA0..=0x11DA9
            | 0x11F50..=0x11F59
            | 0x16A60..=0x16A69
            | 0x16AC0..=0x16AC9
            | 0x16B50..=0x16B59
            | 0x1D7CE..=0x1D7FF
            | 0x1E140..=0x1E149
            | 0x1E2F0..=0x1E2F9
            | 0x1E4F0..=0x1E4F9
            | 0x1E950..=0x1E959
            | 0x1FBF0..=0x1FBF9
    )
}

/// Strip a leading `^\d+\.\s*` prefix from a step line.
pub fn strip_step_number(step: &str) -> &str {
    let mut iter = step.char_indices().peekable();
    let mut saw_digit = false;
    while let Some(&(_, ch)) = iter.peek() {
        if py_is_decimal_digit(ch) {
            saw_digit = true;
            iter.next();
        } else {
            break;
        }
    }
    if !saw_digit {
        return step;
    }
    match iter.next() {
        Some((_, '.')) => {}
        _ => return step,
    }
    let mut rest_start = step.len();
    for (idx, ch) in iter {
        if !py_is_whitespace(ch) {
            rest_start = idx;
            break;
        }
    }
    &step[rest_start..]
}

/// Split lines using Python's `str.splitlines()` boundary set.
pub fn py_splitlines(text: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    let mut start = 0;
    let mut iter = text.char_indices().peekable();

    while let Some((idx, ch)) = iter.next() {
        let is_break = matches!(
            ch,
            '\n' | '\r'
                | '\u{000b}'
                | '\u{000c}'
                | '\u{001c}'
                | '\u{001d}'
                | '\u{001e}'
                | '\u{0085}'
                | '\u{2028}'
                | '\u{2029}'
        );
        if is_break {
            lines.push(&text[start..idx]);
            let mut next_start = idx + ch.len_utf8();
            if ch == '\r' && iter.peek().is_some_and(|&(_, next)| next == '\n') {
                iter.next();
                next_start += 1;
            }
            start = next_start;
        }
    }

    if start < text.len() {
        lines.push(&text[start..]);
    }

    lines
}

/// Iterate over `(line_start, line_end)` byte ranges separated only by `\n`,
/// matching Python `re.MULTILINE` line starts (`^`).
pub fn lf_line_ranges(text: &str) -> impl Iterator<Item = (usize, usize)> + '_ {
    let bytes = text.as_bytes();
    let mut pos = 0;
    let mut done = false;
    std::iter::from_fn(move || {
        if done {
            return None;
        }
        let start = pos;
        if let Some(rel) = bytes[pos..].iter().position(|&b| b == b'\n') {
            let end = pos + rel;
            pos = end + 1;
            Some((start, end))
        } else {
            done = true;
            Some((start, bytes.len()))
        }
    })
}

/// Insert or overwrite a key while keeping Python `dict` insertion order.
pub fn insert_ordered(entries: &mut Vec<(String, String)>, key: String, value: String) {
    if let Some((_, existing)) = entries.iter_mut().find(|(k, _)| *k == key) {
        *existing = value;
    } else {
        entries.push((key, value));
    }
}

/// Look up a key in an ordered key-value list.
pub fn get_ordered<'a>(entries: &'a [(String, String)], key: &str) -> Option<&'a str> {
    entries
        .iter()
        .find(|(k, _)| k == key)
        .map(|(_, v)| v.as_str())
}
