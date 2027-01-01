# Configuration reference

Hachi reads configuration from four layers, lowest to highest precedence:

1. Built-in defaults
2. `settings.toml` in your Hachi config folder, such as `~/.config/hachi/settings.toml`
3. Environment variables, the `.env` file of a [project that you trust](#project-env-files), and the `.env` file in your Hachi config folder
4. CLI flags

Run `hachi doctor` to see the resolved paths.
Use [`settings.example.toml`](../../settings.example.toml) (repo root) as a fully-commented starting template.
Copy it, and never commit the real file.

- [Part 1: `settings.toml`](#part-1-settingstoml) covers every file key, the authority model, and the safety checks.
- [Part 2: Environment variables & operations](#part-2-environment-variables--operations) covers every variable the code reads, Windows secret-setting, and the always-on daemon.

# Part 1: `settings.toml`

## File location

Hachi reads one settings file: `~/.config/hachi/settings.toml` on Linux and macOS, or `%APPDATA%\hachi\settings.toml` on Windows.
It overrides the built-in defaults.
Environment variables and `.env` files override the file, and CLI flags override everything.

Hachi doesn't read a `.hachi/settings.toml` in a project folder.
It loads a `.env` file in the folder where you start it only if you trust that folder.

`.gitignore` lists the file.
Use `settings.example.toml` (repo root) as a template: copy and rename it, and never commit the real file.

## Project `.env` files

A `.env` file can name another address for your provider, or a proxy.
Your chats and your API key then go to that server.
So Hachi doesn't load the `.env` file of a folder until you trust the folder, and says so in one line when you start it there.

```bash
cd ~/projects/website
hachi trust add              # shows the names of the variables in .env, and asks
hachi trust list             # the folders that you trust
hachi trust remove           # stops trusting the current folder, or the one that you name
```

`hachi trust add` never shows a value.
It marks the variables that can let your chats and keys go somewhere else, such as an address or a proxy, but one without a mark can matter too.
With an API key of somebody else, for example, your chats go through that person's account.
If you didn't write the file, read it before you trust it.

- Trust is for one folder, not for the folders above or inside it.
- Trust ends when the file changes in any way.
  Run `hachi trust add` again after you edit it, or after an update of the project changed it.
- Hachi keeps the list in `trusted-folders.json` in its config folder, with a hash of each file.
- A project's file can't set `HOME`, `XDG_CONFIG_HOME`, or another variable that says where Hachi's own folders are, and it can't set `HACHI_DISABLE_DOTENV_AUTOLOAD`.
  Hachi ignores such a line, also in a trusted folder.
- When a variable is set in more than one place, the environment of the process wins, then the trusted project's file, then the `.env` file in your Hachi config folder.
  Hachi always loads the last one.

In a script, `hachi trust add --yes` doesn't ask.
For a container, a CI job, or a service, set the variables in its environment instead.

Set `HACHI_DISABLE_DOTENV_AUTOLOAD=1` to load neither file at the start.

## Automatic setup

`hachi serve`, `hachi gateway`, and the terminal UI set up a provider by themselves only while no settings file names one.
They use the first provider whose API key is in the environment, or Ollama when its server runs and has a model, and keep everything else in the file.
With neither, `hachi` in a terminal runs the guided setup.

Once `settings.toml` has a `[provider]` section, a start never changes it.
If its API key is missing, Hachi names the key and stops, or asks for it in a terminal.
If the file has a syntax error or an invalid value, Hachi prints the problem and stops without changing the file.

## Authority model

`settings.toml` is a read-only authority file from the agent's perspective.

- The agent reads config via `load_effective_config()` at session boot.
- The agent may call `write_global_config()` indirectly (via the settings UI or `hachi config-set`) but only for non-sensitive keys.
  It does not have direct filesystem write access to the config directory through its tool registry.
- `PermissionGate` enforces the tier, paths, and command rules declared here before any OS operation runs.
  The agent cannot override this at runtime.

## World-writable permission check

On POSIX (Linux / macOS), the config loader calls `stat()` on `settings.toml` and warns if the file mode has the world-write bit set (`mode & 0o002`).

```
SECURITY: settings file /home/user/.config/hachi/settings.toml is world-writable
(mode 0o646). An unprivileged process could tamper with agent configuration.
Fix with: chmod o-w "/home/user/.config/hachi/settings.toml"
```

Set `HACHI_CONFIG_STRICT=1` in the environment to make this a hard error (raises `PermissionError` and aborts config load).

On Windows, ACL-based permissions are used and this check is skipped silently.

## Strict mode

Setting the environment variable `HACHI_CONFIG_STRICT=1` (or passing `strict=True` to `load_effective_config()`) switches from warning-mode to abort-mode for:

- World-writable `settings.toml` (raises `PermissionError`).
- Malformed TOML in the primary settings file (re-raises `tomllib.TOMLDecodeError`).
- Unknown keys, at the top level or inside a section (raises `ValueError` listing them).

Strict mode is recommended for CI and production deployments.

## Unknown-key validation

The loader compares every key in the parsed TOML with the fields declared on `ResolvedConfig`, at the top level and inside each section.
Names that you choose yourself, such as `[providers.<name>]`, headers, and `[mcp_servers.<name>]`, aren't checked.
Hachi ignores an unknown key, logs a warning, and starts, because an older or newer version may have written it:

```
settings file /home/user/.config/hachi/settings.toml contains unknown top-level key(s) and key(s) inside a section. Hachi ignores them.
  limits.max_sesion_cost_usd: Did you mean limits.max_session_cost_usd?
  limitz: Did you mean limits?
Run hachi config-validate to check the file.
```

Under `HACHI_CONFIG_STRICT=1` this is a hard error.

`hachi config-validate` reports each unknown key and each bad value with the file, the key, and a suggestion, and exits with status 1.
With `--json`, each of these problems has the fields `file`, `key`, and `suggestion`.

## Key reference

The authoritative list of keys and their defaults is in `settings.example.toml` at the repository root.
Below is a compact summary by section.

### [meta]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `config_version` | int | `1` | Schema version for forward-compat checks |
| `imported_from_legacy` | bool | `false` | Set by migration wizard; do not edit |

### [provider]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `kind` | str | `"anthropic"` | LLM backend selector |
| `model` | str | `"claude-haiku-5-5"` | Model id sent to the provider |
| `base_url` | str\|null | `null` | Base URL of the provider's server, such as a proxy. It needs its own key |
| `api_key_env` | str\|null | `null` | [SENSITIVE] Env var holding the API key. It wins over the provider's usual variable |
| `api_key_ref` | str\|null | `null` | [SENSITIVE] Secret-store reference |
| `allowed_models` | list[str] | `[]` | Allowlist; empty = no restriction |
| `headers` | dict[str,str] | `{}` | [SENSITIVE] Extra HTTP headers |
| `stream_usage` | bool | `true` | Ask an OpenAI-compatible server for the token count of a streamed reply. Spending caps need it, so turn it off only when the server rejects the request |

### [providers.\<name\>]

Named additional providers for multi-model routing.
They take the same fields as `[provider]`.

Hachi sends chat, images, and sub-agent tasks only to `[provider]` and to the providers you name here.
An API key in the environment doesn't add a provider.
Only when no provider is set does Hachi pick one from the keys it finds.

### [agent]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `name` | str | `""` | Display name in TUI/web |
| `persona` | str | `""` | System-prompt persona prefix |
| `max_tokens` | int | `8192` | Max tokens per generated turn, including the model's thinking |
| `temperature` | float | `0.0` | No effect: every model uses its own default |

### [locale]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `timezone` | str\|null | `null` | IANA zone for calendar times and `"local"` schedules (e.g. `"Asia/Kolkata"`); `null` = resolve from the host |

`[locale] timezone` is the user-facing timezone setting.
It is consumed by the shared resolver in `hachi.core.config` (see [Timezones](#timezones)).
Google Calendar embeds it as the event `timeZone`, and it is what a `timezone = "local"` cron schedule is evaluated in.
An invalid name is ignored (the host is used) rather than propagated to an API.
`HACHI_TIMEZONE` overrides it.

### [permissions]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `tier` | str | `"guided"` | PermissionGate enforcement level |

`tier` choices: `"sandbox"` (read-only), `"guided"` (works in the allowed folders, asks before risky actions), `"unrestricted"` (asks only before what `[permissions.ask_before]` covers).

In the `"sandbox"` tier, Hachi reads files in the allowed folders, searches the web, uses its skills, and reads from the accounts you connected.
It still saves what it learns to its own memory.
It can't change files, send messages, or change skills, schedules, or settings, and it doesn't ask you to approve such a change.
It also can't use tools from MCP servers, or skill tools that send anything other than a `GET` request, because Hachi can't tell what those change.
The tier decides this even when `device-permissions.og` says `allow_write=true`.
If you turn on the terminal in that file, only commands that read can run, such as `cat`, `find`, and `git log`.

The `"sandbox"` tier isn't offline.
A web address can carry data out, so text that Hachi read in a file can leave your computer in a search, in the address of a page it opens, or in a `GET` request.
Keep files that must stay private out of the allowed folders.

When you choose a tier with `hachi config-set safety_tier`, `hachi permissions --tier`, setup, or either UI, Hachi saves it in both `settings.toml` and `device-permissions.og`.
A choice in a UI applies to open sessions too, once the turn that is running ends.
A scheduled run in progress also keeps the tier that it started with, so stop it if it shouldn't go on.
Every other choice applies to the next session.
The same goes for your folders and commands: a change in a UI, also in the editor of the web UI, applies to open sessions too.
A folder that you allow or block with `hachi permissions` in a terminal reaches an open chat only when you open the chat again or restart Hachi.

If you edit one of the two files by hand and they name different tiers, Hachi uses the stricter one, because it can't tell which one you meant.
`hachi doctor`, `hachi permissions`, and both UIs show the tier in force and which file says what.
To settle it, choose a tier again in one of the ways above.
A missing `device-permissions.og` counts as `"sandbox"`, and so does a file or a tier name that Hachi can't read.

When you change the tier, Hachi keeps the rules you set in `device-permissions.og`, such as your folders, commands, and comments.
Rules you didn't change get the new tier's defaults.
A folder that was blocked stays blocked in every tier, so after a change to `"unrestricted"` you may want to edit `blocked_paths`.
To start again with a new file, run `hachi permissions --reset`.

The file keeps each list on one line, separated by commas.
Hachi refuses to allow or block a folder whose name has a comma, a line break, or a space at one of its ends, because the file would name another folder then.
To block such a folder, block the one that contains it.

Hachi can run with a settings folder that it can't write to, such as a read-only mount, once the folder has all of its files.
A command or a page that has to save something there says that it can't.

In the `"guided"` tier, the web UI and the terminal UI ask you before Hachi runs a command that isn't on the allowed list, uses a path outside the allowed folders, deletes a file, or does something like sending an email.
They also ask about a command on the allowed list when this form of it isn't known to be safe.
For example, `git status`, `git commit`, and `npm ls` run right away, but Hachi asks about `npm run`, `npx`, `pip download`, `git clone`, `git push`, and `find -delete`, because they can run arbitrary code, delete files, or send data out.
It asks about `git commit` too when the repository has commit hooks.

You can allow the request once, allow it for the rest of the session, or deny it.
A request that nobody answers within 3 minutes is denied.

A command that matches `blocked_commands`, such as `rm -rf`, is never run without asking, and the request names the pattern.

No approval lifts the size limit, `allow_write=false`, or a disabled terminal.
If Hachi recognizes a blocked folder in the text of a command, it refuses the command for good, and no approval changes that.
It doesn't recognize every spelling, and what a program does after you approve it is up to that program: a script can put the name together from parts, and `grep -r` goes through every folder below the working folder, blocked ones included.
So read a request before you allow it, and be careful if the working folder contains a blocked one.
The same goes for a program that you add to `allowed_commands`, because Hachi then runs it without asking.
If you block a folder inside an allowed one, `find` and `tree` don't run on the allowed folder, and Hachi searches it with its own file search, which leaves the blocked folder out.

A Git repository keeps copies of its files, so a blocked folder is harder to close there.
If Hachi finds one in a repository, only simple forms of `git status`, `git log`, `git add`, `git commit`, `git branch`, and `git tag` run, and no approval adds others.
`git add` and `git commit` don't take `-A`, `-a`, a pattern, or a folder that contains the blocked one, so they have to name the files instead.
Use your own terminal for `git diff`, `git push`, `git pull`, `git switch`, and `git merge`, and for a commit if the repository has hooks or unusual settings.

This lowers the risk that Hachi reads such a file, but it's no guarantee.
The names of the files stay visible, and a clone, a remote, a linked working folder, or a copy of the `.git` folder can hold their text in a place that isn't blocked.
To keep a file from Hachi, keep it out of the repository, or block the whole repository and its copies.
In the `"unrestricted"` tier, these rules for Git don't apply.

`hachi run "..."`, schedules, sub-agents, channels, and the OpenAI-compatible API have nobody to ask, so Hachi refuses there right away.

#### [permissions.ask_before]

These settings add to what the tier asks about, in the `"guided"` and the `"unrestricted"` tier.
The `"sandbox"` tier refuses these actions anyway.
Turning one off allows nothing that the tier asks about or refuses.

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `spend_over_threshold` | bool | `true` | None yet. A task always stops at its [per-task cost cap](#limits). |
| `network_egress` | bool | `true` | Hachi asks before it sends something off your machine |
| `delete_files` | bool | `true` | Hachi asks before it deletes files |

Change one in the web UI, or with `hachi config-set permissions.ask_before.delete_files false`.
A change in the web UI applies to open sessions too, once the turn that is running ends.
When nobody can answer, such as in `hachi run`, a schedule, a sub-agent, a channel, or a task that goes on after a wait, Hachi refuses the action.
The refusal names the setting and this file, and `hachi schedule show <id>` shows it for a schedule's last runs.
To let a schedule send messages or delete files in the `"unrestricted"` tier, turn the setting off.

`network_egress` covers messages, email, calendar entries and other changes in the accounts you connected, filling in a web page, a schedule that posts to a webhook, and commands such as `curl -d`, `scp`, and `git push`.
It also covers every tool that Hachi doesn't know, such as one from an MCP server, unless the server marks the tool as read-only.
It doesn't cover opening a page, a web search, a `GET` request, or what Hachi sends to the model, search, speech, and memory services you set up.
A web address can carry data out, so this setting doesn't make Hachi offline.

`delete_files` covers commands such as `rm`, `find -delete`, and `git clean`, undoing the creation of a file, moving a Google Drive file to the trash, and MCP tools with a name such as `delete_file`.
It doesn't cover overwriting a file.

Hachi recognizes a command from its text and from the script files that it runs.
It can't tell what any other program does after it starts, such as `make clean` or a program that you built.

### [limits]

All values default to `null` (no cap).

| Key | Type | Effect |
|-----|------|--------|
| `max_daily_cost_usd` | float\|null | Calendar-day (UTC) spend cap in USD across all sessions |
| `max_session_cost_usd` | float\|null | Per-session cumulative spend cap in USD |
| `max_turn_cost_usd` | float\|null | Per-turn spend cap in USD |
| `max_session_tokens` | int\|null | Per-session token limit (input + output) |
| `max_turn_tokens` | int\|null | Per-turn token limit (input + output of every call in the turn) |

A cap must be a finite number of 0 or more, and a token cap must be a whole number.
0 means no cap.
Hachi doesn't start with any other cap, because it couldn't stop anything, and says which file or environment variable to fix.

Before each model call, Hachi adds the most that the call could use to what is already spent, and refuses the call if the total would cross a cap.
It does the same before it tries a failed call again and before it asks a fallback model.
The most a call could use is the prompt plus `agent.max_tokens` of output.
Sub-agents count toward the session, turn, and daily caps of the session that started them.

The cost of a call counts as soon as the call ends, in every chat and for every Hachi process on the computer, and on the UTC day on which the call ends.
Hachi can't know yet what a call costs that is still running somewhere else.
Chats and sub-agents that work at the same time can therefore pass a cap together, by at most one call each.

- A cap smaller than one call refuses every call.
  With the default `agent.max_tokens` of 8192, the first call of a session can use about 18,000 tokens, which is about $0.01 on `claude-haiku-5-5` and $0.27 on `claude-opus-4-8`.
  The refusal names the cap, what is spent, and the estimate.
  Raise the cap or lower `agent.max_tokens`, then start a new session.
- Without any cap, Hachi still stops a task that has used 2,000,000 tokens since your last message.
  Tokens that the provider read from its cache don't count.
  Send another message, such as "continue", to go on.
- A cost cap needs a model with a known price.
  Hachi counts any other model as $0 and warns once per session and model that the cost cap can't stop it.
  Set `max_session_tokens` or `max_turn_tokens` for that model instead.
  Local servers, such as Ollama, don't get the warning.
- Each call sends the conversation again, and all of it counts toward the token caps.
  A `max_turn_tokens` of 200000 is about 10 calls in one turn.
- The prompt size is an estimate, because only the provider can count tokens exactly.
  Hachi counts one token for every 2.5 bytes of text, which is slightly more than `claude-haiku-5-5` bills for English text and tool definitions.
  Text that is mostly numbers, hashes, or encoded data can use more tokens than the estimate.
- When a Stop, a time limit, or a broken connection ends a call early, the provider doesn't say what the call used in total, so Hachi counts an estimate.
  It covers the prompt and what had arrived of the answer: text, visible thinking, and the arguments of a tool call.
  It doesn't cover thinking that the model kept to itself, which some providers bill.
  Hachi uses the token counts that the server had already sent, or else those of the last call to the same model in this conversation whose counts it knows.
  It then counts the beginning that both prompts share at the price for cached tokens, if the provider has reported cached tokens before.
  Without such counts, it counts one token for every 2.5 bytes at the full price, which can be more than the bill.
- Each try whose answer had begun counts, also when a retry or a fallback model answers in the end.
  A try that got no answer counts only if you, the turn's time limit, or `routing.resilience.timeout_s` stopped it after the whole request was sent.
  A provider may not bill it, so the count can be more than the bill.
- An answer that Hachi has already paid for is returned even when it reaches a cap.
  The cap then stops the next call.
- Background calls count toward the daily cap, and Hachi checks the session and daily caps before each one.
  When a cap leaves no room, Hachi skips the call and logs which cap it was.
  The session then keeps a title made from your first message, the conversation is shortened without a summary, or the facts from that turn aren't saved to memory.
- Speech and images that a tool sends to another model count toward the session, turn, and daily caps.
  The microphone and read-aloud buttons in the web chat, skill changes, and `hachi session retitle` count toward the daily cap.
  Hachi estimates the length of a recording from its file size, except for WAV files.
  Speech from a model without a known price counts as $0, and no cap can stop it.

### [memory]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `enable_session_history` | bool | `true` | Has no effect. Hachi always saves conversations, because it needs them to resume a chat, to search, and for the web UI. To delete them, use `hachi session delete` or `hachi session clean` |
| `enable_semantic_memory` | bool | `true` | Set to `false` for keyword-only memory: `"sqlite"` then searches like `"fts5_only"` and never downloads the embedding model |
| `allow_embedding_download` | bool | `false` | Allow semantic memory to download the about 90 MB embedding model on first use. When false, keyword search stays active until you run `hachi memory download-model`. |
| `backend` | str | `"sqlite"` | Memory backend: `"sqlite"` \| `"fts5_only"` \| `"in_memory"`. `"sqlite"` needs the `memory` extra; without it, Hachi uses `"fts5_only"`. The removed `"chroma"` reads as `"sqlite"`. |

### [voice]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `stt_model` | str\|null | `null` | STT model name (e.g. `"whisper-1"`) |
| `stt_base_url` | str\|null | `null` | STT endpoint base URL |
| `stt_api_key_env` | str\|null | `null` | [SENSITIVE] STT API key env var |
| `stt_provider` | str | `"openai"` | STT provider (only `"openai"` supported) |
| `tts_model` | str\|null | `null` | TTS model name (e.g. `"tts-1"`) |
| `tts_base_url` | str\|null | `null` | TTS endpoint base URL |
| `tts_api_key_env` | str\|null | `null` | [SENSITIVE] TTS API key env var |
| `tts_voice` | str\|null | `null` | Default TTS voice (e.g. `"alloy"`) |
| `tts_provider` | str | `"openai"` | TTS provider: `"openai"` \| `"elevenlabs"` |
| `elevenlabs_api_key_env` | str\|null | `null` | [SENSITIVE] ElevenLabs API key env var |
| `elevenlabs_voice_id` | str\|null | `null` | ElevenLabs voice id |

### [search]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `provider` | str\|null | `null` | Search provider (`"tavily"` for Tavily, or `"webrouter"` for keyless search with the `hachi-og[webrouter]` extra) |
| `max_calls_per_turn` | int | `10` | Max search/extract calls per turn |
| `cache_ttl_seconds` | float | `300.0` | In-session cache TTL in seconds |
| `window_max_calls` | int | `60` | Sliding-window rate limit call count |
| `window_seconds` | float | `3600.0` | Sliding-window duration in seconds |

### [files]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `max_size_bytes` | int | `52428800` | Upload ceiling in bytes (50 MB) |
| `allowed_types` | list[str] | `[]` | MIME type allowlist; empty = all allowed |
| `storage_backend` | str | `"local"` | No effect: files are always stored on this computer |
| `scan_hook` | str | `"noop"` | Malware scan policy: `"noop"` (marks uploads `unscanned`), `"clamav"` (local `clamscan`), or `"reject"` (quarantines all uploads). Unknown or unavailable hooks fail closed with HTTP 503 |

You can attach up to 5 files to a message, or name a file by its path.
Hachi reads any text file, whatever its name, and looks at PNG, JPEG, GIF, and WebP pictures.
PDF, Word (`.docx`), and Excel (`.xlsx`) files need the [`files` extra](#optional-features-extras).
If Hachi can't read an attached file, the reason is shown below it before you send the message.

The text of all files of one message can be up to 32,000 characters long.
If there is more, Hachi is told how much is missing, and reads on in the file with its tools when it needs to.

### [routing]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `default_model` | str | the `model` in `[provider]` | Fallback model id |
| `auto` | bool | `false` | Derive smart-default routing from the model registry |
| `capabilities` | dict[str, list[str]] | `{}` | Ordered candidate model-id lists per capability |
| `model_overrides` | list of tables | `[]` | What Hachi should know about a model, such as its price (see below) |

A model goes to the provider that lists it, as its `model` or in its `allowed_models`.
A model that no provider lists goes to your first provider of that vendor's kind, such as `anthropic` for a `claude-` model.
If a list in `capabilities` names a model twice, its first place counts, and an empty name is ignored.
Hachi warns about a model that none of your providers serves, and answers with the model in `[provider]` instead.
An image needs a model that reads images from one of your providers; without one, `view_image` says what to set.

Hachi counts a model whose price it doesn't know as $0, so a cost cap can't stop it.
Give such a model a price under `[[routing.model_overrides]]`, in dollars per million tokens:

```toml
[[routing.model_overrides]]
id = "my-model"
input_per_mtok = 0.5
output_per_mtok = 2.0
```

You can also set `context_window`, `max_output`, `cache_read_mult`, and `capabilities`, and add one table for each model.
What you leave out stays as Hachi knows it.
A price or a factor must be a number from 0 to 1,000,000, and a size must be a whole number of 1 or more.
If a value can't be used, the whole entry has no effect, and `hachi run`, `hachi config-validate`, and `hachi doctor` name it.
`supports_tools` is a known key too, but it doesn't change a chat.
Hachi does its work through tools, and its instructions tell the model to use them, so it sends them to every model.
Choose a model that supports tool calls.

Hachi also calls a model in the background, to title a session, to summarize a long conversation, and to save facts to memory.
These calls use the provider in `[provider]`, whatever other API keys are in the environment.
On Anthropic they use `claude-haiku-5-5`, its cheapest model, and on any other provider they use the model in `[provider]`.
To use another model for them, name it under `[routing.capabilities]`:

```toml
[routing.capabilities]
title_generation = ["claude-sonnet-5-6"]
compaction = ["claude-sonnet-5-6"]   # summaries and memory
```

- If another provider serves the model, set that provider up under `[providers.<name>]`, with the model as its `model` or in its `allowed_models`.
- If a list names several models, Hachi asks the next one when a call to the one before it fails.
- Hachi warns about a model that no configured provider serves, and leaves it out.
  If no model of the list is left, it uses the default.
- `default_model` and `auto` don't change these calls.
- If `allowed_models` in `[provider]` is set and leaves out `claude-haiku-5-5`, Anthropic calls use your own model.
- Saving facts needs a model that supports tool calls.
  When a model doesn't call the tool, Hachi logs a warning and `hachi serve` prints a line.
- A save that is still waiting when you change the provider is dropped with a warning, so text from a chat with one provider doesn't go to another.

#### [routing.resilience]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `max_attempts` | int | `3` | Max retry attempts |
| `backoff_base_s` | float | `0.5` | Exponential-backoff base in seconds |
| `timeout_s` | float | `60.0` | How long to wait for a model's server to start answering, in seconds. Raise it for a local model that loads slowly |
| `breaker_threshold` | int | `5` | Consecutive failures before circuit breaker opens |
| `breaker_cooldown_s` | float | `30.0` | How many seconds the breaker stays open, before Hachi tries the provider once more |

### [events]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `bus_funnel` | bool | `false` | Route events through the EventBus singleton |

### [jobs]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `durable_handlers` | bool | `false` | Use named handlers for background jobs |
| `worker_count` | int | `1` | No effect: one thread runs the jobs |

### [observability]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `enabled` | bool | `false` | Enable tracing on gateway boot |
| `exporter` | str | `"console"` | Trace exporter: `"console"` \| `"otlp"` \| `"langfuse"` |
| `endpoint` | str\|null | `null` | OTLP exporter endpoint URL |
| `metrics_enabled` | bool | `false` | Also initialize the metrics facade |
| `log_format` | str | `"text"` | Log format: `"text"` (default) \| `"json"` (correlated JSON logs) |

### [eval_reports]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `enabled` | bool | `false` | While the gateway runs, write a report on failed turns to `eval-reports` in the state folder |
| `interval_seconds` | int | `604800` | Seconds between two reports (one week) |
| `limit` | int | `1000` | How many recorded turns each report reads at most |

### [channels.telegram]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `allowlist` | list[str] | `[]` | [SENSITIVE] Telegram chat ids allowed to reach the agent |

### [capabilities.\<name\>]

| Key | Type | Default | Effect |
|-----|------|---------|--------|
| `enabled` | bool | `false` | Enable the integration |
| `configured` | bool | `false` | Set by the setup wizard when credentials are stored |
| `secret_ref` | str\|null | `null` | Secret-store key for the integration credential |

Built-in capabilities: `google`, `notion`, `slack`.

### [mcp_servers.\<name\>]

Each sub-table registers one MCP server.
The web UI saves the servers that you add here, and `hachi mcp add` writes a skill file instead.
`hachi mcp list` shows both, and `hachi mcp remove <name>` removes either.
A running gateway starts no server in a new chat that you removed or turned off, in the terminal or in the web UI.
Chats that are open keep a server that you removed in the terminal until you restart Hachi.

| Key | Type | Effect |
|-----|------|--------|
| `transport` | str | `stdio` (default) for a program on this machine, `http` or `sse` for a server with an address |
| `command` | str | Program that starts a `stdio` server |
| `args` | list[str] | Arguments passed to `command` |
| `url` | str | Address of an `http` or `sse` server |
| `headers` | dict[str,str] | HTTP headers for each request to that address |
| `env` | dict[str,str] | Extra environment variables |
| `cwd` | str | Full path of the folder that a `stdio` server starts in (default: a folder that Hachi keeps for this server) |
| `request_timeout_seconds` | float | How long Hachi waits for each answer (default: 30) |
| `boot_timeout_seconds` | float | How long the server gets to start (default: 60) |
| `enabled` | bool | Set to `false` to disable without removing the entry |

A session starts its servers side by side and waits until each has started or failed.
When a server takes longer than 8 seconds, `hachi run` names it on stderr.
A server doesn't start in the folder where you started Hachi, because a project that you downloaded can contain a program with the server's name.
Write full paths in `command` and `args`, or set `cwd`.
If a server can't start because of that, `hachi run` and `hachi serve` name the argument.

`hachi mcp add` writes a skill file, `mcp-<name>.og`, into Hachi's skills folder.
There, `cwd` is a line under `::config`, without quotes, also if the path has spaces:

```text
::config
command: npx
args: -y my-server ./data
cwd: /Users/me/my project
```

When a server announces that its tools changed, Hachi asks for the new list after the current tool call or at the start of the next turn.

## Quick-start example

```toml
[provider]
kind = "anthropic"
model = "claude-haiku-5-5"
api_key_env = "ANTHROPIC_API_KEY"

[permissions]
tier = "guided"

[limits]
max_daily_cost_usd = 5.0
```

See `settings.example.toml` in the repository root for a fully-commented template covering every section.

# Part 2: Environment variables & operations

## Setting secrets on Windows

On Windows, `.env` files are not auto-loaded by the OS or PowerShell.
Hachi's CLI does parse a project-level `.env` in the current working directory, but only when you run `hachi` from inside the project folder and [trust that folder](#project-env-files).
For reliable credential access, especially when running the gateway as a service, use one of the methods below.

### Option 1: Session-only (current PowerShell window)

```powershell
# Set for this terminal session only (gone when the window closes)
$env:ANTHROPIC_API_KEY = "sk-ant-..."
$env:HACHI_GATEWAY_API_TOKEN = "your-token-here"
```

### Option 2: Persist for your user account (recommended)

```powershell
# Write to the user's persistent environment (survives reboots; takes effect in new terminals)
[System.Environment]::SetEnvironmentVariable("ANTHROPIC_API_KEY", "sk-ant-...", "User")
[System.Environment]::SetEnvironmentVariable("HACHI_GATEWAY_API_TOKEN", "your-token-here", "User")
```

Or use the classic `setx` command.
It is equivalent, but `setx` does not update the current session, so open a new terminal after running it:

```powershell
setx ANTHROPIC_API_KEY "sk-ant-..."
setx HACHI_GATEWAY_API_TOKEN "your-token-here"
```

### Option 3: Keyring vault (most secure)

Run the interactive setup once.
Hachi stores the key in the Windows Credential Manager so it never has to live in plaintext in environment variables or files:

```powershell
hachi quickstart
```

During setup, paste your API key when prompted.
Hachi calls `keyring.set_password("hachi", "ANTHROPIC_API_KEY", <key>)` under the hood, which stores it in Windows Credential Manager.
On subsequent runs the key is loaded from the vault automatically, so no env var is needed.

To inspect or manage stored secrets:

```powershell
hachi secrets --list    # show what is stored in the vault
hachi secrets --check   # probe that the keyring backend is healthy
```

### Option 4: Project `.env` file

Place a `.env` file in the directory you run `hachi` from:

```
ANTHROPIC_API_KEY=sk-ant-...
HACHI_GATEWAY_API_TOKEN=your-token-here
```

Then run `hachi trust add` in that directory, and again after each change of the file.
Hachi doesn't load the file of a folder that you haven't trusted (see [Project `.env` files](#project-env-files)).

Hachi merges this into `os.environ` on startup (existing env vars are not overwritten, so Option 1/2/3 take precedence).
This is the closest Windows equivalent of the `export VAR=...` pattern used in Unix shell profiles.

> Note: if you run the gateway as a Windows Task Scheduler service (`hachi daemon install`), neither the current session nor the `.env` of a project will apply.
> The one in Hachi's config folder does.
> Use Option 2 (persistent user env var) or the keyring vault so the service process inherits the credentials.

## Provider & model

| Variable | Default | Purpose |
|----------|---------|---------|
| `ANTHROPIC_API_KEY` | unset | API key for the `anthropic` provider. |
| `OPENAI_API_KEY` | unset | API key for the `openai-compatible` provider. |
| `HACHI_SERVER_<ADDRESS>_<CHECKSUM>_API_KEY` | unset | API key for a server of your own. Hachi saves the key that you type for it under this name, for example `HACHI_SERVER_LLM_EXAMPLE_COM_EAEFBFB7_API_KEY` for `https://llm.example.com/v1`. The setup names it, and `hachi secrets --list` shows it. Another address has another name. |
| `OPENROUTER_API_KEY` | unset | API key for the `openrouter` provider (200+ models). |
| `ANTHROPIC_BASE_URL` | `https://api.anthropic.com` | Server for the `anthropic` provider, for chats and for connection checks. |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | Base URL for `openai-compatible`, for chats and for connection checks. |
| `OLLAMA_HOST` | `http://127.0.0.1:11434/v1` | Endpoint for the local `ollama` provider. |
| `GEMINI_API_KEY` | unset | Free API key for the `gemini` provider (get one at https://aistudio.google.com/). |
| `GOOGLE_AI_API_KEY` | unset | Alias for `GEMINI_API_KEY` (checked if the primary is unset). |
| `CHATGPT_SESSION_TOKEN` | unset | Browser session cookie for the `chatgpt-web` unofficial provider. |
| `CHATGPT_ACCESS_TOKEN` | unset | Pre-resolved JWT access token for `chatgpt-web` (alternative to session cookie). |
| `HACHI_MODEL` | `claude-haiku-5-5` | Override the configured model id. |
| `HACHI_MAX_TOKENS` | `8192` | Max output tokens per LLM call. |

Supported provider kinds: `anthropic`, `openai-compatible`, `openrouter`, `groq`, `together`, `deepseek`, `ollama`, `gemini`, `chatgpt-web`.

### Model selection & guardrail (`settings.toml`)

```toml
[provider]
kind = "anthropic"
model = "claude-haiku-5-5"
# Hard guardrail: when set, ONLY these models may be selected via /model.
# Leave empty (or omit) to allow any model the provider exposes.
allowed_models = ["claude-haiku-5-5", "claude-sonnet-5-6"]
```

Providers remove old models.
A chat then ends with the provider's error 404, and Hachi tells you to list the models with `hachi models` and to choose one with `hachi config-set provider.model <name>`.

On api.openai.com, Hachi turns off the reasoning of GPT-5.4 and newer models, because OpenAI doesn't combine it with tools in the chat interface that Hachi uses.
A model whose reasoning can't be turned off, such as GPT-6 Astra, doesn't work with Hachi.
On api.deepseek.com, Hachi turns off thinking.

In the TUI, `/model` lists the models the provider currently exposes (discovered live via the provider's models API, falling back to a curated list when offline).
If `allowed_models` is set, the list (and what `/model <name>` will switch to) is restricted to exactly those entries.

### Voice input (speech-to-text)

The `transcribe_audio` tool transcribes a local audio file via an OpenAI-compatible `/audio/transcriptions` endpoint.
Recordings go only to a server that you chose:

1. The server for the key that `stt_api_key_env` under `[voice]` names, or for the key in `HACHI_STT_API_KEY`.
2. Without either, the OpenAI-compatible provider in `[provider]` or `[providers]`, with its own address and key.

An `OPENAI_API_KEY` in the environment isn't enough when your settings name another chat provider.
To use it for speech, name it:

```toml
[voice]
stt_api_key_env = "OPENAI_API_KEY"
tts_api_key_env = "OPENAI_API_KEY"
```

Until a server is set, the tool answers with the setting that is missing.

A key stays with the address it was set for.
If you change `stt_base_url` or `tts_base_url` in the web UI without naming the key next to it, Hachi clears the name of the old key.
When `HACHI_STT_BASE_URL` is set too, `HACHI_STT_API_KEY` goes only to that address, not to another one in your settings.

| Variable | Default | Purpose |
|----------|---------|---------|
| `HACHI_STT_API_KEY` | unset | API key for transcription. |
| `HACHI_STT_BASE_URL` | `OPENAI_BASE_URL` or `https://api.openai.com/v1` | Whisper-compatible endpoint (e.g. Groq). It needs its own key. |
| `HACHI_STT_MODEL` | `whisper-1` | Transcription model id. |

OpenAI shuts down `whisper-1` on 26 February 2027.
Before that day, set its replacement if you use OpenAI:

```toml
[voice]
stt_model = "gpt-transcribe"
```

### Voice output (text-to-speech)

The `speak_text` tool synthesizes speech to a local audio file via an OpenAI-compatible `/audio/speech` endpoint.
Text goes only to a server that you chose, by the same rule with `tts_api_key_env` and `HACHI_TTS_API_KEY`.
The tool can't use ElevenLabs, so with `tts_provider = "elevenlabs"` only the web chat speaks.

OpenAI shuts down `tts-1` and its other models for this endpoint on 6 January 2027.
From then on, Hachi can speak through ElevenLabs or another server with the same endpoint, but not through OpenAI.

| Variable | Default | Purpose |
|----------|---------|---------|
| `HACHI_TTS_API_KEY` | unset | API key for synthesis, for the provider in `tts_provider`. |
| `HACHI_TTS_BASE_URL` | `OPENAI_BASE_URL` or `https://api.openai.com/v1` | Speech-compatible endpoint. It needs its own key. |
| `HACHI_TTS_MODEL` | `tts-1` | Synthesis model id. |
| `HACHI_TTS_VOICE` | `alloy` | Default voice (provider-specific). |

## Timezones

Calendar times and cron schedules need a named IANA zone (a bare UTC offset is not enough: Google resolves a datetime without an offset in the event's `timeZone`).
One resolver, `hachi.core.config.resolve_timezone_name`, feeds both, with this precedence:

1. `HACHI_TIMEZONE` environment variable
2. `[locale] timezone` in `settings.toml`
3. `TZ` environment variable, the usual way to set the zone of a container
4. the `/etc/localtime` symlink target (Linux, macOS)
5. the `/etc/timezone` file (Debian / Ubuntu)
6. a zone whose current UTC offset matches the host's offset
7. `UTC`, the last resort

Every candidate is validated with `zoneinfo.ZoneInfo` and dropped on failure, so an invalid or unset value falls through to the next step instead of being sent to Google as a bogus `timeZone`.
`"local"` and an empty value both mean "ask the host" (steps 3-7).

| Variable | Default | Purpose |
|----------|---------|---------|
| `HACHI_TIMEZONE` | unset (resolve from host) | IANA zone that overrides `[locale] timezone` and host detection, e.g. `Asia/Kolkata`. |

Calendar tools accept naive datetimes (`2026-03-02T10:00:00`, no offset).
They are interpreted in the resolved zone and sent with that offset attached, so a meeting is never quietly resolved in UTC and placed hours away from where the user meant.
A schedule that you ask for in a chat follows the same zone, also when summer time starts or ends.

## Safety, budgets & rate limits

| Variable | Default | Purpose |
|----------|---------|---------|
| `HACHI_PERMISSION_TIER` | unset | Use this permission tier (`sandbox`/`guided`/`unrestricted`) if it is stricter than the saved one. It can't make the tier looser. |
| `HACHI_MAX_SESSION_COST_USD` | `0` (off) | Refuse a model call that could take the session's estimated spend past this (USD). |
| `HACHI_MAX_SESSION_TOKENS` | `0` (off) | Refuse a model call that could take the session's total tokens past this. |
| `HACHI_MAX_TURN_COST_USD` | `0` (off) | Refuse a model call that could take the turn's estimated spend past this (USD). |
| `HACHI_MAX_TURN_TOKENS` | `0` (off) | Refuse a model call that could take the turn's total tokens past this. |
| `HACHI_MAX_DAILY_COST_USD` | `0` (off) | Refuse a model call that could take today's estimated spend (UTC) past this (USD). |
| `HACHI_CHANNEL_RATE_LIMIT` | `30` | Max channel-webhook messages per minute, for each channel and client address. |
| `HACHI_OPENAI_RATE_LIMIT` | `60` | Max `/v1/chat/completions` requests per minute. Each request is a session of its own, so the session caps apply to each one. |
| `HACHI_CHANNEL_ALLOWLIST` | unset | Comma list of `sender` or `channel:sender` allowed to use the webhook. |

The webhook is `POST /channels/{channel}/inbound`, and your own code or an automation service calls it with the gateway's token.
Hachi trusts that caller to name the channel and the sender correctly.
Send the service's own id of the message as `message_id`, such as Slack's `event_id`.
Hachi then runs the message once, also when the service delivers it again or Hachi restarts.
The answer to a repeated delivery has `duplicate` set to `true`, and an empty `reply` means that there is nothing to send.
A turn can take minutes, and Slack waits only 3 seconds, so confirm the event to Slack before you call Hachi.

Budget caps can also be set in `settings.toml`, which wins over a variable:

```toml
[limits]
max_session_cost_usd = 1.50
max_session_tokens = 500000
```

## Gateway (`hachi gateway`)

| Variable | Default | Purpose |
|----------|---------|---------|
| `HACHI_GATEWAY_API_TOKEN` | unset | Bearer token required for protected gateway routes. |
| `HACHI_GATEWAY_API_TOKEN_FILE` | unset | Read the token from a file (Docker-secret friendly). |
| `HACHI_GATEWAY_MAX_SESSIONS` | `100` | How many chats can be open at the same time. Quiet ones make room for a new one, and go on with their next message. |
| `HACHI_GATEWAY_MAX_PROMPT_CHARS` | `100000` | Max characters per prompt. |
| `HACHI_CORS_ORIGINS` | `localhost:5173,4173` | Comma list of allowed CORS origins (`*` for any). |
| `HACHI_NO_BROWSER` | unset | Set to `1` so `hachi serve --open` and the quickstart hand-off print the URL instead of opening a browser. |

`hachi gateway` serves only the API.
Add `--web-ui` to serve the web UI too, as `hachi serve` does.
When Hachi finds no build of the web UI, it says so and serves only the API.

`hachi serve` serves the web UI from the gateway, so the browser needs the bearer token to call protected routes.
When it opens the UI, it puts the token in the URL fragment (`http://127.0.0.1:8787/#token=<token>`), which the browser never sends to the server or in the `Referer` header.
The page moves the token into `sessionStorage` for that tab and removes the fragment with `history.replaceState`, so it does not stay in the address bar.
The server panel and the logs print the base URL only.
`HACHI_NO_BROWSER=1`, or a browser that refuses to open, leaves you with the base URL to open yourself, without the token.

A page without a valid token shows a sign-in form instead of the app.
Paste the token there, or a link that ends in `#token=<token>`.
The token is the value of `HACHI_GATEWAY_API_TOKEN` when you set it, the content of `HACHI_GATEWAY_API_TOKEN_FILE` when you set that, and otherwise the content of `~/.hachi/gateway-token`.
Each tab signs in on its own, and closing the tab forgets the token.

## Channels & outbound calls

| Variable | Default | Purpose |
|----------|---------|---------|
| `TELEGRAM_BOT_TOKEN` | unset | Bot token for `hachi channel telegram` (inbound) and also the `send_telegram_message` tool (outbound). |
| `TELEGRAM_CHAT_ID` | unset | Default chat id for `send_telegram_message` (user, group, or channel). Required unless passed per-call. |
| `META_WHATSAPP_TOKEN` | unset | Meta WhatsApp Business bearer token (`hachi channel whatsapp` inbound + `send_whatsapp_message` outbound). |
| `META_WHATSAPP_PHONE_ID` | unset | Meta sender phone-number ID (from the Meta App Dashboard). |
| `META_WHATSAPP_VERIFY_TOKEN` | unset | Webhook verify token to match in the Meta App Dashboard. Used by `hachi channel whatsapp` for the GET verification handshake. |
| `META_WHATSAPP_APP_SECRET` | unset | Meta App Secret used to verify `X-Hub-Signature-256` on inbound WhatsApp webhook POSTs. Without it (or `--allow-unsigned`), Meta POSTs fail closed with `403`. |
| `TWILIO_ACCOUNT_SID` | unset | Twilio Account SID (alternative to Meta Cloud API for WhatsApp). |
| `TWILIO_AUTH_TOKEN` | unset | Twilio Auth Token (also used to verify `X-Twilio-Signature` on inbound webhook POSTs). |
| `TWILIO_WHATSAPP_FROM` | unset | Twilio WhatsApp sender (e.g. `whatsapp:+14155238886`). |
| `WHATSAPP_WEBHOOK_URL` | unset | Public callback URL used when verifying Twilio `X-Twilio-Signature` headers behind a reverse proxy or tunnel. |
| `SLACK_BOT_TOKEN` | unset | Slack bot token for `send_slack_message` (`chat.postMessage`; pass a channel). |
| `SLACK_WEBHOOK_URL` | unset | Slack incoming-webhook URL (single channel; alternative to a bot token). |
| `DISCORD_WEBHOOK_URL` | unset | Discord webhook URL for `send_discord_message` (single channel). |
| `DISCORD_BOT_TOKEN` | unset | Discord bot token (alternative to a webhook; pass a channel id). |
| `HACHI_SMTP_HOST` | `smtp.gmail.com` | SMTP server for `send_email_digest` and notification digests. |
| `HACHI_SMTP_PORT` | `587` | SMTP port (STARTTLS). |
| `HACHI_SMTP_USER` | unset | SMTP username / sender address. Required to enable email notifications. |
| `HACHI_SMTP_PASSWORD` | unset | SMTP password or app-specific password. |
| `HACHI_SMTP_FROM` | `SMTP_USER` | Override the From: address (defaults to `SMTP_USER`). |
| `HACHI_SMTP_TO` | unset | Default recipient for `send_email_digest` and digest flushes. |
| `HACHI_REST_ALLOWLIST` | unset | Comma list of hosts the Universal REST Adapter may call. A request whose headers carry a vault secret must use `https://`; plain `http://` is allowed only to `localhost` or a loopback address. |
| `HACHI_REST_ALLOW_PRIVATE` | `false` | Allow REST/webhook and browser calls to private/loopback hosts (use with care). |
| `HACHI_ALLOW_OUTBOUND_SECRETS` | `false` | When `true`, disables automatic redaction of API keys/tokens/private keys in outbound Slack/Discord/WhatsApp/Telegram messages. Leave off so secrets can't be accidentally leaked. |

## Optional features (extras)

Some capabilities ship as optional dependency groups so the base install stays lean:

| Extra | Install | Enables |
|-------|---------|---------|
| `browser` | `pip install 'hachi-og[browser]'` then `playwright install chromium` | Headless browser tools (`browse_web`, `browser_act`, `browser_screenshot`). Disabled in the `sandbox` permission tier; URLs are validated like other outbound calls. |
| `files` | `pip install 'hachi-og[files]'` | The text of PDF, Word (`.docx`), and Excel (`.xlsx`) files, both attached and named by path. |
| `tracing` | `pip install 'hachi-og[tracing]'` | OpenTelemetry tracing. Enable at runtime with `HACHI_TRACING=true` (console exporter); emits spans for LLM and tool calls. No-op when the extra is absent or the flag is unset. |

`pip install` fits an installation in your own Python environment.
If you used the installer script or `uv tool`, run `uv tool install 'hachi-og[files]'` instead, and with `pipx`, run `pipx install --force 'hachi-og[files]'`.
Then restart Hachi.

Google/Notion/Slack integrations need no extra install.
They authenticate over `httpx` (a base dependency) via OAuth (Google) or pasted API tokens (Notion, Slack).

## Integrations & secrets

| Variable | Default | Purpose |
|----------|---------|---------|
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | unset | OAuth client for Google Workspace integration. |
| `HACHI_SECRET_PASSPHRASE` | unset | Passphrase for the encrypted secret-store fallback (when no OS keyring). |
| `HACHI_SECRET_STORE` | `keyring` | Where provider keys are kept: `keyring` uses the OS keychain, and `dotenv` uses the `0600` `.env` file in `config_dir` and never touches the keychain. Set `dotenv` when the keychain is locked, prompts for access, or is missing. A key that you saved in the keychain before stays there until you delete it with `HACHI_SECRET_STORE=keyring`. Setup also falls back to that `.env` file when a keychain write does not answer within 5 seconds. |

## Install script overrides

| Variable | Default | Purpose |
|----------|---------|---------|
| `HACHI_REPO` | the public repo | Source repo for `install.sh` / `install.ps1`. |
| `HACHI_HOME` | `~/.hachi-src` | Where the installer clones Hachi. |

## Always-on background daemon

Hachi can run the gateway as a persistent background service that starts automatically when you log in.
The service also serves the web UI, at `http://127.0.0.1:8787` unless you choose another address or port.
The page asks you to sign in with the gateway token, as described in [the gateway section](#gateway-hachi-gateway).
This powers proactive scheduling: the `schedule run-due` tick happens continuously without a manual `hachi schedule run-due` call.

### Install / manage

```bash
# Install the daemon (auto-starts the gateway on every login)
hachi daemon install

# The service doesn't see keys that are set only in your terminal, so save yours
hachi secrets --set ANTHROPIC_API_KEY=<your-key>

# Custom bind address / port
hachi daemon install --host 0.0.0.0 --port 8888

# Check if the daemon is running
hachi daemon status

# Start / stop without re-installing
hachi daemon start
hachi daemon stop

# Remove the daemon completely
hachi daemon uninstall
```

Install again to change the address or the port, or to update a service that an older Hachi installed.
This replaces the service and restarts it, and an address or port that you don't name goes back to the default.
A service that an older Hachi installed serves only the API until you do.

### Platform details

| Platform | Mechanism | Service file |
|----------|-----------|-------------|
| macOS | launchd user agent (`launchctl load -w`) | `~/Library/LaunchAgents/ai.hachi.gateway.plist` |
| Linux | systemd user service (`systemctl --user enable`, then `restart`) | `~/.config/systemd/user/hachi.service` |
| Windows | Task Scheduler (`schtasks /sc ONLOGON`) | Task name: `Hachi Gateway` |

The daemon writes stdout/stderr to `{state_dir}/gateway.log` (run `hachi config --paths` to find the path).

### Schedule runner

Schedules run while a Hachi gateway runs, whether or not a chat is open: the daemon, `hachi serve`, `hachi gateway`, or the terminal UI.
The `--repl` session runs them too.
One run goes on at a time, and Hachi looks for due schedules every 30 seconds.

Each run gets an agent of its own, which starts without the history of any chat or earlier run.
Like a new chat, it can still recall [what Hachi remembers](memory.md) about the task.
The messages of all runs of a schedule are saved in one conversation, which has the schedule's name.

`hachi schedule show <id>` lists the last runs, why one didn't complete, and the id of the conversation:

| Outcome | Meaning |
|---------|---------|
| `completed` | The task ended normally |
| `refused` | Hachi refused something that the task tried, because of the permissions or an [ask-before setting](#permissionsask_before) |
| `limit` | A spending, step, or time [limit](#limits) stopped it. The caps for one session count for each run |
| `failed` | The model or Hachi reported an error |
| `waiting` | The task waits for something before it can go on |
| `interrupted` | Hachi stopped or crashed during the run, or you stopped it or deleted the schedule or its conversation |

A run that waits goes on after its wake with only what was said in that run, and its answer goes where the schedule sends its results.
If you delete the schedule before that, the run doesn't go on.

Hachi doesn't repeat an interrupted run, because it may have sent a message already.
A recurring schedule goes on with its next time.
When Hachi was off at the time of one or more runs, it catches up with one run.

You can change schedules with `hachi schedule` while the gateway runs.
You can also run due schedules manually, and a schedule that the gateway is running already is left alone:

```bash
hachi schedule run-due
```

For a lightweight cron-only setup (no full gateway), call `run-due` from the system cron instead of installing the daemon:

```
# crontab -e
*/5 * * * * hachi schedule run-due >> ~/.hachi-schedule.log 2>&1
```
