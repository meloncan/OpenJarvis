"""[custom] ``claude_cli`` engine: Claude Code CLI in headless mode.

Runs the locally installed, logged-in ``claude`` binary
(``claude -p --output-format stream-json``), so replies are billed to the
user's Claude subscription instead of an API key. Personal, single-user use.

* Opt-in: healthy only when ``~/.openjarvis/claude-cli.toml`` has
  ``enabled = true``. Models are advertised as ``claudecli:<model>``. The
  prefix deliberately avoids ``claude-``, which the cloud router claims.
* The process is started without a shell; the user message goes in on stdin.
* ``ANTHROPIC_API_KEY`` (and other variables that would switch billing or
  leak a parent Claude Code session) are removed from the child environment.
* Each OpenJarvis conversation maps to one CLI session (``--resume``).
* Timeout, cancellation (the process group is killed), one run at a time.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Sequence, Tuple

from openjarvis.core.registry import EngineRegistry
from openjarvis.core.types import Message
from openjarvis.engine._stubs import InferenceEngine

logger = logging.getLogger(__name__)

MODEL_PREFIX = "claudecli:"

# Removed from the child environment. ANTHROPIC_API_KEY / AUTH_TOKEN /
# BASE_URL would switch the CLI to API billing or another endpoint; the
# CLAUDE_CODE_* / CLAUDECODE variables belong to a parent Claude Code session
# when the server itself was started from one.
_STRIP_ENV_EXACT = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "CLAUDECODE",
        "CLAUDE_PID",
        "CLAUDE_EFFORT",
    }
)
_STRIP_ENV_PREFIXES = ("CLAUDE_CODE_",)

_EXECUTABLE_CANDIDATES = (
    "~/.local/bin/claude",
    "/opt/homebrew/bin/claude",
    "/usr/local/bin/claude",
)

_DEFAULT_PERSONA = (
    "You are Jarvis, the user's personal assistant, answering through the "
    "OpenJarvis chat UI (often by voice). Reply in the user's language, "
    "concisely. Use web search for current information. You cannot read or "
    "write files or run commands here, and you do not keep memories outside "
    "this conversation.\n"
)

# One CLI run at a time, across threads and event loops. A plain Lock (not
# RLock) because the async path acquires and releases it without blocking.
_RUN_LOCK = threading.Lock()


class ClaudeCliError(RuntimeError):
    """The CLI failed, timed out, was busy, or returned no result."""


def _config_dir() -> Path:
    from openjarvis.core.paths import get_config_dir

    return get_config_dir()


@dataclass
class ClaudeCliSettings:
    enabled: bool = False
    executable: str = ""
    models: Tuple[str, ...] = ("sonnet", "opus")
    timeout_s: float = 180.0
    queue_wait_s: float = 30.0
    tools: Tuple[str, ...] = ("WebSearch", "WebFetch")
    # Read-only Google Calendar MCP server (openjarvis.mcp.calendar_stdio).
    calendar: bool = False
    # Also offer draft_event/draft_update/draft_delete + confirm_change
    # (two-step, server-enforced).
    calendar_write: bool = False
    # Mac mini control MCP server (openjarvis.mcp.mac_stdio): volume, YouTube.
    mac_control: bool = False
    # Life Brain long-term memory (openjarvis.mcp.brain_stdio): read the
    # Obsidian wiki, add memos to Raw/inbox. Wiki/me.md joins the prompt.
    brain: bool = False
    brain_dir: Path = field(default_factory=lambda: Path.home() / "Life_Brain")
    persona_file: Optional[Path] = None
    work_dir: Path = field(default_factory=lambda: _config_dir() / "claude_cli")

    @property
    def persona_path(self) -> Path:
        return self.persona_file or (self.work_dir / "persona.md")


def load_settings() -> ClaudeCliSettings:
    """Read ``~/.openjarvis/claude-cli.toml``; a missing file means disabled."""
    import tomllib

    path = _config_dir() / "claude-cli.toml"
    settings = ClaudeCliSettings()
    if not path.exists():
        return settings
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        logger.warning("ignoring %s: %s", path, exc)
        return settings
    settings.enabled = bool(data.get("enabled", False))
    settings.executable = str(data.get("executable", "") or "")
    models = [str(m).strip() for m in data.get("models", []) if str(m).strip()]
    if models:
        settings.models = tuple(models)
    settings.timeout_s = float(data.get("timeout_seconds", settings.timeout_s))
    settings.queue_wait_s = float(data.get("queue_wait_seconds", settings.queue_wait_s))
    if "tools" in data:
        settings.tools = tuple(str(t).strip() for t in data["tools"] if str(t).strip())
    settings.calendar = bool(data.get("calendar", False))
    settings.calendar_write = settings.calendar and bool(
        data.get("calendar_write", False)
    )
    settings.mac_control = bool(data.get("mac_control", False))
    settings.brain = bool(data.get("brain", False))
    if data.get("brain_dir"):
        settings.brain_dir = Path(str(data["brain_dir"])).expanduser()
    if data.get("persona_file"):
        settings.persona_file = Path(str(data["persona_file"])).expanduser()
    return settings


def find_executable(configured: str = "") -> Optional[str]:
    """Absolute path of the ``claude`` binary (services may have a short PATH)."""
    candidates: List[str] = []
    if configured:
        candidates.append(configured)
    candidates.extend(_EXECUTABLE_CANDIDATES)
    found = shutil.which("claude")
    if found:
        candidates.append(found)
    for cand in candidates:
        path = Path(cand).expanduser()
        if path.is_absolute() and path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def child_env(base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = dict(os.environ if base is None else base)
    for key in list(env):
        if key in _STRIP_ENV_EXACT or key.startswith(_STRIP_ENV_PREFIXES):
            env.pop(key, None)
    return env


CALENDAR_SERVER = "jarvis_calendar"
CALENDAR_TOOLS = ("list_calendars", "list_events", "search_events")
CALENDAR_WRITE_TOOLS = ("draft_event", "draft_update", "draft_delete", "confirm_change")


def mcp_config_path(settings: ClaudeCliSettings) -> Path:
    return settings.work_dir / "mcp.json"


MAC_SERVER = "jarvis_mac"
MAC_TOOLS = (
    "get_volume",
    "set_volume",
    "change_volume",
    "set_mute",
    "play_youtube",
    "playback",
)


BRAIN_SERVER = "jarvis_brain"
BRAIN_TOOLS = ("brain_search", "brain_read", "brain_index", "brain_remember")


def _uses_mcp(settings: ClaudeCliSettings) -> bool:
    return settings.calendar or settings.mac_control or settings.brain


def write_mcp_config(settings: ClaudeCliSettings) -> Optional[Path]:
    """MCP servers handed to the CLI (only ours, via --strict-mcp-config)."""
    if not _uses_mcp(settings):
        return None
    base_env: Dict[str, str] = {}
    for key in ("OPENJARVIS_HOME", "OPENJARVIS_PUBLIC_URL"):
        if os.environ.get(key):
            base_env[key] = os.environ[key]
    servers: Dict[str, Any] = {}
    if settings.calendar:
        env = dict(base_env)
        if settings.calendar_write:
            env["JARVIS_CALENDAR_WRITE"] = "1"
        servers[CALENDAR_SERVER] = {
            "type": "stdio",
            "command": sys.executable,
            "args": ["-m", "openjarvis.mcp.calendar_stdio"],
            "env": env,
        }
    if settings.mac_control:
        servers[MAC_SERVER] = {
            "type": "stdio",
            "command": sys.executable,
            "args": ["-m", "openjarvis.mcp.mac_stdio"],
            "env": dict(base_env),
        }
    if settings.brain:
        servers[BRAIN_SERVER] = {
            "type": "stdio",
            "command": sys.executable,
            "args": ["-m", "openjarvis.mcp.brain_stdio"],
            "env": {**base_env, "JARVIS_BRAIN_DIR": str(settings.brain_dir)},
        }
    config = {"mcpServers": servers}
    path = mcp_config_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=1), encoding="utf-8")
    return path


def allowed_tools(settings: ClaudeCliSettings) -> List[str]:
    names = list(settings.tools)
    if settings.calendar:
        names += [f"mcp__{CALENDAR_SERVER}__{t}" for t in CALENDAR_TOOLS]
    if settings.calendar_write:
        names += [f"mcp__{CALENDAR_SERVER}__{t}" for t in CALENDAR_WRITE_TOOLS]
    if settings.mac_control:
        names += [f"mcp__{MAC_SERVER}__{t}" for t in MAC_TOOLS]
    if settings.brain:
        names += [f"mcp__{BRAIN_SERVER}__{t}" for t in BRAIN_TOOLS]
    return names


def system_prompt_path(settings: ClaudeCliSettings) -> Path:
    """The persona, plus the Life Brain core profile (Wiki/me.md) when enabled.

    The CLI pins the system prompt at a session's first request, so the core
    profile costs one cached block per conversation, not per message.
    """
    if not settings.brain:
        return settings.persona_path
    from openjarvis.mcp.brain_stdio import core_profile

    core = core_profile(settings.brain_dir.expanduser().resolve())
    if not core:
        return settings.persona_path
    combined = settings.work_dir / "system_prompt.md"
    persona = settings.persona_path.read_text(encoding="utf-8")
    combined.write_text(
        f"{persona.rstrip()}\n\n## 사용자 핵심 정보 (Life Brain: Wiki/me.md)"
        f"\n\n{core}\n",
        encoding="utf-8",
    )
    return combined


def build_args(
    executable: str,
    settings: ClaudeCliSettings,
    model: str,
    *,
    resume: Optional[str] = None,
    persist: bool = True,
    system_prompt: Optional[Path] = None,
) -> List[str]:
    tools = ",".join(settings.tools)
    args = [
        executable,
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--model",
        model,
        "--append-system-prompt-file",
        str(system_prompt or settings.persona_path),
        # Isolation: no user/project settings (hooks, plugins) and only our own
        # MCP servers. Not --bare: that mode ignores the subscription login.
        "--setting-sources",
        "",
        "--strict-mcp-config",
        "--tools",
        tools,
        "--allowedTools",
        ",".join(allowed_tools(settings)),
        # Non-interactive: anything outside --allowedTools is denied.
        "--permission-mode",
        "dontAsk",
    ]
    if _uses_mcp(settings):
        args += ["--mcp-config", str(mcp_config_path(settings))]
    if resume:
        args += ["--resume", resume]
    if not persist:
        args.append("--no-session-persistence")
    return args


def text_delta(event: Dict[str, Any]) -> Optional[str]:
    """Text of a ``stream_event`` / ``content_block_delta`` / ``text_delta``."""
    if event.get("type") != "stream_event":
        return None
    inner = event.get("event") or {}
    if inner.get("type") != "content_block_delta":
        return None
    delta = inner.get("delta") or {}
    if delta.get("type") != "text_delta":
        return None
    text = delta.get("text")
    return text if isinstance(text, str) else None


def _is_message_start(event: Dict[str, Any]) -> bool:
    return (
        event.get("type") == "stream_event"
        and (event.get("event") or {}).get("type") == "message_start"
    )


def _result_error(result: Dict[str, Any]) -> str:
    errors = result.get("errors")
    if isinstance(errors, list) and errors:
        return "; ".join(str(e) for e in errors)
    return str(result.get("result") or result.get("subtype") or "unknown error")


# ---------------------------------------------------------------------------
# Subscription usage (rate_limit_event)
# ---------------------------------------------------------------------------

USAGE_FILE = "usage.json"


def save_rate_limits(work_dir: Path, info: Any) -> None:
    """Keep the latest ``rate_limit_info`` the CLI reported (usage panel)."""
    if not isinstance(info, dict):
        return
    try:
        work_dir.mkdir(parents=True, exist_ok=True)
        path = work_dir / USAGE_FILE
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"seen_at": time.time(), "info": info}), "utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        logger.debug("could not save Claude usage", exc_info=True)


def load_rate_limits(work_dir: Path) -> Optional[Dict[str, Any]]:
    """Return ``{"seen_at", "info"}`` from the last CLI run, or None."""
    try:
        data = json.loads((work_dir / USAGE_FILE).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return (
        data if isinstance(data, dict) and isinstance(data.get("info"), dict) else None
    )


# ---------------------------------------------------------------------------
# Conversation -> CLI session mapping
# ---------------------------------------------------------------------------


class SessionStore:
    """``conversation_id -> session_id`` in ``<work_dir>/sessions.json``."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def _read(self) -> Dict[str, str]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return {str(k): str(v) for k, v in data.items()}
        except (OSError, ValueError, AttributeError):
            return {}

    def get(self, conversation_id: str) -> Optional[str]:
        with self._lock:
            return self._read().get(conversation_id)

    def set(self, conversation_id: str, session_id: str) -> None:
        self._update(conversation_id, session_id)

    def delete(self, conversation_id: str) -> None:
        self._update(conversation_id, None)

    def _update(self, conversation_id: str, session_id: Optional[str]) -> None:
        with self._lock:
            data = self._read()
            if session_id is None:
                data.pop(conversation_id, None)
            else:
                data[conversation_id] = session_id
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=1)
            os.replace(tmp, self._path)


