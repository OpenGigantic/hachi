//! A home, a gateway, and an app of their own for each test.

use std::fs::{self, File};
use std::io::{Read, Write};
use std::net::TcpListener;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use hachi_desktop::gateway::{Occupant, identify_occupant};
use serde_json::Value;
use tempfile::TempDir;

const PATIENCE: Duration = Duration::from_secs(30);
const POLL: Duration = Duration::from_millis(20);
/// The app keeps to one instance per computer with this, whatever its home is.
const INSTANCE_SOCKET: &str = "/tmp/ai_hachi_desktop_si.sock";
pub const TOKEN: &str = "the-token";

pub struct World {
    folder: TempDir,
    pub port: u16,
    variables: Vec<(String, String)>,
    missing: Vec<String>,
    pub outside: Outside,
    /// Only one app can run at a time, also with the tests of another checkout.
    _turn: File,
}

impl World {
    /// Prepare everything, with `script` as the script of the gateway's page.
    pub fn new(script: &str) -> Self {
        let turn = File::create(std::env::temp_dir().join("hachi-desktop-tests.lock")).unwrap();
        turn.lock().unwrap();
        wait_until("no other Hachi window is open", || {
            // Connecting to it would bring that window to the front.
            let holder = Command::new("lsof").args(["-t", INSTANCE_SOCKET]).output();
            holder.unwrap().stdout.is_empty()
        });
        // Tauri refuses to run from a path with a link in it, as macOS's folder for this has.
        let parent = std::env::temp_dir().canonicalize().unwrap();
        let folder = TempDir::new_in(parent).unwrap();
        let port = free_port();
        let outside = Outside::open();
        let world = Self {
            variables: Vec::new(),
            missing: Vec::new(),
            folder,
            port,
            outside,
            _turn: turn,
        };
        for name in [
            "home/.hachi",
            "app/MacOS",
            "app/Resources/python/bin",
            "gateway",
        ] {
            fs::create_dir_all(world.path(name)).unwrap();
        }
        world.write("gateway/page.js", &world.fill_in(script));
        world.write("gateway/token", TOKEN);
        world.write("home/.hachi/gateway-token", TOKEN);
        world.install();
        world
    }

    /// Lay the app out as in its bundle, with the page's gateway in place of its Python.
    fn install(&self) {
        let program = env!("CARGO_BIN_EXE_hachi-desktop");
        fs::copy(program, self.path("app/MacOS/hachi-desktop")).unwrap();
        for name in [
            "page_gateway.py",
            "launch_apart.py",
            "page_process.py",
            "accessibility.py",
        ] {
            fs::copy(fixture(name), self.path(name)).unwrap();
        }
        let python = "app/Resources/python/bin/python3";
        let gateway = self.path("page_gateway.py");
        self.write(
            python,
            &format!("#!/bin/sh\nexec python3 '{}' \"$@\"\n", gateway.display()),
        );
        fs::set_permissions(self.path(python), fs::Permissions::from_mode(0o755)).unwrap();
    }

    fn fill_in(&self, script: &str) -> String {
        script
            .replace("OUTSIDE", &self.outside.address())
            .replace("TOKEN", TOKEN)
    }

    /// Set a variable in the environment of the app, and of the gateways.
    pub fn set(&mut self, name: &str, value: &str) {
        self.variables.push((name.into(), value.into()));
    }

    /// Leave out a variable that the app gets otherwise.
    pub fn unset(&mut self, name: &str) {
        self.missing.push(name.into());
    }

    pub fn path(&self, name: &str) -> PathBuf {
        self.folder.path().join(name)
    }

    pub fn write(&self, name: &str, text: &str) {
        fs::write(self.path(name), text).unwrap();
    }

    pub fn read(&self, name: &str) -> String {
        fs::read_to_string(self.path(name)).unwrap_or_default()
    }

