//! What may load in the window, and what opens elsewhere.

use serde_json::json;

use crate::world::World;

/// `opens` does something that has to open an address in the browser, and waits for it.
const OPENING: &str = "
    const link = (address, more = {}) => {
        const element = document.createElement('a');
        Object.assign(element, { href: address, ...more });
        document.body.append(element);
        element.click();
    };
    const opened = async () => (await read('opened')).split('\\n').filter(Boolean);
    const opens = async (address, act) => {
        act();
        await until(async () => (await opened()).includes(address));
    };
";

#[test]
fn other_addresses_open_in_the_browser_and_never_in_the_app() {
    let script = "
        const results = {};
        await opens('OUTSIDE/unsized', () => {
            results.unsized = window.open('OUTSIDE/unsized') === null;
        });
        await opens('OUTSIDE/noopener', () => {
            results.noopener = window.open('OUTSIDE/noopener', '_blank', 'noopener,noreferrer') === null;
        });
        await opens('OUTSIDE/link', () => link('OUTSIDE/link'));
        await opens('OUTSIDE/assigned', () => { location.href = 'OUTSIDE/assigned'; });
        await opens('mailto:someone@example.com', () => link('mailto:someone@example.com'));
        await opens('OUTSIDE/posted', () => {
            const form = document.createElement('form');
            Object.assign(form, { method: 'post', action: 'OUTSIDE/posted' });
            document.body.append(form);
            form.submit();
        });
        const target = encodeURIComponent('OUTSIDE/redirected');
        await opens('OUTSIDE/redirected', () => link(`/redirect?to=${target}`));
        await report('done', { ...results, opened: await opened(), address: location.pathname });
    ";
    let world = World::new(&format!("{OPENING}{script}"));
    let mut app = world.start();

    let done = app.report("done");

    let expected = [
        "unsized",
        "noopener",
        "link",
        "assigned",
        "",
        "posted",
        "redirected",
    ]
    .map(|name| match name {
        "" => "mailto:someone@example.com".to_owned(),
        name => format!("{}/{name}", world.outside.address()),
    });
    assert_eq!(
        done,
        json!({ "unsized": true, "noopener": true, "opened": expected, "address": "/" })
    );
    assert_eq!(world.outside.requests(), [""; 0]);
    assert_eq!(world.page_loads(), 1);
    app.quit();
}

#[test]
fn a_link_for_a_new_tab_opens_in_the_browser() {
    // The web UI gives this target to every link in an answer.
    let script = "
        const tab = { target: '_blank', rel: 'noreferrer' };
        link('file:///etc/passwd', tab);
        for (const address of ['OUTSIDE/tab', 'mailto:someone@example.com', 'tel:+123']) {
            await opens(address, () => link(address, tab));
        }
        await report('done', await opened());
    ";
    let world = World::new(&format!("{OPENING}{script}"));
    let mut app = world.start();

    let tab = format!("{}/tab", world.outside.address());
    assert_eq!(
        app.report("done"),
        json!([tab, "mailto:someone@example.com", "tel:+123"])
    );
    assert_eq!(world.page_loads(), 1);
    app.quit();
}

#[test]
fn addresses_that_could_do_harm_open_nowhere() {
    let script = "
        const refused = [
            'file:///etc/passwd', 'data:text/html,<script>1</script>', 'vscode://open',
            'x-apple.systempreferences:', 'tauri://localhost/problem.html#reason=Fake',
        ];
        for (const [number, address] of refused.entries()) {
            link(address);
            // The next one shows that the app has decided about it.
            await opens(`OUTSIDE/${number}`, () => link(`OUTSIDE/${number}`));
            window.open(address);
            await opens(`OUTSIDE/${number}-tab`, () => link(`OUTSIDE/${number}-tab`));
        }
        await report('done', (await opened()).filter((address) => !address.startsWith('OUTSIDE/')));
    ";
    let world = World::new(&format!("{OPENING}{script}"));
    let mut app = world.start();

    assert_eq!(app.report("done"), json!([]));
    assert_eq!(world.page_loads(), 1);
    app.quit();
}

#[test]
fn a_frame_loads_nothing_from_elsewhere() {
    let script = "
        const frame = document.createElement('iframe');
        frame.src = 'OUTSIDE/frame';
        document.body.append(frame);
        await opens('OUTSIDE/after', () => link('OUTSIDE/after'));
        await report('done');
    ";
    let world = World::new(&format!("{OPENING}{script}"));
    let mut app = world.start();

    app.report("done");
    assert_eq!(world.outside.requests(), [""; 0]);
    app.quit();
}

#[test]
fn the_web_ui_cannot_use_the_link_of_the_problem_page() {
    let script = "
        link('hachi-desktop://retry');
        await opens('OUTSIDE/after', () => link('OUTSIDE/after'));
        await report('done');
    ";
    let world = World::new(&format!("{OPENING}{script}"));
    let mut app = world.start();

    app.report("done");
    app.quit();
    // The app says that it is starting and loads the page again if the link does something.
    assert_eq!(world.page_loads(), 1);
}

#[test]
fn going_back_from_the_first_page_stays_in_the_web_ui() {
    let script = "
        await report('entries', history.length);
        history.back();
        await new Promise((done) => setTimeout(done, 1000));
        await report('still-here');
    ";
    let world = World::new(script);
    let mut app = world.start();

    assert_eq!(app.report("entries"), 1);
    app.report("still-here");
    app.quit();
}
