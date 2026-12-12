# Flock

A local desktop coding agent that runs on your own computer, in a browser window, with whichever model you already have:

- **an API key**: Anthropic API (Claude, native Messages API with prompt caching & extended thinking), OpenAI API, Gemini, DeepSeek, OpenRouter, Groq, Mistral, Together AI, OrcaRouter, or any OpenAI-compatible API
- **your subscription**: Claude (through Claude Code), ChatGPT (through Codex), Gemini (through Antigravity CLI), OpenCode Go
- **a model on your machine or server**: Ollama, LM Studio, llama.cpp, vLLM, or anything that speaks `/v1/chat/completions` with tool calls

The app is one small Python program (standard library only) plus a plain JavaScript page. No account, no telemetry, no
cloud of its own: it talks only to the model you connect and the websites the agent visits.

<p align="center"><img src="docs/screenshots/group-chat-and-editor.png" alt="A Group Chat in Flock: Claude, ChatGPT, Gemini and a DeepSeek worker fixing a signup page together, with the file they changed open in the built-in editor" width="100%"></p>

## What you get

- **Plug in API keys in seconds.** First-run Quick Connect right inside the chat window (and **Settings > Connections > Add**),
  automatic detection of existing environment variables (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `DEEPSEEK_API_KEY`,
  `OPENROUTER_API_KEY`, etc.), and per-connection key files in `FLOCK_HOME/keys/` (mode 600, never stored in JSON, never sent back to the browser).
  <br><br><img src="docs/screenshots/quick-connect.png" alt="First run: the Quick Connect card, with an API key detected from the environment" width="820"><br><br>
- **Multi-model Group Chats.** Put 2+ models (Claude, ChatGPT/Codex, Gemini, DeepSeek, or local models) in one shared room
  to collaborate on a goal in turns with delta-only Room Board delivery, live inline thinking and tool traces, per-model family
  color styling, soft turn budgets, Pass Baton, live steering, optional asynchronous **Shared Worker** or capped **Open** subagent
  policies (off / 1 shared worker / max 3 open), unanimous sign-off, anti-loop fuse, and full or mid-chat **Group Chat Forking**
  with fresh independent member sessions.
  <br><br><img src="docs/screenshots/group-chat-handoff.png" alt="Models handing work to each other in a Group Chat: ChatGPT passes the phone check to Gemini, which picks it up and reports back" width="820"><br><br>
  <img src="docs/screenshots/group-chat-setup.png" alt="Setting up a Group Chat: pick the council models and their order, a shared worker, and a turn budget" width="400"><br><br>
- **Embedded Subagents on any model.** Any chat can delegate work to a subagent on *any* connected model (e.g. a Claude chat
  calling a DeepSeek or local Ollama subagent, or vice versa) via the `Agent` tool (for API/local models) or the `harness_agent`
  MCP server (for Claude Code, Codex, and Antigravity CLIs). Every subagent is a real interactive child chat under its parent:
  open it to watch live progress, chat with it directly while the main chat keeps working, search main-chat history via `ParentContext`,
  save reusable **Named Subagents** with custom roles, and send findings back with `ReportToMain`.
