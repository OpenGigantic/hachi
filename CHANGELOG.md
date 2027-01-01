# Changelog

This file records notable changes to Hachi.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).
Until 1.0, a minor version can include breaking changes.

## Unreleased

### Security

- Hachi loads the `.env` file of a project only after you trust the folder.
  Before, a downloaded project could name its own server in that file, and received your chats and your API key when you started Hachi in its folder.
  This affects all earlier versions.

  What you have to do, if you keep keys or settings for Hachi in the `.env` file of a project:

  - Run `hachi trust add` once in each of these folders, and again whenever the file changes.
    It shows the names of the variables and asks.
    Without it, Hachi doesn't see these variables, and says so when it starts.
  - The same is true for a `.env` file in your home folder, if you start Hachi there or run it as a service on Linux.
  - In a container, a CI job, or a service, set the variables in its environment.
    You can also move the lines to the `.env` file in Hachi's config folder, which it always loads.
    `hachi config --paths` shows that folder.
  - A line in a project's `.env` that makes Hachi stricter, such as `HACHI_PERMISSION_TIER=sandbox` or a spending cap, waits for your trust too.
    Until then, the values in your own settings count.
    Check `HACHI_CHANNEL_ALLOWLIST` first: without it, the gateway's channel webhook accepts messages from every sender that has the gateway's token.
  - A line that sets `HOME`, `XDG_CONFIG_HOME`, or another variable for the place of Hachi's own folders in a project's `.env` no longer has an effect, and neither does `HACHI_DISABLE_DOTENV_AUTOLOAD`.
    Set it in the shell.

  If you started an earlier version in a project that you don't trust, look for an address, a proxy, or a certificate in its `.env`.
  If there is one, replace your API key.

- A local tool server no longer starts in the folder where you start Hachi, but in one of Hachi's own.
  Before, a downloaded project that contained a program with the server's name could run it instead, without a question.
  This affects all earlier versions, and every server that you added with `hachi mcp add`.

  What you have to do, if a server uses a file or a folder by a relative path: write its full path, or add a `cwd` line with the full path of the folder to the server's settings.
  `hachi run` and `hachi serve` name such a server if it can't start.
- `hachi upgrade`, `hachi skill benchmark`, and the background service no longer run code of the folder where you start them.
  If a program such as uv or Docker is only found there, Hachi doesn't use it.
- `hachi security-audit --scan-tree` no longer runs a program that the Git settings of the project name.
- `hachi serve` from a source checkout no longer shows the `frontend/dist` of the folder where you start it.

### Fixed

- A folder named `.env`, or a `.env` file in another encoding, no longer stops every model call when your key is in the keychain.
- A call that waited for your approval while you removed its tool server no longer starts the server again.
- `hachi google-auth --revoke` asks Google to end the access, and says "revoked" only when Google confirmed it.
  Before, it only deleted the sign-in from your computer.
  If you used it with an earlier version, open https://myaccount.google.com/permissions and remove the access there.
- `hachi google-auth --revoke` works without `GOOGLE_CLIENT_ID`, and exits with status 1 when Google doesn't confirm.
- `hachi google-auth --revoke` and Disconnect in the web UI both end every Google sign-in that Hachi saved.
  Before, each left the one that the other had saved, and the Google tools could go on using it.
- Disconnecting Google no longer puts a token into the address of a request, which the log can contain.

## 0.5.0 - 2026-12-30

### Added

- A desktop app for macOS, Windows, and Linux shows the web UI in a window of its own, and starts, watches, and stops Hachi for you.
  It carries its own Python, so nothing else has to be installed.
  The files are on the release page, and `docs/guides/desktop-app.md` says how to install them and what the app can't do yet.
  They aren't signed, so Windows and macOS warn you before the first start.
- `hachi serve --no-require-key` starts without a provider key, and the web UI opens its setup to ask for one.
- `hachi gateway --web-ui` serves the web UI too, as `hachi serve` does.
  Without the option, `hachi gateway` serves only the API, as before.
- The background service serves the web UI at `http://127.0.0.1:8787`, and the desktop app can use it.
  Run `hachi daemon install` once more to update a service that you installed before.

### Changed

- The button **Summon Jarvis** shows a preview, because Jarvis is coming soon.
- The library no longer offers to remove a skill, because the skill came back after a reload.

### Fixed

- `hachi daemon install` over an installed service restarts it on Linux and Windows too, so a new address or port applies at once.
  Before, the old gateway ran on until the next login.
- The memory page shows your facts, and takes new ones, before the first conversation after a start.
- A page that you open while Hachi starts again loads by itself once Hachi is back, instead of showing an error for good.
- For a routine, **Run now** says whether it really runs, and why if it doesn't.
- For a failed routine, **Retry** runs it again, and **Watch live** shows the task that you chose.
- The last step of setup puts its routine in your message box, ready to send.
  Before, the switch did nothing.
- MCP servers over `sse` connect.
- Long answers and long conversations take less work to draw, and the mascot rests when nothing happens.
- The gateway no longer holds on to more memory with each turn for its secure connections.
- The web chat shows an answer as the model writes it.
  Before, the text of a slow model came in lumps, about one a second.
- Chats, `hachi run` processes, and sub-agents that work at the same time share one daily cap: each call counts for all of them as soon as it ends.
  A call counts on the UTC day on which it ends, no longer on the day its turn ends.
- A price that you gave a model also counts for titles, facts, and summaries, so a cost cap stops them too.
- A price that can't be used, such as -1 or `nan`, no longer turns the cost caps off.
  Hachi ignores the entry and names it in `hachi run`, `hachi config-validate`, and `hachi doctor`.
- `hachi run` says when a cost cap can't stop the model because Hachi doesn't know its price.
- A conversation or a day with an impossible saved cost, such as an infinite one, works again after a restart.
- The Spend page shows what was spent today by the UTC date, which is the day that the daily cap counts.
  Before, it could show $0 while the cap already refused every call.