# ---------------------------------------------------------------------------
# Prompt building
# ---------------------------------------------------------------------------


def _role(m: Message) -> str:
    return m.role.value if hasattr(m.role, "value") else str(m.role)


def last_user_text(messages: Sequence[Message]) -> str:
    for m in reversed(messages):
        if _role(m) == "user" and (m.content or "").strip():
            return m.content or ""
    return ""


def transcript_prompt(messages: Sequence[Message]) -> str:
    """Whole conversation as one prompt, for a fresh CLI session."""
    turns = [m for m in messages if _role(m) in ("user", "assistant") and m.content]
    current = last_user_text(turns)
    earlier = turns[:-1] if turns and _role(turns[-1]) == "user" else turns
    if not earlier:
        return current
    lines = ["Earlier in this conversation:"]
    for m in earlier:
        who = "User" if _role(m) == "user" else "Assistant"
        lines.append(f"[{who}] {m.content}")
    lines += ["", "Current message:", current]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Running the CLI
# ---------------------------------------------------------------------------


async def _acquire_run_slot(wait_s: float) -> None:
    deadline = time.monotonic() + max(0.0, wait_s)
    while not _RUN_LOCK.acquire(blocking=False):
        if time.monotonic() >= deadline:
            raise ClaudeCliError(
                "Claude CLI is busy with another request; try again shortly"
            )
        await asyncio.sleep(0.2)


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    for sig in (signal.SIGTERM,):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            try:
                proc.send_signal(sig)
            except ProcessLookupError:
                pass


