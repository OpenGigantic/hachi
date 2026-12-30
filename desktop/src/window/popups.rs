//! What `window.open` and links with `target="_blank"` do.

use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Arc, Mutex, PoisonError};

use tauri::webview::{NewWindowFeatures, NewWindowResponse};
use tauri::{AppHandle, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder, Wry};

use super::destination::{Destination, choose_destination};
use super::main_window::{open_in_system, save_and_reveal};
use super::sign_in::close_when_connected;

const SIGNING_IN: &str = include_str!("../../pages/signing-in.html");
const SIGN_IN_SIZE: (f64, f64) = (420.0, 200.0);
const PREVIEW_SIZE: (f64, f64) = (900.0, 700.0);

/// Opens the windows that the web UI asks for.
#[derive(Clone)]
pub(super) struct Popups {
    gateway: Url,
    token: Arc<Mutex<String>>,
}

impl Popups {
    pub(super) fn new(gateway: Url) -> Self {
        Self {
            gateway,
            token: Arc::default(),
        }
    }

    /// Use `token` to ask the gateway whether a sign-in has finished.
    pub(super) fn sign_in_with(&self, token: String) {
        *self.token.lock().unwrap_or_else(PoisonError::into_inner) = token;
    }

    /// Answer a request for a new window.
    pub(super) fn open(
        &self,
        app: &AppHandle,
        url: Url,
        features: NewWindowFeatures,
    ) -> NewWindowResponse<Wry> {
        // The web UI gives a size only to the popups in which you sign in to an account.
        let is_sign_in = features.size().is_some();
        let window = match choose_destination(&url, &self.gateway) {
            Destination::Preview => open_preview(app, url, features),
            Destination::System if is_sign_in => self.open_sign_in(app, &url, features),
            Destination::System | Destination::App => {
                open_in_system(app, &url);
                return NewWindowResponse::Deny;
            }
            Destination::Refused => return NewWindowResponse::Deny,
        };
        match window {
            Ok(window) => NewWindowResponse::Create { window },
            Err(error) => {
                log::error!("Could not open a window: {error}");
                NewWindowResponse::Deny
            }
        }
    }

    /// Sign in to an account in the browser, while a small window waits.
    ///
    /// Google refuses to sign you in inside an app's window. The web UI goes on when its popup
    /// closes, so it gets one that closes when the gateway has the account.
    fn open_sign_in(
        &self,
        app: &AppHandle,
        url: &Url,
        features: NewWindowFeatures,
    ) -> tauri::Result<WebviewWindow> {
        let label = next_label("sign-in");
        let (handler, waiting) = (app.clone(), label.clone());
        // The popup stays on about:blank. A page of the app would cut its link to the web UI,
        // which would then take the window for closed.
        let window = WebviewWindowBuilder::new(app, &label, blank()?)
            .window_features(features)
            .inner_size(SIGN_IN_SIZE.0, SIGN_IN_SIZE.1)
            .title("Sign in")
            .resizable(false)
            .on_navigation(move |url| {
                let is_blank = url.as_str() == "about:blank";
                if !is_blank {
                    crate::webview::write_page(&handler, &waiting, SIGNING_IN);
                }
                is_blank
            })
            .build()?;
        open_in_system(app, url);
        let token = self
            .token
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone();
        close_when_connected(app.clone(), label, self.gateway.clone(), token);
        Ok(window)
    }
}

/// Show a file from a conversation, such as a picture or a PDF, in a window of its own.
///
/// Scripts stay off in it. An HTML file would otherwise run as a page of the gateway, and could
/// use what the main window may use, such as notifications and the microphone.
fn open_preview(
    app: &AppHandle,
    file: Url,
    features: NewWindowFeatures,
) -> tauri::Result<WebviewWindow> {
    WebviewWindowBuilder::new(app, next_label("preview"), blank()?)
        .window_features(features)
        .inner_size(PREVIEW_SIZE.0, PREVIEW_SIZE.1)
        .title("Preview")
        .disable_javascript()
        .on_download(save_and_reveal())
        .on_navigation(move |url| *url == file || url.scheme() == "about")
        .build()
}

fn next_label(kind: &str) -> String {
    static NEXT: AtomicU32 = AtomicU32::new(0);
    format!("{kind}-{}", NEXT.fetch_add(1, Ordering::Relaxed))
}

fn blank() -> tauri::Result<WebviewUrl> {
    Ok(WebviewUrl::External(
        Url::parse("about:blank").map_err(tauri::Error::InvalidUrl)?,
    ))
}