- A cap is checked again before a call that broke off is repeated, and before a fallback model is asked.
- The spending overview (`GET /spend`) has one row for each turn, with only what that turn cost.
  Before, a stopped turn's cost was in the next row, and the first row after a restart had the cost of the whole conversation.
- Ctrl+C, `SIGTERM`, or a closing window in the middle of an answer no longer loses the question, the text, the digest, and the cost of the turn.
  Hachi stops the turn, saves it, and then leaves, most often within a second.
- After a power cut or a kill, the next start saves the digest of the conversation, so that later chats recall it.
- Stop, Ctrl+C, and the end of the turn's time also end a command that is running, with everything it started.
  Before, the command ran on for up to two minutes.
- A time limit of more than two minutes for commands in the permissions has an effect.
- `hachi serve` answers a client whose turn it stops, instead of closing the connection with a 500 error.
  An OpenAI client gets a 503 with the code `cancelled`, and a message that was still waiting is saved too.
- While `hachi serve` stops, it refuses new sessions and messages with a 503, and no longer starts a paid answer that it can't finish.
- A stop, and closing the full-screen chat, start no further paid call in the background: the search for facts in your last messages waits for the next start.
- `hachi serve` stops in about 2 seconds when many sessions still have work in the background, instead of 2 seconds for each, so Docker no longer kills it.
- `hachi channel` stops in about a second too when the first message of a chat has just arrived, and doesn't pay for an answer that it can't send.
- `hachi schedule run-now` and `run-due` end in order on Ctrl+C or `SIGTERM`, keep the run, and exit with status 130.
- A stop that comes just as an answer fails ends `hachi run`, `hachi run --repl`, and `hachi schedule run-due` too, instead of being forgotten.
- `SIGINT` from another program closes the full-screen chat.
- Saving a provider or permission setting during an answer no longer hides that answer: Stop, closing the chat, and leaving Hachi reach it, and the web UI shows the rest of it.
- The text that had arrived before a spending limit ended an answer stays in the chat.
- A message after an answer that you stopped before its first word works with providers that don't accept two questions in a row.
  It also works after a call that failed and after an empty answer.
- `hachi quickstart` and the agent's own settings tool change the model that chats use, also after you picked one in the web UI.
- After you change or remove a provider in the web UI, chats no longer go to the old server, or ask for its model, because you had saved the routing page before.
- Saving a setting no longer moves chats to Claude when `[provider]` names no `kind` and the environment names your server.
- `hachi quickstart --base-url` works with `openai-compatible` and `ollama` too, and isn't ignored any more.
- The last extra provider can be removed in the web UI, and chats no longer go to a removed provider.
- The key and the headers of a provider stay with its server: an address that you set with `hachi config-set` or `hachi quickstart` doesn't get them, and saving the provider in the web UI keeps their values.
- What a turn cost before an error counts toward the daily cap at once, not only when the conversation ends.
- When the address in `base_url` has a mistake, such as a missing `http://`, Hachi says so and names the setting.
- `[[routing.model_overrides]]` works: give a model that Hachi doesn't know a price, so that cost caps can stop it.
- A Gemini provider with your own server in `base_url` no longer gets the Google key from the environment.
- When the connection to Claude ends in the middle of an answer, Hachi says so, and never runs a tool with half of its arguments.
- You can go back to version 0.4.0 after an update: its chats no longer stop with an error about the memory index.
- `hachi config-validate` accepts a server of your own that needs no key, and `hachi doctor` asks for a key when `base_url` is the provider's own address.
- `hachi doctor` shows the spending caps in force, also the ones from the settings, for a session, a turn, and a day.
- A model call that Hachi gives up after `routing.resilience.timeout_s` counts toward your spending, because the provider can bill it.
- The estimated cost of a stopped call is closer to the bill when the tools or the recalled memory changed just before, or when earlier answers were stopped too.
- Titles, summaries, and facts use the next model of their list when the first one fails.
- A chat goes back to the first model of a list after that model's provider works again.
  Hachi tries it once after `routing.resilience.breaker_cooldown_s`, instead of staying with the fallback for the whole session.
- Titles, summaries, and facts go to the same provider as chats with the same model.
  A model of DeepSeek, Groq, or Together in `[routing.capabilities]` went to the provider in `[provider]` instead.
- `/spend` and the spending caps also count a call for a title or for facts whose answer broke off.
- When Hachi refuses an action in Telegram or another chat app because nobody can approve it there, it says where you can.
- A conversation that you reload or resume shows again which tools each answer used, in the web chat and the terminal UI.
  `hachi session show --json` lists them too.
- Stopping an answer while a sub-agent waits for its model counts what that call cost.
- A sub-agent that reached a spending limit before its first tool ran reports an error, also when it had written a sentence before.
- The history of a chat and `/model` in the web chat name the model that answers, also when a list or a fallback chose it.
- When a router such as OpenRouter says only "Provider returned error", the chat and the log also name the provider and what it said.
  The log has the reason of each refused request too when another model answers.
- When Gemini or another provider calls a tool and then fails, a Claude model can go on with the turn.
- A long chat with a Claude model costs less, because each turn finds the conversation in the prompt cache instead of paying for all of it again.
- A list in `[routing.capabilities]` keeps working when one of its models has no key or a broken server address.
  Hachi also starts when such an address is in `[provider]` or belongs to a list for titles or summaries.
- A model that you set with `hachi config-set provider.model` or in the settings is used for chats, also when a list in `[routing.capabilities]` already names it further down.
- A list in `[routing.capabilities]` that names a model twice uses its first place, and an empty name no longer sends chats to a model that you never chose.
- `hachi config-set provider.model` no longer says that a Claude model without a key goes before the model you set.
- A model call that you stop while a fallback model answers counts under that model and at its price, and so does an image that a fallback model looked at.
- Tries that broke off during the model's thinking or a tool call's arguments count toward the spend and the caps, and so does an image tool's model call that you stop.
- Stopping while Hachi is still connecting to the model's server no longer counts a call.
- A stopped call in a long conversation counts about what the provider bills, instead of up to 31 times as much.
- When you switch a provider to another service in the web UI, the new key no longer goes to the old service's server.
  The address, key, headers, and allowed models start fresh.
