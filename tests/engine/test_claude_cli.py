# ruff: noqa: E501  (the fake CLI script mirrors real one-line JSON events)
"""[custom] claude_cli engine, driven by a fake ``claude`` executable.

The fake prints the same stream-json event shapes the real CLI 2.1.339
printed on this machine (system/init, stream_event deltas, assistant,
result).
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import textwrap
import time

import pytest

from openjarvis.core.types import Message, Role
from openjarvis.engine import claude_cli as cc

FAKE = textwrap.dedent(
    r"""
    #!PYTHON
    import json, os, sys, time, uuid
    args = sys.argv[1:]
    prompt = sys.stdin.read()
    log = os.environ["FAKE_CLAUDE_LOG"]
    with open(log, "a") as fh:
        fh.write(json.dumps({"args": args, "stdin": prompt, "pid": os.getpid(),
            "env": sorted(k for k in os.environ if k.startswith(("ANTHROPIC", "CLAUDE")))}) + "\n")
    mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
    resume = args[args.index("--resume") + 1] if "--resume" in args else None
    sid = resume or str(uuid.uuid4())
    def out(ev):
        print(json.dumps(ev), flush=True)
    if mode == "lost" and resume:
        out({"type": "result", "subtype": "error_during_execution", "is_error": True,
             "errors": [f"No conversation found with session ID: {resume}"], "session_id": sid})
        sys.exit(1)
    out({"type": "system", "subtype": "init", "session_id": sid, "model": "claude-sonnet-5-5",
         "apiKeySource": "none", "tools": ["WebSearch", "WebFetch"]})
    if mode == "crash":
        print("boom", file=sys.stderr); sys.exit(3)
    if mode == "noresult":
        sys.exit(0)
    out({"type": "stream_event", "event": {"type": "message_start"}, "session_id": sid})
    for piece in ["안녕", "하세요"]:
        out({"type": "stream_event", "session_id": sid, "event": {"type": "content_block_delta",
             "index": 0, "delta": {"type": "text_delta", "text": piece}}})
        if mode in ("slow", "cancel"):
            time.sleep(30)
    out({"type": "assistant", "session_id": sid, "message": {"content": [{"type": "text", "text": "안녕하세요"}]}})
    if mode == "error":
        out({"type": "result", "subtype": "success", "is_error": True, "result": "rate limited",
             "session_id": sid})
        sys.exit(1)
    out({"type": "result", "subtype": "success", "is_error": False, "result": "안녕하세요",
         "session_id": sid, "num_turns": 1, "usage": {"input_tokens": 3, "output_tokens": 5}})
    """
).lstrip()


@pytest.fixture
def fake(tmp_path, monkeypatch):
    exe = tmp_path / "bin" / "claude"
    exe.parent.mkdir()
    exe.write_text(FAKE.replace("#!PYTHON", f"#!{sys.executable}"), encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "ok")
    # Must never reach the child.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-be-removed")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    settings = cc.ClaudeCliSettings(
        enabled=True,
        executable=str(exe),
        timeout_s=10,
        queue_wait_s=0.3,
        work_dir=tmp_path / "work",
    )

    def calls():
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    return settings, calls


def _msgs(*pairs):
    return [Message(role=Role(role), content=text) for role, text in pairs]


async def _collect(engine, messages, conversation_id=None):
    text, result = "", None
    async for kind, value in engine.stream_events(
        messages, model="claudecli:sonnet", conversation_id=conversation_id
    ):
        if kind == "text":
            text += value
        else:
            result = value
    return text, result


def test_args_env_and_executable(fake):
    settings, _ = fake
    args = cc.build_args("/abs/claude", settings, "sonnet", resume="sid-1")
    assert args[0] == "/abs/claude"
    for flag in (
        "-p",
        "--verbose",
        "--include-partial-messages",
        "--strict-mcp-config",
    ):
        assert flag in args
    assert args[args.index("--output-format") + 1] == "stream-json"
    assert args[args.index("--model") + 1] == "sonnet"
    assert args[args.index("--append-system-prompt-file") + 1].endswith("persona.md")
    assert args[args.index("--setting-sources") + 1] == ""
    assert args[args.index("--tools") + 1] == "WebSearch,WebFetch"
    assert args[args.index("--allowedTools") + 1] == "WebSearch,WebFetch"
    assert args[args.index("--permission-mode") + 1] == "dontAsk"
    assert args[args.index("--resume") + 1] == "sid-1"
    assert "--bare" not in args  # would ignore the subscription login

    env = cc.child_env(
        {
            "ANTHROPIC_API_KEY": "x",
            "ANTHROPIC_BASE_URL": "x",
            "CLAUDECODE": "1",
            "CLAUDE_CODE_SESSION_ID": "x",
            "HOME": "/h",
        }
    )
    assert env == {"HOME": "/h"}
    assert cc.find_executable(settings.executable) == settings.executable
    assert cc.find_executable("relative/claude") != "relative/claude"


def test_single_turn_streams_and_stores_session(fake):
    settings, calls = fake
    engine = cc.ClaudeCliEngine(settings)
    text, result = asyncio.run(_collect(engine, _msgs(("user", "안녕")), "conv-1"))
    assert text == "안녕하세요"
    assert result["session_id"]
    (call,) = calls()
    assert call["stdin"] == "안녕"  # message via stdin, not argv
    assert "안녕" not in call["args"]
    assert "--resume" not in call["args"]
    assert call["env"] == []  # ANTHROPIC_* / CLAUDE* stripped
    stored = json.loads((settings.work_dir / "sessions.json").read_text())
    assert stored == {"conv-1": result["session_id"]}
    assert oct((settings.work_dir / "sessions.json").stat().st_mode & 0o777) == "0o600"
    assert settings.persona_path.exists()


def test_follow_up_resumes_with_only_the_new_message(fake):
    settings, calls = fake
    engine = cc.ClaudeCliEngine(settings)
    _, first = asyncio.run(_collect(engine, _msgs(("user", "내 이름은 홍길동")), "c"))
    history = _msgs(
        ("user", "내 이름은 홍길동"), ("assistant", "안녕하세요"), ("user", "내 이름은?")
    )
    _, second = asyncio.run(_collect(engine, history, "c"))
    resumed = calls()[1]
    assert resumed["args"][resumed["args"].index("--resume") + 1] == first["session_id"]
    assert resumed["stdin"] == "내 이름은?"
    assert second["session_id"] == first["session_id"]


def test_lost_session_restarts_with_transcript(fake, monkeypatch):
    settings, calls = fake
    engine = cc.ClaudeCliEngine(settings)
    engine._sessions.set("c", "gone-session")
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "lost")
    history = _msgs(("user", "첫 질문"), ("assistant", "첫 답"), ("user", "다음 질문"))
    text, result = asyncio.run(_collect(engine, history, "c"))
    assert text == "안녕하세요"
    first, retry = calls()
    assert "--resume" in first["args"]
    assert "--resume" not in retry["args"]
    assert "[User] 첫 질문" in retry["stdin"] and retry["stdin"].endswith("다음 질문")
    assert engine._sessions.get("c") == result["session_id"] != "gone-session"


def test_without_conversation_id_nothing_is_persisted(fake):
    settings, calls = fake
    engine = cc.ClaudeCliEngine(settings)
    asyncio.run(_collect(engine, _msgs(("user", "hi"))))
    assert "--no-session-persistence" in calls()[0]["args"]
    assert not (settings.work_dir / "sessions.json").exists()


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("crash", "exited with code 3 and no result: boom"),
        ("noresult", "exited with code 0 and no result"),
        ("error", "rate limited"),
    ],
)
def test_failures_raise(fake, monkeypatch, mode, message):
    settings, _ = fake
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    engine = cc.ClaudeCliEngine(settings)
    with pytest.raises(cc.ClaudeCliError, match=message):
        asyncio.run(_collect(engine, _msgs(("user", "hi")), "c"))
    assert engine._sessions.get("c") is None


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_dead(pid: int) -> bool:
    for _ in range(50):
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return False


def test_timeout_kills_the_process(fake, monkeypatch):
    settings, calls = fake
    settings.timeout_s = 1
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "slow")
    engine = cc.ClaudeCliEngine(settings)
    started = time.monotonic()
    with pytest.raises(cc.ClaudeCliError, match="timed out after 1s"):
        asyncio.run(_collect(engine, _msgs(("user", "hi")), "c"))
    assert time.monotonic() - started < 8
    assert _wait_dead(calls()[0]["pid"])
    assert not cc._RUN_LOCK.locked()


def test_cancel_kills_the_process(fake, monkeypatch):
    settings, calls = fake
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "cancel")
    engine = cc.ClaudeCliEngine(settings)

    async def first_chunk_then_stop():
        gen = engine.stream_events(
            _msgs(("user", "hi")), model="claudecli:sonnet", conversation_id="c"
        )
        kind, value = await gen.__anext__()
        assert (kind, value) == ("text", "안녕")
        await gen.aclose()  # what Starlette does when the client goes away

    asyncio.run(first_chunk_then_stop())
    assert _wait_dead(calls()[0]["pid"])
    assert not cc._RUN_LOCK.locked()


def test_task_cancellation_kills_the_process(fake, monkeypatch):
    settings, calls = fake
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "cancel")
    engine = cc.ClaudeCliEngine(settings)

    async def main():
        task = asyncio.create_task(_collect(engine, _msgs(("user", "hi")), "c"))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if calls():
                break
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert _wait_dead(calls()[0]["pid"])
    assert not cc._RUN_LOCK.locked()


@pytest.mark.parametrize("mode", ["ok", "slow"])
def test_abandoned_stream_still_releases_the_lock(fake, monkeypatch, mode):
    """Regression: a client that disconnects can leave the response generator
    suspended and never closed. The run must still end (CLI exit or timeout)
    and free the lock, or every later request fails with "busy"."""
    settings, calls = fake
    settings.timeout_s = 2
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    engine = cc.ClaudeCliEngine(settings)

    async def main():
        gen = engine.stream_events(
            _msgs(("user", "hi")), model="claudecli:sonnet", conversation_id="c"
        )
        assert await gen.__anext__() == ("text", "안녕")
        # Never iterate or close `gen` again (it stays referenced here).
        for _ in range(100):
            if not cc._RUN_LOCK.locked():
                break
            await asyncio.sleep(0.05)
        assert not cc._RUN_LOCK.locked()
        assert _wait_dead(calls()[0]["pid"])
        # A new request goes through.
        monkeypatch.setenv("FAKE_CLAUDE_MODE", "ok")
        text, _ = await _collect(engine, _msgs(("user", "again")), "d")
        assert text == "안녕하세요"
        del gen

    asyncio.run(main())


def test_only_one_run_at_a_time(fake, monkeypatch):
    settings, calls = fake
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "cancel")
    engine = cc.ClaudeCliEngine(settings)

    async def main():
        busy = asyncio.create_task(_collect(engine, _msgs(("user", "a")), "a"))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if calls():
                break
        with pytest.raises(cc.ClaudeCliError, match="busy"):
            await _collect(engine, _msgs(("user", "b")), "b")
        busy.cancel()
        with pytest.raises(asyncio.CancelledError):
            await busy

    asyncio.run(main())
    assert len(calls()) == 1


def test_settings_file_and_discovery(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    assert cc.load_settings().enabled is False
    assert cc.ClaudeCliEngine().list_models() == []
    (tmp_path / "claude-cli.toml").write_text(
        'enabled = true\nmodels = ["sonnet"]\ntimeout_seconds = 60\n'
        'tools = ["WebSearch"]\n',
        encoding="utf-8",
    )
    s = cc.load_settings()
    assert (s.enabled, s.models, s.timeout_s, s.tools) == (
        True,
        ("sonnet",),
        60.0,
        ("WebSearch",),
    )
    engine = cc.ClaudeCliEngine()
    assert engine.list_models() == ["claudecli:sonnet"]
    assert engine.can_serve("claudecli:opus") and not engine.can_serve("qwen3.5:9b")


# ---------------------------------------------------------------------------
# Server route
# ---------------------------------------------------------------------------


@pytest.fixture
def client(fake):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from openjarvis.engine.multi import MultiEngine
    from openjarvis.server.routes import router

    settings, calls = fake

    class _Local:
        engine_id = "ollama"
        is_cloud = False

        def list_models(self):
            return ["qwen3.5:9b"]

        def health(self):
            return True

        def can_serve(self, model):
            return True

    app = FastAPI()
    app.include_router(router)
    app.state.engine = MultiEngine(
        [("ollama", _Local()), ("claude_cli", cc.ClaudeCliEngine(settings))]
    )
    app.state.agent = None
    return TestClient(app), calls


def test_route_streams_cli_reply_and_resumes(client):
    tc, calls = client
    body = {
        "model": "claudecli:sonnet",
        "messages": [{"role": "user", "content": "안녕"}],
        "stream": True,
        "conversation_id": "conv-9",
    }
    resp = tc.post("/v1/chat/completions", json=body)
    assert resp.status_code == 200
    chunks = [
        json.loads(line[6:])
        for line in resp.text.splitlines()
        if line.startswith("data: {")
    ]
    text = "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks)
    assert text == "안녕하세요"
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
    assert resp.text.rstrip().endswith("data: [DONE]")

    body["messages"] += [
        {"role": "assistant", "content": "안녕하세요"},
        {"role": "user", "content": "또 안녕"},
    ]
    body["stream"] = False
    resp = tc.post("/v1/chat/completions", json=body)
    assert resp.status_code == 200
    assert resp.json()["choices"][0]["message"]["content"] == "안녕하세요"
    second = calls()[1]
    assert "--resume" in second["args"] and second["stdin"] == "또 안녕"


def test_route_reports_cli_errors(client, monkeypatch):
    tc, _ = client
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "crash")
    body = {"model": "claudecli:sonnet", "messages": [{"role": "user", "content": "x"}]}
    resp = tc.post("/v1/chat/completions", json={**body, "stream": True})
    assert "Error: claude exited with code 3" in resp.text
    resp = tc.post("/v1/chat/completions", json=body)
    assert resp.status_code == 502


def test_models_list_marks_cli_models(client):
    tc, _ = client
    data = tc.get("/v1/models").json()["data"]
    owners = {m["id"]: m["owned_by"] for m in data}
    assert owners["claudecli:sonnet"] == "claude_cli"
    assert owners["claudecli:opus"] == "claude_cli"
    assert owners["qwen3.5:9b"] == "openjarvis"


def test_client_disconnect_under_uvicorn_frees_the_lock(fake, monkeypatch):
    """Regression (seen live): a browser that disconnects mid-stream left the
    run lock held, so every later request failed with "busy". TestClient
    can't disconnect, so this runs a real uvicorn server."""
    import threading

    import httpx
    import uvicorn
    from fastapi import FastAPI

    from openjarvis.engine.multi import MultiEngine
    from openjarvis.server.routes import router

    settings, calls = fake
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "cancel")

    class _Local:
        engine_id = "ollama"
        is_cloud = False

        def list_models(self):
            return ["qwen3.5:9b"]

        def health(self):
            return True

        def can_serve(self, model):
            return True

    app = FastAPI()
    app.include_router(router)
    app.state.engine = MultiEngine(
        [("ollama", _Local()), ("claude_cli", cc.ClaudeCliEngine(settings))]
    )
    app.state.agent = None
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        port = server.servers[0].sockets[0].getsockname()[1]
        body = {
            "model": "claudecli:sonnet",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
            "conversation_id": "c",
        }
        with httpx.Client(timeout=30) as client:
            with client.stream(
                "POST", f"http://127.0.0.1:{port}/v1/chat/completions", json=body
            ) as resp:
                for line in resp.iter_lines():
                    if '"content":"' in line:
                        break  # leave mid-stream
        for _ in range(100):
            if not cc._RUN_LOCK.locked():
                break
            time.sleep(0.05)
        assert not cc._RUN_LOCK.locked()
        assert _wait_dead(calls()[0]["pid"])
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def test_calendar_mcp_is_wired_in_read_only(fake, monkeypatch):
    settings, calls = fake
    settings.calendar = True
    monkeypatch.setenv("OPENJARVIS_PUBLIC_URL", "https://mac.example.ts.net")
    engine = cc.ClaudeCliEngine(settings)
    asyncio.run(_collect(engine, _msgs(("user", "이번 주 일정?")), "c"))
    args = calls()[0]["args"]
    assert "--strict-mcp-config" in args  # only our server
    config_path = args[args.index("--mcp-config") + 1]
    config = json.loads(open(config_path, encoding="utf-8").read())
    server = config["mcpServers"]["jarvis_calendar"]
    assert server["command"] == sys.executable
    assert server["args"] == ["-m", "openjarvis.mcp.calendar_stdio"]
    assert server["env"]["OPENJARVIS_PUBLIC_URL"] == "https://mac.example.ts.net"
    allowed = args[args.index("--allowedTools") + 1].split(",")
    assert allowed == [
        "WebSearch",
        "WebFetch",
        "mcp__jarvis_calendar__list_calendars",
        "mcp__jarvis_calendar__list_events",
        "mcp__jarvis_calendar__search_events",
    ]
    assert args[args.index("--tools") + 1] == "WebSearch,WebFetch"  # built-ins only


