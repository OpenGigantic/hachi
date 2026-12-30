//! The web UI's notifications, delivered by macOS.
//!
//! `src/scripts/notifications.js` calls these commands in place of WebKit's own API.
#![allow(unsafe_code)]

use std::ptr::NonNull;
use std::sync::mpsc;
use std::time::Duration;

use block2::{DynBlock, RcBlock};
use objc2::rc::Retained;
use objc2::runtime::{Bool, NSObject, NSObjectProtocol, ProtocolObject};
use objc2::{AnyThread, DefinedClass, define_class, msg_send};
use objc2_foundation::{NSBundle, NSError, NSString};
use objc2_user_notifications::{
    UNAuthorizationOptions, UNAuthorizationStatus, UNMutableNotificationContent, UNNotification,
    UNNotificationPresentationOptions, UNNotificationRequest, UNNotificationResponse,
    UNNotificationSettings, UNUserNotificationCenter, UNUserNotificationCenterDelegate,
};
use tauri::ipc::CapabilityBuilder;
use tauri::{AppHandle, Manager, Url};

use crate::window::{LABEL, MainWindow};

const SCRIPT: &str = include_str!("../scripts/notifications.js");
/// The window waits for this, so it is short. The page asks again when it gets the focus.
const ANSWER_TIMEOUT: Duration = Duration::from_millis(250);
const MAX_TITLE_CHARS: usize = 200;
const MAX_BODY_CHARS: usize = 1000;

/// Return the script that gives the web UI a working `Notification`.
pub fn script(gateway: &Url) -> String {
    let (sender, receiver) = mpsc::channel();
    read_permission(move |permission| {
        // The receiver is gone if macOS took too long.
        let _ = sender.send(permission);
    });
    let permission = receiver.recv_timeout(ANSWER_TIMEOUT).unwrap_or("default");
    SCRIPT
        .replace(
            "__ORIGIN__",
            &quote(&gateway.origin().ascii_serialization()),
        )
        .replace("__PERMISSION__", &quote(permission))
}

/// Let the gateway's pages in the main window call the commands, and nothing else.
pub fn allow_commands(app: &AppHandle, gateway: &Url) -> tauri::Result<()> {
    app.add_capability(
        CapabilityBuilder::new("web-ui-notifications")
            .local(false)
            .remote(gateway.origin().ascii_serialization())
            .window(LABEL)
            .permission("allow-notification-permission")
            .permission("allow-request-notifications")
            .permission("allow-show-notification"),
    )
}

/// Say whether Hachi may notify you: `granted`, `denied`, or `default` if it hasn't asked.
#[tauri::command]
pub async fn notification_permission() -> &'static str {
    let (sender, mut receiver) = tauri::async_runtime::channel(1);
    read_permission(move |permission| {
        let _ = sender.try_send(permission);
    });
    receiver.recv().await.unwrap_or("default")
}

/// Ask whether Hachi may notify you. macOS shows its question only once.
#[tauri::command]
pub async fn request_notifications() -> &'static str {
    let (sender, mut receiver) = tauri::async_runtime::channel(1);
    ask_for_permission(move || {
        let _ = sender.try_send(());
    });
    receiver.recv().await;
    notification_permission().await
}

/// Show a notification. One with the same `id` replaces the earlier one.
#[tauri::command]
pub async fn show_notification(id: String, title: String, body: String) -> Result<(), String> {
    let (sender, mut receiver) = tauri::async_runtime::channel(1);
    deliver(&id, &title, &body, move |result| {
        let _ = sender.try_send(result);
    });
    receiver
        .recv()
        .await
        .unwrap_or_else(|| Err("macOS gave no answer".into()))
}

/// macOS ends a program that asks for its notifications and isn't in an app bundle, such as
/// one started with `cargo run`.
fn notification_center() -> Option<Retained<UNUserNotificationCenter>> {
    NSBundle::mainBundle().bundleIdentifier()?;
    Some(UNUserNotificationCenter::currentNotificationCenter())
}

