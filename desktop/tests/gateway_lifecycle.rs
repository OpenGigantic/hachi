//! The app's handling of the gateway, with real processes and a fake gateway program.
#![cfg(unix)]
#![allow(clippy::unwrap_used)]

use std::fs;
use std::io::{Read, Write};
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU16, Ordering};
use std::sync::mpsc::{self, Receiver};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use hachi_desktop::gateway::{
    Environment, HachiCommand, Occupant, ProcessRecord, StartError, Supervisor, SupervisorOptions,
    identify_occupant,
};
use tempfile::TempDir;

/// The app gives a service manager 12 seconds to start its service again.
const PATIENCE: Duration = Duration::from_secs(40);

struct World {
    folder: TempDir,
    port: u16,
    environment: Arc<Mutex<Environment>>,
}

impl World {
    fn new() -> Self {
        let folder = tempfile::tempdir().unwrap();
        let port = next_port();
        let environment = Environment::from([
            ("PATH".into(), std::env::var("PATH").unwrap()),
            ("FAKE_FOLDER".into(), folder.path().display().to_string()),
        ]);
        Self {
            folder,
            port,
            environment: Arc::new(Mutex::new(environment)),
        }
    }

    fn set(&self, name: &str, value: &str) {
        self.environment
            .lock()
            .unwrap()
            .insert(name.into(), value.into());
    }

    fn path(&self, name: &str) -> PathBuf {
        self.folder.path().join(name)
    }

    fn supervisor(&self) -> (Arc<Supervisor>, Receiver<StartError>) {
        self.supervisor_for(Some(HachiCommand {
            program: "python3".into(),
            arguments: vec![fake_gateway().display().to_string()],
        }))
    }

    fn supervisor_for(
        &self,
        command: Option<HachiCommand>,
    ) -> (Arc<Supervisor>, Receiver<StartError>) {
        let (sender, lost) = mpsc::channel();
        let environment = Arc::clone(&self.environment);
        let supervisor = Supervisor::new(SupervisorOptions {
            port: self.port,
            record: ProcessRecord::new(self.path("record")),
            output: self.path("output"),
            working_directory: self.folder.path().to_owned(),
            find_command: Box::new(move || (command.clone(), environment.lock().unwrap().clone())),
            on_lost: Box::new(move |error| sender.send(error).unwrap()),
        });
        (supervisor, lost)
    }

    /// Start a gateway that the app doesn't know, as the background service does.
    fn start_service(&self) -> Child {
        let environment = self.environment.lock().unwrap().clone();
        self.start_service_with(environment)
    }

    fn start_service_with(&self, environment: Environment) -> Child {
        let service = Command::new("python3")
            .arg(fake_gateway())
            .args(["serve", "--port", &self.port.to_string()])
            .envs(environment)
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        wait_until("the service answers", || self.answers());
        service
    }

    /// The process ids of all the gateways that were started, oldest first.
    fn starts(&self) -> Vec<String> {
        let starts = fs::read_to_string(self.path("starts")).unwrap_or_default();
        starts.lines().map(str::to_owned).collect()
    }

    /// The OS can take a moment to free the port of a process that has ended.
    fn wait_until_free(&self) {
        wait_until("the port is free", || {
            identify_occupant(self.port) == Occupant::Nothing
        });
    }

    fn answers(&self) -> bool {
        matches!(identify_occupant(self.port), Occupant::Hachi { .. })
    }
}

impl Drop for World {
    fn drop(&mut self) {
        // A test that fails leaves its gateways behind.
        let command = format!("fake_gateway.py serve --port {}", self.port);
        for pid in self.starts() {
            let output = Command::new("ps")
                .args(["-ww", "-o", "command=", "-p", &pid])
                .output();
            if output.is_ok_and(|output| String::from_utf8_lossy(&output.stdout).contains(&command))
            {
                let _ = Command::new("kill").args(["-9", &pid]).status();
            }
        }
    }
}

/// Return a port that no other test gets, and that the OS never gives to a connection.
fn next_port() -> u16 {
    static NEXT: AtomicU16 = AtomicU16::new(0);
    // Two test runs can go on at once, such as in two worktrees.
    let first = 10_000 + u16::try_from(std::process::id() % 1_000).unwrap() * 20;
    loop {
        let port = first + NEXT.fetch_add(1, Ordering::Relaxed);
        // Listening on it to find out would leave it open in programs that other tests start.
        if identify_occupant(port) == Occupant::Nothing {
            return port;
        }
    }
}

fn fake_gateway() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/fake_gateway.py")
}

fn wait_until(what: &str, is_true: impl Fn() -> bool) {
    let deadline = Instant::now() + PATIENCE;
    while !is_true() {
        assert!(Instant::now() < deadline, "waited too long until {what}");
        thread::sleep(Duration::from_millis(20));
    }
}

