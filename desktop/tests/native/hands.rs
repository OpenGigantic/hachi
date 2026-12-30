//! What a person does outside of the page: pressing links of the app's own pages, choosing from
//! the menu, and closing the window.

use std::time::{Duration, Instant};

use serde_json::json;

use crate::world::{World, kill, wait_until};

const LOADED: &str = "await report('loaded');";

#[test]
#[ignore = "needs the Accessibility permission"]
fn the_window_says_that_hachi_starts() {
    let world = World::new(LOADED);
    world.raise("hold");
    let mut app = world.start();
    app.check_permission();
    app.wait_for_text("Hachi is waking up");

    std::fs::remove_file(world.path("gateway/hold")).unwrap();
    app.report("loaded");
    app.quit();
}

#[test]
#[ignore = "needs the Accessibility permission"]
fn a_failed_start_is_explained_and_can_be_tried_again() {
    let world = World::new(LOADED);
    world.write("gateway/failure", "3");
    let mut app = world.start();
    app.check_permission();
    app.wait_for_text("Hachi stopped while it was starting (exit status: 3).");

    // The reason has to be the one of the last try.
    world.write("gateway/failure", "4");
    app.press("Try again");
    app.wait_until("it tries again", |world| world.starts().len() == 2);
    app.wait_for_text("Hachi stopped while it was starting (exit status: 4).");

    std::fs::remove_file(world.path("gateway/failure")).unwrap();
    app.press("Try again");
    app.report("loaded");
    app.quit();
}

#[test]
#[ignore = "needs the Accessibility permission"]
fn the_menu_moves_around_without_loading_the_page_again() {
    let script = "
        await report('loaded', location.pathname);
        const width = innerWidth;
        // The router of the web UI hears of a new page in the same two ways.
        const push = history.pushState.bind(history);
        history.pushState = (...entry) => {
            push(...entry);
            report('moved', location.pathname);
        };
        addEventListener('popstate', () => report('moved', location.pathname));
        await until(() => innerWidth < width);
        await report('larger');
        await until(() => innerWidth === width);
        await report('usual');
    ";
    let world = World::new(script);
    let mut app = world.start();
    app.check_permission();
    app.report("loaded");

    let pages = [
        ("Work", "/work"),
        ("The leash", "/approvals"),
        ("Memory", "/memory"),
        ("The library", "/skills"),
        ("OG explorer", "/og"),
        ("Authoring", "/authoring"),
        ("Integrations", "/integrations"),
        ("Review", "/review"),
        ("Settings…", "/settings"),
        ("Back", "/review"),
        ("Forward", "/settings"),
    ];
    for (count, (item, path)) in (1..).zip(pages) {
        app.choose_from_menu(item);
        assert_eq!(app.nth_report("moved", count), path, "{item}");
    }
    app.choose_from_menu("Zoom in");
    app.report("larger");
    app.choose_from_menu("Actual size");
    app.report("usual");
    assert_eq!(world.page_loads(), 1);

    app.choose_from_menu("Reload");
    assert_eq!(app.nth_report("loaded", 2), "/settings");
    app.quit();
}

#[test]
#[ignore = "needs the Accessibility permission"]
fn a_window_that_is_opened_again_while_the_gateway_restarts_gets_the_page() {
    let world = World::new(LOADED);
    let mut app = world.start();
    app.check_permission();
    app.report("loaded");
    app.close_window();
    world.raise("hold");
    kill(&world.starts()[0]);
    app.wait_until("the gateway restarts", |world| world.starts().len() == 2);

    assert!(world.start().wait().success());
    // Either it says that Hachi starts, or it has asked for the page in vain.
    wait_until("the window shows something", || {
        let has_asked = world.path("gateway/asked-too-early").exists();
        has_asked || app.shown_text().contains("Hachi is waking up")
    });
    std::fs::remove_file(world.path("gateway/hold")).unwrap();

    app.nth_report("loaded", 2);
    app.quit();
}

#[test]
#[ignore = "needs the Accessibility permission"]
fn a_window_that_is_opened_again_after_a_service_has_ended_gets_the_page() {
    let world = World::new(LOADED);
    let service = world.start_service();
    let mut app = world.start();
    app.check_permission();
    app.report("loaded");
    app.close_window();
    drop(service);
    wait_until("the port is free", || world.is_port_free());

    assert!(world.start().wait().success());

    app.nth_report("loaded", 2);
    app.quit();
}

#[test]
#[ignore = "takes 6 minutes, and needs the Accessibility permission"]
fn a_page_in_a_minimized_window_goes_on() {
    let script = "
        const start = Date.now();
        await report('loaded');
        setInterval(() => report('alive', (Date.now() - start) / 1000), 5000);
    ";
    let world = World::new(script);
    let mut app = world.start();
    app.check_permission();
    app.report("loaded");
    app.minimize_window();
    let minimized = Instant::now();

    // WebKit suspends a hidden page after a few minutes.
    let wait = Duration::from_secs(360);
    let mut seconds = json!(0);
    let mut count = 0;
    while minimized.elapsed() < wait {
        count += 1;
        seconds = app.nth_report("alive", count);
    }

    assert!(seconds.as_f64().unwrap() > 350.0, "{seconds}");
    app.quit();
}