def test_calendar_off_by_default(fake, tmp_path, monkeypatch):
    settings, calls = fake
    engine = cc.ClaudeCliEngine(settings)
    asyncio.run(_collect(engine, _msgs(("user", "hi")), "c"))
    assert "--mcp-config" not in calls()[0]["args"]
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    (tmp_path / "claude-cli.toml").write_text("enabled = true\ncalendar = true\n")
    assert cc.load_settings().calendar is True


def test_calendar_write_adds_two_step_tools(fake, tmp_path, monkeypatch):
    settings, calls = fake
    settings.calendar = True
    settings.calendar_write = True
    engine = cc.ClaudeCliEngine(settings)
    asyncio.run(_collect(engine, _msgs(("user", "내일 3시 치과 추가")), "c"))
    args = calls()[0]["args"]
    allowed = args[args.index("--allowedTools") + 1].split(",")
    assert allowed[-4:] == [
        "mcp__jarvis_calendar__draft_event",
        "mcp__jarvis_calendar__draft_update",
        "mcp__jarvis_calendar__draft_delete",
        "mcp__jarvis_calendar__confirm_change",
    ]
    config = json.loads(open(args[args.index("--mcp-config") + 1]).read())
    assert (
        config["mcpServers"]["jarvis_calendar"]["env"]["JARVIS_CALENDAR_WRITE"] == "1"
    )
    # calendar_write without calendar stays off
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    (tmp_path / "claude-cli.toml").write_text("enabled = true\ncalendar_write = true\n")
    assert cc.load_settings().calendar_write is False


