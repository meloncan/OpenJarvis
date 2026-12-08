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
    assert data["events"][0]["when"] == "2026-12-09 (수) 10:00–11:00"
    # all-day: inclusive, pre-formatted (Haiku shifted raw exclusive ends a day)
    assert data["events"][1] == {
        "title": "송년회",
        "when": "2026-12-11 (금) 종일",
        "date": "2026-12-11",
        "all_day": True,
        "calendar": "me@example.com",
    }
    assert data["events"][0]["location"] == "본사"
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


# ---------------------------------------------------------------------------
# Adding events: draft -> (new turn) -> confirm
# ---------------------------------------------------------------------------


@pytest.fixture
def writable(creds, monkeypatch):
    monkeypatch.setenv("JARVIS_CALENDAR_WRITE", "1")
    return creds


def _tool_names():
    resp = cal.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    return {t["name"] for t in resp["result"]["tools"]}


def test_write_tools_only_when_enabled(creds, monkeypatch):
    monkeypatch.delenv("JARVIS_CALENDAR_WRITE", raising=False)
    assert "draft_event" not in _tool_names()
    unknown = cal.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "confirm_change", "arguments": {"draft_id": "x"}},
        }
    )
    assert unknown["error"]["code"] == -32602  # unknown tool
    monkeypatch.setenv("JARVIS_CALENDAR_WRITE", "1")
    assert {
        "draft_event",
        "draft_update",
        "draft_delete",
        "confirm_change",
    } <= _tool_names()


def test_draft_adds_nothing_and_confirm_needs_a_new_turn(
    writable, respx_mock, monkeypatch
):
    post = respx_mock.post(f"{API}/calendars/primary/events").mock(
        return_value=httpx.Response(
            200, json={"id": "ev1", "summary": "치과", "htmlLink": "https://cal/ev1"}
        )
    )
    is_error, draft = _call(
        "draft_event",
        {"title": "치과", "start": "2026-12-09T15:00", "location": "강남"},
    )
    assert not is_error
    assert draft["when"] == "2026-12-09 (수) 15:00–16:00"  # default 1 hour
    assert "nothing was added" in draft["status"]
    assert not post.called
    drafts_file = writable.parent.parent / "claude_cli" / "calendar_drafts.json"
    assert oct(drafts_file.stat().st_mode & 0o777) == "0o600"

    # Same process (= same CLI turn): refused.
    is_error, text = _call("confirm_change", {"draft_id": draft["draft_id"]})
    assert is_error and "wait for their explicit confirmation" in text
    assert not post.called

    # Next turn = a new server process.
    monkeypatch.setattr(cal, "RUN_ID", "next-turn")
    is_error, added = _call("confirm_change", {"draft_id": draft["draft_id"]})
    assert not is_error and added["status"] == "ADDED"
    body = json.loads(post.calls[0].request.content)
    assert body == {
        "summary": "치과",
        "start": {"dateTime": "2026-12-09T15:00:00+09:00", "timeZone": "Asia/Seoul"},
        "end": {"dateTime": "2026-12-09T16:00:00+09:00", "timeZone": "Asia/Seoul"},
        "location": "강남",
    }
    # One draft, one event.
    is_error, text = _call("confirm_change", {"draft_id": draft["draft_id"]})
    assert is_error and "Unknown or expired draft" in text
    assert post.call_count == 1


def test_all_day_draft_uses_exclusive_end(writable):
    _, draft = _call(
        "draft_event", {"title": "휴가", "start": "2026-12-24", "end": "2026-12-26"}
    )
    assert draft["when"] == "2026-12-24 (목) 종일 – 2026-12-26 (토)"
    stored = json.loads(
        (writable.parent.parent / "claude_cli" / "calendar_drafts.json").read_text()
    )[draft["draft_id"]]["body"]
    assert stored["start"] == {"date": "2026-12-24"}
    assert stored["end"] == {"date": "2026-12-27"}


def test_drafts_expire(writable, monkeypatch):
    _, draft = _call("draft_event", {"title": "x", "start": "2026-12-09T09:00"})
    monkeypatch.setattr(cal, "RUN_ID", "later")
    real_time = cal.time.time
    monkeypatch.setattr(cal.time, "time", lambda: real_time() + cal.DRAFT_TTL_S + 1)
    is_error, text = _call("confirm_change", {"draft_id": draft["draft_id"]})
    assert is_error and "expired" in text


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"title": "", "start": "2026-12-09"}, "title is required"),
        (
            {"title": "x", "start": "2026-12-09T10:00", "end": "2026-12-09T09:00"},
            "end must be after",
        ),
        (
            {"title": "x", "start": "2026-12-09", "end": "2026-12-01"},
            "must not be before",
        ),
        (
            {"title": "x", "start": "2026-12-01", "end": "2026-12-31"},
            "longer than 14 days",
        ),
    ],
)
def test_draft_validation(writable, args, message):
    is_error, text = _call("draft_event", args)
    assert is_error and message in text


def test_confirm_without_write_scope_asks_for_reauth(writable, respx_mock, monkeypatch):
    respx_mock.post(f"{API}/calendars/primary/events").mock(
        return_value=httpx.Response(
            403,
            json={
                "error": {"message": "Request had insufficient authentication scopes."}
            },
        )
    )
    _, draft = _call("draft_event", {"title": "x", "start": "2026-12-09T09:00"})
    monkeypatch.setattr(cal, "RUN_ID", "later")
    is_error, text = _call("confirm_change", {"draft_id": draft["draft_id"]})
    assert is_error and "authorization expired" in text and "oauth/start" in text


