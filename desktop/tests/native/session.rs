//! Staying signed in, and keeping what a page has saved.

use serde_json::json;

use crate::world::{TOKEN, World};

/// Take the token out of the address and save it, as the web UI does.
const SIGN_IN: &str = "
    const given = new URLSearchParams(location.hash.slice(1)).get('token');
    if (given) sessionStorage.setItem('token', given);
    history.replaceState(null, '', location.pathname);
    const token = sessionStorage.getItem('token');
    const isAccepted = await accepts(token);
";

fn page(script: &str) -> String {
    format!("{SIGN_IN}\n{script}")
}

#[test]
fn a_restart_keeps_what_the_page_saved_and_signs_in_again() {
    let script = "
        const before = localStorage.getItem('theme');
        localStorage.setItem('theme', 'dark');
        await report('loaded', { given, isAccepted, before });
    ";
    let mut world = World::new(&page(script));
    // The variable counts more than the file.
    world.write("home/.hachi/gateway-token", "an-old-token");
    world.set("HACHI_GATEWAY_API_TOKEN", TOKEN);
    let mut app = world.start();
    assert_eq!(
        app.report("loaded"),
        json!({ "given": TOKEN, "isAccepted": true, "before": null })
    );
    app.quit();

    let mut app = world.start();

    assert_eq!(
        app.nth_report("loaded", 2),
        json!({ "given": TOKEN, "isAccepted": true, "before": "dark" })
    );
    app.quit();
}

#[test]
fn a_reload_and_a_crash_of_the_page_keep_you_signed_in() {
    let script = "
        const type = performance.getEntriesByType('navigation')[0].type;
        await report('loaded', { isAccepted, type });
        if (type !== 'reload') {
            await until(() => isSet('may-reload'));
            location.reload();
        }
    ";
    let world = World::new(&page(script));
    // It gets the token from the file that the gateway wrote.
    let mut app = world.start_apart();
    assert_eq!(app.report("loaded")["isAccepted"], true);

    world.raise("may-reload");
    assert_eq!(
        app.nth_report("loaded", 2),
        json!({ "isAccepted": true, "type": "reload" })
    );
    app.crash_pages();

    assert_eq!(app.nth_report("loaded", 3)["isAccepted"], true);
    assert_eq!(world.starts().len(), 1);
    app.quit();
}

#[test]
fn a_token_that_only_the_login_shell_knows_is_used() {
    let mut world = World::new(&page("await report('loaded', { given, isAccepted });"));
    std::fs::remove_file(world.path("home/.hachi/gateway-token")).unwrap();
    world.write(
        "home/.zprofile",
        &format!("export HACHI_GATEWAY_API_TOKEN={TOKEN}\n"),
    );
    world.set("SHELL", "/bin/zsh");
    world.unset("TERM");

    let mut app = world.start();

    assert_eq!(
        app.report("loaded"),
        json!({ "given": TOKEN, "isAccepted": true })
    );
    app.quit();
}

#[test]
fn a_token_in_the_env_file_of_hachi_is_used() {
    let world = World::new(&page("await report('loaded', { given, isAccepted });"));
    std::fs::remove_file(world.path("home/.hachi/gateway-token")).unwrap();
    let settings = "home/Library/Application Support/hachi";
    std::fs::create_dir_all(world.path(settings)).unwrap();
    world.write(
        &format!("{settings}/.env"),
        &format!("# Keys\nOTHER=1\nHACHI_GATEWAY_API_TOKEN={TOKEN}\n"),
    );

    let mut app = world.start();

    assert_eq!(
        app.report("loaded"),
        json!({ "given": TOKEN, "isAccepted": true })
    );
    app.quit();
}

#[test]
fn a_rejected_token_never_reaches_the_page() {
    let mut world = World::new(&page("await report('loaded', { given, isAccepted });"));
    world.set("HACHI_GATEWAY_API_TOKEN", "a-wrong-token");

    let mut app = world.start();

    // The web UI then asks for the token.
    assert_eq!(
        app.report("loaded"),
        json!({ "given": "", "isAccepted": false })
    );
    app.quit();
}
