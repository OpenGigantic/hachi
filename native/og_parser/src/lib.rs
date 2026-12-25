//! Read-only ObjectGraph (`.og`) parser in pure Rust.
//!
//! File I/O stays at the Python boundary; this crate parses raw `.og` text into
//! structured values that match `hachi.og_engine.parser.parse_og_file`.
#![forbid(unsafe_code)]

mod blocks;
mod json_check;
mod node;
mod text;

use std::fmt;

use crate::blocks::{parse_changelog, parse_index, parse_meta, parse_schema};
use crate::node::parse_node_body;
use crate::text::{lf_line_ranges, normalize_newlines, py_strip};

pub use crate::json_check::JSON_MAX_DEPTH;

/// Maximum number of `::node` blocks allowed in one `.og` document.
pub const PARSER_NODE_CAP: usize = 10_000;

/// Category of a parser error raised while parsing `.og` content.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ParseErrorKind {
    NodeCapExceeded,
    JsonDepthExceeded,
    InvalidApiJson,
    MissingApiEndpoint,
}

/// Error returned when `.og` content violates parser limits or `::api` rules.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ParseError {
    pub kind: ParseErrorKind,
    pub message: String,
}

impl ParseError {
    pub(crate) fn new(kind: ParseErrorKind, message: String) -> Self {
        Self { kind, message }
    }
}

impl fmt::Display for ParseError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for ParseError {}

/// A single row in the `::index` routing table.
#[derive(Debug, Clone, PartialEq)]
pub struct OGIndexEntry {
    pub node_id: String,
    pub node_type: String,
    pub scope: String,
    pub confidence: f64,
    pub keywords: Vec<String>,
}

/// File-level metadata parsed from the `::meta` block.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OGFileMeta {
    pub title: String,
    pub version: String,
    pub author: String,
    pub created: String,
    pub updated: String,
    pub domain: String,
    pub scope: String,
    pub tools: String,
    pub min_agent_version: String,
    pub checksum: String,
}

impl Default for OGFileMeta {
    fn default() -> Self {
        Self {
            title: String::new(),
            version: String::new(),
            author: String::new(),
            created: String::new(),
            updated: String::new(),
            domain: String::new(),
            scope: "all".to_owned(),
            tools: String::new(),
            min_agent_version: String::new(),
            checksum: String::new(),
        }
    }
}

/// A single entry in the `::changelog` block.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OGChangelogEntry {
    pub date: String,
    pub action: String,
    pub target: String,
    pub description: String,
}

/// A single parsed `::node` block.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OGNode {
    pub name: String,
    pub source_file: String,
    pub role: String,
    pub scope: String,
    pub keywords: Vec<String>,
    pub requires: Vec<String>,
    pub requires_auth: Vec<String>,
    pub dense: String,
    pub full: String,
    pub summary: String,
    pub code_blocks: Vec<(String, String)>,
    pub steps: Vec<String>,
    pub list_items: Vec<String>,
    pub table: String,
    pub warning: String,
    pub note: String,
    pub example: String,
    pub reference: Vec<(String, String)>,
    pub assertions: Vec<String>,
    pub edges: Vec<String>,
    pub traverse: Vec<(String, String)>,
    pub config: Vec<(String, String)>,
    pub tool_def: Vec<(String, String)>,
    pub api_defs: Vec<(String, Vec<(String, String)>)>,
}

impl OGNode {
    pub(crate) fn new(name: &str, source_file: &str) -> Self {
        Self {
            name: name.to_owned(),
            source_file: source_file.to_owned(),
            role: "general".to_owned(),
            scope: "public".to_owned(),
            keywords: Vec::new(),
            requires: Vec::new(),
            requires_auth: Vec::new(),
            dense: String::new(),
            full: String::new(),
            summary: String::new(),
            code_blocks: Vec::new(),
            steps: Vec::new(),
            list_items: Vec::new(),
            table: String::new(),
            warning: String::new(),
            note: String::new(),
            example: String::new(),
            reference: Vec::new(),
            assertions: Vec::new(),
            edges: Vec::new(),
            traverse: Vec::new(),
            config: Vec::new(),
            tool_def: Vec::new(),
            api_defs: Vec::new(),
        }
    }
}

/// A fully parsed `.og` document.
#[derive(Debug, Clone, PartialEq)]
pub struct OGFile {
    pub source_file: String,
    pub meta: OGFileMeta,
    pub index: Vec<OGIndexEntry>,
    pub og_schema: Vec<(String, String)>,
    pub changelog: Vec<OGChangelogEntry>,
    pub nodes: Vec<OGNode>,
}

struct NodeHeader<'a> {
    name: &'a str,
    start: usize,
    end: usize,
}

/// Find every `^::node\[(.+?)\]` header in `text`.
fn find_node_headers(text: &str) -> Vec<NodeHeader<'_>> {
    let mut headers = Vec::new();
    for (line_start, line_end) in lf_line_ranges(text) {
        let line = &text[line_start..line_end];
        let Some(after_open) = line.strip_prefix("::node[") else {
            continue;
        };
        let Some(first_char) = after_open.chars().next() else {
            continue;
        };
        let first_len = first_char.len_utf8();
        let Some(rel_close) = after_open[first_len..].find(']') else {
            continue;
        };
        let close_pos = first_len + rel_close;
        headers.push(NodeHeader {
            name: &after_open[..close_pos],
            start: line_start,
            end: line_start + "::node[".len() + close_pos + 1,
        });
    }
    headers
}

