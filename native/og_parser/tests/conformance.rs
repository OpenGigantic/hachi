//! Standalone Rust integration tests against conformance fixtures and shipped skills.

use std::fs;
use std::path::{Path, PathBuf};

use hachi_og_parser::parse_og_str;

fn repo_root() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../..")
        .canonicalize()
        .expect("repo root should resolve")
}

fn collect_og_files(dir: &Path, out: &mut Vec<PathBuf>) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    let mut paths: Vec<PathBuf> = entries.flatten().map(|e| e.path()).collect();
    paths.sort();
    for path in paths {
        if path.is_dir() {
            collect_og_files(&path, out);
        } else if path.extension().and_then(|e| e.to_str()) == Some("og") {
            out.push(path);
        }
    }
}

#[test]
fn parses_all_conformance_fixtures() {
    let fixtures_dir = repo_root().join("spec/conformance/fixtures");
    let minimal_path = fixtures_dir.join("01-minimal.og");
    let minimal_raw = fs::read_to_string(&minimal_path).expect("01-minimal.og should read");
    let minimal =
        parse_og_str(&minimal_raw, &minimal_path.to_string_lossy()).expect("01-minimal parses");
    assert_eq!(minimal.meta.title, "Minimal Skill");
    assert_eq!(minimal.meta.version, "1.0.0");
    assert_eq!(minimal.meta.author, "conformance-suite");
    assert_eq!(minimal.meta.scope, "all");
    assert_eq!(minimal.nodes[0].name, "hello");
    assert_eq!(minimal.nodes[0].role, "skill");
    assert_eq!(minimal.nodes[0].scope, "all");
    assert!(minimal.nodes[0].dense.contains("greet"));
    assert!(minimal.nodes[0].full.contains("welcome"));
    assert_eq!(minimal.index[0].node_id, "hello");

    let full_path = fixtures_dir.join("02-full-node.og");
    let full_raw = fs::read_to_string(&full_path).expect("02-full-node.og should read");
    let full = parse_og_str(&full_raw, &full_path.to_string_lossy()).expect("02-full-node parses");
    assert_eq!(full.meta.title, "Full Node Fixture");
    assert_eq!(full.nodes[0].name, "full_example");
    assert!(full.nodes[0].dense.contains("conformance"));
    assert!(full.nodes[0].full.contains("exercises every tag type"));
    assert!(full.nodes[0].warning.contains("conformance test"));
    assert!(full.nodes[0].note.contains("optional block"));
    assert!(full.nodes[0].example.contains("conformance check"));
    assert!(full.nodes[0]
        .traverse
        .iter()
        .any(|(k, v)| k == "priority" && v == "high"));
    assert_eq!(full.nodes[0].requires[0], "hello");
    assert!(full.nodes[0].steps[0].contains("dense"));

    let scoped_path = fixtures_dir.join("03-scoped.og");
    let scoped_raw = fs::read_to_string(&scoped_path).expect("03-scoped.og should read");
    let scoped =
        parse_og_str(&scoped_raw, &scoped_path.to_string_lossy()).expect("03-scoped parses");
    assert_eq!(scoped.meta.title, "Scoped Skill Fixture");
    assert_eq!(scoped.nodes[0].name, "public_action");
    assert_eq!(scoped.nodes[0].scope, "all");
    assert_eq!(scoped.nodes[1].name, "restricted_step");
    assert_eq!(scoped.nodes[1].scope, "orchestrator");
    assert!(scoped.nodes[1].dense.contains("orchestrator"));
    assert_eq!(scoped.index[0].scope, "all");
    assert_eq!(scoped.index[1].scope, "orchestrator");
}

#[test]
fn parses_all_shipped_skills_and_packs() {
    let root = repo_root();
    let mut files = Vec::new();
    collect_og_files(&root.join("src/hachi/default_skills"), &mut files);
    collect_og_files(&root.join("src/hachi/packs"), &mut files);
    assert!(
        files.len() >= 40,
        "Expected at least 40 shipped .og files, found {}",
        files.len()
    );

    for path in files {
        let raw = fs::read_to_string(&path).expect("shipped .og should be valid UTF-8");
        let parsed = parse_og_str(&raw, &path.to_string_lossy())
            .unwrap_or_else(|err| panic!("Failed to parse {}: {err}", path.display()));
        assert!(!parsed.source_file.is_empty());
    }
}