def test_mac_control_server_is_wired(fake):
    settings, calls = fake
    settings.mac_control = True
    engine = cc.ClaudeCliEngine(settings)
    asyncio.run(_collect(engine, _msgs(("user", "볼륨 올려줘")), "c"))
    args = calls()[0]["args"]
    config = json.loads(open(args[args.index("--mcp-config") + 1]).read())
    assert list(config["mcpServers"]) == ["jarvis_mac"]
    assert config["mcpServers"]["jarvis_mac"]["args"] == [
        "-m",
        "openjarvis.mcp.mac_stdio",
    ]
    allowed = args[args.index("--allowedTools") + 1].split(",")
    assert [a for a in allowed if a.startswith("mcp__")] == [
        f"mcp__jarvis_mac__{t}" for t in cc.MAC_TOOLS
    ]


def test_route_spoken_question_asks_cli_for_short_answer(client):
    """[custom] Hands-free questions are read aloud (ElevenLabs bills per char)."""
    tc, calls = client
    body = {
        "model": "claudecli:sonnet",
        "messages": [{"role": "user", "content": "날씨"}],
    }
    tc.post("/v1/chat/completions", json={**body, "spoken": True})
    tc.post("/v1/chat/completions", json=body)
    spoken, typed = calls()[0]["stdin"], calls()[1]["stdin"]
    assert spoken.startswith("날씨") and "음성 질문" in spoken and "2~3문장" in spoken
    assert typed == "날씨"