/// Parse raw `.og` content into a structured `OGFile`.
pub fn parse_og_str(raw_text: &str, source_file: &str) -> Result<OGFile, ParseError> {
    let normalized = normalize_newlines(raw_text);
    let text = normalized.as_ref();

    let headers = find_node_headers(text);
    let preamble = match headers.first() {
        Some(first) => &text[..first.start],
        None => text,
    };

    let meta = parse_meta(preamble);
    let index = parse_index(preamble);
    let og_schema = parse_schema(preamble);
    let changelog = parse_changelog(preamble);

    if headers.len() > PARSER_NODE_CAP {
        return Err(ParseError::new(
            ParseErrorKind::NodeCapExceeded,
            format!(
                "File contains {} ::node blocks which exceeds the parser hard cap of \
                 {PARSER_NODE_CAP}. This is likely a malformed or malicious file.",
                headers.len()
            ),
        ));
    }

    let mut nodes = Vec::with_capacity(headers.len());
    for (idx, header) in headers.iter().enumerate() {
        let body = if idx + 1 < headers.len() {
            &text[header.end..headers[idx + 1].start]
        } else {
            &text[header.end..]
        };
        let node = parse_node_body(py_strip(header.name), body, source_file)?;
        nodes.push(node);
    }

    Ok(OGFile {
        source_file: source_file.to_owned(),
        meta,
        index,
        og_schema,
        changelog,
        nodes,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_minimal_document_with_meta_index_and_node() {
        let raw = "\
::meta
  title: Minimal Skill
  version: 1.0.0
  author: conformance-suite
  min-agent-version: 0.2.0

::index
  # node-id | type | scope | conf | keywords
  hello | skill | all | 0.95 | greet, hi

::node[hello]
->[:role=skill]
->[:scope=all]
->[:keywords=greet, welcome]
::dense
greet user
::full
Say welcome to the user.
::steps
1. Read the greeting.
2. Reply warmly.
::end
";
        let og = parse_og_str(raw, "minimal.og").expect("minimal .og should parse");
        assert_eq!(og.source_file, "minimal.og");
        assert_eq!(og.meta.title, "Minimal Skill");
        assert_eq!(og.meta.min_agent_version, "0.2.0");
        assert_eq!(og.meta.scope, "all");
        assert_eq!(og.index.len(), 1);
        assert_eq!(og.index[0].confidence, 0.95);
        assert_eq!(og.nodes.len(), 1);
        assert_eq!(
            og.nodes[0].steps,
            vec!["Read the greeting.", "Reply warmly."]
        );
    }

    #[test]
    fn normalizes_crlf_and_cr_line_endings() {
        let raw = "::meta\r\n  title: Line Endings\r\n\r::node[one]\r\n::dense\r\nhello\r\n";
        let og = parse_og_str(raw, "lines.og").expect("CRLF/CR should parse");
        assert_eq!(og.meta.title, "Line Endings");
        assert_eq!(og.nodes.len(), 1);
        assert_eq!(og.nodes[0].name, "one");
        assert_eq!(og.nodes[0].dense, "hello");
    }

    #[test]
    fn rejects_node_count_above_cap() {
        let mut raw = String::new();
        for i in 0..=PARSER_NODE_CAP {
            raw.push_str(&format!("::node[n{i}]\n"));
        }
        let err = parse_og_str(&raw, "many.og").expect_err("over-cap file must fail");
        assert_eq!(err.kind, ParseErrorKind::NodeCapExceeded);
    }

    #[test]
    fn rejects_api_json_beyond_depth_limit() {
        let depth = JSON_MAX_DEPTH + 1;
        let deep = format!("{}{}", "[".repeat(depth), "]".repeat(depth));
        let raw =
            format!("::node[deep]\n::api[call]\nendpoint = https://example.com\nschema = {deep}\n");
        let err = parse_og_str(&raw, "deep.og").expect_err("deep JSON must fail");
        assert_eq!(err.kind, ParseErrorKind::JsonDepthExceeded);
    }

    #[test]
    fn accepts_api_json_at_exact_depth_limit() {
        let deep = format!(
            "{}{}",
            "[".repeat(JSON_MAX_DEPTH),
            "]".repeat(JSON_MAX_DEPTH)
        );
        let raw =
            format!("::node[ok]\n::api[call]\nendpoint = https://example.com\nschema = {deep}\n");
        let og = parse_og_str(&raw, "ok.og").expect("depth at cap should pass");
        let api = &og.nodes[0].api_defs[0];
        assert_eq!(api.0, "call");
        assert!(api.1.iter().any(|(k, v)| k == "method" && v == "GET"));
    }

    #[test]
    fn rejects_missing_api_endpoint_and_invalid_json() {
        let missing = "::node[n]\n::api[a]\nmethod = POST\n";
        assert_eq!(
            parse_og_str(missing, "a.og").unwrap_err().kind,
            ParseErrorKind::MissingApiEndpoint
        );

        let bad_json = "::node[n]\n::api[a]\nendpoint = https://example.com\nheaders = {bad}\n";
        assert_eq!(
            parse_og_str(bad_json, "b.og").unwrap_err().kind,
            ParseErrorKind::InvalidApiJson
        );
    }

    #[test]
    fn handles_plural_blocks_word_boundary_and_malformed_input() {
        let raw = "\
this is garbage ::node[ unterminated
::node[real]
::assertions
must pass
::assertionfoo
stays in assertions
::notes
note text
";
        let og = parse_og_str(raw, "edge.og").expect("edge input should parse");
        assert_eq!(og.nodes.len(), 1);
        assert_eq!(
            og.nodes[0].assertions,
            vec!["must pass", "::assertionfoo", "stays in assertions"]
        );
        assert_eq!(og.nodes[0].note, "note text");
    }
}
