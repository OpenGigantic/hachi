//! Single `::node` body parsing: metadata edges and content blocks.

use crate::blocks::parse_key_value_block;
use crate::json_check::{check_json_depth, validate_json, JSON_MAX_DEPTH};
use crate::text::{
    get_ordered, insert_ordered, lf_line_ranges, py_is_word_char, py_splitlines, py_strip,
    strip_step_number,
};
use crate::{OGNode, ParseError, ParseErrorKind};

const BLOCK_TAGS: &[&str] = &[
    "dense",
    "assertion",
    "steps",
    "config",
    "tool",
    "api",
    "full",
    "code",
    "list",
    "table",
    "warning",
    "note",
    "example",
    "reference",
    "edges",
    "traverse",
    "summary",
    "schema-def",
];

struct BlockMatch<'a> {
    block_type: &'static str,
    block_arg: Option<&'a str>,
    start: usize,
    end: usize,
}

/// Parse one node body into a populated `OGNode`.
pub fn parse_node_body(name: &str, body: &str, source_file: &str) -> Result<OGNode, ParseError> {
    let mut node = OGNode::new(name, source_file);
    apply_edges(&mut node, body);

    let blocks = find_blocks(body);
    for (idx, block) in blocks.iter().enumerate() {
        let raw_slice = if idx + 1 < blocks.len() {
            &body[block.end..blocks[idx + 1].start]
        } else {
            &body[block.end..]
        };
        let content = clean_block_content(raw_slice);
        apply_block(&mut node, block.block_type, block.block_arg, content)?;
    }

    Ok(node)
}

/// Match `^->\[:(.+?)=(.+?)\]` on a single line (without `\n`).
fn match_edge_line(line: &str) -> Option<(&str, &str)> {
    let rest = line.strip_prefix("->[:")?;
    for (eq_pos, ch) in rest.char_indices() {
        if ch != '=' || eq_pos == 0 {
            continue;
        }
        let after_eq = &rest[eq_pos + 1..];
        let first_char = after_eq.chars().next()?;
        let first_len = first_char.len_utf8();
        let rel_close = after_eq[first_len..].find(']')?;
        let close_pos = first_len + rel_close;
        return Some((&rest[..eq_pos], &after_eq[..close_pos]));
    }
    None
}

fn apply_edges(node: &mut OGNode, body: &str) {
    for (start, end) in lf_line_ranges(body) {
        let line = &body[start..end];
        let Some((raw_key, raw_value)) = match_edge_line(line) else {
            continue;
        };
        let key = py_strip(raw_key);
        let value = py_strip(raw_value);
        match key {
            "role" => node.role = value.to_owned(),
            "scope" => node.scope = value.to_owned(),
            "keywords" => {
                node.keywords = value.split(',').map(py_strip).map(str::to_owned).collect();
            }
            "requires" => {
                node.requires = value.split(',').map(py_strip).map(str::to_owned).collect();
            }
            "requires_auth" => {
                node.requires_auth = value.split(',').map(py_strip).map(str::to_owned).collect();
            }
            _ => {}
        }
    }
}

/// Find every `BLOCK_PATTERN` match in `body`.
fn find_blocks(body: &str) -> Vec<BlockMatch<'_>> {
    let mut matches = Vec::new();
    for (line_start, line_end) in lf_line_ranges(body) {
        let line = &body[line_start..line_end];
        let Some(after_colons) = line.strip_prefix("::") else {
            continue;
        };
        for &tag in BLOCK_TAGS {
            let Some(after_tag) = after_colons.strip_prefix(tag) else {
                continue;
            };
            let (after_plural, plural_len) = match after_tag.strip_prefix('s') {
                Some(rest) if !rest.chars().next().is_some_and(py_is_word_char) => (rest, 1),
                _ => (after_tag, 0),
            };
            // Verify `\b` after tag (and optional plural `s`).
            if after_plural.chars().next().is_some_and(py_is_word_char) {
                continue;
            }
            let base_end = line_start + 2 + tag.len() + plural_len;
            let (block_arg, match_end) = match parse_optional_bracket_arg(after_plural) {
                Some((arg, consumed)) => (Some(arg), base_end + consumed),
                None => (None, base_end),
            };
            matches.push(BlockMatch {
                block_type: tag,
                block_arg,
                start: line_start,
                end: match_end,
            });
            break;
        }
    }
    matches
}

/// Match `\[(.+?)\]` at the start of `text` (within one line).
fn parse_optional_bracket_arg(text: &str) -> Option<(&str, usize)> {
    let after_open = text.strip_prefix('[')?;
    let first_char = after_open.chars().next()?;
    let first_len = first_char.len_utf8();
    let rel_close = after_open[first_len..].find(']')?;
    let close_pos = first_len + rel_close;
    Some((&after_open[..close_pos], 1 + close_pos + 1))
}

