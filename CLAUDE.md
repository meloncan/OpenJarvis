# CLAUDE.md — OpenJarvis custom fork (meloncan)

Personal development fork of [open-jarvis/OpenJarvis](https://github.com/open-jarvis/OpenJarvis),
used to add custom skills / tools / agents (e.g. macOS control: volume, YouTube/music playback).

## Custom principles

1. **Prefer skills and config (`~/.openjarvis/`) over core edits.** Try, in order:
   skill TOML in `~/.openjarvis/skills/` → external MCP server via `[tools.mcp]` →
   new tool module → core change.
2. **Core changes live only on the `custom` branch and stay minimal.** Keep `main`
   a clean mirror of `upstream/main`; never commit to `main`.
3. Security-sensitive tools stay off unless deliberately enabled with restrictions
   (see "Security state" below).
4. Mark every core edit with a `[custom]` comment so upstream merges are easy to review
   (`git grep -n "\[custom\]"`), and list it under "Core changes" below.

## Core changes on `custom` (keep this list current)

### Think toggle — local Ollama models only (2026-12-07)

Upstream hard-codes `think=False` for Ollama (`engine/ollama.py`, "thinking eats the
budget"). qwen3.5:9b reasons much better with thinking on (multi-step math: wrong → right)
but is ~10–20 s slower, so it is a per-message UI toggle, default **off**.

| Layer | File | Change |
|---|---|---|
| UI | `frontend/src/components/Chat/InputArea.tsx` | "Think" pill next to Deep Research; shown only when the selected model has `owned_by === 'openjarvis'` (local) and Deep Research is off; sends `think` only for local models |
| UI state | `frontend/src/lib/store.ts`, `frontend/src/lib/sse.ts` | `thinkMode` (not persisted, default off); `ChatRequest.think?` |
| API | `src/openjarvis/server/models.py` | `ChatCompletionRequest.think: Optional[bool] = None` |
| API | `src/openjarvis/server/routes.py` | `_resolve_think()` forwards only when `_engine_key_for_model()` is `ollama` (server is the gate; cloud never sees it); raises `max_tokens` to ≥ `_THINK_MIN_MAX_TOKENS` (8192) when on; applied in `_handle_agent` (scoped + restored on the shared agent, under the model lock), `_handle_direct`, `_handle_stream` |
| Agent | `src/openjarvis/agents/_stubs.py` | `"think"` added to `_ALLOWED_ENGINE_OPTION_KEYS` |
| Agent | `src/openjarvis/agents/orchestrator.py` | keeps the tool-call turn's `thinking` in `Message.metadata` |
| Engine | `src/openjarvis/engine/ollama.py` | returns `result["thinking"]`; sends assistant `metadata["thinking"]` back as `thinking` |

Why the thinking round-trip: with think on, dropping the tool-call turn's reasoning made
qwen3.5 return an **empty answer** after the tool result ~1 in 3 times (A/B against raw
Ollama). With the round-trip: 5/5 OK.

Tests: `tests/server/test_think_toggle.py`, `tests/engine/test_ollama_thinking_roundtrip.py`,
`tests/agents/test_orchestrator_thinking.py`. Only `orchestrator` carries thinking across
tool turns; other agents (e.g. `native_react`) still drop it.

Known pre-existing failures (not ours): `tests/engine/test_gemma_cpp.py::TestGemmaCppLive`
(4 tests) fail without gemma.cpp weights, also on unmodified upstream.

### Hands-free "Hey Jarvis" voice mode (2026-12-08)

The Mac mini has no microphone; the iPad is the mic/speaker over Tailscale (below).
Wake word detection runs **in the browser** (openWakeWord `hey_jarvis` ONNX models on
onnxruntime-web, wasm, single-threaded). Nothing streams to the server until a command is
spoken. Frontend-only; the backend is unchanged.

| File | Role |
|---|---|
| `frontend/src/lib/wakeword/detector.ts` | TS port of openWakeWord streaming features + predict (mel → embedding → classifier, 80 ms chunks, first 5 scores zeroed) |
| `frontend/src/lib/wakeword/models.ts` | onnxruntime-web sessions; wasm URL via Vite `?url` |
| `frontend/src/lib/wakeword/audio.ts` | 16 kHz downsampler, energy endpointer + noise floor, WAV encoder, `cleanCommand()` strips a leaked "hey jarvis/헤이 자비스" |
| `frontend/src/hooks/useWakeWord.ts` | mic → AudioWorklet → detect → beep → record until 1.2 s of silence → `/v1/speech/transcribe` (WAV) → `onCommand`; paused while a reply streams or TTS is speaking |
| `frontend/public/wakeword/` | 3 ONNX models (3.7 MB, **CC BY-NC-SA 4.0**, see README) + `capture-worklet.js` |
| `frontend/src/components/Chat/InputArea.tsx` | "Hands-free" pill (shown when Speech-to-Text is enabled and an STT backend is up) + status line with the live wake score; `sendMessage(override?)` |
| `frontend/src/lib/store.ts`, `pages/SettingsPage.tsx` | `settings.wakeWordThreshold` (default 0.4 since 2026-12-09; 0.5 missed real wakes; a saved 0.5 is moved to 0.4 once) + "Hey Jarvis threshold" slider |
| `frontend/src/components/Chat/HandsFreeOverlay.tsx` | full-screen wave overlay while recording/transcribing (live mic level via `AnalyserNode`; tap to cancel) |
| `settings.speechLanguage` (default `ko`) | sent as `language` to `/v1/speech/transcribe` from hands-free **and** the mic button (`hooks/useSpeech.ts`). The server route ignores `[speech].language` from config (only the CLI reads it), and Whisper auto-detect turned short Korean into Chinese characters |
| `frontend/package.json` | `onnxruntime-web` 1.31.1 (exact); `allowScripts.protobufjs = false` (its postinstall is a version check, not needed) |

Verification:
- `npx vitest run src/lib/wakeword` covers the detector and the audio helpers.
- The real-model check matches the Python reference to 4 decimals. Run it with
  `WAKEWORD_AUDIO_DIR=<dir of 16 kHz wavs> npx vitest run scripts/wakeword`, outside
  `src/` so `tsc -b` ignores node types.
- Browser E2E in headless Chrome with an injected WAV-backed `getUserMedia`: detect (score 0.92),
  transcribe ("What is 17 times 23?"), send, answer "391", then back to listening.
  Chrome's `--use-file-for-fake-audio-capture` produced silence here, so the WAV is injected instead.

STT model: `base` (~0.3 s per command). `small` (927 MB, already cached) takes ~1 s; to switch, set `[speech] model = "small"` in `~/.openjarvis/config.toml` and restart the server.

Known limits:
- The model is English-trained: "Hey Travis" also scores 0.94, and a Korean-TTS
  "헤이 자비스" only scored 0.29. Tune the threshold on the real voice; the status line shows the score.
- Quiet voices: the wake model scores the same at −40 dB in clean audio (it is volume-invariant), and
  Whisper transcribes −30 dB fine. The command endpointer was the bottleneck, so the speech
  threshold is now 2.5× the noise floor, minimum RMS 80 (was 3× and 200, in `audio.ts` `NoiseFloor`).
- iOS: the page must stay in the foreground with the screen on. Turning the toggle on must
  be a tap, because of the audio policy.

`frontend/vite.config.ts`: `allowedHosts: ['.ts.net']` lets Tailscale Serve reach the Vite dev server.

### Google Data Sources from the iPad + auto-sync (2026-12-08)

| File | Change |
|---|---|
| `src/openjarvis/server/connectors_router.py` | `_oauth_callback_url()`: `OPENJARVIS_PUBLIC_URL` env overrides the OAuth redirect base (behind Vite's `changeOrigin` proxy the server only sees `localhost:8000`, so consent opened on the iPad never came back). Opt-in auto-sync: `start_auto_sync()` + `load_auto_sync_settings()` read `~/.openjarvis/auto-sync.toml` (`interval_minutes`, `connectors` allowlist; no file = off) |
| `src/openjarvis/server/app.py` | starts/stops the auto-sync thread on app startup/shutdown |
| `src/openjarvis/tools/digest_collect.py` | `_format_gcalendar` adds the date (`2026-12-11 (Fri) 12:00 AM`); with time only, the model could not tell which upcoming events were "this week" |
| `src/openjarvis/connectors/oauth.py` | `GOOGLE_ALL_SCOPES`: `gmail.readonly`, `calendar.readonly` + `calendar.events` (add events via the two-step tools). Upstream asks for `gmail.modify` and full `calendar` for the proactive agent's trash/archive/accept, which therefore won't work here |

Tests: `tests/server/test_custom_connectors_remote.py`; `tests/connectors/test_gmail.py` scope assertion updated.
Pre-existing failure (not ours): `tests/connectors/test_new_connectors_live.py` (needs real Oura credentials).

User config: `[tools] enabled` += `knowledge_search` (search synced data in `~/.openjarvis/knowledge.db`), `digest_collect` (live read of the last N hours from Gmail/Calendar). `~/.openjarvis/auto-sync.toml` = gcalendar + gmail every 15 min.
The server must be started with `OPENJARVIS_PUBLIC_URL=https://<host>.<tailnet>.ts.net` **only while connecting** a Google account. Token refresh does not use the redirect URI.
Google OAuth client: "Web application", redirect URIs `https://<host>.<tailnet>.ts.net/v1/connectors/{gcalendar,gmail}/oauth/callback`.

### Claude Code CLI engine `claude_cli` (2026-12-08)

The chat can use Claude through the logged-in `claude` CLI (`claude -p`, headless). Usage is billed to the Claude subscription, not an API key. It is opt-in, for personal use only.

| File | Change |
|---|---|
| `src/openjarvis/engine/claude_cli.py` (new) | `ClaudeCliEngine` (`@EngineRegistry.register("claude_cli")`). Healthy only when `~/.openjarvis/claude-cli.toml` sets `enabled = true`. Models are `claudecli:<model>`; the prefix avoids `claude-`, which the cloud router claims |
| `src/openjarvis/engine/__init__.py` | imports it |
| `src/openjarvis/server/routes.py` | `_claude_cli_engine_for()` + `_handle_claude_cli()`: `claudecli:*` bypasses the agent loop (stream and non-stream). `/v1/models` marks these models `owned_by: claude_cli`, which keeps the Think pill off |
| `src/openjarvis/server/models.py`, `frontend/src/lib/sse.ts`, `Chat/InputArea.tsx` | `conversation_id` on chat requests |
| `frontend/src/lib/store.ts` (`DEFAULT_CHAT_MODEL`, `preferredChatModel()`), `components/SetupScreen.tsx` | The web app opens on `claudecli:haiku` when the server offers it (models: haiku, sonnet, opus). An explicit Settings `defaultModel` still wins, and the server's hardware-based recommendation comes after it |

How it runs:
- No shell. The prompt goes in on stdin. Arguments:
  `-p --output-format stream-json --verbose --include-partial-messages --model <m> --append-system-prompt-file <persona> --setting-sources "" --strict-mcp-config --tools/--allowedTools WebSearch,WebFetch --permission-mode dontAsk`.
- Never `--bare`: that mode ignores the OAuth subscription login.
- The child environment drops `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, `CLAUDECODE` and `CLAUDE_CODE_*`. The server may itself be started from a Claude Code session.
- `claude` is found by absolute path (`~/.local/bin/claude`, ...).
- Each conversation maps to one CLI session in `~/.openjarvis/claude_cli/sessions.json` (0600), reused with `--resume`, sending only the new message. If the CLI reports "No conversation found", the engine starts a new session from the whole transcript.
- Requests without a `conversation_id` run with `--no-session-persistence`.
- Limits: timeout (`timeout_seconds`, default 180), one run at a time (others wait `queue_wait_seconds`, default 30, then fail "busy"). On client disconnect or timeout the process group is killed.
- A non-zero exit, a missing `result` event or `is_error` is reported as an error.
- The process and the run lock belong to a separate asyncio task, not to the response generator. A browser that disconnects can leave the generator unclosed, and anyio delivers cancellation more than once. The old design leaked the lock and every later request failed with "busy" (seen live 2026-12-08). Cleanup is shielded, and the lock is released in a `finally`. Regression tests: `test_abandoned_stream_*` and `test_client_disconnect_under_uvicorn_*`.
- Events (CLI 2.1.339): text deltas are `stream_event` → `content_block_delta` → `text_delta`. The final event is `type: result` with `result`, `session_id`, `is_error`, `subtype`.

Config: `~/.openjarvis/claude-cli.toml` (`enabled`, `models`, `timeout_seconds`, `queue_wait_seconds`, `tools`, optional `executable`, `persona_file`). The persona is `~/.openjarvis/claude_cli/persona.md`. The CLI pins the system prompt at a session's first request, so persona edits apply to new chats only.

Tests: `tests/engine/test_claude_cli.py` uses a fake `claude` that prints the real event shapes. Live checks (2026-12-08), all passed:
- single turn: first token 2.4 s
- resume: "what was my name?" answered correctly, first token 1.1 s
- WebSearch: ~13 s
- client abort: CLI killed in under 0.5 s
- 4 s timeout: CLI killed

Calendar (2026-12-08): `src/openjarvis/mcp/calendar_stdio.py` is a small read-only MCP server. It speaks stdio JSON-RPC and has no SDK dependency.
- Tools: `list_calendars`, `list_events`, `search_events`.
- It calls the Google Calendar API live with the Data Sources OAuth token (`calendar.readonly`), refreshing it on 401.
- When `claude-cli.toml` sets `calendar = true`, the engine writes `~/.openjarvis/claude_cli/mcp.json` and adds `--mcp-config`. With `--strict-mcp-config`, only this server loads. Only the three tools are allowed.
- Events carry a pre-formatted `when` (date, Korean weekday, time; all-day ends inclusive), because models misread raw Google fields and weekdays.
- Auth failures return the re-auth link (Testing-mode tokens expire every 7 days).
- Tests: `tests/mcp/test_calendar_stdio.py` and `test_calendar_mcp_*` in `tests/engine/test_claude_cli.py`.

Changing events (2026-12-08): `claude-cli.toml` `calendar_write = true` exposes `draft_event`, `draft_update` and `draft_delete`, plus `confirm_change` (the MCP env sets `JARVIS_CALENDAR_WRITE=1`).
- A draft is validated and stored in `~/.openjarvis/claude_cli/calendar_drafts.json` (0600, 10-minute TTL). It changes nothing and returns a preview (update drafts show before/after).
- `confirm_change(draft_id)` applies exactly the stored change. It is refused when the draft came from the same server process. The CLI spawns one MCP process per user turn, so the user's "yes" must arrive in a new message.
- Update and delete send the event etag as `If-Match`. A 412 means "changed elsewhere, draft again".
- Only primary-calendar events get an `event_id` in list/search results, so holiday calendars stay read-only. Recurring instances change one occurrence.
- Scope: `calendar.events` (`connectors/oauth.py`), next to `calendar.readonly`, which `calendarList` needs. A 403 "insufficient scopes" returns the re-auth link.
- Live check: add, then move to 16:00, then delete, each confirmed in the next message. Google shows the test event deleted.

Mac mini control (2026-12-08): `src/openjarvis/mcp/mac_stdio.py`, enabled with `claude-cli.toml` `mac_control = true` (server `jarvis_mac`).
- Tools:
  - `get_volume`, `set_volume` (0–100), `change_volume` (±, default +10), `set_mute`. These use AppleScript `set volume` and need no permission.
  - `play_youtube(query, kind=music|video)`: YouTube Data API search, key in `~/.openjarvis/secrets/youtube_api_key`. The first result opens in the existing YouTube tab (or a new one) in Chrome, as `music.youtube.com` for music.
  - `playback(pause|play|next|previous|status|close)`: fixed JS snippets run in the YouTube tab.
- No shell and no arbitrary commands. User values reach AppleScript only through `osascript` argv, and URLs are built from an 11-character id that has been validated.
- One-time Mac setup for the Chrome tools:
  1. macOS Automation permission for controlling Google Chrome.
  2. Chrome → View → Developer → "Allow JavaScript from Apple Events".
  Done 2026-12-08 without a screen: with Chrome quit, `browser.allow_javascript_apple_events = true` was written to
  `Default/Preferences` (not a MAC-protected pref; backup in `~/.openjarvis/backups/`), plus
  `defaults write com.google.Chrome AutoplayAllowed -bool true` so script-opened tabs play sound.
  Live chat check with Haiku: play, quieter, 꺼줘, 다시 실행해, 다음 곡 all worked (audio on the built-in speaker).
- Tests: `tests/mcp/test_mac_stdio.py` fakes osascript and the API. Live volume check: 33 → 35 → 33 via chat.

Why not the claude.ai Google Calendar connector: headless `claude -p` loads claude.ai connectors only with user settings. That also loads every user plugin, hook and MCP server (one test request created a 260k-token cache). In `-p` mode the CLI does not wait for connectors either: they appeared only when slow, failing plugin servers delayed startup (tested 2026-12-08, CLI 2.1.339). This was not deterministic.

qwen removed (2026-12-08): `ollama rm` of both models. `[intelligence] default_model = "claudecli:haiku"` (Haiku as default since 2026-12-08; Sonnet and Opus stay selectable). Gmail was dropped from `auto-sync.toml`.

Short spoken answers (2026-12-09): hands-free (Hey Jarvis) questions are sent with `spoken: true` (`InputArea.tsx` `sendMessage(text, true)`, `sse.ts`, `models.py`).
- `routes.py` `_mark_spoken()` appends `_SPOKEN_HINT` to the latest user message, for the CLI only: no markdown, lists, links or sources; 2–3 sentences, under 150 characters, unless that message itself asks for detail ("자세히", "길게"; live: 85 → 457 characters).
- The chat, traces and memory keep the original text. Typed questions are unchanged.
- Why: ElevenLabs bills per character. Live: weather 316 → 98 characters, schedule 77.
- Test: `test_route_spoken_question_asks_cli_for_short_answer`.
- Autoplay ("Speak replies automatically") reads only replies to spoken questions. The user message carries `spoken: true` (`types/index.ts`), and
  `ChatArea.tsx` checks `replyWasAskedByVoice()` (`lib/tts.ts`). Typed answers stay silent unless the read-aloud button is used. Test: `tts.test.ts`.

Limits:
- Other OpenJarvis tools (`knowledge_search` over synced data, `digest_collect`, calculator) are not exposed to Claude.
- If a chat switches models, the CLI session does not see the turns another model answered.

### Hosted NIM hidden without a key (2026-12-08)

`src/openjarvis/engine/nim.py` `health()` returns False for a hosted (cloud) endpoint when `NIM_API_KEY` is unset. NVIDIA's public catalog answers `/v1/models` without a key, so about 25 unusable NIM models filled the picker. Test: `tests/engine/test_nim.py`.

### ElevenLabs voice (2026-12-09, config only, no code change)

- `~/.openjarvis/config.toml` `[speech] tts_backend = "elevenlabs"`, `voice_id` = a voice the user designed (My Voices).
- The key is in `~/.openjarvis/secrets/elevenlabs_api_key` (0600). It is restricted to Text to Speech plus Voices read, with a monthly credit cap.
- The backend reads only the `ELEVENLABS_API_KEY` env var, so **start the server with `~/.openjarvis/start-server.sh`**. The script exports the key and `OPENJARVIS_PUBLIC_URL`, taken from `tailscale status`, then restarts `:8000`.
- Model: `eleven_flash_v2_5` (0.5 credit/char, chosen by the user over `eleven_multilingual_v2`). `start-server.sh` sets it through `ELEVENLABS_MODEL`.
- Checked: `/v1/speech/tts/health` → elevenlabs, and `/v1/speech/synthesize` returns WAV.

### Usage panel instead of the System panel (2026-12-09)

The chat's right-hand panel now shows usage. `ChatPage.tsx` renders `Chat/UsagePanel.tsx` in place of `SystemPanel` (energy, token counts, cloud price comparison). `SystemPanel.tsx` itself is untouched, so it is easy to restore.

| File | Role |
|---|---|
| `engine/claude_cli.py` | `save_rate_limits()` stores each CLI `rate_limit_event.rate_limit_info` in `~/.openjarvis/claude_cli/usage.json` (0600), and `load_rate_limits()` reads it back. Windows are under `unifiedWindows` (`five_hour`, `seven_day`, each with `utilization` 0–1 and `resetsAt`), so it refreshes on every reply at no extra cost |
| `server/usage_router.py` (new), `server/app.py` | `GET /v1/usage` returns `claude` (the windows above) plus `elevenlabs` (`/v1/user/subscription`, cached 60 s, which needs the key's **User: Read** permission). The key is never echoed |
| `frontend/src/components/Chat/UsagePanel.tsx`, `lib/usage.ts` | Meters: a 10px bar, a big % figure and a status label (여유 / 주의 ≥70% / 한도 임박 ≥90%, so not color alone). Claude windows get a tick for the share of the window already elapsed. ElevenLabs shows used and remaining tiles. Refreshes every 30 s and after each reply. Checked in headless Chrome, light and dark |

Tests: `tests/server/test_usage_router.py` and `frontend/src/lib/usage.test.ts`.

Google re-auth reminder (2026-12-09): the Google OAuth app is in Testing mode, so its refresh token dies 7 days after consent.
- `connectors/consent.py` (new) stores consent times in `~/.openjarvis/connectors/oauth_consent.json`.
- The OAuth callback in `connectors_router.py` records the time (`[custom]`). The first value, 2026-12-08 15:41, was seeded from the token files' mtime.
- `/v1/usage` `google` gives `state`: `ok`, `expiring` (24 h before), `expired` (the refresh grant is rejected; checked at most every 30 min, and Google's error body is never returned) or `not_connected`.
- Frontend: `Chat/GoogleReauthBanner.tsx` above the chat (dismissible until it actually expires) and a "구글 캘린더 연결" row in the usage panel, both linking to `/v1/connectors/gcalendar/oauth/start`.

### Follow-up listening and Mac mini voice output (2026-12-09)

**Follow-up listening.** After the reply to a hands-free command has finished (the text and, if autoplay is on, the voice), the iPad listens for 5 s without the wake word. It plays a 660 Hz beep and shows "이어서 말씀하세요…". If nothing is said, it silently goes back to waiting for "Hey Jarvis".
- Code: `hooks/useWakeWord.ts` `FOLLOW_UP_MS`, `awaitingReply`, plus `quietSince` with a 400 ms settle, because a reply's text can end a moment before its voice starts.
- Setting: Settings → "Follow-up listening" (`settings.handsFreeFollowUp`, default on).

**Mac mini voice output.** Settings → "Reply sound": This device / Mac mini (`settings.voiceOutputDevice`).
- With Mac mini, `lib/tts.ts` calls `POST /v1/speech/play-local` (`api.ts` `playOnMacMini`) instead of playing in the browser. The TTS store gets the device from `ChatArea.tsx`, so `tts.ts` does not import the app store.
- `server/speech_local_router.py` (new, registered in `app.py`) synthesizes with the configured TTS and plays the WAV with `/usr/bin/afplay` (fixed argv, temp file deleted).
- While it speaks, a playing YouTube video is turned down to 15% through Chrome JS and restored afterwards.
- The request returns when playback ends, which keeps hands-free "busy" for the whole utterance. One utterance at a time: a new one or `POST /v1/speech/stop-local` stops the current one by pid.

Verified:
- Headless Chrome E2E with a fake mic built from `say` clips, in both modes: wake → command → reply → follow-up opened → second command without the wake word → follow-up again → closed after 5.1 s of silence.
- In Mac mini mode the window opened only after `play-local` returned. That was tested at volume 0. Live ducking check, also at volume 0: video volume 1 → 0.15 while speaking → 1.

Tests: `tests/server/test_speech_local.py` and `frontend/src/lib/tts.test.ts` ("Mac mini output").

### Life Brain long-term memory (2026-12-09)

The vault is `~/Life_Brain` on the Mac mini (home folder, so no macOS privacy prompt). It is an Obsidian vault with its own `CLAUDE.md` (Korean, 10 rules) for Claude Code sessions run inside it.
- `Raw/` holds untouched sources. `Raw/inbox/` gets new memos.
- `Wiki/` holds compiled topic pages, with `index.md` (one line per page) and `me.md` (core profile, ≤20 lines).
- `Output/` holds generated results.

Jarvis uses it through `src/openjarvis/mcp/brain_stdio.py` (new MCP server `jarvis_brain`), enabled with `claude-cli.toml` `brain = true` and `brain_dir`.
- `brain_search`: at most 5 hits, each a summary plus 2 lines, Wiki only unless `include_raw`.
- `brain_read`: one page, capped at 4000 characters. Hidden folders and paths outside the vault are refused.
- `brain_index`: the wiki's table of contents.
- `brain_remember`: a new file in `Raw/inbox/`. It never overwrites, never edits the Wiki, and refuses ID, card and password patterns.

Token budget:
- Nothing is loaded up front. The persona allows `brain_search` only for personal questions and `brain_read` only when the summary is not enough.
- `Wiki/me.md` is appended to the system prompt once per conversation (`engine/claude_cli.py` `system_prompt_path()` writes `claude_cli/system_prompt.md`), and is skipped while it is still the empty template.

Compiling inbox memos into wiki pages is done by a Claude Code session in the vault, following the vault's CLAUDE.md. Jarvis does not do it.

Live check (Haiku, test copy of the vault):
- "1+1" made no tool call.
- A hobby question made one `brain_search` and no read, and cited the page.
- "기억해줘 …" saved an inbox memo with an absolute date.
- A card number was refused with no tool call.
- A where-do-I-live question was answered from `me.md` with no tool call.

Tests: `tests/mcp/test_brain_stdio.py`, `test_brain_mcp_and_core_profile`.

Also on this date the web app's default reply sound became the Mac mini (`voiceOutputDevice: 'macmini'`). A saved old default `'device'` is switched once.

## Remote access (Tailscale)

- `tailscale serve --bg 5173` makes `https://<host>.<tailnet>.ts.net` reachable from the tailnet only.
  The real hostname is intentionally kept out of this public repo. To see it, run `tailscale serve status`.
  HTTPS certificates are on and Funnel is **off**.
- HTTPS is required for browser mic access, so plain `http://100.x` will not work on the iPad.
- Status: `/Applications/Tailscale.app/Contents/MacOS/Tailscale serve status`.
  Disable: `... serve --https=443 off`.

## Install environment (as installed 2026-12-07)

| Item | Value |
|---|---|
| Machine | Mac mini, Apple M4, 16 GB unified memory, macOS 27.2 (26B123) |
| Repo path | `/Users/ksh/Project/openjarvis` (repo root = this file) |
| Base commit | `6d5f2efb44c6871d0c0bb036574f3a0eebb4ddc6` (upstream/main, 2026-12-06) |
| Package version | `jarvis, version 1.0.5.dev295+g6d5f2efb` (docs still say 0.1.0) |
| Python | 3.12.16 (uv-managed `.venv`; project requires `>=3.11,<3.14`) |
| uv | 0.13.13 (brew) |
| Rust | 1.100.1 stable via brew `rustup` (keg-only: `/opt/homebrew/opt/rustup/bin`) |
| Rust extension | `openjarvis_rust` 0.1.0, built with maturin (dev profile, editable) |
| Node | v26.13.1 (needed by `jarvis gui`) |
| Ollama | 0.40.21 (brew, `brew services` background service) |
| Models | `qwen3.5:9b` (default, 7.6 GB) · `qwen3.5:4b` (4.0 GB, fast comparison) |
| Engine | `ollama` (`jarvis init --engine ollama`; auto-detect would pick `mlx`) |
| Extras installed | `dev`, `server` (via `uv sync`), `desktop` (auto-installed by `jarvis gui`) |
| User config | `~/.openjarvis/config.toml` (original init output: `config.toml.init-orig`) |

### Git layout

```
origin    https://github.com/meloncan/OpenJarvis.git      (fetch/push)
upstream  https://github.com/open-jarvis/OpenJarvis.git   (fetch; push = DISABLED)
main   -> tracks upstream/main (clean mirror)
custom -> work branch (all local changes)
```

### Security state (intentional)

`jarvis init` enables `code_interpreter, web_search, file_read, shell_exec` by default.
They were reduced to `enabled = ["calculator", "think", "web_search"]` because:

- `shell_exec` (`src/openjarvis/tools/shell_exec.py:119`, `requires_confirmation=True`,
  capability `code:execute`) and `code_interpreter` (`tools/code_interpreter.py`,
  docker variant `tools/code_interpreter_docker.py`, `tools/docker_shell_exec.py`) execute code.
- `file_read` is **unrestricted** while `[security].allowed_dirs` is empty
  (`src/openjarvis/tools/_paths.py:31-34`). Set `allowed_dirs` before enabling it.
- `[security] profile = "personal"` is set (doctor recommendation): redact mode, rate limiting,
  no local engine/tool bypass, API server bound to 127.0.0.1 (`_SECURITY_PROFILES`, `core/config.py:1464`).
- Security policy code: `src/openjarvis/security/`, config `SecurityConfig` (`core/config.py:1432`),
  sandboxing `src/openjarvis/sandbox/`, `SandboxConfig` (`core/config.py:1554`).

## Daily commands

Run from repo root. Prefix with `uv run` (or `source .venv/bin/activate`).

```bash
# Chat / ask
uv run jarvis                                   # interactive chat
uv run jarvis ask "Hello"                       # one-shot, default model (qwen3.5:9b)
uv run jarvis ask -m qwen3.5:4b "Hello"         # other model
uv run jarvis ask --agent orchestrator --tools calculator,think "137*42?"
uv run jarvis ask --json --agent orchestrator --tools calculator "..."  # shows tool_results

# Web UI (API :8000 + Vite :5173; installs frontend npm deps + `desktop` extra on first run)
uv run jarvis gui                    # opens browser
uv run jarvis gui --no-browser       # headless; open http://127.0.0.1:5173
#   API server log: ~/.openjarvis/server.log
uv run jarvis serve --port 8000      # API server only (OpenAI-compatible /v1/chat/completions)

# Health
uv run jarvis doctor
brew services restart ollama ; ollama list

# Restart GUI: Ctrl-C the `jarvis gui` process, then re-run. If a port is stuck:
lsof -nP -iTCP:8000 -sTCP:LISTEN ; lsof -nP -iTCP:5173 -sTCP:LISTEN

# Tests / lint (CONTRIBUTING.md)
uv run pytest tests/ -v
uv run ruff check src/ tests/ && uv run ruff format --check src/ tests/
```

### Update / upstream sync

```bash
git fetch upstream
git checkout main && git merge --ff-only upstream/main && git push origin main
git checkout custom && git merge main          # or: git rebase main (if custom is unpublished)
# re-sync deps + rebuild Rust extension (include desktop so `jarvis gui` doesn't churn)
uv sync --extra dev --extra server --extra desktop
PATH=/opt/homebrew/opt/rustup/bin:$PATH uv run maturin develop -m rust/crates/openjarvis-python/Cargo.toml
uv run jarvis doctor
```

## Code structure map (for customization)

| Concern | Location |
|---|---|
| Registries (Tool, Agent, Skill, Engine, Memory, Channel, Connector…) | `src/openjarvis/core/registry.py` (`ToolRegistry` :121, `AgentRegistry` :117, `SkillRegistry` :141) |
| Tool base types | `src/openjarvis/tools/_stubs.py` — `ToolSpec` :120, `BaseTool` :140, `ToolExecutor` :182 |
| Built-in tool import list | `src/openjarvis/tools/__init__.py` — `_BUILTIN_TOOL_MODULES` (import triggers `@ToolRegistry.register`) |
| Tool collection for agents | `src/openjarvis/mcp/server.py` `_auto_discover_tools()` (hard-coded built-ins, then any extra `ToolRegistry` keys :209-230) |
| Tool selection from config | `src/openjarvis/system/builder.py` `_resolve_tools()` :464 (`[tools].enabled` or `[agent].tools`; CLI `--tools` overrides) |
| Simple reference tool | `src/openjarvis/tools/calculator.py` |
| Existing macOS integration code | `osascript`: `src/openjarvis/connectors/apple_music.py`, `channels/imessage_daemon.py`; local DB: `tools/apple_calendar.py` (sqlite) |
| Skills: config | `SkillsConfig` `core/config.py:1714` (`skills_dir = ~/.openjarvis/skills`) |
| Skills: discovery | `system/builder.py:241-245` scans `./skills` (cwd, highest precedence) then `~/.openjarvis/skills`; `skills/manager.py` `discover()` :68 (`skill.toml` or `SKILL.md` per dir) |
| Skills: format / loader / exec | `skills/loader.py`, `skills/types.py`, `skills/executor.py`, `skills/tool_adapter.py` (skills are exposed to agents as tools) |
| Skills: examples | `src/openjarvis/skills/data/*.toml` (stepped `[[skill.steps]]` with `tool_name` + `arguments_template`) |
| Skills: CLI | `jarvis skill list/install/run/sync…` (`cli/skill_cmd.py`) |
| Agents: base | `src/openjarvis/agents/_stubs.py` (`BaseAgent` :44, `ToolUsingAgent` :404) |
| Agents: registration | `@AgentRegistry.register("name")` in each module + import in `agents/__init__.py` |
| Agents: built-ins | `simple`, `orchestrator`, `native_react` (alias `react`), `deep_research`, `operative`, `proactive`, `claude_code`, `rlm`, … in `src/openjarvis/agents/` |
| Agent config | `AgentConfig` `core/config.py:1132` (`default_agent`, `tools`, `system_prompt[_path]`, `max_turns`) |
| Config schema root | `JarvisConfig` `core/config.py:1776`; loader `load_config()` :2080; TOML → dataclass `_apply_toml_section()` :1943; `jarvis init --full` dumps full reference |
| Config paths | `core/paths.py`, `DEFAULT_CONFIG_DIR` (`~/.openjarvis`, override `OPENJARVIS_HOME`) |
| MCP: external servers | `[tools.mcp]` → `MCPConfig` `core/config.py:987`, `resolve_mcp_servers()` :1065; wiring `system/builder.py:509+`; client `mcp/client.py`, `mcp/transport.py`; adapter `tools/mcp_adapter.py`; docs `docs/user-guide/mcp-external-servers.md` |
| MCP: OpenJarvis as server | `src/openjarvis/mcp/server.py` (`MCPServer`) |
| CLI commands | `src/openjarvis/cli/*_cmd.py` (entry `openjarvis.cli:main`) |
| API server | `src/openjarvis/server/routes.py` (`/v1/chat/completions` :159) |
| Rust crates | `rust/crates/*` (python binding: `rust/crates/openjarvis-python`), bridge `src/openjarvis/_rust_bridge.py` |

### Adding a custom tool (minimal recipe — docs: `docs/user-guide/tools.md` "Tool Registration")

1. Create `src/openjarvis/tools/<name>.py` with a `BaseTool` subclass decorated
   `@ToolRegistry.register("<name>")`, a `spec` property returning `ToolSpec(name, description,
   parameters=<JSON schema>, category, requires_confirmation, required_capabilities)` and
   `execute(**params) -> ToolResult`.
2. Add `"<name>"` to `_BUILTIN_TOOL_MODULES` in `src/openjarvis/tools/__init__.py`
   (that import is what runs the decorator; `MCPServer` then picks it up from `ToolRegistry`).
3. Enable it: `[tools] enabled = [..., "<name>"]` in `~/.openjarvis/config.toml`, or per call
   `jarvis ask --agent orchestrator --tools <name> "..."`.
4. Add a test under `tests/tools/`.

No-core-change alternative: implement the tool as a stdio/HTTP MCP server and register it under
`[tools.mcp] servers = "mcp-servers.json"` in `~/.openjarvis/`.
