"""[custom] Read-only Google Calendar MCP server (openjarvis.mcp.calendar_stdio)."""

from __future__ import annotations

import json
import subprocess
import sys

import httpx
import pytest

from openjarvis.mcp import calendar_stdio as cal

API = "https://www.googleapis.com/calendar/v3"
HOLIDAY = "ko.south_korea#holiday@group.v.calendar.google.com"


@pytest.fixture
def creds(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("OPENJARVIS_PUBLIC_URL", "https://mac.example.ts.net")
    path = tmp_path / "connectors" / "gcalendar.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps(
            {
                "access_token": "old",
                "refresh_token": "r",
                "client_id": "id",
                "client_secret": "s",
            }
        )
    )
    return path


def _call(name, arguments=None):
    resp = cal.handle(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
    )
    result = resp["result"]
    text = result["content"][0]["text"]
    return result["isError"], (text if result["isError"] else json.loads(text))


def _calendar_list(respx_mock):
    return respx_mock.get(f"{API}/users/me/calendarList").mock(
        return_value=httpx.Response(
            200,
            json={
                "items": [
                    {
                        "id": "me@example.com",
                        "summary": "me@example.com",
                        "primary": True,
                        "timeZone": "Asia/Seoul",
                    },
                    {
                        "id": HOLIDAY,
                        "summary": "대한민국의 휴일",
                        "timeZone": "Asia/Seoul",
                    },
                ]
            },
        )
    )


def test_protocol_basics():
    init = cal.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["serverInfo"]["name"] == "jarvis_calendar"
    assert "tools" in init["result"]["capabilities"]
    assert cal.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    names = {
        t["name"]
        for t in cal.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})[
            "result"
        ]["tools"]
    }
    assert names == {"list_calendars", "list_events", "search_events"}  # read-only
    unknown = cal.handle({"jsonrpc": "2.0", "id": 3, "method": "nope"})
    assert unknown["error"]["code"] == -32601


def test_list_events_queries_every_calendar_and_formats(creds, respx_mock):
    _calendar_list(respx_mock)
    mine = respx_mock.get(f"{API}/calendars/me%40example.com/events").mock(
        return_value=httpx.Response(
            200,
            json={
                "items": [
                    {
                        "summary": "송년회",
                        "start": {"date": "2026-12-11"},
                        "end": {"date": "2026-12-12"},
                    },
                    {
                        "summary": "회의",
                        "start": {"dateTime": "2026-12-09T10:00:00+09:00"},
                        "end": {"dateTime": "2026-12-09T11:00:00+09:00"},
                        "location": "본사",
                    },
                    {
                        "summary": "x",
                        "status": "cancelled",
                        "start": {"date": "2026-12-10"},
                    },
                ]
            },
        )
    )
    holidays = respx_mock.get(
        f"{API}/calendars/ko.south_korea%23holiday%40group.v.calendar.google.com/events"
    ).mock(return_value=httpx.Response(200, json={"items": []}))

    is_error, data = _call("list_events", {"start": "2026-12-08", "end": "2026-12-14"})
    assert not is_error
    assert [e["title"] for e in data["events"]] == ["회의", "송년회"]  # by start
    assert data["events"][0]["weekday"] == "수"  # 2026-12-09
    assert data["events"][1] == {
        "title": "송년회",
        "start": "2026-12-11",
        "end": "2026-12-12",
        "all_day": True,
        "calendar": "me@example.com",
        "weekday": "금",
        "note": "all-day; end date is exclusive",
    }
    assert data["range"] == {
        "start": "2026-12-08T00:00:00+09:00",
        "end": "2026-12-15T00:00:00+09:00",  # bare end date includes that day
    }
    params = mine.calls[0].request.url.params
    assert params["singleEvents"] == "true" and params["timeZone"] == "Asia/Seoul"
    assert holidays.called


def test_search_passes_query(creds, respx_mock):
    _calendar_list(respx_mock)
    route = respx_mock.get(url__regex=rf"{API}/calendars/.*/events").mock(
        return_value=httpx.Response(200, json={"items": []})
    )
    is_error, data = _call("search_events", {"query": "생일"})
    assert not is_error and data["count"] == 0
    assert all(c.request.url.params["q"] == "생일" for c in route.calls)
    is_error, text = _call("search_events", {"query": " "})
    assert is_error and "query is required" in text


def test_expired_token_refreshes_once(creds, respx_mock):
    calls = []

    def calendar_list(request):
        calls.append(request.headers["Authorization"])
        if request.headers["Authorization"] == "Bearer old":
            return httpx.Response(401)
        return httpx.Response(200, json={"items": []})

    respx_mock.get(f"{API}/users/me/calendarList").mock(side_effect=calendar_list)
    respx_mock.post("https://oauth2.googleapis.com/token").mock(
        return_value=httpx.Response(
            200, json={"access_token": "new", "expires_in": 3600}
        )
    )
    is_error, data = _call("list_calendars")
    assert not is_error and data == {"calendars": []}
    assert calls == ["Bearer old", "Bearer new"]


def test_auth_failure_tells_how_to_reauthorize(creds, respx_mock):
    respx_mock.get(f"{API}/users/me/calendarList").mock(
        return_value=httpx.Response(401)
    )
    respx_mock.post("https://oauth2.googleapis.com/token").mock(
        return_value=httpx.Response(400, json={"error": "invalid_grant"})
    )
    is_error, text = _call("list_calendars")
    assert is_error
    assert "authorization expired" in text
    assert "https://mac.example.ts.net/v1/connectors/gcalendar/oauth/start" in text


def test_bad_dates_are_tool_errors(creds):
    is_error, text = _call("list_events", {"start": "next tuesday"})
    assert is_error and "Invalid date/time" in text
    is_error, text = _call("list_events", {"start": "2026-12-10", "end": "2026-12-09"})
    assert is_error and "end must be after start" in text


def test_stdio_loop(tmp_path):
    """The module runs as a stdio server: one JSON response line per request."""
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    proc = subprocess.run(
        [sys.executable, "-m", "openjarvis.mcp.calendar_stdio"],
        input="\n".join(json.dumps(r) for r in requests) + "\nnot json\n",
        capture_output=True,
        text=True,
        timeout=60,
    )
    lines = [json.loads(line) for line in proc.stdout.splitlines()]
    assert [r.get("id") for r in lines] == [1, 2, None]
    assert lines[2]["error"]["code"] == -32700
