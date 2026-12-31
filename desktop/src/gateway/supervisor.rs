//! Keeping one gateway running for as long as the app is open.

use std::fs::{self, File};
use std::io;
use std::path::PathBuf;
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::thread;
use std::time::{Duration, Instant};

use thiserror::Error;

use super::probe::find_own_listeners;
use super::process::{self, ProcessRecord};
use super::{Environment, HachiCommand, Occupant, identify_occupant};

const START_TIMEOUT: Duration = Duration::from_secs(60);
const START_POLL: Duration = Duration::from_millis(25);
const SETTLE_TIMEOUT: Duration = Duration::from_secs(5);
const SETTLE_POLL: Duration = Duration::from_millis(200);
/// How long a service manager takes to start its service again. launchd waits ten seconds.
const RETURN_TIMEOUT: Duration = Duration::from_secs(12);
const MAX_RESTARTS: usize = 3;
const RESTART_WINDOW: Duration = Duration::from_secs(60);

/// A gateway that answers.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RunningGateway {
    /// Whether it serves the web UI too, and not only the API.
    pub serves_web_ui: bool,
}

/// Why there is no gateway. The text is for the person who uses the app.
#[derive(Debug, Error)]
pub enum StartError {
    /// The port is taken.
    #[error("Another program uses port {0}, which Hachi needs. Quit it, then try again.")]
    PortTaken(u16),
    /// There is nothing to start.
    #[error("Hachi isn't installed on this computer.")]
    NotInstalled,
    /// The program can't be run at all.
    #[error("Hachi couldn't be started: {0}.")]
    NotRunnable(#[from] io::Error),
    /// The program ended before it answered.
    #[error("Hachi stopped while it was starting ({0}).")]
    Ended(ExitStatus),
    /// The program runs, but doesn't answer.
    #[error("Hachi took too long to start.")]
    TooSlow,
    /// A gateway without the web UI holds the port.
    #[error(
        "Hachi runs in the background without its web UI. Run `hachi daemon install` to update \
         the background service, then try again."
    )]
    NoWebUi,
    /// The program ended again and again.
    #[error("Hachi keeps stopping.")]
    KeepsStopping,
}

/// What a [`Supervisor`] needs to know.
pub struct SupervisorOptions {
    /// The port to use.
    ///
    /// It is always the same one, because the web UI's saved state and the addresses that
    /// providers send you back to after a sign-in belong to it.
    pub port: u16,
    /// Where to note the process that the app started.
    pub record: ProcessRecord,
    /// Where the output of the gateway goes. Each start replaces it.
    pub output: PathBuf,
    /// The folder that the gateway runs in.
    pub working_directory: PathBuf,
    /// The program to start, and the environment for it.
    pub find_command: Box<dyn Fn() -> (Option<HachiCommand>, Environment) + Send + Sync>,
    /// Called when the gateway ended and can't be started again.
    pub on_lost: Box<dyn Fn(StartError) + Send + Sync>,
}

/// Keeps one gateway running for the app.
///
/// It uses a gateway that is already there, such as the background service, because two on the
/// same data would both run your routines. It only ever stops one that the app started.
pub struct Supervisor {
    options: SupervisorOptions,
    state: Mutex<State>,
    /// Held while a gateway is looked for or started, so that this never happens twice at once.
    connecting: Mutex<()>,
}

#[derive(Default)]
struct State {
    /// The gateway that the app has to stop.
    owned: Option<u32>,
    /// The gateway whose end is waited for.
    watched: Option<u32>,
    is_stopping: bool,
    restarts: Vec<Instant>,
}

impl Supervisor {
    /// Create a supervisor that has nothing to watch yet.
    pub fn new(options: SupervisorOptions) -> Arc<Self> {
        Arc::new(Self {
            options,
            state: Mutex::default(),
            connecting: Mutex::default(),
        })
    }

    /// The port that the gateway uses.
    pub fn port(&self) -> u16 {
        self.options.port
    }

    /// Use the gateway on the port, or start one, and wait until it answers.
    pub fn start(self: &Arc<Self>) -> Result<RunningGateway, StartError> {
        let _turn = lock(&self.connecting);
        self.connect()
    }

    /// Stop the gateway if the app started it, and wait until its sessions are saved.
    pub fn stop(&self) {
        let owned = {
            let mut state = lock(&self.state);
            state.is_stopping = true;
            state.owned.take()
        };
        // Another program can have the number of a gateway that has ended.
        if owned.is_some() && owned == self.options.record.find_running() {
            owned.into_iter().for_each(process::stop);
        }
        if owned.is_some() {
            self.options.record.clear();
        }
    }

    /// Return the end of what the gateway printed, to explain a failed start.
    pub fn last_output(&self) -> String {
        const MAX_LINES: usize = 30;
        let output = fs::read(&self.options.output).unwrap_or_default();
        let text = String::from_utf8_lossy(&output);
        let lines: Vec<&str> = text.trim().lines().collect();
        lines[lines.len().saturating_sub(MAX_LINES)..].join("\n")
    }

    fn connect(self: &Arc<Self>) -> Result<RunningGateway, StartError> {
        match self.identify_settled_occupant() {
            Occupant::AnotherProgram => Err(StartError::PortTaken(self.options.port)),
            Occupant::Hachi { serves_web_ui } => self.adopt(serves_web_ui),
            Occupant::Nothing => self.spawn(),
        }
    }

    /// Give a gateway that is still starting or closing the time to finish.
    fn identify_settled_occupant(&self) -> Occupant {
        let deadline = Instant::now() + SETTLE_TIMEOUT;
        loop {
            let occupant = identify_occupant(self.options.port);
            if occupant != Occupant::AnotherProgram || Instant::now() > deadline {
                return occupant;
            }
            thread::sleep(SETTLE_POLL);
        }
    }

