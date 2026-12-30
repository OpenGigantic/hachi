//! The environment that a terminal would give Hachi.

use std::collections::HashMap;
use std::io::Read;
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::Duration;

/// Names and values of environment variables.
pub type Environment = HashMap<String, String>;

const MARK: &str = "__hachi_environment__";
const TIMEOUT: Duration = Duration::from_secs(5);

/// Return `own` with what the login shell's profile adds to it.
///
/// Programs opened from Finder or a Linux launcher don't get what the profile sets, so Hachi
/// would miss API keys and find neither `gh` nor `npx`. If the shell can't be asked in time,
/// Hachi starts with the environment that the app has.
pub fn read_login_environment(own: Environment) -> Environment {
    let started_from_terminal = own.contains_key("TERM");
    if cfg!(windows) || started_from_terminal {
        return own;
    }
    let Some(shell) = own.get("SHELL") else {
        return own;
    };
    let Some(listing) = ask_shell(shell, &own) else {
        log::warn!("Could not read the environment of the login shell {shell}");
        return own;
    };
    own.into_iter().chain(parse(&listing)).collect()
}

fn ask_shell(shell: &str, own: &Environment) -> Option<String> {
    let script = format!("printf %s {MARK}; /usr/bin/env -0; printf %s {MARK}");
    let mut child = Command::new(shell)
        .args(["-ilc", &script])
        .env_clear()
        .envs(own)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    let mut stdout = child.stdout.take()?;
    let (sender, receiver) = mpsc::channel();
    thread::spawn(move || {
        // A program that the profile leaves running keeps the pipe open, so don't wait for its end.
        let mut output = Vec::new();
        let mut chunk = [0; 8192];
        while !is_complete(&output) {
            match stdout.read(&mut chunk) {
                Ok(count @ 1..) => output.extend_from_slice(&chunk[..count]),
                _ => return,
            }
        }
        // The receiver is gone if the shell took too long.
        let _ = sender.send(output);
    });
    let output = receiver.recv_timeout(TIMEOUT).ok();
    if output.is_none() {
        let _ = child.kill();
    }
    let _ = child.wait();
    output.map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
}

fn is_complete(output: &[u8]) -> bool {
    String::from_utf8_lossy(output).matches(MARK).count() == 2
}

/// Read the output of `env -0` between two marks. A profile can print text around it.
fn parse(output: &str) -> Environment {
    let listing = output.split(MARK).nth(1).unwrap_or_default();
    listing
        .split('\0')
        .filter_map(|entry| entry.split_once('='))
        .map(|(name, value)| (name.to_owned(), value.to_owned()))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn text_that_a_profile_prints_is_left_out() {
        let output =
            format!("Welcome=back\n{MARK}PATH=/opt/bin:/bin\0KEY=a=b\nc\0EMPTY=\0{MARK}bye=now");

        let environment = parse(&output);

        assert_eq!(environment.len(), 3);
        assert_eq!(environment["PATH"], "/opt/bin:/bin");
        assert_eq!(environment["KEY"], "a=b\nc");
        assert_eq!(environment["EMPTY"], "");
    }

    #[cfg(unix)]
    #[test]
    fn the_login_shell_adds_what_its_profile_sets() {
        let home = tempfile::tempdir().unwrap();
        std::fs::write(home.path().join(".profile"), "export FROM_PROFILE=yes\n").unwrap();
        let own = Environment::from([
            ("SHELL".into(), "/bin/sh".into()),
            ("HOME".into(), home.path().display().to_string()),
            ("KEPT".into(), "too".into()),
        ]);

        let environment = read_login_environment(own);

        assert_eq!(environment["FROM_PROFILE"], "yes");
        assert_eq!(environment["KEPT"], "too");
    }

    #[cfg(unix)]
    #[test]
    fn a_program_that_the_profile_leaves_running_is_not_waited_for() {
        let home = tempfile::tempdir().unwrap();
        std::fs::write(home.path().join(".profile"), "export KEY=yes\nsleep 30 &\n").unwrap();
        let own = Environment::from([
            ("SHELL".into(), "/bin/sh".into()),
            ("HOME".into(), home.path().display().to_string()),
        ]);

        assert_eq!(read_login_environment(own)["KEY"], "yes");
    }

    #[test]
    fn a_shell_that_does_not_exist_changes_nothing() {
        let own = Environment::from([("SHELL".into(), "/no/such/shell".into())]);

        assert_eq!(read_login_environment(own.clone()), own);
    }
}