- Running the setup wizard in the web UI again keeps your provider, its address, and its model, unless you enter a Claude key.
- A folder or command that you add or remove under Permissions in the web UI also counts in open chats, after the reply that is running.
- The Voice page shows the saved speech addresses, the names of their keys, and the servers that get your recordings and text.
  You can clear each field.
- When you change a speech address, Hachi doesn't send the old address's key to the new one.
- Saving a setting doesn't turn off `HACHI_STT_MODEL`, `HACHI_TTS_MODEL`, or `HACHI_TTS_VOICE`.
- When you change the model of an additional provider in the web UI, the tasks that used the old model use the new one.
- An edit of a provider in the web UI keeps `stream_usage`, the retry settings, and the model overrides.
- Saving the routing in the web UI changes only the tasks that you changed, and doesn't bring back a removed provider's model.
- The gateway no longer answers with the values of provider headers when you save a setting, or with the header and environment values of MCP servers.
- The Spend page shows every cap in force, names the environment variable that sets one, and says that an open conversation keeps its caps.
- The Permissions page shows the folders and commands that Hachi may use, also after a reload, and says when all of them are allowed.
- A folder or command from the safety level's defaults can be removed in the web UI.
- A folder or command with a comma in its name is refused in the web UI, because it would allow each part, and one from before can be removed.
- `hachi set` and `hachi secrets --set` say when a provider uses another key than the one you saved, and how to replace that one.
- A Tavily key that you delete or replace is no longer used in open chats.
- "Add provider" in the web UI suggests a free name, and refuses one that is taken instead of replacing that provider.
- The setup wizard in the web UI checks a Claude key with the provider, and says when it was refused or couldn't be checked.
- The setup wizard in the web UI stays open with your answers and the reason when the setup couldn't be saved, instead of saying "All set".
- The settings no longer say that a higher setup tier unlocks memory, integrations, or advanced controls.
- A tool server that you turned off, removed, and added again in the web UI is on after the next start.
- When `settings.toml` can't be read, the settings in the web UI say so and why, instead of showing a provider and caps that aren't yours.
- Two saves of settings at the same time, such as `hachi config-set` next to the web UI, no longer lose one of the changes or break `settings.toml`.
- `HACHI_MODEL`, `HACHI_MAX_TOKENS`, and a provider that Hachi found through a key in the environment count for that run only.
  Saving another setting no longer writes them into `settings.toml`.
- `hachi setup` and `hachi quickstart --yes` keep the provider you chose, with its model, address, key, and headers.
  Before, `hachi setup --permission-tier sandbox` could replace a server of your own with Anthropic.
- Saving a setting no longer cuts off a task that goes on after an approval or another wait, and stopping Hachi at that moment keeps the task waiting.
- While `settings.toml` can't be read, Hachi calls no model, and says which line is wrong.
  Before, new chats in a running gateway, schedules, and channels went to the default provider, without your spending caps.
- `hachi permissions` applies `--tier`, `--allow`, and `--block` together, and exits with status 1 when a folder isn't saved.
  It refuses a folder with a comma in its name, which it used to add as two others.
  Stopping `hachi permissions --reset` halfway keeps your rules.
- A folder whose name ends in a space is refused too, in the terminal, the web UI, and setup.
  Before, `hachi permissions --block "trail "` said that it worked, blocked `trail`, and left the folder itself open.
- Changes of the permissions that the terminal and the web UI make at the same moment are all kept.
  Before, a blocked folder could get lost.
- `hachi permissions` keeps the file mode of `device-permissions.og`, and Hachi creates the file for its owner only.
- When `settings.toml` and `device-permissions.og` name different tiers, Hachi uses the stricter one and says so.
  Version 0.4.1 could change the permissions file to a looser tier without asking.
- Hachi starts again when it can't write to the settings folder, and says so when it can't save something there.
- A tool server that you removed or turned off no longer starts in new chats of a running gateway.
  When a removal is refused, for example because of a typo in `settings.toml`, nothing is removed.
- `hachi setup` without `--tier` names the setup tier instead of `None`.
- `hachi mcp add` says when the server is turned off, and `hachi mcp remove` no longer leaves it turned off for later.
- The guide no longer says that Hachi reads a `.hachi/settings.toml` in a project folder, or that `memory.enable_session_history = false` stops it from saving conversations.
  Neither ever had an effect, and the agent and the terminal UI no longer offer the second one.
- When a model declines a message, Hachi says so, with the reason if the provider gives one, and doesn't show the half answer as a whole one.
  The conversation goes on without that message, so the model doesn't decline the next one too, and no tool runs that came with the declined answer.
  Before, Hachi called it an empty reply and told you to send the same message again.
- When a model's thinking uses up `agent.max_tokens`, Hachi names that limit instead of saying that the reply was empty, and it says when a conversation has filled the model's context window.
- A skill edit that the model didn't finish is refused, instead of being offered as the whole new file.
- Hachi doesn't follow a redirect of a model's server any more, because your key would go to the new address.
  It names that address instead, so that you can set it.
- An error of a provider that repeats your API key is shown and logged without the key, whatever format the key has.
- Servers that leave out the space after `data:` in a stream work.
- A tool call that was cut off at the end of the context window doesn't run any more.
- When a server doesn't know the address, Hachi says to check `base_url`, instead of saying that the model is old.
- Long chats go on with local models that want the user and the assistant to take turns, such as Gemma.
- An app that uses the OpenAI-compatible API can send a document or a tool result right before its question.
- When a model declines a message, Hachi also removes the facts that its tools had just saved from it.
- `hachi memory erase-forgotten` also erases messages of more than 50,000 characters, and requests to forget that the model declined.
- A new provider address never gets the headers or the key of the old one, whichever API route changes it.
- The model in `HACHI_MODEL` isn't saved any more when you change another setting in the web UI.
- When a content filter such as Azure's stops a message, Hachi says so and leaves the message out, and the chat goes on.
- A gateway that runs for weeks opens every new chat.
  Before, it refused new ones after 48 to 100 chats until you restarted it, and it kept the memory of every chat.
  Now the chats that were quiet the longest rest, and go on with your next message.
