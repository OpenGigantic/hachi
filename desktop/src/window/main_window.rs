//! The one main window: first the app's own pages, then the web UI.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, PoisonError};
use std::thread;

use tauri::utils::config::BackgroundThrottlingPolicy;
use tauri::webview::DownloadEvent;
use tauri::window::Color;
use tauri::{AppHandle, Manager, Theme, Url, Webview, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_opener::OpenerExt;

use super::destination::{Destination, choose_destination};
use super::menu::Zoom;
use super::popups::Popups;

/// The label of the main window. The permissions of the web UI name it.
pub const LABEL: &str = "main";

const SIZE: (f64, f64) = (1280.0, 820.0);
const MIN_SIZE: (f64, f64) = (480.0, 560.0);
/// The canvas color of each theme, so the window doesn't flash before its page is drawn.
const CANVAS_LIGHT: Color = Color(0xfb, 0xf7, 0xef, 0xff);
const CANVAS_DARK: Color = Color(0x16, 0x15, 0x1a, 0xff);
/// Names a file that gets the addresses instead of your browser, so that tests can check them.
#[cfg(debug_assertions)]
const OPENED_VARIABLE: &str = "HACHI_DESKTOP_OPENED";
/// The scheme of the "Try again" link on the problem page.
const OWN_SCHEME: &str = "hachi-desktop";
/// The address of the app's own pages, which differs between systems.
const OWN_ADDRESS: &str = if cfg!(windows) {
    "http://tauri.localhost/"
} else {
    "tauri://localhost/"
};
const STARTING_PAGE: &str = include_str!("../../pages/starting.html");
const STYLE: &str = include_str!("../../pages/style.css");
const MARK: &str = include_str!("../../pages/mark.svg");
/// Where the start page is written. The web UI then loads in the process that WebKit started for
/// it, while a page with an address of its own would keep that process and need a second one.
const BLANK: &str = "about:blank";
const HOME_PAGE: &str = "/";

/// Opens the main window and chooses what it shows.
pub struct MainWindow {
    gateway: Url,
    popups: Popups,
    scripts: String,
    start: Box<dyn Fn(&AppHandle) + Send + Sync>,
    /// The page of the web UI to open once it can be shown.
    next_page: Mutex<String>,
    /// Whether the window shows the problem page, the only one that may ask for another try.
    offers_retry: AtomicBool,
}

impl MainWindow {
    /// Create the window's state, without opening it yet.
    ///
    /// `gateway` is the address whose pages may load, and `scripts` runs before each of them.
    /// `start` is called whenever the window needs a gateway: when it opens, and when you ask
    /// for another try. It answers with [`Self::show_web_ui`] or [`Self::show_problem`].
    pub fn new(
        gateway: Url,
        scripts: String,
        start: impl Fn(&AppHandle) + Send + Sync + 'static,
    ) -> Self {
        Self {
            popups: Popups::new(gateway.clone()),
            gateway,
            scripts,
            start: Box::new(start),
            next_page: Mutex::new(HOME_PAGE.to_owned()),
            offers_retry: AtomicBool::new(false),
        }
    }

    /// Bring the window to the front, and open it again if it was closed.
    pub fn show(&self, app: &AppHandle) -> tauri::Result<()> {
        let Some(window) = app.get_webview_window(LABEL) else {
            self.open(app)?;
            // The gateway can have ended while the window was closed.
            (self.start)(app);
            return Ok(());
        };
        window.unminimize()?;
        window.show()?;
        window.set_focus()
    }

    /// Say why Hachi can't start.
    pub fn show_problem(&self, app: &AppHandle, reason: &str, output: &str) -> tauri::Result<()> {
        self.offers_retry.store(true, Ordering::Relaxed);
        let mut page = own_page("problem.html")?;
        page.set_fragment(Some(&encode(&[("reason", reason), ("output", output)])?));
        navigate(app, page)
    }

    /// Load the web UI, signed in with `token`.
    pub fn show_web_ui(&self, app: &AppHandle, token: String) -> tauri::Result<()> {
        self.offers_retry.store(false, Ordering::Relaxed);
        let mut address = self.gateway.clone();
        address.set_path(&self.replace_next_page(HOME_PAGE));
        // The page takes the token out of its address right away.
        address.set_fragment(Some(&encode(&[("token", &token)])?));
        self.popups.sign_in_with(token);
        match app.get_webview_window(LABEL) {
            // Going back must not lead to the start page, which nothing would end then.
            Some(window) if window.url()?.as_str() == BLANK => {
                let address = serde_json::Value::from(address.as_str());
                window.eval(format!("location.replace({address})"))
            }
            _ => navigate(app, address),
        }
    }

    /// Go to a page of the web UI without loading it again, so that a draft survives.
    pub fn open_page(&self, app: &AppHandle, path: &str) -> tauri::Result<()> {
        if let Some(window) = app.get_webview_window(LABEL)
            && window.url()?.origin() == self.gateway.origin()
        {
            self.show(app)?;
            let path = serde_json::Value::from(path);
            return window.eval(format!("history.pushState({{}}, '', {path})"));
        }
        self.replace_next_page(path);
        self.show(app)
    }

    fn replace_next_page(&self, path: &str) -> String {
        let mut next = self
            .next_page
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        std::mem::replace(&mut next, path.to_owned())
    }

    fn open(&self, app: &AppHandle) -> tauri::Result<()> {
        let popups = self.popups.clone();
        let (opener, navigator) = (app.clone(), app.clone());
        let window = WebviewWindowBuilder::new(app, LABEL, WebviewUrl::External(blank_page()?))
            .title("Hachi")
            .inner_size(SIZE.0, SIZE.1)
            .min_inner_size(MIN_SIZE.0, MIN_SIZE.1)
            .initialization_script(starting_script())
            .initialization_script(&self.scripts)
            // The page takes dropped files itself, as in a browser.
            .disable_drag_drop_handler()
            // Hachi asks for approvals from the page, also while its window is minimized.
            .background_throttling(BackgroundThrottlingPolicy::Disabled)
            .on_download(save_and_reveal())
            .on_new_window(move |url, features| popups.open(&opener, url, features))
            .on_navigation(move |url| navigator.state::<Self>().may_load(&navigator, url))
            .build()?;
        let is_dark = window.theme()? == Theme::Dark;
        window.set_background_color(Some(if is_dark { CANVAS_DARK } else { CANVAS_LIGHT }))?;
        // Tauri doesn't load this address when it creates a window, so no script would run.
        window.navigate(blank_page()?)?;
        window.set_zoom(app.state::<Zoom>().get())
    }

    /// Return whether an address may load in the window, and open it elsewhere if not.
    fn may_load(&self, app: &AppHandle, url: &Url) -> bool {
        if url.scheme() == OWN_SCHEME {
            if self.offers_retry.swap(false, Ordering::Relaxed) {
                let app = app.clone();
                // The window can't load another page while it still decides about this one.
                thread::spawn(move || app.state::<Self>().try_again(&app));
            }
            return false;
        }
        if url.as_str().starts_with(OWN_ADDRESS) || url.as_str() == BLANK {
            return true;
        }
        match choose_destination(url, &self.gateway) {
            Destination::App | Destination::Preview => true,
            Destination::System => {
                open_in_system(app, url);
                false
            }
            Destination::Refused => false,
        }
    }

    fn try_again(&self, app: &AppHandle) {
        if let Err(error) = blank_page().and_then(|page| navigate(app, page)) {
            log::error!("Could not show the start page: {error}");
        }
        (self.start)(app);
    }
}

fn navigate(app: &AppHandle, address: Url) -> tauri::Result<()> {
    // Without a window there is nothing to show: opening it asks for a gateway again.
    app.get_webview_window(LABEL)
        .map_or(Ok(()), |window| window.navigate(address))
}

fn blank_page() -> tauri::Result<Url> {
    Url::parse(BLANK).map_err(tauri::Error::InvalidUrl)
}

/// Return the script that fills the blank page while Hachi starts.
fn starting_script() -> String {
    let page = STARTING_PAGE.replace("<!-- mark.svg -->", MARK);
    let page = serde_json::Value::from(format!("<title>Hachi</title><style>{STYLE}</style>{page}"));
    format!(
        "if (location.href === '{BLANK}') addEventListener('DOMContentLoaded', () => {{ \
         document.documentElement.lang = 'en'; \
         document.documentElement.innerHTML = {page}; }});"
    )
}

fn own_page(name: &str) -> tauri::Result<Url> {
    Url::parse(OWN_ADDRESS)
        .and_then(|address| address.join(name))
        .map_err(tauri::Error::InvalidUrl)
}

/// Save what the webview can't show in the downloads folder, and show it there.
pub(super) fn save_and_reveal()
-> impl Fn(Webview, DownloadEvent<'_>) -> bool + Send + Sync + 'static {
    let saved = Mutex::new(None);
    move |webview, event| {
        let mut saved = saved.lock().unwrap_or_else(PoisonError::into_inner);
        match event {
            DownloadEvent::Requested { destination, .. } => *saved = Some(destination.clone()),
            DownloadEvent::Finished { success, .. } => {
                if let Some(file) = saved.take().filter(|_| success)
                    && let Err(error) = webview.opener().reveal_item_in_dir(file)
                {
                    log::error!("Could not show a saved file: {error}");
                }
                // A preview of such a file has nothing in it.
                if webview.label() != LABEL
                    && let Err(error) = webview.window().close()
                {
                    log::error!("Could not close an empty preview: {error}");
                }
            }
            _ => {}
        }
        true
    }
}

/// Encode names and values as `URLSearchParams` reads them.
fn encode(fields: &[(&str, &str)]) -> tauri::Result<String> {
    let url = Url::parse_with_params("x:/", fields).map_err(tauri::Error::InvalidUrl)?;
    Ok(url.query().unwrap_or_default().to_owned())
}

/// Open an address in the browser, or in the program for email or calls.
pub(super) fn open_in_system(app: &AppHandle, url: &Url) {
    #[cfg(debug_assertions)]
    if let Some(file) = std::env::var_os(OPENED_VARIABLE) {
        if let Err(error) = note_address(file.as_ref(), url) {
            log::error!("Could not note an address: {error}");
        }
        return;
    }
    if let Err(error) = app.opener().open_url(url.as_str(), None::<&str>) {
        log::error!("Could not open an address outside the app: {error}");
    }
}

#[cfg(debug_assertions)]
fn note_address(file: &std::path::Path, url: &Url) -> std::io::Result<()> {
    use std::io::Write;

    let mut file = std::fs::File::options()
        .create(true)
        .append(true)
        .open(file)?;
    writeln!(file, "{url}")
}
