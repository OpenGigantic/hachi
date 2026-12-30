//! The gateway behind the window: starting, crashing, stopping, and being someone else's.

use serde_json::json;

use crate::world::{Outside, TOKEN, World, kill, wait_until};

const LOADED: &str = "await report('loaded');";

#[test]
fn an_answer_arrives_in_pieces() {
    let script = "
        const pieces = [];
        const reader = (await fetch('/pieces')).body.getReader();
        for (let number = 0; ; number += 1) {
            const { done, value } = await reader.read();
            if (done) break;
            pieces.push(new TextDecoder().decode(value).trim());
            // The gateway sends no further piece before this.
            await set(`got-${number}`);
        }
        await report('pieces', pieces);
    ";
    let world = World::new(script);
    let mut app = world.start();

    assert_eq!(
        app.report("pieces"),
        json!(["data: 0", "data: 1", "data: 2"])
    );
    app.quit();
}

#[test]
fn events_that_are_sent_together_all_arrive() {
    let script = "
        const reader = (await fetch('/together')).body.getReader();
        let text = '';
        for (let group = 0; ; group += 1) {
            while (!text.includes(`data: ${group}.2`)) {
                const { done, value } = await reader.read();
                if (done) {
                    await report('all');
                    return;
                }
                text += new TextDecoder().decode(value);
                await report('last', text.trim().split('\\n').at(-1));
            }
            // The gateway sends nothing more before the page has the whole group.
            await set(`got-group-${group}`);
        }
    ";
    let world = World::new(script);
    let mut app = world.start();

    app.report("all");
    app.quit();
}

#[test]
fn a_crash_of_the_gateway_heals_without_loading_the_page_again() {
    let script = "
        window.draft = 'half a sentence';
        await report('loaded');
        await until(() => fetch('/health').then(() => false, () => true));
        await until(() => fetch('/health').then(() => true, () => false));
        await report('healed', window.draft);
    ";
    let world = World::new(script);
    let mut app = world.start();
    app.report("loaded");

    kill(&world.starts()[0]);

    assert_eq!(app.report("healed"), "half a sentence");
    assert_eq!(world.starts().len(), 2);
    assert_eq!(world.page_loads(), 1);
    app.quit();
    // The app also stops the one that it started later.
    assert!(world.path("gateway/saved").exists());
    wait_until("the port is free", || world.is_port_free());
}

#[test]
fn a_service_is_used_and_left_running_and_a_second_start_shows_the_first_window() {
    let world = World::new(LOADED);
    let _service = world.start_service();
    let mut app = world.start();
    app.report("loaded");
    assert_eq!(app.main_windows(), "1");

    let mut second = world.start();

    assert!(second.wait().success());
    wait_until("the first window is in front", || app.is_in_front());
    assert_eq!(app.main_windows(), "1");
    assert_eq!(world.page_loads(), 1);
    app.quit();
    assert!(world.answers());
    assert_eq!(world.starts().len(), 1);
    assert!(!world.path("gateway/saved").exists());
}

#[test]
fn a_service_without_the_web_ui_is_explained() {
    let mut world = World::new(LOADED);
    world.set("FAKE_API_ONLY", "1");
    let _service = world.start_service();

    let mut app = world.start();

    app.wait_until("the app says what is missing", |world| {
        world.log().contains("Run `hachi daemon install`")
    });
    app.quit();
    assert_eq!(world.page_loads(), 0);
    assert!(world.answers());
}

#[test]
fn another_program_on_the_port_never_gets_the_token() {
    let world = World::new(LOADED);
    let other = Outside::open_at(world.port);

    let mut app = world.start();

    app.wait_until("the app says what is wrong", |world| {
        world.log().contains("Another program uses port")
    });
    app.quit();
    let requests = other.requests();
    assert_ne!(requests, [""; 0]);
    assert!(!requests.iter().any(|request| request.contains(TOKEN)));
}

#[test]
fn quitting_while_the_gateway_starts_leaves_none_behind() {
    let world = World::new(LOADED);
    world.raise("hold");
    let mut app = world.start();
    app.wait_until("the gateway starts", |world| world.starts().len() == 1);

    app.quit();

    let pid = &world.starts()[0];
    let is_running = std::process::Command::new("ps").args(["-p", pid]).output();
    assert!(!is_running.unwrap().status.success());
    assert_eq!(world.starts().len(), 1);
    assert!(world.is_port_free());
}
