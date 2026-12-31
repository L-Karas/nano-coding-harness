English | [简体中文](README.md)

# nano-harness

<p align="center">
  <img src="examples/TUI.png" alt="nano-harness full-screen TUI welcome screen" width="880">
</p>

<p align="center">
  <sub>Full-screen TUI: the card-based chat log and status line on the left, the Information panel (Todos / Background Tasks / Subagents) on the right</sub>
</p>

<p align="center">
  <img alt="Python 3.13+" src="https://img.shields.io/badge/Python-3.13%2B-3776AB?logo=python&logoColor=3776AB&labelColor=FFD43B">
  <img alt="Textual" src="https://img.shields.io/badge/TUI-Textual-5A5FD1">
  <img alt="Platform" src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-0078D4">
</p>

A coding agent harness built with Python 3.13 and [Textual](https://textual.textualize.io/): full-screen TUI
chat, streaming tool calls, layered context compaction, background tasks, cron scheduling, and subagents.

> The source code is the documentation: the main implementation lives in `core/`, docs in `docs/`,
> examples in `examples/`, and tests in `tests/`.

> The detailed documentation under [`docs/`](docs/) is currently available in Chinese only.

## Contents

- [Core Features](#core-features)
- [Quick Start](#quick-start)
- [Model Configuration](#model-configuration)
- [Using the TUI](#using-the-tui)
- [Configuration Directory](#configuration-directory)
- [Permission Policy](#permission-policy)
- [Extension System](#extension-system)
- [Project Layout](#project-layout)
- [Documentation Index](#documentation-index)

## Core Features

- **Full-screen TUI**: card-based chat log, streaming rendering of thinking and response text, tool calls and results (write / edit diffs are rendered in the same card), and a right-hand Information panel for Todos, Background Tasks, and Subagents;
- **Tool system**: file read/write/edit (`read_file` supports local png/jpg/jpeg/gif/webp images — ≤ 5 MB each; oversized images are scaled down and re-encoded — and image URLs; images reach vision models as user messages), shell (slow commands move to the background automatically), glob / grep, clarify, and MCP tools merged into the pool;
- **Two-layer context compaction**: uniform truncation of tool output plus history summarization, with thresholds resolved dynamically for the current model;
- **Robustness**: Esc interruption, provider-specific error classification and backoff retries, automatic max-token escalation and continuation prompts after truncation, and each session message persisted to disk immediately;
- **Subagents**: their own prompts and tool pools; they run in the background for up to 500 rounds, return only the final text conclusion, and appear under their role label in the right-hand panel;
- **Extensibility**: allow / ask / deny permission rules in `.nano-harness/.permissions.json`, plus external extensions under `.nano-harness/extensions/` that hook into five events; see [`docs/extensions.md`](docs/extensions.md).

## Quick Start

### Prerequisites

- **[uv](https://docs.astral.sh/uv/)**: the only runtime prerequisite you must install. If it is missing, run one command for your platform:

**macOS / Linux**

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**Windows (PowerShell or CMD)**

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

> Inside PowerShell, when the execution policy allows scripts, the short form `irm https://astral.sh/uv/install.ps1 | iex` also works.

The installer adds a user PATH entry (`%USERPROFILE%\.local\bin` on Windows, `~/.local/bin` on macOS / Linux);
**restart the terminal**, then verify:

```bash
uv --version
```

If you see `uv: command not found`: on macOS / Linux run `source $HOME/.local/bin/env` or add
`~/.local/bin` to PATH manually; on Windows sign out / restart the terminal so the new PATH applies.

### Install

```bash
# 1. Clone the source from GitHub (needs Git; without it, download the ZIP and skip this step)
git clone https://github.com/L-Karas/nano-coding-harness.git
cd nano-coding-harness

# 2. Install dependencies (requires-python >= 3.13; also installs nh into .venv)
uv sync

# 3. Install as a global command (run at the repo root): nh / nano-harness go into uv's shim directory, which must be on PATH
# Windows defaults to %USERPROFILE%\.local\bin; macOS / Linux default to ~/.local/bin
uv tool install --editable .
```

The repository directory is named `nano-coding-harness`, while the installed package and commands are
`nano-harness` / `nh`. An editable install uses the repository code directly, so source edits take effect
immediately.

### Run

Pick a run mode first. The mode only decides where `.nano-harness/` (config, sessions, skills, tasks, logs,
extensions) lives; the working directory and tool sandbox are unaffected:

- **`prod` (production, everyday use)**: data lives in `~/.nano-harness/` under your home directory, so all
  projects **share one** configuration; project directories stay clean, which suits using `nh` as a global command.
- **`dev` (development, source edits and experiments)**: data lives in `.nano-harness/` under **the directory
  the terminal is in when you launch** (the process cwd, not the repository root — it only lands at
  `<repo>/.nano-harness` when launched from the repo root). Configuration follows that directory and **does not
  leak** into others, which suits editing the source in the repo or trying several configurations in parallel.

Note that `uv run` does not change directory: **`cd` to the repo root before launching**, otherwise dev mode
puts `.nano-harness/` in whatever subdirectory you were in.

```bash
nh                 # Start from any directory: prod (~/.nano-harness)
nh -dev            # dev: use .nano-harness in the terminal's current directory (same as uv run main.py)
nano-harness       # Long command, fully equivalent to nh

uv run main.py               # In-repo development: dev (.nano-harness at the repo root; cd there first)
uv run main.py --production  # prod: .nano-harness lives in the home directory (~/.nano-harness)
```

On first launch the harness creates those directories for the selected mode (see
[Configuration Directory](#configuration-directory)). The UI opens normally even with no model configured:
enter an API Key with `/provider`, pick a model with `/model`, and start chatting.

### Update and Uninstall

```bash
# 1. Pull the latest code (editable install: source edits are live, no reinstall needed)
git pull

# 2. Reinstall only when dependencies or the version number changed
uv tool install --editable . --force

# Remove the global commands
uv tool uninstall nano-harness

# For in-repo `uv run` development, sync dependencies
uv sync
```

### Self-check

```bash
uv run pytest tests/                          # Unit tests
uv run python -m core.tui.ui_textual --smoke  # Headless TUI smoke self-check (rendering / streaming / completion / dialogs / permissions)
```

## Model Configuration

Built-in providers include Deepseek, Qwen, Kimi, and Z.AI (`core/client/models.json`); custom providers
can also be registered. For vision / thinking-level declarations and registry details, see
[`docs/configuration.md`](docs/configuration.md).

| Command | Description |
| --- | --- |
| `/provider` | Add/remove API Keys: model providers (written to `.nano-harness/.auth.json`) and web search providers (written to `.nano-harness/.web_search_auth.json`; environment variables are not read) |
| `/model` | Switch the current session's model from the configured providers' model lists (changes only the in-memory client and is not persisted; the default model is changed in `/settings`) |
| `/effort` | Switch the thinking level (`minimal` / `low` / `medium` / `high` / `max`) |
| `/login` (alias `/logout`) | Register / unregister custom providers and models |

## Using the TUI

Two columns: the left side is the session (card-based chat log + status line + input bar + footer), and
the right side is the Information panel (Todos / Background Tasks / Subagents; collapsed by default,
expanded automatically when there is activity, and clickable to collapse). For layout and UI modules,
see [`docs/tui.md`](docs/tui.md).

### Keybindings

| Action | Description |
| --- | --- |
| `Enter` | Send the message when no candidates are shown; with `/` command candidates shown, complete the selection first, then send |
| `Ctrl+J` | Insert a newline (with no `/` or `@` candidates, `Tab` does not indent and is ignored) |
| `/` | Show command candidates; `Tab`/`Enter` complete the selection, `↑`/`↓` moves through candidates |
| `Enter` / click in the `/skills` window | Invoke the selected skill directly |
| `Tab` in the `/skills` window | Fill the selected skill's invocation into the input bar (without sending), so you can add a follow-up message and send both together |
| `Ctrl+E` in the `/skills` window | Enable/disable the selected skill; while disabled it is dropped from the system prompt and not loaded by `load_skill`, so Enter / Tab / click only show a "disabled" notice; press `Ctrl+E` again to restore it |
| `Ctrl+E` in the `/mcp` window | Enable/disable the selected server; disabling disconnects it and removes its tools while keeping the config; toggling again reconnects |
| `@` | Typing `@` at line start or after a space shows project file candidates; `Enter` / `Tab` / click fills the picked path into the input without sending |
| `Esc` | Dismiss candidates; answer / cancel a pending prompt (deny permission, answer No to a Yes/No confirm, cancel clarify); otherwise interrupt the current turn; with no turn running, ask before cancelling running background tasks / subagents |
| `Ctrl+C` | Does not exit (copies text when there is a selection); use `/exit` or `Ctrl+Q` to exit |
| `Ctrl+←` / `Ctrl+→` | Widen/narrow the Information panel (20%–40%); when collapsed, `Ctrl+←` expands it, and `Ctrl+→` at the narrowest width collapses it |
| Mouse | In most dialog lists, clicking a row is the same as `Enter` (in the unregister dialog a click only selects); chat cards and Information panel sections/entries are clickable; a `■` at the end of a running Background Tasks / Subagents row stops that specific item (handles remain valid across turns, see [ADR-0009](docs/adr/0009-background-cancel.md)); in `/settings`, clicking a dropdown option persists the change immediately, and clicking an input enters edit mode |

`Ctrl+J` inserts a newline in every terminal; `Shift+Enter` / `Ctrl+Enter` only work in terminals that support the
kitty keyboard protocol; terminals without it treat both keys as `Enter` and send the message.

### Built-in Commands

| Command | Description |
| --- | --- |
| `/new` | New session |
| `/sessions` | Session picker |
| `/compact` | Compact the current context (can be interrupted with Esc) |
| `/fork` | List the current session's user messages; selecting one forks a new session just before that message and replays the history, with the original message text filled back into the input bar for editing |
| `/export` | Export the current session as a self-contained single-file HTML (`.nano-harness/exports/session-export-<ts>-<short-id>.html`, works offline): system prompt / tool definitions (from the request context record saved in the session, or rebuilt at export time and labelled when no record exists), messages, token summary, outline / search / filters; a toast shows the exported file path |
| `/skills` | Skill list: Enter/click sends the skill as a turn; Tab fills the invocation into the input bar; `Ctrl+E` enables/disables the selected skill |
| `/extensions` | Extension list including disabled entries and an optional `description`; `[user]` / `[builtin]` mark the source, while disabled entries and entries that failed to load show `(disabled)` / `(error)` before the source; `Ctrl+E` enables/disables the selection |
| `/mcp` | List of MCP server names: Enter shows that server's tool list (failed or disabled servers cannot be viewed); `Ctrl+E` enables/disables the selected server; `Insert` opens the JSON config window and `Ctrl+S` persists it; `Delete` deletes the server |
| `/provider` | Add/remove API Keys for model and web search providers |
| `/model` | Switch the current session's model |
| `/effort` | Switch the thinking level |
| `/settings` | Edit AgentConfig runtime parameters |
| `/login` (alias `/logout`) | Register/unregister custom providers and models |
| `/exit` (alias `/quit`) | Exit |

## Configuration Directory

The location of `.nano-harness/` follows the run mode (`prod` → `~/.nano-harness`, `dev` → `.nano-harness`
under the terminal's current directory at launch; see [Run](#run)). Both modes use the same directory name, so the entire tree can
be moved as a unit; the working directory / tool sandbox is always the launch directory (cwd) and never changes
with the mode. On first launch, `core.bootstrap.bootstrap()` creates the directory automatically (config,
sessions, skills, tasks, logs, and more; idempotent and thread-safe). For the full directory listing and
mode rules, see [`docs/configuration.md`](docs/configuration.md).

## Permission Policy

Every tool call is first adjudicated by the built-in permission gate (`before_tool`'s gate stage): the
hardcoded floor always denies dangerous terminal commands (`sudo`, etc.); users can write rules in
`.nano-harness/.permissions.json` (terminal command regexes plus `external_directory` policy / file-tool
path regexes plus outside-working-directory policy) to express allow / ask / deny; external extensions can also cast deciding votes via `decide()`,
and conflicts raise a confirmation card. For the decision order, rule format, and known risks, see
[`docs/permissions.md`](docs/permissions.md).

## Extension System

External extensions live in `.nano-harness/extensions/<name>/`. Without modifying the harness source, they
can hook into the main flow before/after LLM calls and before/after tool calls, or take over built-in
tool execution with `tool_execute`. For loading rules, event semantics, practical recipes, and
troubleshooting, see [`docs/extensions.md`](docs/extensions.md).

## Project Layout

| Path | Responsibility |
| --- | --- |
| `core/cli.py`, `main.py` | CLI entry: `core/cli.py` parses args and starts the TUI; `main.py` only calls it with `dev` as the default mode (`uv run main.py`) |
| `core/agent_loop.py`, `agent_step.py`, `turn_runtime.py` | Agent main loop, a single step (model call + tool dispatch), and the turn thread contract |
| `core/tui/` | Textual UI: app wiring, card / streaming rendering, commands and dialogs, Information panel |
| `core/tools/` | Tool base classes, registry, and `ToolPool`; built-in / extra tools and vision handling |
| `core/context/` | Session messages, two-layer context compaction, and long-term memory |
| `core/client/` | Provider / model registry and the streaming client |
| `core/extension/` | External extension system (events, stages, deciding votes) and built-in extensions (permission gate) |
| `core/mcp/` | MCP server connections and tool merging |
| `core/background_task.py`, `sub_agent.py`, `cron_scheduler.py` | Background tasks, subagents, and cron scheduling |
| `smoke/`, `tests/` | Headless TUI smoke self-check and unit tests |
| `docs/`, `examples/` | Project documentation and examples (config, extensions, s01–s18 tutorial scripts) |

For the full module map and main-loop details, see [`docs/architecture.md`](docs/architecture.md).

## Documentation Index

| Document | Contents |
| --- | --- |
| [`docs/architecture.md`](docs/architecture.md) | Module map of `core/`, the Agent main loop, two-layer context compaction, and robustness design |
| [`docs/tools.md`](docs/tools.md) | Tool system, built-in tool list, and background tasks |
| [`docs/tui.md`](docs/tui.md) | TUI layout and UI modules |
| [`docs/configuration.md`](docs/configuration.md) | Model registry, the `.nano-harness/` directory, `/settings` parameters, and compaction runtime parameters |
| [`docs/context-compaction.md`](docs/context-compaction.md) | Two-layer context compaction: triggers / retention budget, splitting and summarization, and behavior on model switch |
| [`docs/features.md`](docs/features.md) | MCP, Skills, Memory, and Cron scheduling |
| [`docs/permissions.md`](docs/permissions.md) | Permission policy: three-layer decision flow, rule file, extension deciding votes, and risks |
| [`docs/teams.md`](docs/teams.md) | Subagents: their own prompts, tool pools, and round limits |
| [`docs/extensions.md`](docs/extensions.md) | Complete guide to the external extension system |
| [`examples/`](examples/) | Screenshot `TUI.png`, config example `permission_config_example.json`, extension examples (`extension_example`, `jev-for-web-search`, `jev-for-terminal`), and tutorial scripts s01–s18 under `tutorials/` (agent-loop evolution examples; the teammate / task board / worktree features in s12 and s15–s18 are standalone prototypes that never made it into `core/`) |
