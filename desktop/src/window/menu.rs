//! The menu bar, with what a browser offers around a page: zoom, history, find, and print.

use std::sync::{Mutex, PoisonError};

use tauri::menu::{Menu, MenuBuilder, MenuItem, MenuItemBuilder, SubmenuBuilder};
use tauri::{AppHandle, Manager, Url, WebviewWindow, Wry};

use super::main_window::{LABEL, MainWindow, open_in_system};

const HELP: &str = "https://github.com/OpenGigantic/hachi#readme";
const ZOOM_STEP: f64 = 0.1;
const ZOOM_RANGE: (f64, f64) = (0.5, 3.0);
/// Marks the items that open a page of the web UI. The rest of the id is its path.
const PAGE_PREFIX: &str = "page:";

/// The pages in the web UI's sidebar, in its order.
const PAGES: [(&str, &str); 9] = [
    ("Home", "/"),
    ("Work", "/work"),
    ("The leash", "/approvals"),
    ("Memory", "/memory"),
    ("The library", "/skills"),
    ("OG explorer", "/og"),
    ("Authoring", "/authoring"),
    ("Integrations", "/integrations"),
    ("Review", "/review"),
];

/// How much larger than usual the web UI is drawn.
pub struct Zoom(Mutex<f64>);

impl Default for Zoom {
    fn default() -> Self {
        Self(Mutex::new(1.0))
    }
}

impl Zoom {
    /// Return the factor to draw the web UI with.
    pub fn get(&self) -> f64 {
        *self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn change(&self, change: impl Fn(f64) -> f64) -> f64 {
        let mut zoom = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        *zoom = change(*zoom).clamp(ZOOM_RANGE.0, ZOOM_RANGE.1);
        *zoom
    }
}

/// Build the menu bar.
///
/// Command+K stays free, because the web UI opens its command palette with it.
pub fn build(app: &AppHandle) -> tauri::Result<Menu<Wry>> {
    let item = |id: &str, label: &str, keys: &str| -> tauri::Result<MenuItem<Wry>> {
        MenuItemBuilder::with_id(id, label)
            .accelerator(keys)
            .build(app)
    };
    let settings = item("page:/settings", "Settings…", "CmdOrCtrl+,")?;
    let hachi = SubmenuBuilder::new(app, "Hachi")
        .about(None)
        .separator()
        .item(&settings)
        .separator()
        .services()
        .separator()
        .hide()
        .hide_others()
        .show_all()
        .separator()
        .quit()
        .build()?;
    let file = SubmenuBuilder::new(app, "File")
        .item(&item("print", "Print…", "CmdOrCtrl+P")?)
        .separator()
        .close_window()
        .build()?;
    let edit = SubmenuBuilder::new(app, "Edit")
        .undo()
        .redo()
        .separator()
        .cut()
        .copy()
        .paste()
        .select_all()
        .separator()
        .item(&item("find", "Find…", "CmdOrCtrl+F")?)
        .item(&item("find-next", "Find next", "CmdOrCtrl+G")?)
        .item(&item(
            "find-previous",
            "Find previous",
            "CmdOrCtrl+Shift+G",
        )?)
        .build()?;
    let view = SubmenuBuilder::new(app, "View")
        .item(&item("reload", "Reload", "CmdOrCtrl+R")?)
        .separator()
        .item(&item("zoom-reset", "Actual size", "CmdOrCtrl+0")?)
        .item(&item("zoom-in", "Zoom in", "CmdOrCtrl+=")?)
        .item(&item("zoom-out", "Zoom out", "CmdOrCtrl+-")?)
        .separator()
        .fullscreen()
        .build()?;
    let mut go = SubmenuBuilder::new(app, "Go")
        .item(&item("back", "Back", "CmdOrCtrl+[")?)
        .item(&item("forward", "Forward", "CmdOrCtrl+]")?)
        .separator();
    for (position, (label, path)) in (1..).zip(PAGES) {
        let keys = format!("CmdOrCtrl+{position}");
        go = go.item(&item(&format!("{PAGE_PREFIX}{path}"), label, &keys)?);
    }
    let window = SubmenuBuilder::new(app, "Window")
        .minimize()
        .maximize()
        .build()?;
    let help = SubmenuBuilder::new(app, "Help")
        .text("help", "Hachi help")
        .build()?;
    MenuBuilder::new(app)
        .items(&[&hachi, &file, &edit, &view, &go.build()?, &window, &help])
        .build()
}

/// Do what a menu item says.
pub fn handle(app: &AppHandle, id: &str) {
    if let Err(error) = run(app, id) {
        log::error!("The menu item {id} failed: {error}");
    }
}

fn run(app: &AppHandle, id: &str) -> tauri::Result<()> {
    if let Some(path) = id.strip_prefix(PAGE_PREFIX) {
        return app.state::<MainWindow>().open_page(app, path);
    }
    if id == "help" {
        open_in_system(app, &Url::parse(HELP).map_err(tauri::Error::InvalidUrl)?);
        return Ok(());
    }
    if id == "print" {
        // A preview can be in front.
        let windows = app.webview_windows();
        let window = windows
            .values()
            .find(|window| window.is_focused().unwrap_or(false));
        return window.map_or(Ok(()), WebviewWindow::print);
    }
    let Some(window) = app.get_webview_window(LABEL) else {
        return Ok(());
    };
    let zoom = app.state::<Zoom>();
    match id {
        "find" => window.eval("hachiFind.open()"),
        "find-next" => window.eval("hachiFind.next()"),
        "find-previous" => window.eval("hachiFind.previous()"),
        "reload" => window.reload(),
        "back" => window.eval("history.back()"),
        "forward" => window.eval("history.forward()"),
        "zoom-reset" => window.set_zoom(zoom.change(|_| 1.0)),
        "zoom-in" => window.set_zoom(zoom.change(|zoom| zoom + ZOOM_STEP)),
        "zoom-out" => window.set_zoom(zoom.change(|zoom| zoom - ZOOM_STEP)),
        _ => Ok(()),
    }
}
