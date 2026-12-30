//! The app itself, tested by the pages in its window.
//!
//! Nothing inside the app helps the tests. A stand-in for the gateway serves a page that tries
//! things out and sends back what it finds.
//!
//! Windows open and close on your screen while this runs, and what you type goes to them. So
//! `cargo test` leaves these tests out, and you start them when you don't need the computer:
//! `cargo test --features window-tests --test native`. Add `-- --include-ignored` for the ones in
//! `hands`, which press things from outside. Your terminal needs the Accessibility permission for
//! those.
#![cfg(target_os = "macos")]
#![allow(clippy::unwrap_used)]

mod commands;
mod gateway;
mod hands;
mod navigation;
mod popups;
mod session;
mod world;
