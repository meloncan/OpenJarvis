"""[custom] Read-only Google Calendar MCP server (stdio) for the claude_cli engine.

Run as ``python -m openjarvis.mcp.calendar_stdio``. It speaks MCP over
stdio (newline-delimited JSON-RPC) and queries the Google Calendar API
live with the OAuth tokens from Data Sources
(``~/.openjarvis/connectors/gcalendar.json``, scope ``calendar.readonly``),
refreshing the access token when Google answers 401.

Tools: ``list_calendars``, ``list_events``, ``search_events``. With
``JARVIS_CALENDAR_WRITE=1`` it also offers ``draft_event``, ``draft_update``,
``draft_delete`` and ``confirm_change``. Every change takes two steps the
server enforces:

1. A ``draft_*`` tool validates and stores the change, then returns a preview.
   It changes nothing.
2. ``confirm_change(draft_id)`` applies exactly the stored change. It is
   refused when the draft was made by this same server process. The CLI
   starts one process per user turn, so confirmation always needs a new user
   message (the user's "yes"). Drafts expire after 10 minutes.

Updates and deletes send the event's etag (``If-Match``), so an event changed
elsewhere after the draft is not overwritten. Only the primary calendar is
writable.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx

SERVER_NAME = "jarvis_calendar"
PROTOCOL_VERSION = "2025-06-18"
_API = "https://www.googleapis.com/calendar/v3"
_DESC_LIMIT = 300

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "list_calendars",
        "description": "List the user's Google calendars (id, name, time zone).",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "list_events",
        "description": (
            "List Google Calendar events between start and end, ordered by start "
            "time. Times are returned in the calendar's time zone (Asia/Seoul for "
            "this user). Dates may be 'YYYY-MM-DD' or ISO 8601 date-times; a bare "
            "date for `end` includes that whole day. Defaults: start = now, "
            "end = start + 7 days, all calendars."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "start": {"type": "string", "description": "Range start"},
                "end": {"type": "string", "description": "Range end"},
                "calendar_id": {
                    "type": "string",
                    "description": "A calendar id, or 'all' (default)",
                },
                "max_results": {"type": "integer", "minimum": 1, "maximum": 250},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "search_events",
        "description": (
            "Full-text search of event titles, descriptions, locations and "
            "attendees. Defaults: start = 1 year ago, end = 1 year ahead."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "calendar_id": {"type": "string"},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["query"],
        },
        "annotations": {"readOnlyHint": True},
    },
]


_CONFIRM_NOTE = (
    "Nothing is changed yet. Show the user the returned preview (title, date, "
    "weekday, time) and ask them to confirm. Then STOP and wait for their reply."
)
WRITE_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "draft_event",
        "description": (
            "Draft ADDING an event to the primary calendar. "
            + _CONFIRM_NOTE
            + " A bare date (YYYY-MM-DD) for start makes an all-day event. "
            "Default end: start + 1 hour (all-day: same day)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "start": {"type": "string", "description": "YYYY-MM-DD or ISO"},
                "end": {"type": "string"},
                "location": {"type": "string"},
                "description": {"type": "string"},
            },
            "required": ["title", "start"],
        },
    },
    {
        "name": "draft_update",
        "description": (
            "Draft CHANGING an existing event (event_id from list_events/"
            "search_events; only events that have an event_id are editable). "
            + _CONFIRM_NOTE
            + " Pass only the fields to change. A new start without end keeps "
            'the event\'s duration. Use "" to clear location/description.'
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string"},
                "title": {"type": "string"},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "location": {"type": "string"},
                "description": {"type": "string"},
            },
            "required": ["event_id"],
        },
    },
    {
        "name": "draft_delete",
        "description": (
            "Draft DELETING an event (event_id from list_events/search_events). "
            "For a recurring event this deletes only that occurrence. " + _CONFIRM_NOTE
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"event_id": {"type": "string"}},
            "required": ["event_id"],
        },
    },
    {
        "name": "confirm_change",
        "description": (
            "Apply a drafted add/update/delete. Call this only after the user "
            "explicitly confirmed the draft in a NEW message. It is rejected in "
            "the same turn as the draft."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"draft_id": {"type": "string"}},
            "required": ["draft_id"],
        },
    },
]

DRAFT_TTL_S = 600
# Identifies this server process. The CLI spawns one per turn, so a draft can
# only be confirmed by a later turn.
RUN_ID = secrets.token_hex(8)


def write_enabled() -> bool:
    return os.environ.get("JARVIS_CALENDAR_WRITE", "") == "1"


class ToolError(Exception):
    """A user-facing tool failure (returned with ``isError: true``)."""


# ---------------------------------------------------------------------------
# Google Calendar API
# ---------------------------------------------------------------------------


def _credentials_path() -> str:
    from openjarvis.connectors.oauth import resolve_google_credentials
    from openjarvis.core.paths import get_config_dir

    return resolve_google_credentials(
        str(get_config_dir() / "connectors" / "gcalendar.json")
    )


def _api_get(token: str, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
    resp = httpx.get(
        f"{_API}{path}",
        headers={"Authorization": f"Bearer {token}"},
        params=params,
        timeout=20.0,
    )
    resp.raise_for_status()
    return resp.json()


def _api_write(
    token: str,
    method: str,
    path: str,
    body: Optional[Dict[str, Any]],
    etag: Optional[str],
) -> Any:
    headers = {"Authorization": f"Bearer {token}"}
    if etag:
        headers["If-Match"] = etag
    resp = httpx.request(
        method, f"{_API}{path}", headers=headers, json=body, timeout=20.0
    )
    resp.raise_for_status()
    return resp.json() if resp.content else {}


def _reauth_hint() -> str:
    base = os.environ.get("OPENJARVIS_PUBLIC_URL", "").rstrip("/")
    link = (
        f"{base}/v1/connectors/gcalendar/oauth/start"
        if base
        else "Data Sources → Google Calendar → Connect"
    )
    return f"Google Calendar authorization expired or missing. Re-authorize: {link}"


def _call(
    path: str,
    params: Optional[Dict[str, Any]] = None,
    *,
    method: str = "GET",
    body: Optional[Dict[str, Any]] = None,
    etag: Optional[str] = None,
) -> Any:
    from openjarvis.connectors.google_auth import call_with_refresh

    write = method != "GET"
    try:
        if write:
            return call_with_refresh(
                _api_write, _credentials_path(), method, path, body, etag
            )
        return call_with_refresh(_api_get, _credentials_path(), path, params)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code if exc.response is not None else 0
        detail = ""
        try:
            detail = exc.response.json()["error"]["message"]
        except Exception:  # noqa: BLE001
            pass
        if status == 401 or (
            status == 403 and "insufficient" in detail.lower()
        ):  # missing scope (e.g. write) also needs a new consent
            raise ToolError(f"{_reauth_hint()} (HTTP {status})") from None
        if status == 400 and not write:
            raise ToolError(f"{_reauth_hint()} (HTTP {status})") from None
        if status == 412:
            raise ToolError(
                "The event was changed elsewhere after the draft. Look it up "
                "again, make a new draft and ask the user again."
            ) from None
        if status in (404, 410):
            raise ToolError("Event not found (it may have been deleted).") from None
        raise ToolError(
            f"Google Calendar API error: HTTP {status}"
            + (f": {detail}" if detail else "")
        ) from None
    except httpx.HTTPError as exc:
        raise ToolError(f"Google Calendar API unreachable: {exc}") from None
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        raise ToolError(f"{_reauth_hint()} ({exc})") from None


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


def _local_tz():
    return datetime.now().astimezone().tzinfo


def parse_time(
    value: Optional[str], *, default: datetime, end_of_day: bool = False
) -> datetime:
    """'YYYY-MM-DD' or ISO date-time → aware datetime in the local zone."""
    if not value:
        return default
    text = value.strip()
    try:
        if len(text) == 10:
            d = date.fromisoformat(text)
            dt = datetime(d.year, d.month, d.day, tzinfo=_local_tz())
            return dt + timedelta(days=1) if end_of_day else dt
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ToolError(
            f"Invalid date/time {value!r}: use YYYY-MM-DD or ISO 8601"
        ) from exc
    return dt if dt.tzinfo else dt.replace(tzinfo=_local_tz())


def _calendars() -> List[Dict[str, Any]]:
    data = _call("/users/me/calendarList")
    return [
        c for c in data.get("items", []) if c.get("selected", True) or c.get("primary")
    ]


_WEEKDAYS_KO = ("월", "화", "수", "목", "금", "토", "일")


def _weekday(start: Optional[str]) -> Optional[str]:
    """Korean weekday of an event start (the model got weekdays wrong before)."""
    if not start:
        return None
    try:
        return _WEEKDAYS_KO[date.fromisoformat(start[:10]).weekday()]
    except ValueError:
        return None


def _event_view(
    event: Dict[str, Any], calendar_name: str, *, editable: bool = False
) -> Dict[str, Any]:
    start = event.get("start", {})
    end = event.get("end", {})
    all_day = "date" in start and "dateTime" not in start
    view: Dict[str, Any] = {
        "title": event.get("summary") or "(no title)",
        "start": start.get("dateTime") or start.get("date"),
        "end": end.get("dateTime") or end.get("date"),
        "all_day": all_day,
        "calendar": calendar_name,
    }
    weekday = _weekday(view["start"])
    if weekday:
        view["weekday"] = weekday
    if event.get("location"):
        view["location"] = event["location"]
    if event.get("description"):
        view["description"] = event["description"][:_DESC_LIMIT]
    attendees = [a.get("email") for a in event.get("attendees", []) if a.get("email")]
    if attendees:
        view["attendees"] = attendees[:10]
    if all_day:
        # Google's all-day end date is exclusive.
        view["note"] = "all-day; end date is exclusive"
    if editable and event.get("id"):
        view["event_id"] = event["id"]
        if event.get("recurringEventId"):
            view["recurring"] = True
    return view


def _events(
    *,
    start: datetime,
    end: datetime,
    calendar_id: str,
    max_results: int,
    query: Optional[str] = None,
) -> Dict[str, Any]:
    if end <= start:
        raise ToolError("end must be after start")
    if calendar_id and calendar_id != "all":
        calendars = [{"id": calendar_id, "summary": calendar_id}]
    else:
        calendars = _calendars()
    events: List[Dict[str, Any]] = []
    for cal in calendars:
        params: Dict[str, Any] = {
            "timeMin": start.isoformat(),
            "timeMax": end.isoformat(),
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": max_results,
        }
        if cal.get("timeZone"):
            params["timeZone"] = cal["timeZone"]
        if query:
            params["q"] = query
        cal_path = quote(str(cal["id"]), safe="")  # ids contain '#' and '@'
        data = _call(f"/calendars/{cal_path}/events", params)
        name = cal.get("summaryOverride") or cal.get("summary") or cal["id"]
        editable = write_enabled() and (
            bool(cal.get("primary")) or cal["id"] == "primary"
        )
        events += [
            _event_view(e, name, editable=editable)
            for e in data.get("items", [])
            if e.get("status") != "cancelled"
        ]
    events.sort(key=lambda e: str(e["start"]))
    return {
        "range": {"start": start.isoformat(), "end": end.isoformat()},
        "count": min(len(events), max_results),
        "events": events[:max_results],
    }


def tool_list_calendars(_: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "calendars": [
            {
                "id": c.get("id"),
                "name": c.get("summaryOverride") or c.get("summary"),
                "primary": bool(c.get("primary")),
                "time_zone": c.get("timeZone"),
            }
            for c in _calendars()
        ]
    }


def tool_list_events(args: Dict[str, Any]) -> Dict[str, Any]:
    now = datetime.now(tz=_local_tz())
    start = parse_time(args.get("start"), default=now)
    end = parse_time(
        args.get("end"), default=start + timedelta(days=7), end_of_day=True
    )
    return _events(
        start=start,
        end=end,
        calendar_id=str(args.get("calendar_id") or "all"),
        max_results=int(args.get("max_results") or 50),
    )


def tool_search_events(args: Dict[str, Any]) -> Dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("query is required")
    now = datetime.now(tz=_local_tz())
    start = parse_time(args.get("start"), default=now - timedelta(days=365))
    end = parse_time(
        args.get("end"), default=now + timedelta(days=365), end_of_day=True
    )
    return _events(
        start=start,
        end=end,
        calendar_id=str(args.get("calendar_id") or "all"),
        max_results=int(args.get("max_results") or 25),
        query=query,
    )


# -- changing events (two steps) ---------------------------------------------


def _drafts_path():
    from openjarvis.core.paths import get_config_dir

    return get_config_dir() / "claude_cli" / "calendar_drafts.json"


def _load_drafts() -> Dict[str, Any]:
    try:
        data = json.loads(_drafts_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    now = time.time()
    return {
        k: v
        for k, v in data.items()
        if isinstance(v, dict) and now - float(v.get("created", 0)) < DRAFT_TTL_S
    }


def _save_drafts(drafts: Dict[str, Any]) -> None:
    path = _drafts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(drafts, fh, ensure_ascii=False)
    os.replace(tmp, path)


def _store_draft(draft: Dict[str, Any]) -> str:
    drafts = _load_drafts()
    draft_id = secrets.token_hex(4)
    drafts[draft_id] = {"created": time.time(), "run": RUN_ID, **draft}
    _save_drafts(drafts)
    return draft_id


def _when_text(event: Dict[str, Any]) -> str:
    start, end = event["start"], event["end"]
    if "date" in start:
        first = date.fromisoformat(start["date"])
        last = date.fromisoformat(end["date"]) - timedelta(days=1)
        text = f"{first.isoformat()} ({_WEEKDAYS_KO[first.weekday()]}) all day"
        if last > first:
            text += f" – {last.isoformat()} ({_WEEKDAYS_KO[last.weekday()]})"
        return text
    s = datetime.fromisoformat(start["dateTime"]).astimezone(_local_tz())
    e = datetime.fromisoformat(end["dateTime"]).astimezone(_local_tz())
    text = f"{s:%Y-%m-%d} ({_WEEKDAYS_KO[s.weekday()]}) {s:%H:%M}–"
    text += f"{e:%H:%M}" if e.date() == s.date() else f"{e:%Y-%m-%d %H:%M}"
    return text


def _summary(event: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "title": event.get("summary") or "(no title)",
        "when": _when_text(event),
    }
    for key in ("location", "description"):
        if event.get(key):
            out[key] = event[key]
    return out


_TZ_NAME = "Asia/Seoul"


def _time_fields(
    raw_start: str, raw_end: Optional[str], *, default_duration: timedelta
) -> Tuple[Dict[str, str], Dict[str, str], timedelta]:
    """Google start/end objects from user strings (bare date = all-day)."""
    now = datetime.now(tz=_local_tz())
    if len(raw_start) == 10:  # all-day
        first = parse_time(raw_start, default=now).date()
        if raw_end:
            last = parse_time(raw_end, default=now).date()
        else:
            last = first + max(default_duration - timedelta(days=1), timedelta(0))
        if last < first:
            raise ToolError("end must not be before start")
        return (
            {"date": first.isoformat()},
            {"date": (last + timedelta(days=1)).isoformat()},  # exclusive
            last - first,
        )
    start = parse_time(raw_start, default=now)
    end = parse_time(raw_end, default=start + default_duration)
    if end <= start:
        raise ToolError("end must be after start")
    return (
        {"dateTime": start.isoformat(), "timeZone": _TZ_NAME},
        {"dateTime": end.isoformat(), "timeZone": _TZ_NAME},
        end - start,
    )


def _check_span(span: timedelta) -> None:
    if span > timedelta(days=14):
        raise ToolError("events longer than 14 days are not allowed")


def build_event(args: Dict[str, Any]) -> Dict[str, Any]:
    """Validated Google event body from draft_event arguments."""
    title = str(args.get("title") or "").strip()
    if not title:
        raise ToolError("title is required")
    raw_start = str(args.get("start") or "").strip()
    if not raw_start:
        raise ToolError("start is required")
    raw_end = str(args.get("end") or "").strip() or None
    default = timedelta(days=1) if len(raw_start) == 10 else timedelta(hours=1)
    start, end, span = _time_fields(raw_start, raw_end, default_duration=default)
    _check_span(span)
    body: Dict[str, Any] = {"summary": title[:200], "start": start, "end": end}
    for key in ("location", "description"):
        value = str(args.get(key) or "").strip()
        if value:
            body[key] = value[:1000]
    return body


def _event_path(event_id: str) -> str:
    return f"/calendars/primary/events/{quote(event_id, safe='')}"


def _fetch_editable(event_id: str) -> Dict[str, Any]:
    event_id = event_id.strip()
    if not event_id:
        raise ToolError("event_id is required (from list_events/search_events)")
    event = _call(_event_path(event_id))
    if event.get("status") == "cancelled":
        raise ToolError("Event not found (it may have been deleted).")
    return event


def _duration(event: Dict[str, Any]) -> timedelta:
    s, e = event.get("start", {}), event.get("end", {})
    if "date" in s:
        return date.fromisoformat(e["date"]) - date.fromisoformat(s["date"])
    return datetime.fromisoformat(e["dateTime"]) - datetime.fromisoformat(s["dateTime"])


def tool_draft_event(args: Dict[str, Any]) -> Dict[str, Any]:
    event = build_event(args)
    draft_id = _store_draft({"action": "create", "body": event})
    return {
        "draft_id": draft_id,
        "action": "ADD",
        "status": "DRAFT ONLY - nothing was added. Ask the user to confirm.",
        **_summary(event),
        "expires_in_minutes": DRAFT_TTL_S // 60,
    }


def tool_draft_update(args: Dict[str, Any]) -> Dict[str, Any]:
    current = _fetch_editable(str(args.get("event_id") or ""))
    patch: Dict[str, Any] = {}
    if "title" in args and str(args["title"]).strip():
        patch["summary"] = str(args["title"]).strip()[:200]
    raw_start = str(args.get("start") or "").strip()
    raw_end = str(args.get("end") or "").strip() or None
    if raw_start or raw_end:
        if not raw_start:  # only the end moves
            cur = current["start"]
            raw_start = cur.get("date") or cur.get("dateTime")
        start, end, span = _time_fields(
            raw_start, raw_end, default_duration=_duration(current)
        )
        _check_span(span)
        patch["start"], patch["end"] = start, end
    for key in ("location", "description"):
        if key in args:
            patch[key] = str(args[key] or "").strip()[:1000]
    if not patch:
        raise ToolError(
            "Nothing to change: pass title, start, end, location or description"
        )
    after = {**current, **patch}
    draft_id = _store_draft(
        {
            "action": "update",
            "event_id": current["id"],
            "etag": current.get("etag"),
            "patch": patch,
            "before": _summary(current),
            "after": _summary(after),
        }
    )
    return {
        "draft_id": draft_id,
        "action": "UPDATE",
        "status": "DRAFT ONLY - nothing was changed. Ask the user to confirm.",
        "before": _summary(current),
        "after": _summary(after),
        "recurring_occurrence_only": bool(current.get("recurringEventId")),
        "expires_in_minutes": DRAFT_TTL_S // 60,
    }


def tool_draft_delete(args: Dict[str, Any]) -> Dict[str, Any]:
    current = _fetch_editable(str(args.get("event_id") or ""))
    draft_id = _store_draft(
        {
            "action": "delete",
            "event_id": current["id"],
            "etag": current.get("etag"),
            "before": _summary(current),
        }
    )
    return {
        "draft_id": draft_id,
        "action": "DELETE",
        "status": "DRAFT ONLY - nothing was deleted. Ask the user to confirm.",
        **_summary(current),
        "recurring_occurrence_only": bool(current.get("recurringEventId")),
        "expires_in_minutes": DRAFT_TTL_S // 60,
    }


def tool_confirm_change(args: Dict[str, Any]) -> Dict[str, Any]:
    draft_id = str(args.get("draft_id") or "").strip()
    drafts = _load_drafts()
    draft = drafts.get(draft_id)
    if draft is None:
        raise ToolError(
            "Unknown or expired draft. Make a new draft and ask the user again."
        )
    if draft.get("run") == RUN_ID:
        raise ToolError(
            "Not confirmed yet: show the draft to the user and wait for their "
            "explicit confirmation in their next message."
        )
    action = draft.get("action", "create")
    if action == "create":
        created = _call("/calendars/primary/events", method="POST", body=draft["body"])
        result = {"status": "ADDED", **_summary({**draft["body"], **(created or {})})}
        result["event_id"] = created.get("id")
    elif action == "update":
        updated = _call(
            _event_path(draft["event_id"]),
            method="PATCH",
            body=draft["patch"],
            etag=draft.get("etag"),
        )
        result = {"status": "UPDATED", "before": draft["before"], **_summary(updated)}
    elif action == "delete":
        _call(_event_path(draft["event_id"]), method="DELETE", etag=draft.get("etag"))
        result = {"status": "DELETED", **draft["before"]}
    else:
        raise ToolError(f"Unknown draft action: {action}")
    drafts = _load_drafts()
    drafts.pop(draft_id, None)
    _save_drafts(drafts)
    return result


HANDLERS: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
    "list_calendars": tool_list_calendars,
    "list_events": tool_list_events,
    "search_events": tool_search_events,
}
WRITE_HANDLERS: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
    "draft_event": tool_draft_event,
    "draft_update": tool_draft_update,
    "draft_delete": tool_draft_delete,
    "confirm_change": tool_confirm_change,
}


def _tools() -> List[Dict[str, Any]]:
    return TOOLS + (WRITE_TOOLS if write_enabled() else [])


def _handler(name: str) -> Optional[Callable[[Dict[str, Any]], Dict[str, Any]]]:
    if name in HANDLERS:
        return HANDLERS[name]
    if write_enabled():
        return WRITE_HANDLERS.get(name)
    return None


# ---------------------------------------------------------------------------
# MCP over stdio (newline-delimited JSON-RPC 2.0)
# ---------------------------------------------------------------------------


def handle(message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Return the JSON-RPC response for *message*, or None for notifications."""
    method = message.get("method")
    msg_id = message.get("id")
    if msg_id is None:  # notification (e.g. notifications/initialized)
        return None

    def ok(result: Any) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    if method == "initialize":
        requested = (message.get("params") or {}).get("protocolVersion")
        return ok(
            {
                "protocolVersion": requested or PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": "1.0.0"},
            }
        )
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": _tools()})
    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        handler = _handler(str(name))
        if handler is None:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": f"Unknown tool: {name}"},
            }
        try:
            payload = handler(params.get("arguments") or {})
            text, is_error = json.dumps(payload, ensure_ascii=False), False
        except ToolError as exc:
            text, is_error = str(exc), True
        except Exception as exc:  # noqa: BLE001 - never kill the server
            text, is_error = f"Unexpected error: {type(exc).__name__}: {exc}", True
        return ok({"content": [{"type": "text", "text": text}], "isError": is_error})
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            response: Optional[Dict[str, Any]] = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
        else:
            response = handle(message) if isinstance(message, dict) else None
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
