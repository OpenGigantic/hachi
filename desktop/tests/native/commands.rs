//! What a page can make the app do.

use serde_json::{Value, json};

use crate::world::World;

/// `call` says whether a command ran in `target`: `ran`, or why it didn't.
const CALL: &str = "
    const call = async (command, args = {}, target = window) => {
        const invoke = target.__TAURI_INTERNALS__?.invoke;
        if (!invoke) return 'no way to call';
        return invoke(command, args).then(() => 'ran', (error) => String(error));
    };
";

fn is_refused(answer: &Value) -> bool {
    let answer = answer.as_str().unwrap();
    answer == "no way to call" || answer.contains("not allowed") || answer.contains("not found")
}

#[test]
fn a_page_can_only_call_the_commands_for_notifications() {
    let script = "
        const results = {};
        const commands = {
            'plugin:opener|open_url': { url: 'OUTSIDE/command' },
            'plugin:opener|open_path': { path: '/etc/passwd' },
            'plugin:opener|reveal_item_in_dir': { paths: ['/etc/passwd'] },
            'plugin:log|log': { level: 3, message: 'from the page' },
            'plugin:window-state|save_window_state': { flags: 1 },
            'plugin:window|close': { label: 'main' },
            'plugin:window|destroy': { label: 'main' },
            'plugin:window|set_title': { label: 'main', value: 'x' },
            'plugin:window|get_all_windows': {},
            'plugin:webview|create_webview_window': { options: { label: 'x', url: '/' } },
            'plugin:webview|get_all_webviews': {},
            'plugin:event|listen': { event: 'x', target: { kind: 'Any' }, handler: 1 },
            'plugin:event|emit': { event: 'x' },
            'plugin:app|version': {},
            'plugin:path|resolve_directory': { directory: 1 },
            'plugin:menu|new': { kind: 'Menu', handler: 1 },
            'plugin:tray|new': { options: {}, handler: 1 },
            'plugin:image|from_path': { path: '/etc/passwd' },
            'plugin:resources|close': { rid: 1 },
            'no_such_command': {},
        };
        for (const [name, args] of Object.entries(commands)) results[name] = await call(name, args);
        await report('refused', results);
        await report('permission', await call('notification_permission'));
    ";
    let world = World::new(&format!("{CALL}{script}"));
    let mut app = world.start();

    let results = app.report("refused");
    let reached: Vec<_> = results
        .as_object()
        .unwrap()
        .iter()
        .filter(|(_, answer)| !is_refused(answer))
        .collect();
    assert_eq!(reached, [] as [(&String, &Value); 0]);
    assert_eq!(app.report("permission"), "ran");
    assert_eq!(world.opened(), [""; 0]);
    app.quit();
}

#[test]
fn a_popup_and_a_frame_can_call_nothing() {
    let script = "
        const popup = window.open('OUTSIDE/sign-in', 'x', 'width=600,height=700');
        const fromPopup = await call('notification_permission', {}, popup);
        popup.close();

        const inside = `<script>(async () => {
            const invoke = window.__TAURI_INTERNALS__?.invoke;
            const called = invoke
                ? await invoke('notification_permission').then(() => 'ran', String)
                : 'no way to call';
            const direct = await fetch('ipc://localhost/notification_permission', {
                method: 'POST', body: '{}',
            }).then((answer) => (answer.ok ? 'ran' : 'not allowed'), () => 'not allowed');
            parent.postMessage({ called, direct }, '*');
        })()</` + `script>`;
        const frame = document.createElement('iframe');
        frame.sandbox = 'allow-scripts';
        frame.src = URL.createObjectURL(new Blob([inside], { type: 'text/html' }));
        const answer = new Promise((done) => addEventListener('message', (event) => done(event.data)));
        document.body.append(frame);
        await report('results', { fromPopup, ...(await answer) });
    ";
    let world = World::new(&format!("{CALL}{script}"));
    let mut app = world.start();

    let results = app.report("results");

    for name in ["fromPopup", "called", "direct"] {
        assert!(is_refused(&results[name]), "{name}: {results}");
    }
    app.quit();
}

#[test]
fn notifications_have_the_api_that_the_web_ui_uses() {
    let script = "
        const notification = new Notification('Title', { body: 'Body', tag: 'one' });
        const failed = await new Promise((done) => {
            notification.onerror = () => done(true);
            notification.onshow = () => done(false);
        });
        await report('done', { permission: Notification.permission, failed });
    ";
    let world = World::new(script);
    let mut app = world.start();

    // The program isn't in an app bundle here, so macOS takes no notifications from it.
    assert_eq!(
        app.report("done"),
        json!({ "permission": "denied", "failed": true })
    );
    app.quit();
}