- Closing the newest chat no longer makes `/readiness`, and so the Docker health check, report that the gateway isn't ready.
- A chat that goes on after a restart no longer finds its own summary among your past conversations.
- A setting that you save while a task waits no longer makes the model forget what the task waits for.
- A long chat no longer ends for good at 2,000,000 tokens.
  Hachi counts them since your last message, and says that another message goes on.
- On a full disk, an answer that couldn't be saved says so, and a setting that couldn't be saved names the cause.
- A task that goes on in a resting chat, or after a restart, shows its progress there, and you can stop it.
  If you delete the chat in the meantime, nothing of the task stays on the disk.
- A setting that you save while a resting chat opens again no longer makes that chat start with an empty conversation.
- After a restart, a long chat still knows how it began, and not only its last 40 messages.
- The spending report of a chat that rests, or that a restart ended, shows what this chat has cost, and not another one.
- With Ollama, a saved setting no longer waits until the model is loaded.
- A task that waited is no longer lost when every open chat is busy at that moment.
  It goes on as soon as one of them is quiet.
- `GET /spend?session_id=...` answers only a token that may use the chat.
- A chat that opens at the moment in which you save a stricter permission tier, or another setting, gets the new one.
- A scheduled run that waits for an approval or a time goes on with its own task only.
  Its answer goes where the schedule sends its results.
- You can stop a scheduled run in its conversation, and a conversation that you delete during a run stays deleted.
- Hachi no longer crashes when a chat ends while another request reads the list of chats.
- A chat that you open while many others work always belongs to you.
  Sometimes it answered every message with `unknown_session`.
- Deleting a conversation also removes its summary from the logs of chats that recalled it.
  Chats go on without a pause while `hachi session clean` deletes many conversations.
- The Review page says how many earlier messages and chats an answer recalled, instead of showing their ids.
- The session spending cap counts everything that a scheduled run did before it waited, instead of starting again at each wake.
- A scheduled run that a stop, a cap, or a failed call cut off knows at its next attempt what it had already done.
- Deleting a conversation with its facts also removes them from the logs of chats that recalled them.
- A task that waits for a free place is no longer listed as running, and a resumed task is listed while it runs.
- A schedule that you delete while its run starts, and a background job that Hachi gave up, no longer look as if they were still running.
- A conversation that you delete during `hachi schedule run-now` or `run-due` stays deleted.
- A chat saves its messages again after another program has locked the database for a while.
- A running gateway shows the restored chats after `hachi restore`.
- A stricter tier also applies to a scheduled run that is just starting, and Hachi says so when an open chat couldn't take it over.
  The same holds for a folder or a command that you remove, and saving the change again reaches that chat.
- The cleanup of empty chats no longer deletes one that is open.
- A chat that is opening gets a tool server that you add, turn off, or delete at that moment.
- `hachi run --resume` keeps the conversation when a setting is saved at the same time.
- Canceling a task that is working now stops the model too.
- Spending caps now also hold when a paid model stands in for one without a known price, such as a local one.
- A key that you type for a server of your own is saved under a name with its address, and no longer replaces or deletes your `OPENAI_API_KEY`.
- The Test button checks the server that chats use, also when `OPENAI_BASE_URL` names it.
- An answer keeps its text when it has unusual line separators in it, and a key that a server repeats in an error is never shown.
- Tools without arguments, and several tool calls at once, work with more model servers.
- A task that waits for a time goes on after the next start of Hachi, even if Hachi was killed or the disk was full just as the task began to wait.
- If Hachi can't save a task that waits, the answer says that the task won't go on by itself.
- The notice of a task that waits for a time says when Hachi goes on by itself, instead of asking you to reply 'continue'.
- The web UI's editor no longer overwrites a file that changed since you opened it.
- A change of the permissions in the web UI's editor applies to open chats too.
- Erasing a message also erases what its sub-agents were asked and answered.
- Erasing a message also erases why its task waits, and the task still goes on.
- `hachi permissions --block` and `--allow` change the section that Hachi reads, also if another section has a line with the same name.
- Removing an allowed folder also works with other capitalization, if the disk treats both names as one folder.
- If a change of the permissions doesn't reach an open chat, the web UI says that instead of "Nothing was changed", and shows what is saved.
- A task that waits for something the model names in an odd way, such as a number, no longer loses your message.
- A stricter tier that you save in `settings.toml` in the web UI's editor applies to open chats too.
- A canceled task can't begin to wait again.
- The web UI's editor doesn't save a `settings.toml` that Hachi can't use, and names the mistake.
- Hachi changes a part of a file with the new tool `edit_file`, without writing the rest of it again.
  Small changes no longer lose other lines, and long files can be changed too.
- A reminder that you ask for in a chat runs at that hour on your clock, and not in UTC.
  Schedules that you made earlier keep their hour, and the lists of routines mark a time that is in UTC.
- Models of every provider can look at a picture, and not only Claude.
  With a model that can't read pictures, Hachi says so.
- Hachi follows the `TZ` variable, so a container needs no extra setting for its time zone.
- When a part of Hachi isn't installed, the answer names the command for your installation, and the model no longer tries to install it.
- The agent finds its optional tools more often, for example to list your reminders or the MCP servers that are set up.
- When your model provider allows only some requests per minute, Hachi waits for up to a minute and goes on, and Stop ends the wait.
- A chat says which spending cap variable has a mistake, instead of "Internal server error".
- On a computer without a keychain, `hachi set` and `hachi secrets --set` say how to save keys, instead of a traceback.
- In the skill editor, Reject takes a change back if it reached the file before an error.
- Hachi can count, sum, sort, and filter what is in a text, CSV, or Excel file with the new tool `query_file`.
  Before, the model did that in its head, and the figures were often wrong.
- A chat goes on after its model's provider refuses a picture, in whatever way the provider says so.
  If the provider takes only one picture at a time, the model sees the newest one.