- **Rich inline chat visuals & media.** Models can emit interactive SVG charts (```` ```chart ```` / ```` ```compare ````: bar, hbar,
  line, area, scatter, donut, progress, error bars, confidence bands, reference lines, `null` gaps), KPI stat tiles (```` ```numbers ````),
  sortable searchable tables with inline proportion bars (```` ```table ```` and auto-upgraded Markdown tables with Copy TSV),
  step timelines (```` ```steps ````), and callouts (`[!NOTE]`, `[!CAUTION]`, `[!TIP]`, `[!PREDICTION]`). Backticked local paths to
  images, audio, or video render inline as zoomable lightboxes and media players with a fullscreen video viewer.
  <br><br><img src="docs/screenshots/visuals-and-subagent.png" alt="A chat with stat tiles, a stacked bar chart, a callout and a sortable table, plus a DeepSeek subagent the main model called" width="820"><br><br>
- **Chat, files and preview side by side.** A collapsible chat list with editable **Sections** (`General`, `Work`, `Personal`),
  nested groups, multi-select, archive/cleanup with one-click Undo, chat **Forking** across any engine, a file tree you can drag
  files from into the message, a code editor (CodeMirror), a live preview of the project's pages, and a **Browser** tab that shows the agent's browser
  live (you can click, scroll and type in it too, or go somewhere with its address bar).
  <br><br><img src="docs/screenshots/chat-and-live-preview.png" alt="Chat on the left, a live preview of the project's page on the right" width="820"><br><br>
- **Studio: a shared poster, PDF and presentation editor.** Open any `.pdf` or `.pptx` (or create a new poster or deck from
  the file tree) in an interactive canvas editor shared live between you and your agents: drag, resize, rotate, restyle,
  re-type text, reorder layers, edit slide animations, undo/redo, and export to PDF, PPTX or PNG. Agents read your canvas
  selection and hand edits and update the open document in place via `studio_get_state`, `studio_apply_ops` and `studio_new`
  (or `tools/studio.py`), with revision conflict protection so agent changes never clobber yours. Install its optional worker
  with `python install.py --with-studio` (PyMuPDF + python-pptx); without it, PDFs and decks still open in the built-in viewer
  and annotator.
- **A viewer and editor for every common file.** Images (zoom and pan), PDF (Studio canvas editor plus quick annotation and
  read-only archive viewing), video and audio, rendered markdown, editable CSV and genomics tables (VCF, BED, GFF, SAM),
  JSON and XML trees, Jupyter notebooks, editable Word, Excel and PowerPoint, ZIP and TAR archives (browse, preview PDFs/HTML/images
  and download individual entries or whole archives), 3D models (glTF, STL, OBJ, PLY), molecules (PDB, mmCIF, SDF, MOL2, XYZ),
  FASTA/FASTQ statistics, fonts, SQLite tables, and a hex view for anything else. Text files switch between View and Source. All offline.
  <br><br><img src="docs/screenshots/file-viewers.png" alt="Built-in viewers and editors: an editable CSV table, a 3D model, rendered Markdown and a JSON tree" width="820"><br><br>
- **The tools a coding agent needs:** Read, Write, Edit, Bash, Glob, Grep, WebSearch, WebFetch, a real Browser
  (built in: it drives Chrome, or Edge or Chromium, and you watch it in the Browser tab: open, click, type, scroll, select,
  upload, console, eval, screenshot, downloads, and a check that reads chart text from canvases), View (native vision),
  Computer (opt-in screen & desktop control with explicit Allow/Deny cards and Esc safety stop), Agent (subagents), TodoWrite,
  Notes, OrganizeChats, and Skills (including the bundled `charts` skill).
- **Mid-turn steering, live activity, and restart resilience.** Send a follow-up while a turn is running to steer it at the next step;
  long commands show live activity and their latest output line; running turns survive app restarts and reconnect cleanly.
- **Fast, Think, Deep (plus native CLI effort levels).** One switch per chat: no thinking, thinking, or deep thinking; Claude Code,
  Codex, and Antigravity connections expose their native effort levels (`Low` to `Max`).
  <br><br><img src="docs/screenshots/model-picker.png" alt="The model picker: every connected model with its status, and the Fast / Think / Deep switch" width="400"><br><br>
- **Long chats that stay cheap.** The system prompt and tool list never change mid-chat, so providers' prompt caches
  keep hitting. Near the context limit (default 85%) the chat is compacted into a summary that keeps your requests, the
  chat's notes and its turn log.
- **Memory per chat:** a `notes.md` the agent keeps (and you can edit) and a `log.md` of every turn.
- **Imports:** skills and MCP servers from Claude Code and Codex, linked rather than copied (their keys stay put). Drop a ChatGPT or
  Claude.ai data export on the chat list (or Settings > Import), or sync Claude Code and Codex sessions from this computer.
- **Updates itself from GitHub**: checks for a new version on start and every 12 hours (can be turned off), shows what's new,
  and updates in one click with backup and rollback.
- **Optional extras:** **Studio** (poster, PDF and presentation canvas editor via `--with-studio`), local **speech to text**
  (live streaming Whisper on your computer via `--with-dictation`), a **model-server launcher** (start, switch and stop
  local/remote model servers via `profile.json`), and **Meetings** (built into Flock via `--with-meetings`).

## Quick start

You need **Python 3.11 or newer**. On Windows also **Git for Windows** (its bash runs the agent's commands). For the
Browser tool, **Google Chrome** (or Microsoft Edge or Chromium); only without any of them, **Node.js 20 or newer**.

```bash
git clone https://github.com/TremayneKS/flock.git
cd flock
python install.py
python run.py --open
```

`install.py` sets up web search and the Browser tool inside the app's own data folder, checks everything else, starts
the app once to prove it works, and tells you what (if anything) is missing. Nothing is installed globally (the one
exception: Playwright's Chromium, when the computer has none of Chrome, Edge or Chromium). Run it again any time; it skips what
is already done.

Then in the app: pick a provider in the **Quick Connect** card (or **Settings > Connections > Add**), paste your API key
(or let it pick up your environment variable), and start chatting.

Using an AI agent to install it? Point it at [INSTALL.md](INSTALL.md): exact commands per operating system, with a
check after each step.

## Connecting a model

| Group | Choices | What you need |
|---|---|---|
| API key | Anthropic API (Claude), OpenAI API, Gemini, DeepSeek, OpenRouter, Groq, Mistral, Together AI, OrcaRouter | an API key from the provider (or set `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `DEEPSEEK_API_KEY`, etc.) |
| Your subscription | Claude (via Claude Code) | `npm i -g @anthropic-ai/claude-code`, then run `claude` once and sign in |
| | ChatGPT (via Codex) | `npm i -g @openai/codex`, then `codex login` once |
| | Gemini (via Antigravity CLI) | install `agy` and sign in |
| | OpenCode Go | an OpenCode Go key |
| Local model | Ollama, LM Studio, llama.cpp, vLLM | the server running (the preset shows the command) |
| Other | Custom OpenAI-compatible | its `/v1` address, model name, key if any |