fn apply_block(
    node: &mut OGNode,
    block_type: &str,
    block_arg: Option<&str>,
    content: String,
) -> Result<(), ParseError> {
    match block_type {
        "dense" => node.dense = content,
        "full" => node.full = content,
        "table" => node.table = content,
        "warning" => node.warning = content,
        "note" => node.note = content,
        "example" => node.example = content,
        "summary" => node.summary = content,
        "reference" => node.reference = parse_key_value_block(&content),
        "traverse" => node.traverse = parse_key_value_block(&content),
        "config" => node.config = parse_key_value_block(&content),
        "tool" => node.tool_def = parse_key_value_block(&content),
        "list" => node.list_items = non_empty_stripped_lines(&content),
        "edges" => node.edges = non_empty_stripped_lines(&content),
        "assertion" => node.assertions = non_empty_stripped_lines(&content),
        "code" => {
            let lang = match block_arg {
                Some(arg) if arg.contains("lang=") => arg.replace("lang=", ""),
                _ => "text".to_owned(),
            };
            insert_ordered(&mut node.code_blocks, lang, content);
        }
        "steps" => {
            node.steps = non_empty_stripped_lines(&content)
                .into_iter()
                .map(|step| strip_step_number(&step).to_owned())
                .collect();
        }
        "api" => {
            if let Some(arg) = block_arg.filter(|a| !a.is_empty()) {
                let parsed = parse_api_block(&node.name, arg, &content)?;
                insert_api_def(&mut node.api_defs, arg.to_owned(), parsed);
            }
        }
        _ => {}
    }
    Ok(())
}

fn insert_api_def(
    entries: &mut Vec<(String, Vec<(String, String)>)>,
    key: String,
    value: Vec<(String, String)>,
) {
    if let Some((_, existing)) = entries.iter_mut().find(|(k, _)| *k == key) {
        *existing = value;
    } else {
        entries.push((key, value));
    }
}

fn non_empty_stripped_lines(content: &str) -> Vec<String> {
    py_splitlines(content)
        .into_iter()
        .map(py_strip)
        .filter(|line| !line.is_empty())
        .map(str::to_owned)
        .collect()
}

fn parse_api_block(
    node_name: &str,
    block_arg: &str,
    content: &str,
) -> Result<Vec<(String, String)>, ParseError> {
    let mut api_def = parse_key_value_block(content);
    if let Some(schema) = get_ordered(&api_def, "schema") {
        check_json_depth(schema, JSON_MAX_DEPTH)
            .map_err(|msg| ParseError::new(ParseErrorKind::JsonDepthExceeded, msg))?;
        validate_json(schema).map_err(|err| {
            ParseError::new(
                ParseErrorKind::InvalidApiJson,
                format!("Invalid JSON schema in ::api[{block_arg}] of node '{node_name}': {err}"),
            )
        })?;
    }
    if let Some(headers) = get_ordered(&api_def, "headers") {
        check_json_depth(headers, JSON_MAX_DEPTH)
            .map_err(|msg| ParseError::new(ParseErrorKind::JsonDepthExceeded, msg))?;
        validate_json(headers).map_err(|err| {
            ParseError::new(
                ParseErrorKind::InvalidApiJson,
                format!("Invalid JSON headers in ::api[{block_arg}] of node '{node_name}': {err}"),
            )
        })?;
    }
    if get_ordered(&api_def, "endpoint").is_none() {
        return Err(ParseError::new(
            ParseErrorKind::MissingApiEndpoint,
            format!("Missing 'endpoint' in ::api[{block_arg}] of node '{node_name}'"),
        ));
    }
    if get_ordered(&api_def, "method").is_none() {
        insert_ordered(&mut api_def, "method".to_owned(), "GET".to_owned());
    }
    Ok(api_def)
}

/// Strip `::end` markers, decorative comment dividers, and outer whitespace.
pub fn clean_block_content(raw: &str) -> String {
    let mut lines = Vec::new();
    for line in py_splitlines(raw) {
        let stripped = py_strip(line);
        if stripped == "::end" {
            continue;
        }
        if stripped.starts_with('#') && stripped.chars().count() > 3 {
            let non_decorator = py_strip(stripped.trim_start_matches('#'));
            if !non_decorator.is_empty()
                && non_decorator
                    .chars()
                    .all(|ch| matches!(ch, '─' | '═' | '━' | '-' | '=' | '~' | ' '))
            {
                continue;
            }
        }
        lines.push(line);
    }
    py_strip(&lines.join("\n")).to_owned()
}
