//! Finding, starting, watching, and stopping the gateway that the window shows.
//!
//! Nothing here knows about windows, so all of it can be tested with real processes.

mod command;
mod environment;
mod probe;
mod process;
mod supervisor;
mod token;

pub use command::{HachiCommand, find_hachi};
pub use environment::{Environment, read_login_environment};
pub use probe::{Occupant, accepts_token, identify_occupant};
pub use process::ProcessRecord;
pub use supervisor::{RunningGateway, StartError, Supervisor, SupervisorOptions};
pub use token::read_token;
