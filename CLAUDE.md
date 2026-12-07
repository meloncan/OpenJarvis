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