    /// Start the app, as a terminal does.
    pub fn start(&self) -> App<'_> {
        self.run(&mut Command::new(self.path("app/MacOS/hachi-desktop")))
    }

    /// Start the app, as Finder does.
    pub fn start_apart(&self) -> App<'_> {
        let mut command = Command::new("python3");
        command
            .arg(self.path("launch_apart.py"))
            .arg(self.path("app/MacOS/hachi-desktop"));
        self.run(&mut command)
    }

    fn run(&self, command: &mut Command) -> App<'_> {
        let process = self.prepare(command).spawn().unwrap();
        App {
            world: self,
            process,
        }
    }

    /// Start a gateway that the app doesn't know, as the background service does.
    pub fn start_service(&self) -> Service {
        let mut command = Command::new("python3");
        command.arg(self.path("page_gateway.py"));
        command.args(["serve", "--port", &self.port.to_string()]);
        let service = Service(self.prepare(&mut command).spawn().unwrap());
        wait_until("the service answers", || self.answers());
        service
    }

    fn prepare<'a>(&self, command: &'a mut Command) -> &'a mut Command {
        let home = self.path("home");
        let errors = File::options()
            .create(true)
            .append(true)
            .open(self.path("errors"));
        command
            .env_clear()
            .env("HOME", &home)
            .env("CFFIXED_USER_HOME", &home)
            .env("PATH", std::env::var_os("PATH").unwrap())
            .env("TMPDIR", std::env::temp_dir())
            // With it, the app doesn't ask the login shell.
            .env("TERM", "dumb")
            .env("HACHI_SECRET_STORE", "dotenv")
            .env("HACHI_DESKTOP_PORT", self.port.to_string())
            .env("HACHI_DESKTOP_OPENED", self.path("gateway/opened"))
            .env("FAKE_FOLDER", self.path("gateway"))
            .envs(self.variables.iter().cloned());
        for name in &self.missing {
            command.env_remove(name);
        }
        command
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(errors.unwrap())
    }

    pub fn answers(&self) -> bool {
        matches!(identify_occupant(self.port), Occupant::Hachi { .. })
    }

    pub fn is_port_free(&self) -> bool {
        identify_occupant(self.port) == Occupant::Nothing
    }

    /// The process ids of all the gateways that were started, oldest first.
    pub fn starts(&self) -> Vec<String> {
        lines(&self.read("gateway/starts"))
    }

    /// The addresses that the app gave to the browser.
    pub fn opened(&self) -> Vec<String> {
        lines(&self.read("gateway/opened"))
    }

    pub fn log(&self) -> String {
        let log = self.read("home/Library/Logs/ai.hachi.desktop/Hachi.log");
        log + &self.read("errors")
    }

    /// Let the page go on that waits for `flag`.
    pub fn raise(&self, flag: &str) {
        self.write(&format!("gateway/{flag}"), "");
    }

    /// How often a page of the gateway has loaded.
    pub fn page_loads(&self) -> usize {
        self.requests("/page.js")
    }

    /// How often `path` was asked for.
    pub fn requests(&self, path: &str) -> usize {
        json_lines(&self.read("gateway/requests"))
            .iter()
            .filter(|request| request["path"] == path)
            .count()
    }

    fn reports(&self, name: &str) -> Vec<Value> {
        let reports = json_lines(&self.read("gateway/reports"));
        if let Some(error) = reports.iter().find(|report| report["name"] == "error") {
            panic!("The page failed: {}", error["value"]);
        }
        let of_name = reports.into_iter().filter(|report| report["name"] == name);
        of_name.map(|report| report["value"].clone()).collect()
    }
}

impl Drop for World {
    fn drop(&mut self) {
        // A test that failed can leave a gateway behind.
        for pid in self.starts() {
            let output = Command::new("ps")
                .args(["-ww", "-o", "command=", "-p", &pid])
                .output();
            let folder = self.folder.path().display().to_string();
            if output.is_ok_and(|output| String::from_utf8_lossy(&output.stdout).contains(&folder))
            {
                kill(&pid);
            }
        }
    }
}

/// A gateway that the app didn't start.
pub struct Service(Child);

impl Drop for Service {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

/// The running app.
pub struct App<'a> {
    world: &'a World,
    process: Child,
}

