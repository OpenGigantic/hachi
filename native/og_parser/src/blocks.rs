//! Preamble block parsers: `::meta`, `::index`, `::schema`, `::changelog`.

use crate::text::{
    get_ordered, insert_ordered, lf_line_ranges, py_is_whitespace, py_splitlines, py_strip,
};
use crate::{OGChangelogEntry, OGFileMeta, OGIndexEntry};

/// Match `^::<tag>\s*\n(.*?)(?=^::|\Z)` with `re.MULTILINE | re.DOTALL`.
fn find_preamble_block<'a>(preamble: &'a str, tag: &str) -> Option<&'a str> {
    let prefix = format!("::{tag}");
    for (line_start, _line_end) in lf_line_ranges(preamble) {
        let rest = &preamble[line_start..];
        if !rest.starts_with(&prefix) {
            continue;
        }
        let after_tag = line_start + prefix.len();
        let mut last_nl_end: Option<usize> = None;
        for (rel_idx, ch) in preamble[after_tag..].char_indices() {
            if !py_is_whitespace(ch) {
                break;
            }
            if ch == '\n' {
                last_nl_end = Some(after_tag + rel_idx + 1);
            }
        }
        let Some(content_start) = last_nl_end else {
            continue;
        };

        let tail = &preamble[content_start..];
        for (rel_start, _) in lf_line_ranges(tail) {
            if tail[rel_start..].starts_with("::") {
                return Some(&tail[..rel_start]);
            }
        }
        return Some(tail);
    }
    None
}

/// Parse the `::meta` block from the file preamble.
pub fn parse_meta(preamble: &str) -> OGFileMeta {
    let mut meta = OGFileMeta::default();
    let Some(content) = find_preamble_block(preamble, "meta") else {
        return meta;
    };
    let data = parse_key_value_block(content);
    meta.title = get_ordered(&data, "title").unwrap_or("").to_owned();
    meta.version = get_ordered(&data, "version").unwrap_or("").to_owned();
    meta.author = get_ordered(&data, "author").unwrap_or("").to_owned();
    meta.created = get_ordered(&data, "created").unwrap_or("").to_owned();
    meta.updated = get_ordered(&data, "updated").unwrap_or("").to_owned();
    meta.domain = get_ordered(&data, "domain").unwrap_or("").to_owned();
    meta.scope = get_ordered(&data, "scope").unwrap_or("all").to_owned();
    meta.tools = get_ordered(&data, "tools").unwrap_or("").to_owned();
    meta.min_agent_version = get_ordered(&data, "min-agent-version")
        .unwrap_or("")
        .to_owned();
    meta.checksum = get_ordered(&data, "checksum").unwrap_or("").to_owned();
    meta
}

/// Parse the `::index` routing table from the file preamble.
pub fn parse_index(preamble: &str) -> Vec<OGIndexEntry> {
    let mut entries = Vec::new();
    let Some(content) = find_preamble_block(preamble, "index") else {
        return entries;
    };
    for raw_line in py_splitlines(content) {
        let line = py_strip(raw_line);
        if line.is_empty() || line.starts_with('#') || line.starts_with("::") {
            continue;
        }
        let parts: Vec<&str> = line.split('|').map(py_strip).collect();
        if parts.len() < 2 {
            continue;
        }
        let mut entry = OGIndexEntry {
            node_id: parts[0].to_owned(),
            node_type: parts[1].to_owned(),
            scope: "all".to_owned(),
            confidence: 1.0,
            keywords: Vec::new(),
        };
        if parts.len() >= 3 {
            entry.scope = parts[2].to_owned();
        }
        if parts.len() >= 4 {
            if let Ok(parsed) = parse_py_float(parts[3]) {
                entry.confidence = parsed;
            }
        }
        if parts.len() >= 5 {
            entry.keywords = parts[4]
                .split(',')
                .map(py_strip)
                .filter(|kw| !kw.is_empty())
                .map(str::to_owned)
                .collect();
        }
        entries.push(entry);
    }
    entries
}

/// Parse a Python-compatible float string (including valid underscores).
fn parse_py_float(raw: &str) -> Result<f64, ()> {
    let s = py_strip(raw);
    if s.is_empty() {
        return Err(());
    }
    if !s.contains('_') {
        return s.parse::<f64>().map_err(|_| ());
    }
    // Python allows single underscores between digits in float literals.
    let bytes = s.as_bytes();
    let mut cleaned = String::with_capacity(s.len());
    for (idx, &b) in bytes.iter().enumerate() {
        if b == b'_' {
            let prev_digit = idx > 0 && bytes[idx - 1].is_ascii_digit();
            let next_digit = idx + 1 < bytes.len() && bytes[idx + 1].is_ascii_digit();
            if !(prev_digit && next_digit) {
                return Err(());
            }
        } else {
            cleaned.push(b as char);
        }
    }
    cleaned.parse::<f64>().map_err(|_| ())
}

/// Parse the `::schema` block from the file preamble.
pub fn parse_schema(preamble: &str) -> Vec<(String, String)> {
    let Some(content) = find_preamble_block(preamble, "schema") else {
        return Vec::new();
    };
    parse_key_value_block(content)
}

/// Parse the `::changelog` block from the file preamble.
pub fn parse_changelog(preamble: &str) -> Vec<OGChangelogEntry> {
    let mut entries = Vec::new();
    let Some(content) = find_preamble_block(preamble, "changelog") else {
        return entries;
    };
    for raw_line in py_splitlines(content) {
        let line = py_strip(raw_line);
        if line.is_empty() || line.starts_with('#') || line.starts_with("::") {
            continue;
        }
        let parts: Vec<&str> = line.split('|').map(py_strip).collect();
        if parts.len() < 3 {
            continue;
        }
        entries.push(OGChangelogEntry {
            date: parts[0].to_owned(),
            action: parts[1].to_owned(),
            target: parts[2].to_owned(),
            description: if parts.len() >= 4 {
                parts[3].to_owned()
            } else {
                String::new()
            },
        });
    }
    entries
}

/// Parse a block of `key=value` or `key: value` lines while preserving order.
pub fn parse_key_value_block(text: &str) -> Vec<(String, String)> {
    let mut result = Vec::new();
    for raw_line in py_splitlines(text) {
        let line = py_strip(raw_line);
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let split = line.split_once('=').or_else(|| line.split_once(':'));
        let Some((key, value)) = split else {
            continue;
        };
        insert_ordered(
            &mut result,
            py_strip(key).to_owned(),
            py_strip(value).to_owned(),
        );
    }
    result
}