- On Windows, and with a `TZ` that is a rule or a file, reminders and calendar events keep the right hour when summer time begins or ends.
- A key that can't be saved now says why in the web form, in Telegram setup, and with a wrong `HACHI_SECRET_PASSPHRASE`.
  Answers over HTTP no longer include the path of the `.env` file.
- You can delete a key without a keychain, or without a passphrase on a computer with a keychain.
  A delete that fails now says so and exits with status 1.
- A turn waits for an overloaded Claude server at least as long as before, unless that would take more than about a minute.
- With a list of models, a Stop ends every wait, and a second model that is down or refuses its key no longer ends the wait for the first.
- The waits for one model call take about a minute at most.
  When a wait doesn't fit in the turn's time, the answer names the provider's limit.
- `/v1/chat/completions` tells a client not to repeat a request after Hachi has waited for a rate limit, or for as long as the provider asked.
- Asked for a Word document, a PDF, or an Excel file, Hachi now saves a web page or a CSV file that Word, a browser, or Excel opens, and says so.
  Before, it tried one program after the other until it reached its token limit.
- `write_file` and `edit_file` no longer replace a document or a picture with plain text.
- Hachi sorts, filters, cleans, and converts tables and lists of any length itself, and every value that you don't ask to change stays as it was.
  Before, the model wrote the rows again itself, and could lose some.
- A date in an Excel file no longer ends with `00:00:00` when Hachi reads it.
- Deleting a key also removes older copies of it from the keychain, the encrypted file, and Hachi's own `.env`.
  If one of them can't be opened, the answer names it and says what to do.
  Before, `hachi unset` said "Removed" while an older copy stayed.
- A key that the provider refused during setup no longer comes back from the keychain.
- `hachi get` says that the keychain is locked, instead of "[not set]" for a key in it.
- The note after `hachi unset` no longer blames the shell for a line in Hachi's own `.env`, and it names the `.env` file of the current folder.
- Removing a provider or a connector's key in the web UI says so when Hachi can't delete the key, instead of reporting success.
  The provider stays until its key is deleted.
- Hachi can compare, join, and put together several files of a folder in one step, such as the tables of two months, without writing the rows again.
- A picture that the model has already seen stays in the chat when the provider's server fails for a while.
  Before, two failures in a row could replace it with a note that the provider refused it.
- One picture that the provider can't read no longer limits the chat to one picture at a time.
- The note about a picture that the provider refused says why.
- When a model refuses a picture, the next model of your list looks at it before one answers without it.
  Before, a fallback model or a second `vision` model that reads pictures wasn't asked.
- `view_image` says why the vision model refused an image, instead of returning an answer from a model that didn't see it.
- When Claude's server reports an overload or a limit after it has opened its answer, Hachi tries again.
  Before, the turn failed at once.
- A second model with a bad key or a long limit no longer ends a turn that the first model can still answer after a short wait.
- `view_image` waits about a minute at most for a limited vision model, and a Stop ends the wait.
  Before, it could wait for 6 minutes.
- With a time zone rule without dates, such as `TZ=CET-1CEST`, Hachi keeps the summer time.
- When a passage occurs more than once, a second try at an edit no longer deletes the lines around it.
- Hachi no longer promises a reminder that it only wrote into its memory.
- Hachi cancels a reminder without a question about sending data.
- If the model's thinking uses up its output limit, Hachi asks it once more instead of ending the turn without an answer.
- With a list of models, a limit of one that lasts for hours no longer ends the turn when another one failed only for a moment.
- Hachi no longer remembers a reminder as a habit of yours, so canceling or moving it in a later chat changes the reminder itself.
- When you ask Hachi to forget something, a second copy of it goes too, and Hachi looks at everything else from the same message, so the next chat doesn't know it any more.
- Forgetting one thing no longer also removes other facts from the same message, for example an allergy that you mentioned beside a phone number.
- A reminder such as "one week before 1 March" comes on the right day more often, because Hachi tells the model how far apart the two dates are, and it refuses a time that is over.
- In tables, Hachi sorts, compares, and adds up amounts such as `1,200.50 €`, `1.200,50`, and `(300)` by their value.
- `hachi memory forget` names the facts from the same message that are still saved.
- What you ask Hachi to forget no longer comes back in a later chat when no fact about it was saved, or when it was saved twice.
- In tables, Hachi sorts, compares, and adds up amounts with a unit, such as `1,200 km` and `90 min`, and converts `500 g` and `2 kg` where they are in one column.
- Forgetting a fact no longer takes back messages and facts that only have a similar word, such as "vacation" for "cat", or that say the opposite in the same words.
- A reminder that you move no longer stays at its old time too.
- In tables, Hachi sorts and compares dates such as `28.02.2026`, `2/28/2026`, and `28 Feb 2026` by the day, and asks which day `3/4/2026` is if the file doesn't tell.
- After you make Hachi forget something, an earlier answer that said it in other words no longer brings it back, and Hachi checks past messages that may say it too.
- A fact that you tell Hachi is saved once, no longer in two wordings.
- A fact about someone whose name you didn't give goes to a file such as `people/sister.og`, no longer to `people/the.og`.
- If files can't be deleted, the model no longer refuses to delete a reminder or a memory.
- In the menus of the setup, an arrow key is no longer lost on a busy computer.
- An answer that begins with words such as `[CANCELLED]` or `[INCOMPLETE]` is an answer like any other, not a stopped task.
- The plain terminal chat (`hachi run --repl`) says why an answer stopped and what to do, instead of printing a marker such as `[INCOMPLETE]`.
- Commands refuse values that can't work instead of saving them: `hachi config-set` an empty model, 0 tokens, or something that isn't an address, `hachi schedule add` an unknown or incomplete delivery, `hachi setup` an unknown tier, and `hachi set` an empty value.
- Saving a setting or closing the chat while a resumed task runs no longer leaves the old tool servers running, and a closed chat gets its digest.
- A resumed task that something cut off, such as a stop, a spending cap, a failed model call, or a crash, waits again, and the web UI says why.
  You can wake it once more, and the model then checks what is already done.
  Before, such a task stayed `running` for good, or counted as completed or failed, and couldn't be woken again.