    /// Use a gateway that already runs, unless it belongs to somebody else.
    fn adopt(self: &Arc<Self>, serves_web_ui: bool) -> Result<RunningGateway, StartError> {
        if let Some(listeners) = find_own_listeners(self.options.port) {
            let pid = *listeners
                .first()
                .ok_or(StartError::PortTaken(self.options.port))?;
            let is_new = {
                let mut state = lock(&self.state);
                state.owned = self.options.record.find_running();
                state.watched.replace(pid) != Some(pid)
            };
            if is_new {
                let supervisor = Arc::clone(self);
                thread::spawn(move || {
                    process::wait_for_end(pid);
                    supervisor.recover(pid, RETURN_TIMEOUT);
                });
            }
        }
        Ok(RunningGateway { serves_web_ui })
    }

    fn spawn(self: &Arc<Self>) -> Result<RunningGateway, StartError> {
        let (command, environment) = (self.options.find_command)();
        let command = command.ok_or(StartError::NotInstalled)?;
        let output = File::create(&self.options.output)?;
        let mut child = process::hide_console(Command::new(&command.program))
            .args(&command.arguments)
            .args([
                "serve",
                "--port",
                &self.options.port.to_string(),
                "--no-require-key",
            ])
            .env_clear()
            .envs(environment)
            .env("NO_COLOR", "1")
            .current_dir(&self.options.working_directory)
            .stdin(Stdio::null())
            .stdout(output.try_clone()?)
            .stderr(output)
            .spawn()?;
        let pid = child.id();
        if !self.take_ownership(pid) {
            // The app quit while the gateway was being started.
            end(&mut child)?;
            return Err(StartError::TooSlow);
        }
        let result = self.wait_until_it_answers(&mut child);
        let is_running = matches!(child.try_wait(), Ok(None));
        let listens = find_own_listeners(self.options.port).is_none_or(|pids| {
            pids.into_iter()
                .any(|listener| process::belongs_to(listener, pid))
        });
        if result.is_ok() && is_running && listens {
            lock(&self.state).watched = Some(pid);
            let supervisor = Arc::clone(self);
            thread::spawn(move || {
                match child.wait() {
                    Ok(status) => log::info!("The gateway ended ({status})"),
                    Err(error) => log::error!("Could not wait for the gateway: {error}"),
                }
                supervisor.recover(pid, Duration::ZERO);
            });
            return result;
        }
        let status = end(&mut child);
        self.forget_owned();
        // Another gateway, such as the background service, can take the port meanwhile.
        if let Occupant::Hachi { serves_web_ui } = identify_occupant(self.options.port) {
            return self.adopt(serves_web_ui);
        }
        // It can also answer once and end before anybody looks again.
        result.and(Err(StartError::Ended(status?)))
    }

    fn take_ownership(&self, pid: u32) -> bool {
        let mut state = lock(&self.state);
        if state.is_stopping {
            return false;
        }
        state.owned = Some(pid);
        if let Err(error) = self.options.record.write(pid) {
            // It only matters if the app crashes.
            log::error!("Could not note the gateway's process: {error}");
        }
        true
    }

    fn wait_until_it_answers(&self, child: &mut Child) -> Result<RunningGateway, StartError> {
        let deadline = Instant::now() + START_TIMEOUT;
        while Instant::now() < deadline {
            if let Some(status) = child.try_wait()? {
                return Err(StartError::Ended(status));
            }
            if let Occupant::Hachi { serves_web_ui } = identify_occupant(self.options.port) {
                return Ok(RunningGateway { serves_web_ui });
            }
            thread::sleep(START_POLL);
        }
        Err(StartError::TooSlow)
    }

    /// Get a gateway again after the one with the number `pid` has ended.
    ///
    /// A service manager starts its service again by itself, so that one gets `patience` first.
    /// The web UI reconnects by itself, so the window doesn't need to load again.
    fn recover(self: &Arc<Self>, pid: u32, patience: Duration) {
        let _turn = lock(&self.connecting);
        {
            let mut state = lock(&self.state);
            if state.is_stopping || state.watched != Some(pid) {
                return;
            }
            state.watched = None;
        }
        self.forget_owned();
        let deadline = Instant::now() + patience;
        while Instant::now() < deadline && identify_occupant(self.options.port) == Occupant::Nothing
        {
            thread::sleep(SETTLE_POLL);
        }
        if let Err(error) = self.reconnect()
            && !lock(&self.state).is_stopping
        {
            (self.options.on_lost)(error);
        }
    }

    /// Connect again, and once more if a gateway ends before it answers.
    fn reconnect(self: &Arc<Self>) -> Result<RunningGateway, StartError> {
        while self.may_restart() {
            match self.connect() {
                Err(StartError::Ended(status)) => {
                    log::warn!("The gateway ended while it was starting again ({status})");
                }
                result => return result,
            }
        }
        Err(StartError::KeepsStopping)
    }

    fn may_restart(&self) -> bool {
        let mut state = lock(&self.state);
        state
            .restarts
            .retain(|time| time.elapsed() < RESTART_WINDOW);
        state.restarts.push(Instant::now());
        !state.is_stopping && state.restarts.len() <= MAX_RESTARTS
    }

    fn forget_owned(&self) {
        lock(&self.state).owned = None;
        self.options.record.clear();
    }
}

/// End a gateway that nobody uses yet, so it has nothing to save.
fn end(child: &mut Child) -> io::Result<ExitStatus> {
    child.kill()?;
    child.wait()
}

/// No code panics while it holds one of these locks, and the state is valid at each step.
fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}
