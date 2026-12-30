//! The gateway process that the app started, which can outlive the app.

use std::fs;
use std::io;
use std::path::PathBuf;
use std::process::Command;
use std::thread;
use std::time::{Duration, Instant};

const STOP_TIMEOUT: Duration = Duration::from_secs(15);
/// Asking costs a system call, so this can go on for as long as the app is open.
const END_POLL: Duration = Duration::from_secs(1);
const STOP_POLL: Duration = Duration::from_millis(25);

/// A file that names the gateway process that the app started.
///
/// If the app crashes, its gateway goes on. The next start finds the record, uses that
/// gateway, and still ends it when you quit.
#[derive(Debug, Clone)]
pub struct ProcessRecord {
    path: PathBuf,
}

impl ProcessRecord {
    /// Keep the record at `path`, in a folder that exists.
    pub fn new(path: PathBuf) -> Self {
        Self { path }
    }

    pub(super) fn write(&self, pid: u32) -> io::Result<()> {
        fs::write(&self.path, pid.to_string())
    }

    pub(super) fn clear(&self) {
        // The record is already gone if the gateway never started.
        let _ = fs::remove_file(&self.path);
    }

    /// Return the recorded process if it is still a gateway, not a later one with its number.
    pub(super) fn find_running(&self) -> Option<u32> {
        let pid = fs::read_to_string(&self.path).ok()?.trim().parse().ok()?;
        read_command_line(pid)?.contains(" serve ").then_some(pid)
    }
}

#[cfg(unix)]
fn read_command_line(pid: u32) -> Option<String> {
    let output = Command::new("/bin/ps")
        .args(["-ww", "-o", "command=", "-p", &pid.to_string()])
        .output();
    Some(String::from_utf8_lossy(&output.ok()?.stdout).into_owned())
}

#[cfg(windows)]
fn read_command_line(pid: u32) -> Option<String> {
    let query = format!("(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine");
    run_powershell(&query).ok()
}

/// Return whether `pid` is the process `started`, or on Windows one that it started in turn.
///
/// The `python.exe` of a virtual environment there runs the real Python as a second process.
pub(super) fn belongs_to(pid: u32, started: u32) -> bool {
    #[cfg(windows)]
    if read_parent(pid) == Some(started) {
        return true;
    }
    pid == started
}

#[cfg(windows)]
fn read_parent(pid: u32) -> Option<u32> {
    let query =
        format!("(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').ParentProcessId");
    run_powershell(&query).ok()?.trim().parse().ok()
}

/// Run a `PowerShell` script without a console window, and return what it printed.
#[cfg(windows)]
pub(super) fn run_powershell(script: &str) -> io::Result<String> {
    let output = hide_console(Command::new("powershell"))
        .args(["-NoProfile", "-NonInteractive", "-Command", script])
        .output()?;
    Ok(String::from_utf8_lossy(&output.stdout).into_owned())
}

/// Keep Windows from opening a console window for a program that the app runs.
#[cfg_attr(
    not(windows),
    expect(unused_mut, reason = "only Windows changes the command")
)]
pub(super) fn hide_console(mut command: Command) -> Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;

        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    command
}

/// Wait until a process that isn't a child of the app has ended.
pub(super) fn wait_for_end(pid: u32) {
    while is_running(pid) {
        thread::sleep(END_POLL);
    }
}

/// Ask a process to save its work and end, and end it by force if it takes too long.
pub(super) fn stop(pid: u32) {
    signal(pid, false);
    let deadline = Instant::now() + STOP_TIMEOUT;
    while is_running(pid) {
        if Instant::now() > deadline {
            log::warn!("The gateway didn't stop in time");
            signal(pid, true);
            return;
        }
        thread::sleep(STOP_POLL);
    }
}

#[cfg(unix)]
fn to_pid(pid: u32) -> Option<rustix::process::Pid> {
    rustix::process::Pid::from_raw(i32::try_from(pid).ok()?)
}

#[cfg(unix)]
fn signal(pid: u32, by_force: bool) {
    use rustix::process::{Signal, kill_process};

    let signal = if by_force { Signal::KILL } else { Signal::TERM };
    if let Some(pid) = to_pid(pid) {
        // It fails when the process has ended, which is the aim.
        let _ = kill_process(pid, signal);
    }
}

#[cfg(unix)]
fn is_running(pid: u32) -> bool {
    to_pid(pid).is_some_and(|pid| rustix::process::test_kill_process(pid).is_ok())
}

/// Windows has no signal that asks a program without a console window to end.
#[cfg(windows)]
fn signal(pid: u32, _by_force: bool) {
    let _ = hide_console(Command::new("taskkill"))
        .args(["/F", "/T", "/PID", &pid.to_string()])
        .output();
}

#[cfg(windows)]
fn is_running(pid: u32) -> bool {
    read_command_line(pid).is_some_and(|line| !line.trim().is_empty())
}
