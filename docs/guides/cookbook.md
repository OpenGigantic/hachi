# Hachi cookbook

Practical, copy-paste recipes for the most common tasks.
Each recipe shows the exact commands to run and what you will see.

## Contents

- [First-time setup](#first-time-setup)
- [Chat with the agent (TUI)](#chat-with-the-agent-tui)
- [Run a one-shot task from the CLI](#run-a-one-shot-task-from-the-cli)
- [Work with files and tables](#work-with-files-and-tables)
- [Switch model providers](#switch-model-providers)
- [Google Workspace integration](#google-workspace-integration)
- [Generate a PowerPoint presentation](#generate-a-powerpoint-presentation)
- [Import conversation history](#import-conversation-history)
- [Work with sessions](#work-with-sessions)
- [Write and load a custom skill (.og)](#write-and-load-a-custom-skill-og)
- [Delegate to a sub-agent](#delegate-to-a-sub-agent)
- [Schedule recurring tasks](#schedule-recurring-tasks)
- [Run the agent as an always-on background daemon](#run-the-agent-as-an-always-on-background-daemon)
- [Chat with Hachi on WhatsApp](#chat-with-hachi-on-whatsapp)
- [Voice: transcribe and speak](#voice-transcribe-and-speak)
- [Permissions & security tiers](#permissions--security-tiers)
- [Diagnose problems](#diagnose-problems)

## First-time setup

```bash
# Install with uv (Python 3.11+ required)
pip install uv          # or brew install uv / scoop install uv
uv tool install hachi-og

# Run the interactive setup wizard
hachi setup --tier lightning
```

The wizard asks for your API key (Anthropic by default), writes `~/.config/hachi/settings.toml`, and verifies the connection.

To skip the wizard, set env vars instead:

```bash
export ANTHROPIC_API_KEY=sk-ant-...
hachi run          # starts immediately
```

## Chat with the agent (TUI)

```bash
hachi run
```

The terminal UI opens.
Type your message and press **Enter**.

| Key | Action |
|-----|--------|
| `Ctrl+J` | Start a new line in your message |
| `Page Up`, `Page Down`, `Home`, `End` | Scroll the conversation |
| `Esc` | Stop the running task, or turn the single-key shortcuts on |
| `Ctrl+C` | Stop the running task, or clear your message; press it twice to quit |
| `Ctrl+K` | Open the list of commands |
| `Ctrl+O` | Switch between the chat and the cockpit, which shows tasks, approvals, memory, and spend |
| `Ctrl+Q` | Quit |

The bottom line shows the keys that work in the view you're in.
Outside the chat, `?` shows all of them.
In the chat, press `Esc` first.

When you quit during a task, Hachi stops the task first, and a command that is running for it.
`Esc`, the Stop button, and `Ctrl+C` in `hachi run` end a running command too.

Resume a previous session:

```bash
# Interactively pick a past session to resume (numbered list):
hachi run --resume

# Or jump straight back into the most recent session:
hachi run --continue

# List sessions first if you want to see what's there:
hachi session list
```

The conversation opens with its last 50 questions and answers, and your next message continues it.

## Run a one-shot task from the CLI

```bash
# Pipe a prompt in
echo "Summarise CHANGELOG.md in three bullet points" | hachi run --once

# Or pass it directly
hachi run --once "What files changed in the last git commit?"
```

`--once` runs a single turn, prints the response, and exits, with no TUI.
It's useful in shell scripts and CI.

Only the reply goes to stdout.
Errors and the next step to take go to stderr.
Hachi's log records go to `gateway.log` in the state folder, which `hachi config --paths` shows.
When a reply is cut off or breaks off, stdout has the part that arrived, with a note at the end that says so.
When the model declines the task, stdout has only `[DECLINED]`, with the reason if the provider gives one.
The exit status says whether the task was finished:

| Exit status | Meaning |
|:--|:--|
| 0 | The task is finished. |
| 1 | The task failed: Hachi couldn't start, the model sent an error, a web page, or an empty reply, the model declined the task, or the reply broke off. |
| 2 | The command was used the wrong way, for example without a prompt. |
| 3 | Hachi stopped before the task was finished: at a spending, step, or time limit, or at a limit of the model for its output or its context window. |
| 130 | You pressed Ctrl+C, or another program stopped Hachi. The conversation keeps the part that arrived. |

```bash
if ! hachi run --once "Update the changelog" > reply.txt; then
  echo "The task isn't finished" >&2
fi
```

## Work with files and tables

Ask in your own words, in a chat or with `hachi run --once`, and name the file or its folder:

```text
Which files in ~/Documents mention the insurance?
In ~/notes/plan.md, change the meeting from Tuesday to Wednesday.
What did each customer spend in total? The orders are in ~/sales/2026.csv.
Which names in ~/lists/old.txt are missing in ~/lists/new.txt?
Sort ~/shop/items.csv by price and save it as ~/shop/sorted.csv.
```

Hachi calculates over CSV, TSV, Excel, and text files with SQL, and not in the model's head, so long files work too.
A saved table keeps every value that you didn't ask to change as it was.

Amounts can be written as people write them, such as `1,200.50 €`, `1.200,50`, `Rs.12,500`, or `(300)` for money that was paid.
Hachi sorts, compares, and adds them up by their value.

- Weights, distances, file sizes, and durations such as `1:30` and `1h 30min` work too.
  Hachi converts them where a column has several, such as `2 kg` and `500 g`.
  It doesn't convert cups, stone, or degrees.
- Dates can be written as `28.02.2026`, `2/28/2026`, or `28 Feb 2026`.
  If all days in a file are below 13, say whether `3/4/2026` is in March or in April.
- If a file doesn't tell whether `1.200` is 1200 or 1.2, say which one it is.
- If a column has several currencies, ask for one total for each of them, because Hachi doesn't convert them there.

Word, Excel, and PDF files can be read with the [`files` extra](configuration.md#optional-features-extras).
Hachi doesn't write them: it saves a web page that Word opens, or a CSV file that Excel opens.

Hachi keeps a copy of each file before its file tools change it, so you can ask it to undo the change.
A terminal command that changes a file, such as `cp` or `sed -i`, leaves no copy.
What it may read and change depends on your [permission tier](#permissions--security-tiers).

## Switch model providers

Edit `~/.config/hachi/settings.toml`:

```toml
[provider]
kind  = "anthropic"
model = "claude-opus-5-6"
```

OpenAI:

```toml
[provider]
kind  = "openai-compatible"
model = "gpt-6-luna"
# set OPENAI_API_KEY in your environment
```

Local Ollama:

```bash
ollama pull llama3.1
OLLAMA_CONTEXT_LENGTH=32768 ollama serve   # or set the context length in the Ollama app
```

```toml
[provider]
kind  = "ollama"
model = "llama3.1"
# OLLAMA_HOST defaults to http://127.0.0.1:11434/v1
```

Hachi's instructions and tools alone take about 6,000 tokens.
On many computers, Ollama gives a model only 4,096 and cuts the rest, so Hachi doesn't send a request that is longer.
16,384 tokens are enough for short tasks.
More takes more memory.

OpenRouter (200+ models, one key):

```toml
[provider]
kind  = "openrouter"
model = "openai/gpt-6-luna"
# set OPENROUTER_API_KEY in your environment
```

Restart the agent after changing the config.

## Google Workspace integration

### Prerequisites

No extra install is needed.
The Google integration authenticates via OAuth over `httpx`, which is a base dependency.

Enable Google OAuth in settings:

```toml
[integrations.google]
enabled = true
client_id     = "YOUR_OAUTH_CLIENT_ID"
client_secret = "YOUR_OAUTH_CLIENT_SECRET"
```

The first `hachi run` triggers a browser OAuth consent screen.
Credentials are stored in the system keychain, so you only authenticate once.

### Example prompts

```
> Check my calendar for tomorrow
> Create a weekly standup every Monday at 10am IST with a Meet link
> What are my pending Google Tasks?
> Plan my day for 2026-06-10: include calendar, email, and tasks
> Draft an email to ops@example.com and schedule it for 9am
```

### Available tools (loaded automatically)

| Tool | What it does |
|------|-------------|
| `google_list_events` | Next N calendar events |
| `google_create_event` | One-off event |
| `google_create_recurring_event` | RRULE-based recurring event |
| `google_get_events_for_date` | All events on a specific date |
| `google_list_tasks` / `google_create_task` | Google Tasks CRUD |
| `google_complete_task` | Mark a task done |
| `google_plan_my_day` | Synthesize calendar + Gmail + Tasks into a day plan |
| `google_list_emails` | Recent inbox |
| `google_search_emails` | Gmail search |
| `google_send_email` | Send email |
| `google_create_doc` | New Google Doc |
| `google_search_drive` | Search Google Drive |

### End the access

```bash
hachi google-auth --revoke
```

The command asks Google to end the access, and deletes the sign-in from this computer.
That includes a sign-in that you made on the Integrations screen of the web UI.
It works without `GOOGLE_CLIENT_ID`.

Google ends the access of every program that uses the same Google Cloud project, so Hachi on your other computers loses it too.
It can take some time until that has [full effect](https://developers.google.com/identity/protocols/oauth2/native-app).

| Exit status | Meaning |
|-------------|---------|
| 0 | Google confirmed that the access ended, or no sign-in was saved. |
| 1 | Google didn't confirm or couldn't be reached, or a sign-in is still saved on this computer. |

When Google doesn't confirm, the sign-in is still deleted from this computer.
Open https://myaccount.google.com/permissions to see whether the app still has access, and remove it there.

With `--json`, `revoked` is `true` only when Google confirmed it, and `deleted` says whether a sign-in was deleted from this computer.

If you signed in with the command and on the Integrations screen, Google can confirm the first sign-in and refuse the second, because both can be the same access.
The status is 1 then too.

After a sign-in on the Integrations screen, Disconnect there does the same, but doesn't show whether Google confirmed.
If it didn't, the log of the gateway has a warning.

## Generate a PowerPoint presentation

The agent can build `.pptx` files directly; no PowerPoint is required.

### Install the optional dependency

```bash
uv tool install "hachi-og[presentations]"
# or inside the dev repo:
uv sync --inexact --extra presentations
```

### Example prompts

```
> Create a 5-slide pitch deck about our Q3 roadmap.
  Themes: market opportunity, product vision, key milestones, team, ask.
  Use the professional theme and save to ~/Desktop/Q3_Pitch.pptx

> Build a dark-themed onboarding presentation with slides:
  Welcome | What is Hachi | First steps | Getting help
  Include presenter notes on each slide.
```

### Direct tool call (for scripting)

```python
# Using the Hachi Python SDK (coming soon) or via agent tool call:
{
  "tool": "generate_presentation",
  "title": "Q3 Roadmap",
  "subtitle": "June 2026",
  "theme": "professional",
  "output_path": "~/Desktop/Q3_Roadmap.pptx",
  "slides": [
    {
      "heading": "Market Opportunity",
      "bullets": ["$4B TAM", "35% YoY growth", "Underserved SMB segment"],
      "notes": "Reference the Gartner report here."
    },
    {
      "heading": "Product Vision",
      "bullets": ["Autonomous agent engine", "No-code skill authoring", "Native Google integration"]
    }
  ]
}
```

Available themes: `default` · `dark` · `light` · `professional`

Output defaults to `~/Downloads/<title>.pptx` when no path is given.

## Import conversation history

Bring your ChatGPT, Gemini, or Hermes history into Hachi so the agent remembers your past conversations.

### Export from each platform

| Platform | How to export |
|----------|---------------|
| ChatGPT | Settings → Data Controls → Export data → download `conversations.json` |
| Gemini | Google Takeout → select "Gemini Apps Activity" → download `conversations.json` |
| Hermes | Session export in the Hermes UI → `sessions.json` |

### Import

```bash
# Auto-detect format
hachi memory import ~/Downloads/conversations.json

# Explicit format
hachi memory import ~/Downloads/conversations.json --format chatgpt

# Dry run: shows what would be imported without writing anything
hachi memory import ~/Downloads/conversations.json --dry-run

# Import history only (skip the summary facts in long-term memory)
hachi memory import ~/Downloads/conversations.json --no-memory

# JSON output for scripting
hachi memory import ~/Downloads/conversations.json --json
```

Each conversation becomes a searchable session and a summary fact in long-term memory, in whichever backend `[memory]` configures.
After import, `hachi session list` shows the imported conversations with their original titles.

## Work with sessions

```bash
# List recent sessions (most recent first)
hachi session list

# Show a session transcript
hachi session show <session-id>

# Search across all sessions
hachi session search "OAuth bug"

# Export a session to JSON
hachi session export <session-id> > session.json

# Delete a session
hachi session delete <session-id>

# Backfill titles for sessions that have none
hachi session retitle

# Force-regenerate titles for all sessions
hachi session retitle --force
```

## Write and load a custom skill (.og)

Skills are `.og` files that teach the agent a specialized capability.
The agent reads them in 3 passes (index → summary → full) to minimize token usage.

Minimal skill template (`my-skill.og`):

```
::index
name: my-skill
description: Brief description for routing (shown in list_skills)
tags: [custom, example]
::

::dense
What this skill does and when the agent should reach for it.
::

::full
## Detailed instructions

Step-by-step guidance, tool names, example inputs/outputs.
Place long reference content here; it is only loaded on demand.
::
```

Install the skill:

```bash
# Copy to the skills directory
cp my-skill.og "$(hachi doctor --json | jq -r '.skills_dir')/my-skill.og"

# Or ask the agent to save it inline:
# > Save the following as a skill called my-skill: ...
```

Load the skill in a session:

```
> load skill my-skill
> [now the agent has access to everything in ::full]
```

## Delegate to a sub-agent

Sub-agents run in isolation with their own tool registry and a specialized brain loaded from a matching `brain-<role>.og` skill.

```
> Delegate to the researcher role:
  summarise the top 5 Python async frameworks released in 2025

> Delegate to the coder role:
  write a FastAPI endpoint that proxies requests to api.example.com/data
  and caches responses for 60 seconds
```

The main agent gets the sub-agent's answer, and the sub-agent's tool calls stay out of your history.
An answer can have about 1,000 words (6,000 characters).
If it is longer, the main agent sees how many characters are missing, and can delegate a narrower task to get them.

The main agent can also delegate up to ten tasks at once, of which three run at the same time.
Their answers share about 8,000 characters, so ask for short answers when you delegate many tasks.
Each task gets 300 seconds unless the main agent sets another limit, and all of them have to end before the turn does.
When a task takes too long, the others still return their results, and the sub-agent stops at its next step.
What it did until then stays, such as the files that it wrote.

Available built-in roles (add more by creating `brain-<role>.og` skills):

- `researcher`: web search + summarization
- `coder`: write and test code
- `analyst`: data analysis and charting

## Schedule recurring tasks

```
> Every weekday at 8am, check my Google Tasks and send me a morning briefing
> Set a reminder every Friday at 4pm: prepare the weekly team update
> Run the test suite every hour and notify me if it fails
```

Schedules are saved in `schedules.json` in Hachi's state folder and survive restarts.
`hachi doctor` prints where that folder is.

CLI management:

```bash
hachi schedule add briefing "Send me a morning briefing" --cron "0 8 * * 1-5"
hachi schedule list
hachi schedule show briefing          # its last runs, and why one didn't complete
hachi schedule pause briefing
hachi schedule remove briefing
```

A schedule goes by its name, its id, or the start of its id.
`--cron` times are in UTC, and `add` also shows the next run in your time zone.
A time that you give in a chat is in your time zone.

## Run the agent as an always-on background daemon

Scheduled tasks fire while Hachi runs, and stop when you close it.
Install the daemon so they fire automatically 24/7, even when no terminal is open.

```bash
# Install the gateway as a background service (auto-starts on login)
hachi daemon install

# Check the daemon is running
hachi daemon status

# Temporarily stop it (does NOT uninstall)
hachi daemon stop
hachi daemon start

# Remove completely
hachi daemon uninstall
```

The daemon binds to `127.0.0.1:8787` by default, and serves the web UI there too.
Use `--host`/`--port` to change it:

```bash
hachi daemon install --host 0.0.0.0 --port 8888
```

Logs go to `{state_dir}/gateway.log`.
Find the path with `hachi config --paths`.

Platforms: macOS (launchd) · Linux (systemd --user) · Windows (Task Scheduler).

## Chat with Hachi on WhatsApp

Hachi can receive and reply to WhatsApp messages via a local webhook server compatible with both the Meta Cloud API and Twilio.

### Quick start: Meta Cloud API

```bash
# 1. Set credentials (Meta App Dashboard → WhatsApp → API Setup)
export META_WHATSAPP_TOKEN=<bearer-token>
export META_WHATSAPP_PHONE_ID=<phone-number-id>
export META_WHATSAPP_VERIFY_TOKEN=mysecret   # any string you choose
export META_WHATSAPP_APP_SECRET=<app-secret> # verifies X-Hub-Signature-256

# 2. Start the webhook server (pass --allow; an empty allowlist drops all messages)
hachi channel whatsapp --port 8080 --verify-token "$META_WHATSAPP_VERIFY_TOKEN" --allow "+14155551234"

# 3. Expose it publicly (ngrok, Cloudflare Tunnel, etc.)
ngrok http 8080
# → copy the HTTPS URL into Meta App Dashboard → Webhooks → Edit → Callback URL
```

### Quick start: Twilio

```bash
export TWILIO_ACCOUNT_SID=ACxxx
export TWILIO_AUTH_TOKEN=<auth-token>
export TWILIO_WHATSAPP_FROM=whatsapp:+14155238886
export WHATSAPP_WEBHOOK_URL="https://<your-host>/"

hachi channel whatsapp --port 8080 --allow "+14155551234"
# Point Twilio Sandbox → "When a message comes in" to https://<your-host>/
```

For local testing without webhook signatures, pass `--allow-unsigned`.
Do not use `--allow-unsigned` on a public host.

### Restrict access

```bash
# Only allow messages from these E.164 numbers
hachi channel whatsapp --allow "+447911123456,+14155238886"
```

You can write the numbers with or without the plus sign.

### What to expect in the chat

This is the same for `hachi channel telegram`.

- Hachi answers up to four people at the same time, and the messages of one person in order.
- A long answer arrives as several messages.
- Hachi reads only text.
  It answers a photo, a voice message, or an edited message with a note that says so.
- If Hachi stops while it works on a message, it doesn't run that message again.
  At the next start it tells the sender that the request was interrupted, and that part of it may be done.

## Voice: transcribe and speak

### Transcribe audio

```
> Transcribe the voice note at ~/voice-notes/meeting-2026-06-07.m4a
> Transcribe and summarise ~/recordings/standup.wav in 3 bullet points
```

Supported formats: `mp3`, `m4a`, `wav`, `webm`, `flac`, `ogg`.
Requires an OpenAI-compatible API key with Whisper access:

```toml
[voice]
stt_api_key_env = "OPENAI_API_KEY"   # the variable that holds your key
```

### Text to speech

```
> Read aloud: "Your standup is in 5 minutes."
> Generate a voice file for the following and save to ~/welcome.mp3: Welcome to Hachi!
```

```toml
[voice]
tts_provider    = "openai"
tts_api_key_env = "OPENAI_API_KEY"
tts_voice       = "nova"   # alloy | echo | fable | onyx | nova | shimmer
```

## Permissions & security tiers

Hachi ships three tiers that gate what the agent can do:

| Tier | What's allowed |
|------|---------------|
| `sandbox` | Read files in the allowed folders, search and read the web, and read connected accounts. No changes to files, no messages, no MCP tools, and no approvals that allow them. |
| `guided` | Also change files in the allowed folders and run the allowed commands that are known to be safe. Hachi asks before other folders and commands, deleting a file, sending an email, and what `[permissions.ask_before]` covers. |
| `unrestricted` | Everything except blocked folders and commands. Hachi asks only before what `[permissions.ask_before]` covers: sending data out and deleting files, unless you turn them off. Use it only on a computer you trust Hachi with. |

The `sandbox` tier isn't offline.
A web address can carry data out, so text that Hachi read in a file can leave your computer in a search or in the address of a page it opens.
Keep files that must stay private out of the allowed folders in every tier.

Choose the tier with a command:

```bash
hachi permissions --tier guided
```

Or set it in `settings.toml`, and to the same value in `device-permissions.og`, because Hachi uses the stricter of the two:

```toml
[permissions]
tier = "guided"
```

The allowed folders are in `device-permissions.og`:

```bash
hachi permissions --allow ~/projects
```

Audit what the agent can access:

```bash
hachi security-audit
hachi security-audit --json          # machine-readable output
hachi security-audit --fail-on-high  # exit 1 if any HIGH findings
```

## Diagnose problems

```bash
# Full diagnostics: checks API keys, paths, DB, permissions
hachi doctor

# JSON output for scripting
hachi doctor --json
```

Common issues:

| Symptom | Fix |
|---------|-----|
| `ANTHROPIC_API_KEY not set` | Export the key or run `hachi setup` |
| `hachi doctor` shows `memory_backend` as `fts5_only` | `uv sync --extra memory` |
| `python-pptx not found` | `uv sync --inexact --extra presentations` |
| `Google OAuth failed` | Check `client_id`/`client_secret` in settings.toml |
| TUI won't start on Windows | Ensure Windows Terminal or a VT100-capable console |
| Tests fail with `OSError: [Errno 4551]` | Use `uv run python -m pytest` (not bare `pytest`) |

## Getting help

- Run `hachi --help` or `hachi <command> --help` for CLI docs.
- In the TUI, type `/help` for a list of slash commands.
- Open an issue: https://github.com/OpenGigantic/hachi/issues
