//! Putting the gateway, the window, and the menu together.

use std::collections::HashMap;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock};
use std::thread;

use tauri::{AppHandle, Manager, RunEvent, Url};
use tauri_plugin_window_state::StateFlags;

use crate::gateway::{
    Environment, ProcessRecord, StartError, Supervisor, SupervisorOptions, accepts_token,
    find_hachi, read_login_environment, read_token,
};
use crate::window::{MainWindow, menu};

const DEFAULT_PORT: u16 = 8787;
/// Lets the tests run beside a Hachi that you use.
const PORT_VARIABLE: &str = "HACHI_DESKTOP_PORT";
const FIND_SCRIPT: &str = include_str!("scripts/find.js");
const MAX_LOG_BYTES: u128 = 1_000_000;

/// The environment of the app itself.
static OWN_ENVIRONMENT: LazyLock<Environment> = LazyLock::new(|| {
    let is_text = |(name, value): (std::ffi::OsString, std::ffi::OsString)| {
        Some((name.into_string().ok()?, value.into_string().ok()?))
    };
    env::vars_os()
        .filter_map(is_text)
        .collect::<HashMap<_, _>>()
});

/// Return whether a second start has to show the window of the first one.
///
/// A copy on a port of its own runs beside the app that you use. The tests of the window and the
/// benchmark run one at a time, and need a second start to work as it does for you.
fn is_only_copy() -> bool {
    cfg!(feature = "window-tests") || !OWN_ENVIRONMENT.contains_key(PORT_VARIABLE)
}

/// Run the app until you quit it.
pub fn run() -> tauri::Result<()> {
    let mut builder = tauri::Builder::default();
    if is_only_copy() {
        // This has to be the first plugin, so that a second start does nothing else.
        builder = builder.plugin(tauri_plugin_single_instance::init(
            |app, _arguments, _folder| {
                show_window(app);
            },
        ));
    }
    let builder = builder
        .plugin(
            tauri_plugin_log::Builder::new()
                .level(log::LevelFilter::Info)
                .max_file_size(MAX_LOG_BYTES)
                .build(),
        )
        // Its script for links would swallow the click and then have no permission to open them.
        .plugin(
            tauri_plugin_opener::Builder::new()
                .open_js_links_on_click(false)
                .build(),
        )
        .plugin(
            tauri_plugin_window_state::Builder::new()
                .with_state_flags(StateFlags::SIZE | StateFlags::POSITION | StateFlags::MAXIMIZED)
                .with_filter(|label| label == crate::window::LABEL)
                .build(),
        )
        .manage(menu::Zoom::default())
        .menu(menu::build)
        .on_menu_event(|app, event| menu::handle(app, event.id().as_ref()))
        .setup(|app| set_up(app.handle()));
    #[cfg(target_os = "macos")]
    let builder = {
        use crate::webview::notifications;
        builder
            // macOS ends a page's process when memory is short, which leaves the window blank.
            .on_web_content_process_terminate(|webview| {
                if let Err(error) = webview.reload() {
                    log::error!("Could not load the page again: {error}");
                }
            })
            .invoke_handler(tauri::generate_handler![
                notifications::notification_permission,
                notifications::request_notifications,
                notifications::show_notification
            ])
    };
    builder
        .build(tauri::generate_context!())?
        .run(|app, event| handle_event(app, &event));
    Ok(())
}

fn set_up(app: &AppHandle) -> Result<(), Box<dyn std::error::Error>> {
    let port = match OWN_ENVIRONMENT.get(PORT_VARIABLE) {
        Some(port) => port.parse()?,
        None => DEFAULT_PORT,
    };
    let gateway = Url::parse(&format!("http://127.0.0.1:{port}"))?;
    app.manage(create_supervisor(app, port)?);
    app.manage(MainWindow::new(
        gateway.clone(),
        page_scripts(&gateway),
        start_gateway,
    ));
    #[cfg(target_os = "macos")]
    {
        use crate::webview::{enable_spell_check, notifications};
        enable_spell_check();
        notifications::allow_commands(app, &gateway)?;
        notifications::handle_clicks(app);
    }
    app.state::<MainWindow>().show(app)?;
    Ok(())
}

