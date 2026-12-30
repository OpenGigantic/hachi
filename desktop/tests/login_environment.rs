//! Asking a real login shell for its variables.
#![cfg(unix)]
#![allow(clippy::unwrap_used)]

use std::fs;
use std::process::Command;

use hachi_desktop::gateway::{Environment, read_login_environment};

#[test]
fn a_profile_that_leaves_a_program_running_still_gives_its_variables() {
    let home = tempfile::tempdir().unwrap();
    // The program keeps the output of the shell open, as an agent started like this does.
    let profile = "sleep 60 &\necho $! > \"$HOME/pid\"\nexport FROM_PROFILE=yes\n";
    fs::write(home.path().join(".profile"), profile).unwrap();
    let own = Environment::from([
        ("SHELL".into(), "/bin/sh".into()),
        ("HOME".into(), home.path().display().to_string()),
    ]);

    let environment = read_login_environment(own);

    let pid = fs::read_to_string(home.path().join("pid")).unwrap();
    let _ = Command::new("kill").arg(pid.trim()).status();
    assert_eq!(
        environment.get("FROM_PROFILE").map(String::as_str),
        Some("yes")
    );
}
