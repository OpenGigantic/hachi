//! Offline parity driver for comparing `hachi-og-parser` against Python.
//!
//! Reads length-prefixed `(source_file, content)` records from stdin and emits
//! one JSON object per record on stdout. File I/O stays in the caller.
#![forbid(unsafe_code)]

use std::io::{self, BufRead, BufReader, BufWriter, Read, Write};

use hachi_og_parser::{
    parse_og_str, OGChangelogEntry, OGFile, OGFileMeta, OGIndexEntry, OGNode, ParseError,
    ParseErrorKind,
};

fn main() -> io::Result<()> {
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut reader = BufReader::new(stdin.lock());
    let mut writer = BufWriter::new(stdout.lock());

    let mut header = String::new();
    loop {
        header.clear();
        let bytes_read = reader.read_line(&mut header)?;
        if bytes_read == 0 {
            break;
        }
        let trimmed = header.trim_end_matches(['\r', '\n']);
        if trimmed.is_empty() {
            continue;
        }
        let (src_len, body_len) = parse_header(trimmed)?;
        let source_file = read_utf8_exact(&mut reader, src_len)?;
        let content = read_utf8_exact(&mut reader, body_len)?;

        let mut out = String::new();
        match parse_og_str(&content, &source_file) {
            Ok(og_file) => {
                out.push_str("{\"ok\":true,\"file\":");
                write_og_file(&mut out, &og_file);
                out.push('}');
            }
            Err(err) => {
                write_error(&mut out, &err);
            }
        }
        writeln!(writer, "{out}")?;
    }
    writer.flush()
}

fn parse_header(line: &str) -> io::Result<(usize, usize)> {
    let Some((left, right)) = line.split_once('\t') else {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            format!("Invalid record header: {line:?}"),
        ));
    };
    let src_len = left
        .parse::<usize>()
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidInput, e))?;
    let body_len = right
        .parse::<usize>()
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidInput, e))?;
    Ok((src_len, body_len))
}

fn read_utf8_exact<R: Read>(reader: &mut R, len: usize) -> io::Result<String> {
    let mut buf = vec![0u8; len];
    reader.read_exact(&mut buf)?;
    String::from_utf8(buf).map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))
}

fn write_error(out: &mut String, err: &ParseError) {
    let kind = match err.kind {
        ParseErrorKind::NodeCapExceeded => "node_cap_exceeded",
        ParseErrorKind::JsonDepthExceeded => "json_depth_exceeded",
        ParseErrorKind::InvalidApiJson => "invalid_api_json",
        ParseErrorKind::MissingApiEndpoint => "missing_api_endpoint",
    };
    out.push_str("{\"ok\":false,\"kind\":");
    write_json_str(out, kind);
    out.push_str(",\"message\":");
    write_json_str(out, &err.message);
    out.push('}');
}

fn write_og_file(out: &mut String, file: &OGFile) {
    out.push_str("{\"source_file\":");
    write_json_str(out, &file.source_file);
    out.push_str(",\"meta\":");
    write_meta(out, &file.meta);
    out.push_str(",\"index\":");
    write_slice(out, &file.index, write_index_entry);
    out.push_str(",\"og_schema\":");
    write_kv_object(out, &file.og_schema);
    out.push_str(",\"changelog\":");
    write_slice(out, &file.changelog, write_changelog_entry);
    out.push_str(",\"nodes\":");
    write_slice(out, &file.nodes, write_node);
    out.push('}');
}

fn write_meta(out: &mut String, meta: &OGFileMeta) {
    out.push('{');
    write_str_field(out, "title", &meta.title, true);
    write_str_field(out, "version", &meta.version, false);
    write_str_field(out, "author", &meta.author, false);
    write_str_field(out, "created", &meta.created, false);
    write_str_field(out, "updated", &meta.updated, false);
    write_str_field(out, "domain", &meta.domain, false);
    write_str_field(out, "scope", &meta.scope, false);
    write_str_field(out, "tools", &meta.tools, false);
    write_str_field(out, "min_agent_version", &meta.min_agent_version, false);
    write_str_field(out, "checksum", &meta.checksum, false);
    out.push('}');
}

fn write_index_entry(out: &mut String, entry: &OGIndexEntry) {
    out.push('{');
    write_str_field(out, "node_id", &entry.node_id, true);
    write_str_field(out, "node_type", &entry.node_type, false);
    write_str_field(out, "scope", &entry.scope, false);
    out.push_str(",\"confidence\":");
    write_json_f64(out, entry.confidence);
    out.push_str(",\"keywords\":");
    write_str_list(out, &entry.keywords);
    out.push('}');
}