def _hard_kill(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    _kill_group(proc)
    try:
        await asyncio.wait_for(proc.wait(), timeout=3)
    except asyncio.TimeoutError:
        _hard_kill(proc)
        await proc.wait()
    except asyncio.CancelledError:
        # Cancelled again mid-cleanup: don't leave the CLI running.
        _hard_kill(proc)
        raise


_DONE = object()


async def run_cli(
    prompt: str,
    *,
    model: str,
    settings: ClaudeCliSettings,
    resume: Optional[str] = None,
    persist: bool = True,
) -> AsyncIterator[Tuple[str, Any]]:
    """Run the CLI once. Yields ``("text", str)`` chunks, then ``("result", dict)``.

    Raises :class:`ClaudeCliError` on timeout, non-zero exit, a missing result
    event or an error result.

    The process and the run lock are owned by a separate task, not by this
    generator. A streaming response whose client went away may leave this
    generator suspended and never closed. The task still finishes when the
    CLI exits or times out, and it always releases the lock. Closing or
    cancelling this generator cancels the task, which kills the process at
    once.
    """
    queue: asyncio.Queue = asyncio.Queue()

    async def pump() -> None:
        try:
            async for item in _run_cli_owned(
                prompt, model=model, settings=settings, resume=resume, persist=persist
            ):
                queue.put_nowait(item)
        except BaseException as exc:  # incl. CancelledError: hand it over
            queue.put_nowait(exc)
            if isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            queue.put_nowait(_DONE)

    task = asyncio.create_task(pump())
    try:
        while True:
            item = await queue.get()
            if item is _DONE:
                break
            if isinstance(item, BaseException):
                if isinstance(item, asyncio.CancelledError):
                    break
                raise item
            yield item
    finally:
        if not task.done():
            task.cancel()
            # shield: if this consumer is cancelled again while waiting (anyio
            # re-delivers cancellation on every await), don't forward a second
            # cancel into the task's cleanup.
            try:
                await asyncio.shield(task)
            except BaseException:  # noqa: BLE001 - cleanup only
                pass


async def _run_cli_owned(
    prompt: str,
    *,
    model: str,
    settings: ClaudeCliSettings,
    resume: Optional[str] = None,
    persist: bool = True,
) -> AsyncIterator[Tuple[str, Any]]:
    """Process + lock lifetime. Only ever iterated to the end by ``pump``."""
    executable = find_executable(settings.executable)
    if executable is None:
        raise ClaudeCliError("claude executable not found")
    settings.work_dir.mkdir(parents=True, exist_ok=True)
    if not settings.persona_path.exists():
        settings.persona_path.write_text(_DEFAULT_PERSONA, encoding="utf-8")
    write_mcp_config(settings)
    system_prompt = system_prompt_path(settings)

    await _acquire_run_slot(settings.queue_wait_s)
    proc: Optional[asyncio.subprocess.Process] = None
    stderr_task: Optional[asyncio.Task] = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *build_args(
                executable,
                settings,
                model,
                resume=resume,
                persist=persist,
                system_prompt=system_prompt,
            ),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(settings.work_dir),
            env=child_env(),
            start_new_session=True,  # own process group, so cancel kills it all
            limit=16 * 1024 * 1024,
        )
        assert proc.stdin and proc.stdout and proc.stderr
        stderr_task = asyncio.ensure_future(proc.stderr.read())
        proc.stdin.write(prompt.encode("utf-8"))
        await proc.stdin.drain()
        proc.stdin.close()

        deadline = time.monotonic() + settings.timeout_s
        result: Optional[Dict[str, Any]] = None
        emitted = False
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise asyncio.TimeoutError
            line = await asyncio.wait_for(proc.stdout.readline(), timeout=remaining)
            if not line:
                break
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "result":
                result = event
                continue
            if event.get("type") == "rate_limit_event":
                save_rate_limits(settings.work_dir, event.get("rate_limit_info"))
                continue
            if _is_message_start(event) and emitted:
                yield ("text", "\n\n")  # separate text of successive turns
                continue
            text = text_delta(event)
            if text:
                emitted = True
                yield ("text", text)

        remaining = max(0.1, deadline - time.monotonic())
        returncode = await asyncio.wait_for(proc.wait(), timeout=remaining)
        stderr = (await stderr_task).decode("utf-8", "replace").strip()
        if result is None:
            raise ClaudeCliError(
                f"claude exited with code {returncode} and no result"
                + (f": {stderr[-500:]}" if stderr else "")
            )
        if result.get("is_error") or result.get("subtype") != "success":
            raise ClaudeCliError(_result_error(result))
        if returncode != 0:
            raise ClaudeCliError(
                f"claude exited with code {returncode}"
                + (f": {stderr[-500:]}" if stderr else "")
            )
        if not emitted and result.get("result"):
            yield ("text", str(result["result"]))
        yield ("result", result)
    except asyncio.TimeoutError:
        raise ClaudeCliError(
            f"Claude CLI timed out after {settings.timeout_s:.0f}s"
        ) from None
    finally:
        try:
            if proc is not None:
                await _terminate(proc)
        finally:
            # Always, even if the cleanup above is itself cancelled.
            if stderr_task is not None and not stderr_task.done():
                stderr_task.cancel()
            _RUN_LOCK.release()


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