CLI subscriptions (`claude`, `codex`) appear automatically when installed; they run the agent with that tool's own engine
and your plan's limits. Everything else (including native Anthropic Messages API and OpenAI-compatible APIs) runs through
the app's own agent loop.

Keys you type into Quick Connect or Settings are saved one per file in `FLOCK_HOME/keys/` (mode 600 on macOS and Linux),
never in a settings JSON file, and never sent back to the browser page. You can also use environment variables or a key
file referenced in a local `profile.json`.

## Where things live

| | Default | Change with |
|---|---|---|
| App data: chats, logs, settings, keys, tools | `~/.flock` (keeps existing `~/.nest` / `~/.raven` / `~/.kc-harness`) | `FLOCK_HOME` (or `KCH_HOME`) |
| What `install.py` sets up (venvs, Playwright MCP) | `FLOCK_HOME/tools` | `FLOCK_TOOLS` (or `KCH_TOOLS`) |
| This computer's own setup (optional) | `FLOCK_HOME/profile.json` | `FLOCK_PROFILE` (or `KCH_PROFILE`) |
| Port | `8780` (previews on `8781`) | `FLOCK_PORT` (or `KCH_PORT`) |
| The Bash tool's shell | Git Bash on Windows, `bash` elsewhere | `FLOCK_BASH` (or `KCH_BASH`) |
| Claude Code / Codex / Antigravity CLI | found on PATH | `FLOCK_CLAUDE` / `FLOCK_CODEX` / `FLOCK_AGY` (or `KCH_*`) |
| Tailscale CLI (Settings > Phone) | found on PATH or in its installer's folder | `FLOCK_TAILSCALE` (or `KCH_TAILSCALE`), or `"tailscale"` in the profile |

Inside `FLOCK_HOME` (legacy `KCH_HOME` / `RAVEN_HOME` also work): `config.json` (what you changed in the app, only the differences from the defaults), `keys/`,
`chats/<id>/` (`messages.jsonl`, `notes.md`, `log.md`), `logs/`, `workspace/` (default home for new projects),
`tools/` (what `install.py` set up), `cache/`, `browser/`.

**Nothing personal lives in the repository.** Anything specific to one machine (a model server to start, keys kept
elsewhere, extra paths, folders to fence off, a few lines about you for the system prompt) goes in a hand-written
`profile.json` outside it. [examples/profile.example.json](examples/profile.example.json) explains every field.

## On your phone (Settings > Phone)

Use Flock from your phone's browser, privately, over [Tailscale](https://tailscale.com). The work still runs on your
computer, and Flock keeps listening on `127.0.0.1` only.

1. Install Tailscale on the computer and on the phone, and sign in to **the same account** on both.
2. On the computer: **Settings > Phone > Turn on**. Flock finds Tailscale, this computer's private `*.ts.net` name and
   your login by itself, then adds one Tailscale Serve route, `https://<computer>.<tailnet>.ts.net[:port]/` to
   `http://127.0.0.1:8780`. It uses port 443, or the next free one (8443, 10000, ...) if you already serve something
   there; your other routes are never changed. Nothing to edit by hand.
3. On the phone: scan the QR code or open the address shown (Copy button). Optional: browser menu > **Add to Home
   screen**.

Use **+ > Add photos** to attach one or more JPEG, PNG, WebP, GIF or BMP images (up to 15 MB each).
Choose **Reference a file** to search the project on the computer instead. Check the thumbnails before sending.
Uploads are stored in the chat folder on the PC. Removing a thumbnail from the draft does not erase the uploaded file.

Tap the microphone to dictate. In Automatic mode, Flock requests on-device speech on supported phones. Otherwise
the text box opens and you can tap the microphone on your keyboard. Keyboard dictation uses your device's settings.
If you explicitly choose browser speech recognition in **Settings > General**, the browser may send audio to its provider.
Use **Off** to hide Flock's mic. Review the text and tap Send.