impl App<'_> {
    pub fn pid(&self) -> u32 {
        self.process.id()
    }

    /// Wait until the page has sent `name`, and return what it sent with it.
    pub fn report(&mut self, name: &str) -> Value {
        self.nth_report(name, 1)
    }

    /// Wait until pages have sent `name` this many times, and return the last value.
    pub fn nth_report(&mut self, name: &str, count: usize) -> Value {
        let mut found = Value::Null;
        self.wait_until(&format!("the page reports {name}"), |world| {
            let reports = world.reports(name);
            found = reports.get(count - 1).cloned().unwrap_or_default();
            reports.len() >= count
        });
        found
    }

    /// Wait for something, and fail at once when the app ends before it.
    pub fn wait_until(&mut self, what: &str, mut is_true: impl FnMut(&World) -> bool) {
        let deadline = Instant::now() + PATIENCE;
        while !is_true(self.world) {
            if let Some(status) = self.process.try_wait().unwrap() {
                panic!(
                    "The app ended ({status}) before {what}\n{}",
                    self.world.log()
                );
            }
            assert!(
                Instant::now() < deadline,
                "waited too long until {what}\n{}\n{}\n{}",
                self.world.log(),
                self.world.read("gateway/opened"),
                self.world.read("gateway/reports"),
            );
            thread::sleep(POLL);
        }
    }

    pub fn wait(&mut self) -> ExitStatus {
        let deadline = Instant::now() + PATIENCE;
        loop {
            if let Some(status) = self.process.try_wait().unwrap() {
                return status;
            }
            assert!(Instant::now() < deadline, "the app didn't end");
            thread::sleep(POLL);
        }
    }

    /// Quit the app as the Dock does, and wait until it is gone.
    pub fn quit(mut self) {
        let asked = self.ask_system("app.terminate");
        assert_eq!(asked, "true", "macOS didn't pass on the wish to quit");
        assert!(self.wait().success());
    }

    pub fn is_in_front(&self) -> bool {
        self.ask_system("app.isActive") == "true"
    }

    /// How many windows there are of at least the main window's smallest height.
    pub fn main_windows(&self) -> String {
        self.ask_system(
            "ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(0, 0)))
               .filter((window) => window.kCGWindowOwnerPID === pid)
               .filter((window) => window.kCGWindowBounds.Height >= 560).length",
        )
    }

    fn ask_system(&self, question: &str) -> String {
        let script = format!(
            "ObjC.import('AppKit'); ObjC.import('CoreGraphics'); const pid = {};
             const app = $.NSRunningApplication.runningApplicationWithProcessIdentifier(pid);
             {question}",
            self.pid()
        );
        let output = Command::new("osascript")
            .args(["-l", "JavaScript", "-e", &script])
            .output()
            .unwrap();
        String::from_utf8(output.stdout).unwrap().trim().to_owned()
    }

    /// Do something in the app's windows through the accessibility of macOS.
    ///
    /// Returns what there is to read, or nothing if it can't be done yet.
    fn access(&self, action: &[&str]) -> Option<String> {
        let output = Command::new("python3")
            .arg(self.world.path("accessibility.py"))
            .arg(self.pid().to_string())
            .args(action)
            .output()
            .unwrap();
        let text = String::from_utf8(output.stdout).unwrap();
        output.status.success().then_some(text)
    }

    pub fn check_permission(&self) {
        assert!(
            self.access(&["trusted"]).is_some(),
            "Allow your terminal to control this computer in System Settings, under Accessibility"
        );
    }

    /// Wait until the windows show `text`.
    pub fn wait_for_text(&mut self, text: &str) {
        let deadline = Instant::now() + PATIENCE;
        while !self.shown_text().contains(text) {
            let shown = self.shown_text();
            assert!(Instant::now() < deadline, "{text:?} isn't in {shown:?}");
        }
    }

    pub fn shown_text(&self) -> String {
        self.access(&["text"]).unwrap_or_default()
    }

    /// Press a link or button, once it is there.
    pub fn press(&self, title: &str) {
        wait_until(&format!("{title} can be pressed"), || {
            self.access(&["press", title]).is_some()
        });
    }

    pub fn choose_from_menu(&self, title: &str) {
        assert!(
            self.access(&["menu", title]).is_some(),
            "no {title} in the menu"
        );
    }

    pub fn close_window(&self) {
        assert!(self.access(&["close"]).is_some());
        wait_until("the window is closed", || self.access(&["close"]).is_none());
    }

    pub fn minimize_window(&self) {
        assert!(self.access(&["minimize"]).is_some());
    }

    /// End the processes that draw the app's pages, as macOS does when memory is short.
    pub fn crash_pages(&self) {
        let output = Command::new("python3")
            .arg(self.world.path("page_process.py"))
            .arg(self.pid().to_string())
            .output()
            .unwrap();
        let pages = lines(&String::from_utf8(output.stdout).unwrap());
        assert!(!pages.is_empty(), "the app has no page process");
        for page in pages {
            kill(&page);
        }
    }
}

impl Drop for App<'_> {
    fn drop(&mut self) {
        let _ = self.process.kill();
        let _ = self.process.wait();
    }
}

/// A server that isn't the gateway, and keeps the start of each request that reaches it.
pub struct Outside {
    port: u16,
    requests: Arc<Mutex<Vec<String>>>,
}

impl Outside {
    fn open() -> Self {
        Self::open_at(0)
    }

    pub fn open_at(port: u16) -> Self {
        let listener = TcpListener::bind(("127.0.0.1", port)).unwrap();
        let port = listener.local_addr().unwrap().port();
        let requests = Arc::<Mutex<Vec<String>>>::default();
        let noted = Arc::clone(&requests);
        thread::spawn(move || {
            for mut stream in listener.incoming().flatten() {
                let mut start = [0; 1024];
                let length = stream.read(&mut start).unwrap_or_default();
                let request = String::from_utf8_lossy(&start[..length]).into_owned();
                noted.lock().unwrap().push(request);
                let _ = stream.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nhi");
            }
        });
        Self { port, requests }
    }

    pub fn address(&self) -> String {
        format!("http://127.0.0.1:{}", self.port)
    }

    pub fn requests(&self) -> Vec<String> {
        self.requests.lock().unwrap().clone()
    }
}

fn free_port() -> u16 {
    let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
    listener.local_addr().unwrap().port()
}

fn fixture(name: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures")
        .join(name)
}

pub fn wait_until(what: &str, is_true: impl Fn() -> bool) {
    let deadline = Instant::now() + PATIENCE;
    while !is_true() {
        assert!(Instant::now() < deadline, "waited too long until {what}");
        thread::sleep(POLL);
    }
}

pub fn kill(pid: &str) {
    let status = Command::new("kill").args(["-9", pid]).status().unwrap();
    assert!(status.success());
}

fn lines(text: &str) -> Vec<String> {
    text.lines().map(str::to_owned).collect()
}

/// Read lines of JSON, without a last one that is still being written.
fn json_lines(text: &str) -> Vec<Value> {
    text.split_inclusive('\n')
        .filter(|line| line.ends_with('\n'))
        .map(|line| serde_json::from_str(line).unwrap())
        .collect()
}