fn kill(pid: &str) {
    assert!(
        Command::new("kill")
            .args(["-9", pid])
            .status()
            .unwrap()
            .success()
    );
}

#[test]
fn quitting_lets_the_gateway_save_its_sessions() {
    let world = World::new();
    let (supervisor, lost) = world.supervisor();

    let gateway = supervisor.start().unwrap();
    supervisor.stop();

    assert!(gateway.serves_web_ui);
    assert!(world.path("saved").exists());
    world.wait_until_free();
    assert!(!world.path("record").exists());
    assert_eq!(world.starts().len(), 1);
    assert!(lost.try_recv().is_err());
}

#[test]
fn a_gateway_that_was_already_there_is_used_and_left_running() {
    let world = World::new();
    world.set("FAKE_API_ONLY", "1");
    let mut service = world.start_service();
    let (supervisor, _lost) = world.supervisor();

    let gateway = supervisor.start().unwrap();
    supervisor.stop();

    assert!(!gateway.serves_web_ui);
    assert!(world.answers());
    assert_eq!(world.starts().len(), 1);
    service.kill().unwrap();
    service.wait().unwrap();
}

#[test]
fn a_gateway_that_was_already_there_is_replaced_when_it_ends() {
    let world = World::new();
    let mut service = world.start_service();
    let (supervisor, lost) = world.supervisor();
    supervisor.start().unwrap();

    service.kill().unwrap();
    service.wait().unwrap();
    wait_until("the app has started its own gateway", || {
        world.starts().len() == 2 && world.answers()
    });
    supervisor.stop();

    world.wait_until_free();
    assert!(lost.try_recv().is_err());
}

#[test]
fn a_gateway_that_takes_the_port_during_a_restart_is_used() {
    let world = World::new();
    let (supervisor, lost) = world.supervisor();
    supervisor.start().unwrap();
    // From now on, only the gateway that the test starts itself can work.
    let environment = world.environment.lock().unwrap().clone();
    world.set("FAKE_DELAY", "2");

    kill(&world.starts()[0]);
    wait_until("the restart has begun", || world.starts().len() == 2);
    let mut service = world.start_service_with(environment);

    // It answers all along: the app has to notice that its own gateway lost the port.
    supervisor.start().unwrap();
    assert!(lost.recv_timeout(Duration::from_secs(4)).is_err());
    supervisor.stop();
    assert!(world.answers());
    service.kill().unwrap();
    service.wait().unwrap();
}

#[test]
fn starting_twice_at_once_starts_one_gateway() {
    let world = World::new();
    let (supervisor, _lost) = world.supervisor();

    let starts: Vec<_> = (0..4)
        .map(|_| {
            let supervisor = Arc::clone(&supervisor);
            thread::spawn(move || supervisor.start().is_ok())
        })
        .collect();

    assert!(starts.into_iter().all(|start| start.join().unwrap()));
    assert_eq!(world.starts().len(), 1);
    supervisor.stop();
    world.wait_until_free();
}

#[test]
fn another_program_on_the_port_is_reported_and_left_alone() {
    let world = World::new();
    let listener = TcpListener::bind(("127.0.0.1", world.port)).unwrap();
    thread::spawn(move || {
        for stream in listener.incoming() {
            let mut stream = stream.unwrap();
            let _ = stream.read(&mut [0; 1024]);
            let _ = stream.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nhi");
        }
    });
    let (supervisor, _lost) = world.supervisor();

    let error = supervisor.start().unwrap_err();

    assert!(matches!(error, StartError::PortTaken(port) if port == world.port));
    assert_eq!(world.starts(), [""; 0]);
}

#[test]
fn a_gateway_that_is_still_closing_is_waited_for() {
    let world = World::new();
    let listener = TcpListener::bind(("127.0.0.1", world.port)).unwrap();
    thread::spawn(move || {
        let closes = Instant::now() + Duration::from_secs(1);
        // It takes connections and drops them, as a server does that is about to end.
        while Instant::now() < closes {
            drop(listener.accept());
        }
    });
    let (supervisor, _lost) = world.supervisor();

    assert!(supervisor.start().is_ok());
    supervisor.stop();
}

#[test]
fn a_gateway_that_crashes_is_started_again() {
    let world = World::new();
    let (supervisor, lost) = world.supervisor();
    supervisor.start().unwrap();

    kill(&world.starts()[0]);
    wait_until("a second gateway answers", || {
        world.starts().len() == 2 && world.answers()
    });
    supervisor.stop();

    world.wait_until_free();
    assert!(lost.try_recv().is_err());
}

