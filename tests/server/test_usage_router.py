"""[custom] /v1/usage: Claude limits (rate_limit_event) and ElevenLabs credits."""

from __future__ import annotations

import json

import httpx
import pytest

from openjarvis.engine import claude_cli as cc
from openjarvis.server import usage_router as ur

INFO = {
    "status": "allowed",
    "unifiedWindows": {
        "five_hour": {"utilization": 0.13, "resetsAt": 1796796600, "status": "allowed"},
        "seven_day": {"utilization": 0.02, "resetsAt": 1797375600, "status": "allowed"},
    },
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    ur.reset_cache()
    app = FastAPI()
    app.include_router(ur.create_usage_router())
    return TestClient(app), tmp_path


def test_no_data_yet(client):
    tc, _ = client
    body = tc.get("/v1/usage").json()
    assert body["claude"] == {"available": False, "reason": "no_data"}
    assert body["elevenlabs"] == {"available": False, "reason": "no_key"}


def test_claude_windows_from_saved_event(client):
    tc, home = client
    work = cc.load_settings().work_dir
    cc.save_rate_limits(work, INFO)
    assert (work / "usage.json").stat().st_mode & 0o777 == 0o600
    claude = tc.get("/v1/usage").json()["claude"]
    assert claude["available"] and claude["status"] == "allowed"
    assert [(w["name"], w["utilization"]) for w in claude["windows"]] == [
        ("five_hour", 0.13),
        ("seven_day", 0.02),
    ]


def test_cli_run_records_rate_limit_event(tmp_path):
    """The engine stores the event the real CLI prints (shape from CLI 2.1.339)."""
    event = {"type": "rate_limit_event", "rate_limit_info": INFO}
    cc.save_rate_limits(tmp_path, event["rate_limit_info"])
    assert cc.load_rate_limits(tmp_path)["info"] == INFO
    (tmp_path / "usage.json").write_text("not json")
    assert cc.load_rate_limits(tmp_path) is None


def test_elevenlabs_credits(client, respx_mock, monkeypatch):
    tc, _ = client
    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_test")
    route = respx_mock.get(ur._ELEVENLABS_SUBSCRIPTION).mock(
        return_value=httpx.Response(
            200,
            json={
                "tier": "free",
                "character_count": 1200,
                "character_limit": 10000,
                "next_character_count_reset_unix": 1798000000,
            },
        )
    )
    el = tc.get("/v1/usage").json()["elevenlabs"]
    assert el == {
        "available": True,
        "used": 1200,
        "limit": 10000,
        "remaining": 8800,
        "resets_at": 1798000000,
        "tier": "free",
    }
    tc.get("/v1/usage")
    assert route.call_count == 1  # cached
    assert route.calls[0].request.headers["xi-api-key"] == "sk_test"


def test_elevenlabs_missing_permission(client, respx_mock, monkeypatch):
    tc, _ = client
    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_test")
    respx_mock.get(ur._ELEVENLABS_SUBSCRIPTION).mock(
        return_value=httpx.Response(
            401, json={"detail": {"status": "missing_permissions", "message": "x"}}
        )
    )
    body = tc.get("/v1/usage")
    assert body.json()["elevenlabs"] == {"available": False, "reason": "permission"}
    assert "sk_test" not in json.dumps(body.json())
