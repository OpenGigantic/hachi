# Desktop app

The desktop app is Hachi in a window of its own.
It has the same pages and features as the web UI of `hachi serve`, and starts Hachi for you.

The app carries its own Python, so nothing else has to be installed.

## Install it

Download the file for your system from the [releases page](https://github.com/OpenGigantic/hachi/releases).

| System | File |
|:--|:--|
| macOS 13 or later, Apple silicon | `Hachi_<version>_aarch64.dmg` |
| Windows 10 or later, 64-bit | `Hachi_<version>_x64-setup.exe` |
| Ubuntu 22.04, Debian 12, or later, 64-bit | `Hachi_<version>_amd64.deb` |
| Other Linux systems, 64-bit | `Hachi_<version>_amd64.AppImage` |

The files aren't signed yet, so your system warns you before the first start:

- On macOS, move Hachi to **Applications** and open it once.
  Then open **System Settings**, **Privacy & Security**, and choose **Open Anyway**.
- On Windows, choose **More info**, then **Run anyway**.
- On Linux, make the AppImage executable with `chmod +x`.

You can also [build the app yourself](../../desktop/README.md#build-the-app-for-other-people).

## The first start

Open Hachi.
If Hachi has no provider that can answer, its setup opens and asks for a key.
You can close it and come back later through **Settings**, **Run setup**.

The app uses the same settings, conversations, and memory as `hachi` in the terminal.
If Hachi already runs on this computer, such as with `hachi serve` or as a background service, the app uses that one.

## Window, menu, and quitting

- On macOS, closing the window keeps Hachi running, so your routines go on.
  Click the icon in the Dock to open the window again.
- On Windows and Linux, closing the window quits the app.
- Quitting with Command+Q stops Hachi, unless it was already running before you opened the app.

On Windows and Linux, use Ctrl in place of Command.

| Keys | What they do |
|:--|:--|
| Command+K | Open the command palette |
| Command+1 to Command+9 | Go to a page, in the order of the sidebar |
| Command+, | Open the settings |
| Command+F, Command+G | Find in the page, and go to the next match |
| Command+[ and Command+] | Go back and forward |
| Command+plus, Command+minus, Command+0 | Change the size of the text |
| Command+R | Load the page again |
| Command+P | Print |

## Questions that macOS asks

macOS asks before an app does certain things, and remembers your answer in **System Settings**, **Privacy & Security**.

| Question | When it comes |
|:--|:--|
| Notifications | With your first message, so that Hachi can tell you when it needs your approval. |
| Microphone, speech recognition | When you talk to Hachi. |
| Desktop, documents, and downloads folders | When Hachi first uses a file there for you. |
| Control of another app | When Hachi first does something in another app for you. |

The answers belong to the app.
What you allowed for your terminal doesn't count here.

## Signing in to an account

When you connect an account, such as Google, your browser opens for the sign-in, and a small window waits in the app.
It closes by itself once the account is connected.
If you renew an account that was already connected, close it yourself when the browser says that you're done.

## When Hachi can't start

The window says why, and **Show details** has the last lines that Hachi printed.
**Try again** starts it once more.

| Message | What to do |
|:--|:--|
| Another program uses port 8787 | Quit that program. `lsof -nP -iTCP:8787 -sTCP:LISTEN` names it. |
| Hachi runs in the background without its web UI | Update the background service as the message says. |
| Hachi stopped while it was starting | Read the details. Often a line in the settings file is wrong. |
| Hachi keeps stopping | Look at the logs in `~/Library/Logs/ai.hachi.desktop`. |

## Differences from a browser

- Hachi remembers with keyword search only.
  The model for search by meaning needs macOS 14 and would add about 112 MB.
- The app has no presentations, headless browser, or web search with Tavily or WebRouter, and you can't add them to it.
  To use one, install Hachi for the command line with that extra, such as `uv tool install 'hachi-og[presentations]'`, quit the app, and run `hachi serve`.
  When you open the app again, it uses that Hachi.
- `hachi upgrade` doesn't update the app.
  Replace it with a newer one.
- On macOS, the page is drawn at about 60 frames per second, also on a faster display.

## Known limits

- The app is new on Windows and Linux.
  Each version is installed and started there before a release, but most features were only tested on macOS.
- On Windows and Linux, the app shows no notifications, so look into the window for requests that wait for you.
- On Windows and Linux, routines run only while the window is open.
  To run them all the time, install Hachi for the command line and use `hachi daemon install`.
- On Windows, quitting ends Hachi at once, so an answer that is being written is lost.
- There is no app for Macs with Intel processors, and none for Windows or Linux on ARM.
- Jarvis is coming soon, and its button only shows a preview.
- Hachi can't remove a skill from the library yet.
- Memory was measured on macOS only, in the [desktop benchmark](../reference/desktop-benchmark.md).