#[test]
fn a_gateway_that_keeps_crashing_is_given_up() {
    let world = World::new();
    let (supervisor, lost) = world.supervisor();
    supervisor.start().unwrap();

    for crash in 1..=4 {
        wait_until("the gateway answers", || {
            world.starts().len() == crash && world.answers()
        });
        kill(&world.starts()[crash - 1]);
    }

    assert!(matches!(
        lost.recv_timeout(PATIENCE).unwrap(),
        StartError::KeepsStopping
    ));
    assert_eq!(world.starts().len(), 4);
    world.wait_until_free();
}

#[test]
fn a_failed_start_says_what_the_gateway_printed() {
    let world = World::new();
    world.set("FAKE_FAILURE", "The settings file is broken");
    let (supervisor, _lost) = world.supervisor();

    let error = supervisor.start().unwrap_err();

    assert!(matches!(error, StartError::Ended(_)));
    assert_eq!(supervisor.last_output(), "The settings file is broken");
    assert!(!world.path("record").exists());
}

#[test]
fn a_start_can_be_tried_again_after_the_cause_is_gone() {
    let world = World::new();
    world.set("FAKE_FAILURE", "Not yet");
    let (supervisor, _lost) = world.supervisor();
    supervisor.start().unwrap_err();

    world.environment.lock().unwrap().remove("FAKE_FAILURE");

    assert!(supervisor.start().is_ok());
    supervisor.stop();
    world.wait_until_free();
}

#[test]
fn the_gateway_of_an_app_that_crashed_is_used_and_stopped_by_the_next_one() {
    let world = World::new();
    let orphan = world.start_service();
    fs::write(world.path("record"), orphan.id().to_string()).unwrap();
    let ending = thread::spawn(move || { orphan }.wait().unwrap());
    let (supervisor, _lost) = world.supervisor();

    supervisor.start().unwrap();
    supervisor.stop();

    assert!(ending.join().unwrap().success());
    assert!(world.path("saved").exists());
    assert!(!world.path("record").exists());
    assert_eq!(world.starts().len(), 1);
}

#[test]
fn an_old_record_never_stops_another_program() {
    let world = World::new();
    let mut service = world.start_service();
    let mut other = Command::new("sleep").arg("60").spawn().unwrap();
    fs::write(world.path("record"), other.id().to_string()).unwrap();
    let (supervisor, _lost) = world.supervisor();

    supervisor.start().unwrap();
    supervisor.stop();

    assert!(other.try_wait().unwrap().is_none());
    assert!(world.answers());
    for process in [&mut other, &mut service] {
        process.kill().unwrap();
        process.wait().unwrap();
    }
}

#[test]
fn a_computer_without_hachi_gets_an_explanation() {
    let world = World::new();
    let (supervisor, _lost) = world.supervisor_for(None);

    let error = supervisor.start().unwrap_err();

    assert_eq!(error.to_string(), "Hachi isn't installed on this computer.");
}

/// How long the app may take to give up on a gateway of its own that can't start.
const GIVING_UP: Duration = Duration::from_secs(4);

#[test]
fn a_service_that_takes_the_port_during_the_start_is_used() {
    let world = World::new();
    fs::write(world.path("hold"), "").unwrap();
    let (supervisor, lost) = world.supervisor();
    let starting = {
        let supervisor = Arc::clone(&supervisor);
        thread::spawn(move || supervisor.start())
    };
    wait_until("the app starts a gateway", || world.starts().len() == 1);

    let mut service = world.start_service();
    fs::remove_file(world.path("hold")).unwrap();

    assert!(starting.join().unwrap().is_ok());
    assert!(lost.recv_timeout(GIVING_UP).is_err());
    supervisor.stop();
    assert!(world.answers());
    service.kill().unwrap();
    service.wait().unwrap();
}

#[test]
fn a_service_that_takes_the_port_during_a_restart_is_used() {
    let world = World::new();
    let (supervisor, lost) = world.supervisor();
    supervisor.start().unwrap();
    fs::write(world.path("hold"), "").unwrap();
    kill(&world.starts()[0]);
    wait_until("the app starts another gateway", || {
        world.starts().len() == 2
    });

    let mut service = world.start_service();
    fs::remove_file(world.path("hold")).unwrap();

    assert!(lost.recv_timeout(GIVING_UP).is_err());
    supervisor.stop();
    assert!(world.answers());
    service.kill().unwrap();
    service.wait().unwrap();
}

#[test]
fn the_gateway_of_an_app_that_crashed_is_started_again_too() {
    let world = World::new();
    let orphan = world.start_service();
    fs::write(world.path("record"), orphan.id().to_string()).unwrap();
    let pid = orphan.id().to_string();
    let ending = thread::spawn(move || { orphan }.wait().unwrap());
    let (supervisor, lost) = world.supervisor();
    supervisor.start().unwrap();

    kill(&pid);
    ending.join().unwrap();
    wait_until("a second gateway answers", || {
        world.starts().len() == 2 && world.answers()
    });

    supervisor.stop();
    world.wait_until_free();
    assert!(lost.try_recv().is_err());
}
