//! Noticing that a sign-in in the browser has finished.

use std::collections::BTreeSet;
use std::thread;
use std::time::Duration;

use serde::Deserialize;
use tauri::{AppHandle, Manager, Url};

const POLL: Duration = Duration::from_millis(1500);
const TIMEOUT: Duration = Duration::from_secs(5);

#[derive(Deserialize)]
struct Connector {
    id: String,
    #[serde(default)]
    connected: bool,
}

/// Close the window `label` once an account is connected that wasn't before.
///
/// If you sign in again to an account that is already connected, nothing tells the two apart,
/// so you close the window yourself.
pub(super) fn close_when_connected(app: AppHandle, label: String, gateway: Url, token: String) {
    thread::spawn(move || {
        let mut before = None;
        while app.get_webview_window(&label).is_some() {
            if let Some(now) = read_connected(&gateway, &token) {
                let before = before.get_or_insert_with(|| now.clone());
                if now.difference(before).next().is_some() {
                    break;
                }
            }
            thread::sleep(POLL);
        }
        if let Some(window) = app.get_webview_window(&label)
            && let Err(error) = window.destroy()
        {
            log::error!("Could not close the sign-in window: {error}");
        }
    });
}

fn read_connected(gateway: &Url, token: &str) -> Option<BTreeSet<String>> {
    let connectors: Vec<Connector> = ureq::get(gateway.join("integrations").ok()?.as_str())
        .config()
        .timeout_global(Some(TIMEOUT))
        // A proxy from the environment must not see the token.
        .proxy(None)
        .build()
        .header("Authorization", format!("Bearer {token}"))
        .call()
        .and_then(|mut response| response.body_mut().read_json())
        .inspect_err(|error| log::warn!("Could not check the sign-in: {error}"))
        .ok()?;
    Some(
        connectors
            .into_iter()
            .filter(|item| item.connected)
            .map(|item| item.id)
            .collect(),
    )
}