def test_api_validation_error_is_not_reported_as_auth(
    writable, respx_mock, monkeypatch
):
    respx_mock.post(f"{API}/calendars/primary/events").mock(
        return_value=httpx.Response(
            400, json={"error": {"message": "Invalid start time."}}
        )
    )
    _, draft = _call("draft_event", {"title": "x", "start": "2026-12-09T09:00"})
    monkeypatch.setattr(cal, "RUN_ID", "later")
    is_error, text = _call("confirm_change", {"draft_id": draft["draft_id"]})
    assert is_error and text.endswith("HTTP 400: Invalid start time.")


# -- update / delete ---------------------------------------------------------

EVENT = {
    "id": "ev42",
    "etag": '"e1"',
    "summary": "치과",
    "start": {"dateTime": "2026-12-09T15:00:00+09:00", "timeZone": "Asia/Seoul"},
    "end": {"dateTime": "2026-12-09T16:00:00+09:00", "timeZone": "Asia/Seoul"},
    "location": "강남",
}


def _next_turn(monkeypatch):
    monkeypatch.setattr(cal, "RUN_ID", f"turn-{cal.secrets.token_hex(2)}")


def test_list_exposes_event_ids_only_for_the_primary_calendar(writable, respx_mock):
    _calendar_list(respx_mock)
    respx_mock.get(f"{API}/calendars/me%40example.com/events").mock(
        return_value=httpx.Response(200, json={"items": [EVENT]})
    )
    respx_mock.get(url__regex=rf"{API}/calendars/ko\.south_korea.*/events").mock(
        return_value=httpx.Response(
            200,
            json={
                "items": [
                    {
                        "id": "h1",
                        "summary": "성탄절",
                        "start": {"date": "2026-12-25"},
                        "end": {"date": "2026-12-26"},
                    }
                ]
            },
        )
    )
    _, data = _call("list_events", {"start": "2026-12-08", "end": "2026-12-31"})
    by_title = {e["title"]: e for e in data["events"]}
    assert by_title["치과"]["event_id"] == "ev42"
    assert "event_id" not in by_title["성탄절"]


def test_update_moves_time_keeping_duration_with_etag(
    writable, respx_mock, monkeypatch
):
    respx_mock.get(f"{API}/calendars/primary/events/ev42").mock(
        return_value=httpx.Response(200, json=EVENT)
    )
    patch = respx_mock.patch(f"{API}/calendars/primary/events/ev42").mock(
        return_value=httpx.Response(
            200,
            json={
                **EVENT,
                "start": {"dateTime": "2026-12-09T17:00:00+09:00"},
                "end": {"dateTime": "2026-12-09T18:00:00+09:00"},
            },
        )
    )
    _, draft = _call("draft_update", {"event_id": "ev42", "start": "2026-12-09T17:00"})
    assert draft["before"]["when"] == "2026-12-09 (수) 15:00–16:00"
    assert draft["after"]["when"] == "2026-12-09 (수) 17:00–18:00"
    assert "nothing was changed" in draft["status"] and not patch.called

    is_error, _ = _call("confirm_change", {"draft_id": draft["draft_id"]})
    assert is_error and not patch.called  # same turn

    _next_turn(monkeypatch)
    is_error, done = _call("confirm_change", {"draft_id": draft["draft_id"]})
    assert not is_error and done["status"] == "UPDATED"
    req = patch.calls[0].request
    assert req.headers["If-Match"] == '"e1"'
    assert json.loads(req.content) == {
        "start": {"dateTime": "2026-12-09T17:00:00+09:00", "timeZone": "Asia/Seoul"},
        "end": {"dateTime": "2026-12-09T18:00:00+09:00", "timeZone": "Asia/Seoul"},
    }


def test_update_title_and_clear_location(writable, respx_mock):
    respx_mock.get(f"{API}/calendars/primary/events/ev42").mock(
        return_value=httpx.Response(200, json=EVENT)
    )
    _, draft = _call(
        "draft_update", {"event_id": "ev42", "title": "치과 검진", "location": ""}
    )
    assert draft["after"]["title"] == "치과 검진" and "location" not in draft["after"]
    is_error, text = _call("draft_update", {"event_id": "ev42"})
    assert is_error and "Nothing to change" in text


def test_delete_with_etag_and_conflict(writable, respx_mock, monkeypatch):
    respx_mock.get(f"{API}/calendars/primary/events/ev42").mock(
        return_value=httpx.Response(200, json=EVENT)
    )
    delete = respx_mock.delete(f"{API}/calendars/primary/events/ev42").mock(
        side_effect=[httpx.Response(412), httpx.Response(204)]
    )
    _, draft = _call("draft_delete", {"event_id": "ev42"})
    assert draft["action"] == "DELETE" and "nothing was deleted" in draft["status"]
    assert draft["when"] == "2026-12-09 (수) 15:00–16:00"
    _next_turn(monkeypatch)
    is_error, text = _call("confirm_change", {"draft_id": draft["draft_id"]})
    assert is_error and "changed elsewhere" in text  # 412: not overwritten
    _, draft2 = _call("draft_delete", {"event_id": "ev42"})
    _next_turn(monkeypatch)
    is_error, done = _call("confirm_change", {"draft_id": draft2["draft_id"]})
    assert not is_error and done["status"] == "DELETED" and done["title"] == "치과"
    assert delete.calls[-1].request.headers["If-Match"] == '"e1"'


def test_missing_event_is_reported(writable, respx_mock):
    respx_mock.get(f"{API}/calendars/primary/events/gone").mock(
        return_value=httpx.Response(404)
    )
    is_error, text = _call("draft_delete", {"event_id": "gone"})
    assert is_error and "Event not found" in text