fn page_scripts(gateway: &Url) -> String {
    #[cfg(target_os = "macos")]
    let notifications = crate::webview::notifications::script(gateway);
    #[cfg(not(target_os = "macos"))]
    let (notifications, _) = (String::new(), gateway);
    format!("{FIND_SCRIPT}\n{notifications}")
}

fn create_supervisor(app: &AppHandle, port: u16) -> Result<Arc<Supervisor>, tauri::Error> {
    let paths = app.path();
    let (data, logs) = (paths.app_local_data_dir()?, paths.app_log_dir()?);
    fs::create_dir_all(&data)?;
    fs::create_dir_all(&logs)?;
    let resources = paths.resource_dir()?;
    let handle = app.clone();
    Ok(Supervisor::new(SupervisorOptions {
        port,
        record: ProcessRecord::new(data.join("gateway.pid")),
        output: logs.join("gateway-output.log"),
        working_directory: paths.home_dir()?,
        find_command: Box::new(move || {
            // Read it each time: you may have installed something, or set a key, since then.
            let environment = read_login_environment(OWN_ENVIRONMENT.clone());
            (
                find_hachi(&resources, checkout().as_deref(), &environment),
                environment,
            )
        }),
        on_lost: Box::new(move |error| show_problem(&handle, &error)),
    }))
}

/// Return the checkout that a development build comes from.
fn checkout() -> Option<PathBuf> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent()?;
    cfg!(debug_assertions).then(|| root.to_owned())
}

/// Start the gateway without blocking the window, and show the web UI once it answers.
fn start_gateway(app: &AppHandle) {
    let app = app.clone();
    thread::spawn(move || match app.state::<Arc<Supervisor>>().start() {
        Ok(gateway) if gateway.serves_web_ui => show_web_ui(&app),
        Ok(_) => show_problem(&app, &StartError::NoWebUi),
        Err(error) => show_problem(&app, &error),
    });
}

fn show_web_ui(app: &AppHandle) {
    let token = find_token(app);
    if let Err(error) = app.state::<MainWindow>().show_web_ui(app, token) {
        log::error!("Could not show the web UI: {error}");
    }
}

/// Return the token that the gateway accepts, or an empty one, with which the web UI asks you.
fn find_token(app: &AppHandle) -> String {
    let port = app.state::<Arc<Supervisor>>().port();
    let paths = app.path();
    // On Windows, Hachi keeps its settings in the folder that stays on this computer.
    let settings = if cfg!(windows) {
        paths.local_data_dir()
    } else {
        paths.config_dir()
    };
    let (Ok(home), Ok(settings)) = (paths.home_dir(), settings) else {
        return String::new();
    };
    let find = |environment: &Environment| {
        let token = read_token(environment, &home, &settings.join("hachi")).ok()?;
        accepts_token(port, &token).then_some(token)
    };
    // The login shell is slow to ask, so it only is if the token isn't found without it.
    find(&OWN_ENVIRONMENT)
        .or_else(|| find(&read_login_environment(OWN_ENVIRONMENT.clone())))
        .unwrap_or_else(|| {
            log::warn!("The gateway accepts none of the tokens on this computer");
            String::new()
        })
}

fn show_problem(app: &AppHandle, error: &StartError) {
    log::error!("The gateway isn't available: {error}");
    let output = match error {
        StartError::Ended(_) | StartError::TooSlow | StartError::KeepsStopping => {
            app.state::<Arc<Supervisor>>().last_output()
        }
        _ => String::new(),
    };
    let window = app.state::<MainWindow>();
    if let Err(error) = window.show_problem(app, &error.to_string(), &output) {
        log::error!("Could not show the problem page: {error}");
    }
}

fn show_window(app: &AppHandle) {
    if let Err(error) = app.state::<MainWindow>().show(app) {
        log::error!("Could not show the window: {error}");
    }
}

fn handle_event(app: &AppHandle, event: &RunEvent) {
    match event {
        // On macOS, an app goes on without a window, and so do your routines.
        #[cfg(target_os = "macos")]
        RunEvent::ExitRequested {
            api, code: None, ..
        } => api.prevent_exit(),
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { .. } => show_window(app),
        RunEvent::Exit => app.state::<Arc<Supervisor>>().stop(),
        _ => {}
    }
}
