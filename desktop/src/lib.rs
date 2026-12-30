//! Hachi's desktop app: a window around the web UI that the gateway serves.

mod app;
pub mod gateway;
mod webview;
mod window;

pub use app::run;
