# Desktop app architecture

The desktop app in `desktop/` shows Hachi's web UI in a window of its own, and looks after the gateway behind it.
[ADR-0013](adr/0013-build-the-desktop-app-with-tauri.md) says why it is built with Tauri, [the Rust page](../engineering/rust.md) how its code is written, and [the guide](../guides/desktop-app.md) how to use it.

## Overview

```
┌──────────────────────── Hachi.app ────────────────────────┐
│  app.rs                                                   │
│   ├── window/    window, menu, popups, sign-in            │
│   ├── webview/   notifications, spell check (macOS)       │
│   └── gateway/   find, start, watch, stop ──────────┐     │
└───────────────┬─────────────────────────────────────┼─────┘
                │ shows                               │ runs
                ▼                                     ▼
┌───────────────────────────────┐   HTTP   ┌──────────────────────┐
│ WebKit: the web UI            │ ───────▶ │ hachi serve          │
│ http://127.0.0.1:8787         │ ◀─────── │ gateway, web UI, API │
└───────────────────────────────┘  events  └──────────────────────┘
```

The web UI is the same one that `hachi serve` shows in a browser, loaded from the gateway.
The gateway and the web UI don't know that the app exists.

## From start to web UI

1. The window opens at once with a page of the app, `desktop/pages/starting.html`.
2. `Supervisor::start` looks at port 8787:
   - A gateway answers: the app uses it, if the process belongs to you.
     A program of another user, or one behind a tunnel, could pretend to be Hachi and would get your token.
   - Another program holds the port: the app waits five seconds, in case it is a gateway that is closing, and then says so.
   - Nothing is there: the app starts `hachi serve --no-require-key` and waits until it answers.
3. The app reads the token from the places where the gateway looks for it: `HACHI_GATEWAY_API_TOKEN` and `HACHI_GATEWAY_API_TOKEN_FILE`, in the environment or in the `.env` file of Hachi's settings folder, and `~/.hachi/gateway-token`.
   It asks the gateway whether it accepts the token.
4. The window loads `http://127.0.0.1:8787/#token=...`.
   The page stores the token for the window and takes it out of the address, as it does for `hachi serve --open`.

If a step fails, the window shows `desktop/pages/problem.html` with the reason, the last lines that the gateway printed, and a way to try again.

## Which Hachi it starts

`find_hachi` takes the first of these:

1. The Python inside the app, at `python/bin/python3` in its resources.
2. In a development build, the `.venv` of the checkout.
3. A `hachi` on your `PATH`.

A program that you open from Finder doesn't get what your shell's profile sets.
So the app asks your login shell for its environment first, and Hachi finds your API keys, `gh`, and `npx` as it does in a terminal.
If the shell takes longer than five seconds, Hachi starts with the environment that the app has.

## One gateway

Two gateways on the same data would both run your routines, so there is only ever one.

| Event | What happens |
|:--|:--|
| A gateway already runs | The app uses it, and leaves it running when you quit. |
| The gateway crashes | The app starts it again, up to three times a minute. The web UI reconnects without a reload. |
| A gateway that the app only uses ends | The app gives the background service 12 seconds to come back, and then starts its own. |
| It keeps crashing | The window says so, with the last output. |
| You close the window | On macOS, the app and the gateway go on, so your routines still run. WebKit frees the page. When you open the window again, the app looks for the gateway first. |
| You quit | The gateway gets 15 seconds to save its sessions. |
| The app crashes | The gateway goes on. The next start finds it through `gateway.pid`, uses it, and stops it when you quit. |

The port never changes by itself.
The web UI's settings in the browser storage belong to the address, and so do the addresses that Google and others send you back to after a sign-in.

## What a page may do

The page in the window holds the gateway's token, so the app limits what can load there and what it can reach.

| Address | Where it opens |
|:--|:--|
| The gateway, at `127.0.0.1` and its port | the window, or your browser if the page asks for a new window |
| A file from a conversation (`blob:` of the gateway) | a window of its own, without scripts; what WebKit can't show goes to your downloads folder |
| Any other web page, `mailto:`, `tel:` | your browser, or the program for it |
| Everything else, such as `file:` or `javascript:` | nowhere |

`choose_destination` holds these rules, and its test lists the tricky cases, such as `localhost` in place of `127.0.0.1`.

A page can call three commands of the app: read the notification permission, ask for it, and show a notification.
`allow_commands` allows them for the main window and the gateway's address only.

## Signing in to an account

Google refuses a sign-in inside an app's window.
The web UI opens a popup for it and goes on when the popup closes.

So the app opens the provider's page in your browser, and gives the web UI a small window that says so.
The gateway receives the result from the browser.
The app asks the gateway every 1.5 seconds which accounts are connected, and closes the window when a new one is.
When you sign in again to an account that is already connected, nothing changes in that list, so you close the window yourself.

## What the app adds to WebKit

| Need | How |
|:--|:--|
| Notifications | `desktop/src/scripts/notifications.js` replaces the page's `Notification`, and `desktop/src/webview/notifications.rs` shows them through macOS. |
| Zoom, history, reload, print | Menu items, because a webview has none. |
| Find in page | A small bar in `desktop/src/scripts/find.js`. |
| Spell check while you type | A setting that a webview starts without. |
| Work while the window is minimized | WebKit would pause the page after some minutes, and Hachi couldn't tell you about an approval. The app turns that off, which needs macOS 14. |
| A page whose process macOS ended | The app loads it again. |

## Files

The app keeps its own files apart from Hachi's, which stay where [the configuration guide](../guides/configuration.md) says.

| On macOS | Holds |
|:--|:--|
| `~/Library/Application Support/ai.hachi.desktop` | The place of the window, and `gateway.pid`. |
| `~/Library/Logs/ai.hachi.desktop` | The app's log, and the output of the gateway since its last start. |
| `~/Library/WebKit/ai.hachi.desktop` | What the web UI stores in the browser. |