@EngineRegistry.register("claude_cli")
class ClaudeCliEngine(InferenceEngine):
    """Inference through the local Claude Code CLI (subscription billing)."""

    engine_id = "claude_cli"
    is_cloud = False

    def __init__(self, settings: Optional[ClaudeCliSettings] = None) -> None:
        self._settings = settings or load_settings()
        self._sessions = SessionStore(self._settings.work_dir / "sessions.json")

    # -- discovery ---------------------------------------------------------

    def health(self) -> bool:
        return self._settings.enabled and (
            find_executable(self._settings.executable) is not None
        )

    def list_models(self) -> List[str]:
        if not self._settings.enabled:
            return []
        return [f"{MODEL_PREFIX}{m}" for m in self._settings.models]

    def can_serve(self, model: str) -> bool:
        return model.startswith(MODEL_PREFIX)

    @staticmethod
    def cli_model(model: str) -> str:
        return model[len(MODEL_PREFIX) :] if model.startswith(MODEL_PREFIX) else model

    # -- inference ---------------------------------------------------------

    async def stream_events(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        conversation_id: Optional[str] = None,
    ) -> AsyncIterator[Tuple[str, Any]]:
        """Text chunks, then the result event; resumes the conversation's session."""
        cli_model = self.cli_model(model)
        resume = self._sessions.get(conversation_id) if conversation_id else None
        if resume:
            prompt = last_user_text(messages)
        else:
            prompt = transcript_prompt(messages)
        if not prompt.strip():
            raise ClaudeCliError("no user message to send")

        try:
            async for kind, value in run_cli(
                prompt,
                model=cli_model,
                settings=self._settings,
                resume=resume,
                persist=bool(conversation_id),
            ):
                if kind == "result" and conversation_id and value.get("session_id"):
                    self._sessions.set(conversation_id, str(value["session_id"]))
                yield kind, value
        except ClaudeCliError as exc:
            if not (resume and "No conversation found" in str(exc)):
                raise
            # The CLI lost the session: start over with the whole transcript.
            logger.info("claude_cli session %s gone; starting a new one", resume)
            self._sessions.delete(conversation_id or "")
            async for kind, value in run_cli(
                transcript_prompt(messages),
                model=cli_model,
                settings=self._settings,
                persist=True,
            ):
                if kind == "result" and conversation_id and value.get("session_id"):
                    self._sessions.set(conversation_id, str(value["session_id"]))
                yield kind, value

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        async for kind, value in self.stream_events(
            messages, model=model, conversation_id=kwargs.get("conversation_id")
        ):
            if kind == "text":
                yield value

    async def agenerate(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        conversation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        parts: List[str] = []
        result: Dict[str, Any] = {}
        async for kind, value in self.stream_events(
            messages, model=model, conversation_id=conversation_id
        ):
            if kind == "text":
                parts.append(value)
            else:
                result = value
        usage = result.get("usage") or {}
        prompt_tokens = int(usage.get("input_tokens") or 0)
        completion_tokens = int(usage.get("output_tokens") or 0)
        return {
            "content": "".join(parts),
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
            "model": model,
            "finish_reason": "stop",
            "session_id": result.get("session_id"),
        }

    def generate(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Synchronous wrapper; call from a worker thread, not the event loop."""
        return asyncio.run(
            self.agenerate(
                messages, model=model, conversation_id=kwargs.get("conversation_id")
            )
        )


__all__ = [
    "ClaudeCliEngine",
    "ClaudeCliError",
    "ClaudeCliSettings",
    "MODEL_PREFIX",
    "SessionStore",
    "build_args",
    "child_env",
    "find_executable",
    "load_rate_limits",
    "load_settings",
    "run_cli",
    "text_delta",
    "transcript_prompt",
]