fn read_permission(answer: impl Fn(&'static str) + Send + 'static) {
    let Some(center) = notification_center() else {
        return answer("denied");
    };
    let read = RcBlock::new(move |settings: NonNull<UNNotificationSettings>| {
        // SAFETY: macOS passes settings that live for the length of the call.
        let status = unsafe { settings.as_ref() }.authorizationStatus();
        answer(match status {
            UNAuthorizationStatus::Authorized | UNAuthorizationStatus::Provisional => "granted",
            UNAuthorizationStatus::Denied => "denied",
            _ => "default",
        });
    });
    center.getNotificationSettingsWithCompletionHandler(&read);
}

fn ask_for_permission(done: impl Fn() + Send + 'static) {
    let Some(center) = notification_center() else {
        return done();
    };
    let answered = RcBlock::new(move |_granted: Bool, error: *mut NSError| {
        // SAFETY: macOS passes null or an error that lives for the length of the call.
        if let Some(error) = unsafe { error.as_ref() } {
            log::warn!(
                "macOS refused notifications: {}",
                error.localizedDescription()
            );
        }
        done();
    });
    let options = UNAuthorizationOptions::Alert | UNAuthorizationOptions::Sound;
    center.requestAuthorizationWithOptions_completionHandler(options, &answered);
}

fn deliver(id: &str, title: &str, body: &str, done: impl Fn(Result<(), String>) + Send + 'static) {
    let Some(center) = notification_center() else {
        return done(Err("Hachi doesn't run as an app".into()));
    };
    let shorten =
        |text: &str, length| NSString::from_str(&text.chars().take(length).collect::<String>());
    let content = UNMutableNotificationContent::new();
    content.setTitle(&shorten(title, MAX_TITLE_CHARS));
    content.setBody(&shorten(body, MAX_BODY_CHARS));
    let request = UNNotificationRequest::requestWithIdentifier_content_trigger(
        &shorten(id, MAX_TITLE_CHARS),
        &content,
        None,
    );
    let added = RcBlock::new(move |error: *mut NSError| {
        // SAFETY: macOS passes null or an error that lives for the length of the call.
        let error = unsafe { error.as_ref() };
        done(error.map_or(Ok(()), |error| {
            Err(error.localizedDescription().to_string())
        }));
    });
    center.addNotificationRequest_withCompletionHandler(&request, Some(&added));
}

fn quote(text: &str) -> String {
    serde_json::Value::from(text).to_string()
}

struct Clicks {
    app: AppHandle,
}

define_class!(
    // SAFETY: NSObject has no rules for its subclasses, and this one doesn't implement Drop.
    #[unsafe(super(NSObject))]
    #[ivars = Clicks]
    struct NotificationDelegate;

    // SAFETY: NSObjectProtocol has no rules to keep.
    unsafe impl NSObjectProtocol for NotificationDelegate {}

    // SAFETY: The signatures are the ones that macOS declares.
    unsafe impl UNUserNotificationCenterDelegate for NotificationDelegate {
        /// Show a notification while Hachi is in front too, such as with its window minimized.
        #[unsafe(method(userNotificationCenter:willPresentNotification:withCompletionHandler:))]
        fn will_present(
            &self,
            _center: &UNUserNotificationCenter,
            _notification: &UNNotification,
            present: &DynBlock<dyn Fn(UNNotificationPresentationOptions)>,
        ) {
            present.call((UNNotificationPresentationOptions::Banner
                | UNNotificationPresentationOptions::List
                | UNNotificationPresentationOptions::Sound,));
        }

        /// Open the window on a click, and tell the web UI which notification it was.
        #[unsafe(method(userNotificationCenter:didReceiveNotificationResponse:withCompletionHandler:))]
        fn did_receive(
            &self,
            _center: &UNUserNotificationCenter,
            response: &UNNotificationResponse,
            done: &DynBlock<dyn Fn()>,
        ) {
            let id = response.notification().request().identifier().to_string();
            if let Err(error) = open_for_click(&self.ivars().app, &id) {
                log::error!("Could not open the window for a notification: {error}");
            }
            done.call(());
        }
    }
);

fn open_for_click(app: &AppHandle, id: &str) -> tauri::Result<()> {
    app.state::<MainWindow>().show(app)?;
    let Some(window) = app.get_webview_window(LABEL) else {
        return Ok(());
    };
    let detail = quote(id);
    window.eval(format!(
        "dispatchEvent(new CustomEvent('hachi:notification-click', {{ detail: {detail} }}))"
    ))
}

/// Open the window when you click a notification. Call this before the app has finished
/// launching, or the click that started it is lost.
pub fn handle_clicks(app: &AppHandle) {
    let Some(center) = notification_center() else {
        return;
    };
    let delegate = NotificationDelegate::alloc().set_ivars(Clicks { app: app.clone() });
    // SAFETY: `init` of NSObject is the initializer to call, and the ivars are set.
    let delegate: Retained<NotificationDelegate> = unsafe { msg_send![super(delegate), init] };
    center.setDelegate(Some(ProtocolObject::from_ref(&*delegate)));
    // The notification center doesn't keep its delegate, which has to live as long as the app.
    std::mem::forget(delegate);
}
