//! Calls to WebKit that Tauri has no function for.
#![allow(unsafe_code)]

use objc2::runtime::AnyObject;
use objc2_foundation::{NSDictionary, NSNumber, NSString, NSUserDefaults, ns_string};
use objc2_web_kit::WKWebView;
use tauri::{AppHandle, Manager};

/// Check your spelling while you type, as Safari does, unless you turned that off.
///
/// A webview starts with it off.
pub fn enable_spell_check() {
    let key = ns_string!("WebContinuousSpellCheckingEnabled");
    let on: &AnyObject = &NSNumber::new_bool(true);
    let defaults = NSDictionary::from_slices(&[key], &[on]);
    // SAFETY: The dictionary has a string as its key and a number as its value, which are both
    // kinds that the user defaults can hold.
    unsafe { NSUserDefaults::standardUserDefaults().registerDefaults(&defaults) };
}

/// Replace what a window shows with `html`, although no page has loaded in it.
///
/// Tauri keeps scripts back until a page has loaded, and a refused address never does.
pub fn write_page(app: &AppHandle, label: &str, html: &str) {
    let Some(window) = app.get_webview_window(label) else {
        return;
    };
    let html = serde_json::Value::from(html);
    let script = format!("document.documentElement.innerHTML = {html}");
    let result = window.with_webview(move |webview| {
        // SAFETY: On macOS, `inner` is the window's live WKWebView, and Tauri runs this on the
        // main thread, where WebKit has to be called.
        unsafe {
            let webview = &*webview.inner().cast::<WKWebView>();
            webview.evaluateJavaScript_completionHandler(&NSString::from_str(&script), None);
        }
    });
    if let Err(error) = result {
        log::error!("Could not fill the window {label}: {error}");
    }
}
