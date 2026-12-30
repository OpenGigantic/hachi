# Desktop benchmark

The desktop benchmark measures what the [desktop app](../guides/desktop-app.md) costs while you use it: memory, processor time, and how long it takes to open.
The code is in `benchmarks/desktop`, and it runs on macOS.

## What it measures

It starts a release build of the app with an empty home folder and a fake model, goes through a day with the app, and measures each stage at rest:

| Stage | What happened before it |
|:--|:--|
| Idle | The web UI opened. |
| Every page visited | Each page of the sidebar was opened once. |
| 30, 100, and 300 turns | That many replies were streamed in one conversation. |
| Idle after the turns | The conversation was left open. |
| Window closed | Only the app and the gateway go on. |
| Window opened again | The web UI loaded anew. |
| Window hidden | Another window covers it, or it is minimized. |

The soak repeats conversations and then rests, and reports how fast each process grows, in MB per 100 turns and in MB per hour.
For comparison, the same web UI also runs in a tab of Chrome.

## How it counts memory

- The number is the physical footprint, which Activity Monitor shows as "Memory".
  Adding up the resident size (RSS) counts pages that processes share more than once.
- WebKit draws a page, and loads it, in processes that aren't children of the app.
  The system records which app is responsible for them, and the benchmark counts those too.
  Without them, the app looks about three times lighter than it is.
- The gateway is listed apart, because `hachi serve` costs the same without the app.
- A window that is covered gives its drawing memory back.
  So the benchmark asks the page whether it is visible, and leaves out samples where that isn't what the stage needs.

## Running it

Windows open and close for as long as it runs, so start it when you don't need the computer.
A click or a key in the window spoils a trial.

```bash
npm run build --prefix frontend
uv run python -m benchmarks.desktop                                     # everything
uv run python -m benchmarks.desktop --parts app --most-turns 30         # a short run
uv run python -m benchmarks.desktop --check                             # fail when over budget
uv run python -m benchmarks.desktop --output benchmarks/DESKTOP_BASELINE.json
```

## Budgets

`benchmarks/desktop/budgets.py` holds the most that a figure may be, as the median of the trials.
A limit is the highest of at least three trials plus 10%.
The stages after 100 and 300 turns, and the soak, have too few trials for limits.

## Results

These figures are from three trials on 2026-12-30, on an Apple M5 Pro with macOS 27.4 at commit `84fc6f9c`.
They are medians with the range of the trials, in MB.

| Stage | App with all of WebKit | Gateway |
|:--|--:|--:|
| Idle | 117 (115 to 118) | 96 (96 to 97) |
| Every page visited | 154 (139 to 162) | 98 (97 to 98) |
| 30 turns | 204 (179 to 223) | 109 (109 to 110) |
| Idle after the turns | 203 (181 to 204) | 109 (109 to 110) |
| Window closed | 37 (36 to 38) | 109 (108 to 109) |
| Window opened again | 147 (147 to 153) | 108 (108 to 109) |
| Window hidden | 145 (144 to 151) | 108 (108 to 109) |

At idle, the app used 0.24% to 0.28% of one processor core.
It took 3.8 seconds (2.7 to 7.3) until the web UI could be used, and 1.0 second (0.2 to 1.2) to open the closed window again.

- The Mac was busy with other work, with a load of 15 to 39 on 15 cores.
  That changes the times much more than the memory.
- The trials ran one at a time, with the program outside its bundle, because macOS refused to start new bundles that night.
- Chrome was not measured.

### Long chats and leaks

One trial had a longer chat, so these figures have no range.

| Stage | App with all of WebKit | Gateway |
|:--|--:|--:|
| 100 turns | 243 | 112 |
| 300 turns | 323 | 117 |

The soak held 40 conversations and then rested with a hidden window.

| Process | MB per 100 turns | MB per hour at rest |
|:--|--:|--:|
| App | 0.1 | 0.4 |
| Page | 2.2 | 0.8 |
| Gateway | 6.2 | 0.0 |

Nothing grew much at rest.
The gateway grew with use, and why isn't known yet.

### What made it smaller

The app before these changes was measured on 2026-12-29, with three trials at idle and one after 30 turns.

| | Before | Now |
|:--|--:|--:|
| App, idle | 168 | 117 |
| App, 30 turns | 254 | 204 |
| Gateway, 30 turns | 147 | 109 |

- The web UI loads in the process of the start page, so WebKit keeps one page process instead of three.
- The mascot rests when nothing happens, so its drawing takes less memory.
- The gateway shares its certificates between connections, and closes those of a session that ended.