fn write_changelog_entry(out: &mut String, entry: &OGChangelogEntry) {
    out.push('{');
    write_str_field(out, "date", &entry.date, true);
    write_str_field(out, "action", &entry.action, false);
    write_str_field(out, "target", &entry.target, false);
    write_str_field(out, "description", &entry.description, false);
    out.push('}');
}

fn write_node(out: &mut String, node: &OGNode) {
    out.push('{');
    write_str_field(out, "name", &node.name, true);
    write_str_field(out, "source_file", &node.source_file, false);
    write_str_field(out, "role", &node.role, false);
    write_str_field(out, "scope", &node.scope, false);
    out.push_str(",\"keywords\":");
    write_str_list(out, &node.keywords);
    out.push_str(",\"requires\":");
    write_str_list(out, &node.requires);
    out.push_str(",\"requires_auth\":");
    write_str_list(out, &node.requires_auth);
    write_str_field(out, "dense", &node.dense, false);
    write_str_field(out, "full", &node.full, false);
    write_str_field(out, "summary", &node.summary, false);
    out.push_str(",\"code_blocks\":");
    write_kv_object(out, &node.code_blocks);
    out.push_str(",\"steps\":");
    write_str_list(out, &node.steps);
    out.push_str(",\"list_items\":");
    write_str_list(out, &node.list_items);
    write_str_field(out, "table", &node.table, false);
    write_str_field(out, "warning", &node.warning, false);
    write_str_field(out, "note", &node.note, false);
    write_str_field(out, "example", &node.example, false);
    out.push_str(",\"reference\":");
    write_kv_object(out, &node.reference);
    out.push_str(",\"assertions\":");
    write_str_list(out, &node.assertions);
    out.push_str(",\"edges\":");
    write_str_list(out, &node.edges);
    out.push_str(",\"traverse\":");
    write_kv_object(out, &node.traverse);
    out.push_str(",\"config\":");
    write_kv_object(out, &node.config);
    out.push_str(",\"tool_def\":");
    write_kv_object(out, &node.tool_def);
    out.push_str(",\"api_defs\":");
    write_api_defs(out, &node.api_defs);
    out.push('}');
}

fn write_api_defs(out: &mut String, defs: &[(String, Vec<(String, String)>)]) {
    out.push('{');
    for (idx, (name, kv)) in defs.iter().enumerate() {
        if idx > 0 {
            out.push(',');
        }
        write_json_str(out, name);
        out.push(':');
        write_kv_object(out, kv);
    }
    out.push('}');
}

fn write_kv_object(out: &mut String, entries: &[(String, String)]) {
    out.push('{');
    for (idx, (key, value)) in entries.iter().enumerate() {
        if idx > 0 {
            out.push(',');
        }
        write_json_str(out, key);
        out.push(':');
        write_json_str(out, value);
    }
    out.push('}');
}

fn write_str_field(out: &mut String, name: &str, value: &str, first: bool) {
    if !first {
        out.push(',');
    }
    write_json_str(out, name);
    out.push(':');
    write_json_str(out, value);
}

fn write_str_list(out: &mut String, items: &[String]) {
    out.push('[');
    for (idx, item) in items.iter().enumerate() {
        if idx > 0 {
            out.push(',');
        }
        write_json_str(out, item);
    }
    out.push(']');
}

fn write_slice<T>(out: &mut String, items: &[T], write_item: fn(&mut String, &T)) {
    out.push('[');
    for (idx, item) in items.iter().enumerate() {
        if idx > 0 {
            out.push(',');
        }
        write_item(out, item);
    }
    out.push(']');
}

fn write_json_f64(out: &mut String, value: f64) {
    if value.is_nan() {
        out.push_str("NaN");
    } else if value.is_infinite() {
        if value.is_sign_positive() {
            out.push_str("Infinity");
        } else {
            out.push_str("-Infinity");
        }
    } else {
        use std::fmt::Write as _;
        let _ = write!(out, "{value:?}");
    }
}

fn write_json_str(out: &mut String, text: &str) {
    out.push('"');
    for ch in text.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\u{0008}' => out.push_str("\\b"),
            '\u{000c}' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                use std::fmt::Write as _;
                let _ = write!(out, "\\u{:04x}", c as u32);
            }
            c => out.push(c),
        }
    }
    out.push('"');
}