- A task that waits in a chat you closed can't be woken any more: the wake is refused with a reason and the task is cancelled, instead of running where nobody can read it.
- Deleting a chat while its resumed task runs deletes that task too, with the reason that the model gave for it.
- With two Hachi open on one computer, such as `hachi serve` and the terminal chat, the one that has the chat open carries on its resumed task.
  Before, the other one could do it, so the chat didn't know about it, or `hachi run --repl` could make the wake have no effect.
- A task that waits for a time goes on by itself at that time while `hachi serve`, the web app, or the terminal app is open, and otherwise at their next start.
  Before, it waited until you woke it.

## 0.4.1 - 2026-12-25

### Added

- The web UI shows the running Hachi version in the sidebar.
- You can copy a sent message, edit it, and rewind the conversation to that turn.
- Home combines the conversation with Hachi's activity panel, and the phone layout adds an activity sheet and recent conversations in the menu.
- Uploaded files report a `scan_status`, and `files.scan_hook` chooses `noop`, `clamav`, or `reject`.
- `github.og` covers every native GitHub tool, including the approval flow and handling untrusted text.
- ADR-0011 defines the schema for durable action receipts, verification, undo tokens, and worker pack v2.
- The 0.4.0 product baseline records setup, eval, skill, memory, and gate measurements.

### Changed

- The web UI makes Home the single starting page in place of Today and Conversation, and `/conversation` redirects to Home.
- The message bar has one Send button that becomes Stop while Hachi replies, and the activity panel slides in and out.
- The full test suite runs in parallel with bounded pytest-xdist workers in CI and `scripts/preflight.py`.
- CI checks a clean-home first run on Ubuntu, macOS, and Windows.
- Terminal commands receive an allowlisted environment instead of the full host environment.
- Windows daemon tasks wrap the command in `cmd.exe /s /c`, and the restart interval is at least one minute.
- Gateway sessions use `RegistryApprover`, honor `permissions.ask_before`, and sync a changed tier back to `device-permissions.og`.
- File routes enforce per-caller ownership isolation and use one SQLite connection per file lookup.
- POSIX menus fall back to numbered prompts when raw terminal mode cannot be enabled.

### Fixed

- Reopening a chat restores file attachment chips instead of showing the file text in the message.
- Scheduled tasks keep running after the first gateway session closes.
- Custom OpenAI-compatible endpoints can run without an API key across onboarding, `hachi doctor`, and gateway readiness checks.
- Tool arguments are checked against each tool's JSON Schema before the tool handler runs.
- MCP servers complete the SSE endpoint handshake, and colliding MCP tool names no longer replace built-in tools.
- Gateway sessions share one MCP pool, session store, and job queue, close their SQLite connections, evict idle sessions, coalesce concurrent retries, and offload blocking route work.
- Streaming retries handle unusable clients, fallback models, custom timeouts, and Anthropic HTTP 529, and vision image blocks survive message adaptation.
- Memory fact extraction and ObjectGraph hot reload keep restricted metadata out of responses and track the active vision client.
- The web UI shows a sign-in gate when the gateway token is missing, preserves provider 401 messages, and returns focus after closing the phone menu and activity sheet.

### Security

- Transcripts and JSON logs redact secrets before they are stored.
- Vision and community pack downloads, and remote MCP endpoints, connect to validated and pinned IPs and refuse redirects.
- `run_shell_script` checks its working directory and blocked commands, and the guided tier no longer allowlists `npm` and `npx` by default.
- MCP tool metadata and destructive calls are guarded, and MCP URL checks are offloaded from the event loop.

## 0.4.0 - 2026-12-23

### Added

- `hachi memory download-model` downloads the semantic memory embedding model on request and announces its size before starting.
- `memory.allow_embedding_download = true` lets semantic memory download the model on first use.
- The `memory` benchmark opts into the model download for its explicit `sqlite` run and prints a notice before starting.

### Changed

- Semantic memory keeps keyword search without downloading the about 90 MB embedding model until you opt in.
  When the model is missing, memory search logs one warning with the opt-in command and keeps keyword results for that provider.
- The web UI received a design and accessibility pass.
  Today's approval decisions reach the gateway.
  The footer reports a gateway outage instead of saying "connected".
  Choosing the light theme on a dark OS resets state colors.
  Tall dialogs and the phone drawer scroll and fit a phone, and backdrop clicks no longer discard a half-filled MCP server form.
  Switches show focus rings and toggle from their whole row labels, arrow keys move selection with focus, and dialogs and drawers return focus to the control that opened them.
  The command palette returns focus when it closes, the shell has a skip link, and the phone drawer closes from its button or Escape.
  Every sidebar link fits an 800px-tall window, and the leash prompt, Work rows, voice status, and reconnecting notice fit a 375px screen.
  Past sessions open as read-only history without replacing the live transcript, and conversation status, starter buttons, and scroll state match the active session.
  The pixel dog replaces the geometric mark in the app chrome, and connector and provider logos keep their labels and bounds.
- Decline all on the leash screen now needs a second click.
- Today's header says "Hachi is blocked and needs you" while an approval waits, and Today's spend appears in the sidebar budget widget instead of the footer.
- A 503 the gateway sends itself shows the gateway's message in chat instead of the reconnecting notice.
- The design system color tokens, component guide, compiled bundle, and manifest match the updated web UI.
- Gateway stream, session, cleanup, permission, and runtime routes offload blocking SQLite, keyring, TOML, and control-plane work off the event loop, so concurrent sessions stay responsive.
- The release guide matches the publish workflow, and the backend API gap page is marked historical.

### Fixed

- The first-run key prompt offers every provider that `hachi quickstart` does except a custom endpoint, and points to `hachi quickstart` for the rest.
- Switching provider from the first-run key prompt configures the provider you pick, even when another provider's key is in the environment.
- Switching provider from the first-run key prompt drops the previous provider's endpoint, headers, and key reference, so the new key cannot go to the old endpoint.
- `hachi secrets --set NAME=VALUE` stores the value without prompting or needing a terminal.
  In a non-interactive session, `hachi secrets --set NAME` explains the inline form instead of failing at a missing prompt.