def test_brain_mcp_and_core_profile(tmp_path):
    """[custom] Life Brain: own MCP server, 4 tools, Wiki/me.md in the prompt."""
    vault = tmp_path / "Life_Brain"
    (vault / "Wiki").mkdir(parents=True)
    (vault / "Wiki" / "me.md").write_text("# me\n## 요약\n- 커피는 디카페인\n")
    settings = cc.ClaudeCliSettings(
        enabled=True, brain=True, brain_dir=vault, work_dir=tmp_path / "w"
    )
    settings.work_dir.mkdir()
    settings.persona_path.write_text("너는 자비스다.")
    config = json.loads(cc.write_mcp_config(settings).read_text())
    server = config["mcpServers"]["jarvis_brain"]
    assert server["args"] == ["-m", "openjarvis.mcp.brain_stdio"]
    assert server["env"]["JARVIS_BRAIN_DIR"] == str(vault)
    assert [t for t in cc.allowed_tools(settings) if "brain" in t] == [
        f"mcp__jarvis_brain__{t}" for t in cc.BRAIN_TOOLS
    ]
    prompt = cc.system_prompt_path(settings)
    text = prompt.read_text()
    assert text.startswith("너는 자비스다.") and "커피는 디카페인" in text
    args = cc.build_args("/abs/claude", settings, "haiku", system_prompt=prompt)
    assert args[args.index("--append-system-prompt-file") + 1] == str(prompt)
    settings.brain = False
    assert cc.system_prompt_path(settings) == settings.persona_path
