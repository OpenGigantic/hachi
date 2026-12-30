//! Generates what Tauri needs, and names the only commands that a page may call.

fn main() {
    let commands = &[
        "notification_permission",
        "request_notifications",
        "show_notification",
    ];
    let manifest = tauri_build::AppManifest::new().commands(commands);
    if let Err(error) =
        tauri_build::try_build(tauri_build::Attributes::new().app_manifest(manifest))
    {
        println!("cargo:error={error:#}");
    }
}
