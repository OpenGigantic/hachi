//! What the webview of an operating system needs so that the web UI works as in a browser.

#[cfg(target_os = "macos")]
mod macos;
#[cfg(target_os = "macos")]
pub mod notifications;

#[cfg(target_os = "macos")]
pub use macos::{enable_spell_check, write_page};

/// Replace what a window shows with `html`, although no page has loaded in it.
#[cfg(not(target_os = "macos"))]
pub fn write_page(app: &tauri::AppHandle, label: &str, html: &str) {
    use tauri::Manager;

    let html = serde_json::Value::from(html);
    let Some(window) = app.get_webview_window(label) else {
        return;
    };
    if let Err(error) = window.eval(format!("document.documentElement.innerHTML = {html}")) {
        log::error!("Could not fill the window {label}: {error}");
    }
}