- Built-in provider kinds fall back to their default API key environment variable or saved key when `api_key_env` and `api_key_ref` are unset.
  Custom endpoints still do not receive the key.

### Security

- WhatsApp webhook requests verify Meta and Twilio signatures and fail closed on unsigned requests, empty verification tokens, empty allowlists, and malformed or oversized bodies.
- Terminal commands check the working directory and every path operand against allowed and blocked paths, including `cwd` overrides, `git` directory flags, and delete subcommands.
- Provider probes reuse a saved key only for its configured server, and outbound gateway, webhook, REST, and voice requests connect to validated IPs in deterministic order with TLS hostname checks.
- Documented the accepted Pillow CVE-2026-137940 advisory while no fixed release exists.

## 0.3.0 - 2026-12-22

### Added

- The installers show one progress line with the download percentage and size, and print the full output only when a step fails.
- The first `hachi` on a terminal runs the guided setup when no provider is set up.
- GitHub and GitLab integrations read repositories, files, and pull or merge requests.
  GitHub also has write tools, and each one asks for approval first.
  `docs/guides/github-integration.md` explains the setup.
- Bundled skills look up package details for Go modules, Hex, and RubyGems.
- A request to wake a run goes through a durable job queue, so it survives a restart.
- The web UI has provider logos and its own favicon.

### Changed

- `hachi quickstart` shows one step at a time on its own screen and asks only for a provider and a key.
  Guided access and no spending limit are the starting values, and you can change both on the last screen before your settings are saved.
- The key prompt in `hachi quickstart` shows a dot for each character and a count, so you can tell that a paste arrived.
- `hachi serve` prints one short line for each message, tool, and error, and writes the full log to `gateway.log`.
  It also says where the access token is saved instead of printing the token.
- An MCP server that the agent adds starts only in the unrestricted tier or after you allow it in `[mcp_servers] allowed_servers`.
- A saved key is used only for its own provider and address.
  If you use a custom endpoint with a key saved by 0.2.3, enter the key again with `hachi quickstart`.
- An installed Ollama no longer replaces the recommended provider as the preselected choice.

### Fixed

- Choosing no spending limit in `hachi quickstart` removes a limit saved earlier.
- Hachi no longer reports every bundled skill as a node ID collision when a session starts.
- Skills that Hachi learns are saved in your skills folder instead of the installed package, where an upgrade removed them.
- A key that setup saved in the system keyring works after you close the terminal you ran setup in.
- Ctrl+C stops `hachi serve` and `hachi gateway` at once on Windows, instead of after up to a minute.
- Switching provider in setup no longer keeps the old provider's key name and server address, which could send its key to the new server.
- Changing a provider's address in the web settings asks for its key again instead of sending the saved key to the new server.
- Setup prompts no longer end with an empty `()`.
- Gemini tool calls keep the data that Gemini needs on the next turn.
- A model id such as `openai/gpt-4o-mini` stays on the gateway you configured, such as OpenRouter.
- The agent stops when it repeats the same tool call or a tool runs too long, and a sub-agent that times out no longer holds up its caller.
- Memory writes that happen at the same time no longer overwrite each other, and a failed edit keeps the saved fact.
- Restoring a backup removes leftover SQLite files that could bring back old data.
- Recovering the job queue no longer releases jobs that are still running.
- File uploads are no longer held in memory twice, and an interrupted upload leaves nothing behind.
- The session store opens again right after a crash on Windows.
- The preview of `hachi session clean` counts every session it would remove.

### Security

- Sessions keep their owner across restarts, and reading a session's messages checks the owner.
- `browser_screenshot`, terminal commands, file downloads, and blob storage follow the allowed and blocked paths.
- Skill packs can no longer write or delete files outside their own folder through a crafted name, path, or link.
- Invalid gateway limits and timeouts fall back to safe values instead of blocking the server.

## 0.2.3 - 2026-12-17

### Fixed

- The gateway app factory fails closed when no auth token is configured, and tests and OpenAPI export opt in explicitly.
- Provider settings allow switching the provider kind and model after onboarding, including Gemini models.
- Search fallback status reports Tavily when it is active instead of always reporting the Playwright fallback.
- Authoring keeps space below the `.og` explainer banner and wraps long source error text on phones.
- Settings buttons show their hover and active states again.
- The Dictate menu names Hachi instead of speaking as "I".
- TypeScript build info files are ignored by Git.

## 0.2.2 - 2026-12-13

### Added

- `hachi upgrade` upgrades the installed package with the manager that installed it: `uv`, `pipx`, or `pip`.

## 0.2.1 - 2026-12-13

### Added

- Windows subprocess execution uses Job Objects to contain child processes and clean them up on exit.
- The ObjectGraph tree groups nodes by kind.

### Fixed

- The PowerShell installer handles native command stderr, forces `uv tool install`, and locates the installed launcher directly on disk instead of falling back to a source clone.
- Prompt routing errors surface clear messages and headers, and the web UI recovers from gateway auth failures during prompts.
- TUI chat send and streaming work reliably end to end.
- Memory fact round-trips stay isolated across layers and sessions.
- Subprocess containment, HTTP exception responses, Telegram allowlist enforcement, REST secret HTTPS checks, and Windows occupied-port detection behave consistently.
- Web UI polish across the Home, Conversation, Review, Authoring, Spend, and ObjectGraph screens, including pending attachments, hover states, keyboard navigation, and legend wrapping.

## 0.2.0 - 2026-12-08

### Added