Tap the model name, choose **Subagents**, then open a conversation. The list includes nested conversations
under their parents, with active branches first. You can send a photo directly to a subagent and change its
model for the next message without changing the parent chat. Reloading the same tab restores the open chat,
including a subagent. Flock keeps up to 40 drafts per browser for up to 14 days, including unsent text and
attachment paths. Use a trusted browser. Project previews on the separate loopback port stay on the desktop.

Only your own Tailscale login gets in. Anyone else on your tailnet, a tagged device, another website, or the public
internet gets "not shared with you", and Settings > Phone shows the last refused attempt and why. Funnel (public
access) is never used. **Turn off** stops the phone at once and removes only Flock's own route. The page names the fix
for each problem: Tailscale not installed, disconnected or signed out, MagicDNS or HTTPS certificates off (it shows
Tailscale's approval link), no free port, the account or route changed. Phone setup works only in the window on the
computer itself, never from the phone. The computer must stay on and awake with Tailscale connected and Flock running.

A `"remote"` block in `profile.json` (`{"hosts": [...], "tailscale_logins": [...]}`) still works for other setups.
Its logins apply only to its own hosts, and Settings > Phone's login only to its own host.

## Updating

Settings > Updates checks this repository on start and then every 12 hours, in the background (a switch there turns
the automatic checks off; nothing is installed without your click). When there is a new version, a dot appears on
the Settings button and the Updates page shows what's new with an **Update** button:

- **A git clone** follows its branch: Update is `git pull --ff-only`. It refuses, and changes nothing, when you have
  local changes or commits of your own (then pull by hand). Undo goes back to the commit before.
- **A zip download** follows releases: Update downloads the new release from GitHub, checks it, keeps every file it
  replaces in `FLOCK_HOME/updates/`, then copies the new files in. **Roll back** puts the old ones back.

Either way your data (`FLOCK_HOME`: chats, keys, settings) and profile are never touched. **Restart now** starts the
new version on the same port; running turns and model servers carry on across the restart.

## Safety

- The app listens on `127.0.0.1` only. Every request's Host and Origin are checked and every change needs a custom
  header (`X-Flock-App: 1` (legacy `X-KC-App: 1` also accepted)), so a web page open in your browser cannot drive it. Project previews are served from a second
  port so a previewed page cannot reach the app's API either.
- Phone access (Settings > Phone) is off until you turn it on. Requests through it must come over Tailscale Serve from
  your own Tailscale login. A request that came through any proxy but claims to be `127.0.0.1` is refused.
- **The agent runs commands as you, with your permissions. There is no sandbox.** Use it on projects you are happy for
  it to change, and keep backups (git). The tools refuse to read common credential stores (SSH keys, cloud CLI
  credentials, browser password stores, `.netrc`, the app's own `keys/`, ...; add your own with `deny_extra`), which
  stops accidents, not a determined attacker.
- With the Claude, ChatGPT, and Antigravity CLI plan connections, those CLIs run their own tools without asking for
  approval (that is how the app drives them). Same caution applies.
- Web pages, search results and files the agent reads can contain instructions aimed at it. Treat what it fetched as
  untrusted, like you would yourself.

## For developers

- `harness/` the server and agent (Python standard library only). `web/` the page (vanilla JS, no build step).
  `harness/servers/search.py` the web research MCP server; `harness/servers/agents.py` the subagents MCP server;
  `harness/servers/computer.py` the desktop Computer tool MCP server. [AGENTS.md](AGENTS.md) (CLAUDE.md imports it) maps
  the code for AI coding agents.
- Tests (all run against isolated temp `KCH_HOME` folders via `tools/testhome.py`, never touching live user data):
  `tools/test_public_release.py`, `tools/test_studio_editor.py`, `tools/test_zip_viewer.py`, `tools/test_group_chat.py`,
  `tools/test_cli_turn_finish.py`, `tools/test_interrupted_tool_calls.py`, `tools/test_subagent_tools.py`,
  `tools/test_visual_rule.py`, `node tools/test_visuals.mjs`, `tools/test_fork.py`, `tools/test_steer.py`,
  `tools/test_resume.py`, `tools/test_chat_import.py`, `tools/test_computer.py`, `tools/test_dictation.py`,
  `tools/test_never_down.py`, `tools/smoke.py`.
- `tools/publish.py scan` checks the repository for secrets, keys, emails, and personal paths.
- Dependencies are pinned in `deps/`; `python tools/lock_deps.py` regenerates them from `requirements-*.txt` and `mcp.PLAYWRIGHT_MCP`.
- The editor bundle `web/editor/cm.js` is prebuilt (`cd tools/editor && npm ci && node build.mjs`); the 3D viewer bundle
  `web/vendor/three/three-viewer.js` is prebuilt (`cd tools/three && npm ci && node build.mjs`).

## License

MIT, see [LICENSE](LICENSE). Bundled third-party code and fonts keep their own licenses: [THIRD_PARTY.md](THIRD_PARTY.md).
