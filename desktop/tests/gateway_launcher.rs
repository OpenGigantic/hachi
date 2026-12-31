//! A gateway that another program starts, with real processes. On Windows, the Python of a
//! checkout is such a program.
#![cfg(windows)]
#![allow(clippy::unwrap_used)]

use std::path::Path;

use hachi_desktop::gateway::{
    HachiCommand, Occupant, ProcessRecord, Supervisor, SupervisorOptions, identify_occupant,
};

#[test]
fn a_gateway_that_the_started_program_runs_for_it_is_used() {
    let folder = tempfile::tempdir().unwrap();
    let port = 10_000 + u16::try_from(std::process::id() % 20_000).unwrap();
    let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/fake_gateway.py");
    let command = HachiCommand {
        program: "cmd".into(),
        arguments: vec!["/C".into(), "python".into(), script.display().to_string()],
    };
    let mut environment: hachi_desktop::gateway::Environment = std::env::vars().collect();
    environment.insert("FAKE_FOLDER".into(), folder.path().display().to_string());
    let supervisor = Supervisor::new(SupervisorOptions {
        port,
        record: ProcessRecord::new(folder.path().join("record")),
        output: folder.path().join("output"),
        working_directory: folder.path().to_owned(),
        find_command: Box::new(move || (Some(command.clone()), environment.clone())),
        on_lost: Box::new(|_error| {}),
    });

    let gateway = supervisor.start();
    let is_owned = folder.path().join("record").exists();
    supervisor.stop();

    assert!(gateway.unwrap().serves_web_ui);
    assert!(is_owned);
    assert_eq!(identify_occupant(port), Occupant::Nothing);
}