- The published wheel bundles the built web UI at `hachi/webui/dist`, so `hachi serve` works from a PyPI install without Node or a source checkout.
- `hachi serve --open` opens the web UI in your browser once the gateway answers readiness, and the guided setup hands off to it.
- `hachi serve` hands the gateway bearer token to the web UI in the URL fragment, and the page keeps it in `sessionStorage` for the tab and removes it from the address bar, so the UI can call protected routes without a proxy injecting the header.
- The web UI calls the gateway through the `/api` prefix under `hachi serve`: the gateway strips it in-process, as the Vite dev and nginx proxies do.
- `HACHI_NO_BROWSER=1` keeps the browser closed: `hachi serve --open` and the quickstart hand-off print the URL and keep serving.
- On the `sqlite` and `fts5_only` memory backends, the Memory screen lists the user profile, Hachi's directives, and the workspace facts from the memory files.
- On the `sqlite` and `fts5_only` memory backends, the user profile tools, `/remember`, and the memory API save to and delete from `profile.og`, `agent.og`, and the other memory files, with a limit of 25 facts per profile.
- On the `sqlite` and `fts5_only` memory backends, each turn starts with the user's profile, the agent's directives, and the newest facts from the memory files.
- A `sqlite` memory backend, the default, that keeps vectors with `sqlite-vec` next to the keyword index over the `.og` memory files.
- A memory recall benchmark (`uv run python -m benchmarks.memory_bench`) that scores each memory backend on 60 facts and 45 queries.
- A writing style guide in `docs/style-guide.md`, checked on every commit and in CI, where a finding now blocks the change.
- `pre-commit` hooks for writing style, commit messages, and ruff.
- Pull request checks for the title, the description, a linked issue, and commit messages.
- A policy for AI-assisted contributions in `CONTRIBUTING.md`.
- CI scans every tracked file for committed credentials and fails the build on a match.
- A docstring layout check (Google style) for files a change touches under `src/`.
- `scripts/check_standard.py` checks each change against the code standard's ratchet (size, complexity, added ruff rules, environment reads, and strict typing) in pre-commit, preflight, and CI.
- CI runs the Python test suite again, on Linux, with a coverage floor, and runs the frontend tests.
- Biome lints and formats the web UI, and `scripts/check_standard.py` fails on new frontend lint findings.
- `read_env` in `hachi.core.config` for reading one environment variable outside the settings models.
- A code standard in `docs/engineering/` for structure, Python, TypeScript, the gateway API, and tests, with ADRs that lock the tech stack, keep the engine synchronous, and version the gateway API.

### Changed

- The last step of `hachi quickstart` offers "Open web UI" first and defaults to it when a build exists.
  With no build it offers "Start Hachi TUI now" first, so a new install never points the browser at a URL that serves nothing.
- Semantic memory runs on SQLite: `memory.backend` defaults to `sqlite`, which needs the `memory` extra (`pip install 'hachi-og[memory]'`, or `uv sync --extra memory`).
  Without it, Hachi uses keyword search over the `.og` memory files, and `hachi doctor` says so.
  A settings file that still names `chroma` reads as `sqlite`.
- Skills are ranked by keyword search only.
- `CODEOWNERS` lists owners by area (core, the `.og` engine, the gateway, the web UI, CI and tooling, and the standard), so assigning an area is a one-line change.
- The session start hook reminds coding agents of the code standard and the command that checks it.
- `AGENTS.md` is now the main rules file for coding agents, and `CLAUDE.md` imports it.
- The architecture overview moved from `ARCHITECTURE.md` to `docs/architecture/README.md`.
- The code of conduct is now Contributor Covenant 3.0.
- The root docs were rewritten to follow the style guide, and claims were checked against the code.

### Fixed

- `hachi serve` waits for the gateway to answer readiness with a configurable 30 second budget, and reports an occupied port as its own error instead of a five second timeout.
- Under `hachi serve`, every call the web UI made to `/api/<route>` answers from the gateway instead of 404, and a missing API route answers 404 instead of the web app.
- The TUI opens on the chat with a focused composer and starter prompts at 80x24, instead of a dashboard with no text box and a demo transcript.
- Pasting an API key in `hachi quickstart` no longer waits on a locked macOS Keychain: the key is checked with the provider first, the keychain write is bounded, a store that does not answer falls back to the `0600` `config_dir/.env` file, and `HACHI_SECRET_STORE=dotenv` skips the keychain entirely.
- Without the `memory` extra, `/remember` and `POST /memory/facts` save to the memory files, `/remember` says so when a save fails, and the recall endpoint searches the memory files.
- `hachi backup` and `hachi restore` cover the memory files and the memory records; before, a backup held no long-term memory on the default backend.
- Without the `memory` extra, Hachi saves facts from conversations to the `.og` memory files and recalls them in later turns; before, it did neither.
- Without the `memory` extra, keyword memory search finds facts for natural questions; recall at 1 on the memory benchmark rose from 0.29 to 0.71.
- Validating a routing change (`POST /config/routing/validate`) reports when a capability is routed to a much pricier model than the default.
- Waking a durable run no longer logs a job queue failure on every call.
- The strict mypy gate checks types across Hachi's own modules; before, it read every `hachi` import as untyped.
- On Python 3.11, the setup wizard's arrow-key menu works instead of falling back to the numbered prompt, and the terminal is restored afterward.
- `hachi skill new` prints the created path on one line, so it can be copied.
- QA report file names keep the timezone of the time they were generated for.
- Garbled text in the TUI's schedule rows and the web UI's voice settings panel.
- Empty values now show the same marker in the CLI, the TUI, and the web UI.
- On Windows, unknown API paths return 404 instead of the web app.
- On Windows, the test suite no longer writes to an installed Hachi's settings, permissions, sessions, or memory.
- Recent jobs and interactions list newest first even when their timestamps are equal.

### Removed

- ChromaDB (ADR-0010): the `chroma` memory backend and its vault, the `memory.graph`, `memory.core_memory_max_entries`, and `memory.decay_half_life_days` settings, and the `chromadb` package.
  Facts in a ChromaDB vault aren't copied to the memory files.
- The `search_attachments` tool and its index.
- Internal audit, strategy, and planning documents.
- The old `TOKOBOROS_*` environment variables are no longer read.
  Rename any you still set to their `HACHI_*` names, such as `HACHI_SMTP_USER`.
