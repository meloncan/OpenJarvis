"""[custom] Mac mini control MCP server (stdio) for the claude_cli engine.

Run as ``python -m openjarvis.mcp.mac_stdio``. Every tool performs one fixed
action with validated arguments. Nothing here runs a shell or arbitrary
commands:

* volume: ``get_volume``, ``set_volume`` (0-100), ``change_volume`` (+/-),
  ``set_mute``. These use AppleScript ``set volume`` and need no permission.
* YouTube / YouTube Music in Google Chrome:
  * ``play_youtube(query, kind)`` searches with the YouTube Data API (key in
    ``~/.openjarvis/secrets/youtube_api_key``). It opens the first result in
    the existing YouTube tab, or a new one.
  * ``playback(action)``: pause / play / next / previous / status / close.
    It runs fixed JavaScript snippets in the YouTube tab.

The Chrome tools need two one-time steps on the Mac:
1. macOS Automation permission: "… wants to control Google Chrome" → Allow.
2. Chrome → View → Developer → "Allow JavaScript from Apple Events".

Only fixed scripts are executed. User text never becomes script text: it is
passed through ``osascript`` argv, and URLs are built from a validated video id.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List, Optional

import httpx

SERVER_NAME = "jarvis_mac"
PROTOCOL_VERSION = "2025-06-18"
_OSASCRIPT = "/usr/bin/osascript"
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YT_SEARCH = "https://www.googleapis.com/youtube/v3/search"


class ToolError(Exception):
    """A user-facing tool failure (returned with ``isError: true``)."""


# ---------------------------------------------------------------------------
# AppleScript plumbing
# ---------------------------------------------------------------------------


def osascript(script: str, *args: str, timeout: float = 15.0) -> str:
    """Run a fixed AppleScript; arguments arrive as ``argv`` (never spliced)."""
    try:
        proc = subprocess.run(
            [_OSASCRIPT, "-e", script, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise ToolError("macOS did not respond in time") from None
    if proc.returncode != 0:
        err = proc.stderr.strip()
        if "-1743" in err or "Not authorized" in err or "권한이 없" in err:
            raise ToolError(
                "macOS blocked control of Google Chrome. On the Mac mini open "
                "System Settings → Privacy & Security → Automation and allow it."
            )
        # English or localized (ko: "자바스크립트 실행 기능이 꺼져 있습니다 ... (12)")
        if ("JavaScript" in err and ("turned off" in err or "Apple Events" in err)) or (
            "자바스크립트" in err and "꺼져" in err
        ):
            raise ToolError(
                "Chrome blocks scripted playback control. On the Mac mini: Chrome "
                "→ View → Developer → Allow JavaScript from Apple Events."
            )
        raise ToolError(f"AppleScript failed: {err[:300]}")
    return proc.stdout.strip()


def chrome_running() -> bool:
    proc = subprocess.run(
        ["/usr/bin/pgrep", "-x", "Google Chrome"], capture_output=True, text=True
    )
    return proc.returncode == 0


# ---------------------------------------------------------------------------
# Volume
# ---------------------------------------------------------------------------

_GET_VOLUME = """
set s to get volume settings
return (output volume of s as text) & "," & (output muted of s as text)
"""
_SET_VOLUME = """
on run argv
  set volume output volume (item 1 of argv as integer)
end run
"""
_SET_MUTED = """
on run argv
  set volume output muted ((item 1 of argv) is "true")
end run
"""


def _volume_state() -> Dict[str, Any]:
    level, muted = osascript(_GET_VOLUME).split(",")
    return {"volume": int(level), "muted": muted.strip() == "true"}


def _int_arg(args: Dict[str, Any], key: str, lo: int, hi: int) -> int:
    value = args.get(key)
    if isinstance(value, bool) or value is None:
        raise ToolError(f"{key} must be an integer from {lo} to {hi}")
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        raise ToolError(f"{key} must be an integer from {lo} to {hi}") from None
    if not lo <= number <= hi:
        raise ToolError(f"{key} must be from {lo} to {hi}")
    return number


def tool_get_volume(_: Dict[str, Any]) -> Dict[str, Any]:
    return _volume_state()


def tool_set_volume(args: Dict[str, Any]) -> Dict[str, Any]:
    level = _int_arg(args, "level", 0, 100)
    osascript(_SET_VOLUME, str(level))
    if level > 0:
        osascript(_SET_MUTED, "false")
    return _volume_state()


def tool_change_volume(args: Dict[str, Any]) -> Dict[str, Any]:
    delta = _int_arg({"delta": args.get("delta", 10)}, "delta", -100, 100)
    current = _volume_state()["volume"]
    level = max(0, min(100, current + delta))
    osascript(_SET_VOLUME, str(level))
    if delta > 0:
        osascript(_SET_MUTED, "false")
    return {"previous": current, **_volume_state()}


def tool_set_mute(args: Dict[str, Any]) -> Dict[str, Any]:
    muted = args.get("muted")
    if not isinstance(muted, bool):
        raise ToolError("muted must be true or false")
    osascript(_SET_MUTED, "true" if muted else "false")
    return _volume_state()


# ---------------------------------------------------------------------------
# YouTube in Chrome
# ---------------------------------------------------------------------------

# Opens the URL in the first YouTube tab (or a new tab) and brings it forward.
_OPEN_IN_CHROME = """
on run argv
  set theURL to item 1 of argv
  tell application "Google Chrome"
    activate
    if (count of windows) = 0 then make new window
    repeat with w in windows
      set i to 0
      repeat with t in tabs of w
        set i to i + 1
        if (URL of t) contains "youtube.com" then
          set URL of t to theURL
          set active tab index of w to i
          set index of w to 1
          return "reused"
        end if
      end repeat
    end repeat
    tell front window to make new tab with properties {URL:theURL}
    return "new"
  end tell
end run
"""

# Runs item 1 of argv (one of the fixed snippets below) in the first YouTube
# watch / YouTube Music tab.
_RUN_IN_YOUTUBE_TAB = """
on run argv
  set js to item 1 of argv
  tell application "Google Chrome"
    repeat with w in windows
      repeat with t in tabs of w
        set u to URL of t
        if u contains "youtube.com/watch" or u contains "music.youtube.com" then
          return (execute t javascript js) as text
        end if
      end repeat
    end repeat
  end tell
  return "NO_TAB"
end run
"""

_CLOSE_YOUTUBE_TABS = """
tell application "Google Chrome"
  set n to 0
  repeat with w in windows
    repeat with t in (tabs of w whose URL contains "youtube.com")
      close t
      set n to n + 1
    end repeat
  end repeat
  return n as text
end tell
"""

_STATUS_JS = (
    "(()=>{const v=document.querySelector('video');"
    "const t=(document.querySelector('ytmusic-player-bar .title')||{}).textContent"
    "||document.title.replace(/ - YouTube( Music)?$/,'');"
    "return JSON.stringify({title:(t||'').trim(),"
    "playing:!!v&&!v.paused&&!v.ended,"
    "position:v?Math.round(v.currentTime):null,"
    "duration:v&&isFinite(v.duration)?Math.round(v.duration):null,"
    "music:location.host.startsWith('music.')});})()"
)
_PLAYBACK_JS = {
    "pause": "(()=>{const v=document.querySelector('video');"
    "if(!v)return 'NO_VIDEO';v.pause();return 'ok';})()",
    "play": "(()=>{const v=document.querySelector('video');"
    "if(!v)return 'NO_VIDEO';v.play();return 'ok';})()",
    "next": "(()=>{const b=document.querySelector("
    "'ytmusic-player-bar .next-button, .ytp-next-button');"
    "if(!b)return 'NO_BUTTON';b.click();return 'ok';})()",
    "previous": "(()=>{const b=document.querySelector("
    "'ytmusic-player-bar .previous-button, .ytp-prev-button');"
    "if(!b)return 'NO_BUTTON';b.click();return 'ok';})()",
}


def _api_key() -> str:
    from openjarvis.core.paths import get_config_dir

    path = get_config_dir() / "secrets" / "youtube_api_key"
    try:
        key = path.read_text(encoding="utf-8").strip()
    except OSError:
        key = ""
    if not key:
        raise ToolError(
            "YouTube search is not set up (no API key in "
            "~/.openjarvis/secrets/youtube_api_key)."
        )
    return key


def search_youtube(query: str, *, music: bool) -> Dict[str, str]:
    params: Dict[str, Any] = {
        "part": "snippet",
        "type": "video",
        "maxResults": 1,
        "q": query,
        "regionCode": "KR",
        "relevanceLanguage": "ko",
        "key": _api_key(),
    }
    if music:
        params["videoCategoryId"] = "10"
    try:
        resp = httpx.get(_YT_SEARCH, params=params, timeout=15.0)
    except httpx.HTTPError as exc:
        raise ToolError(f"YouTube search unreachable: {exc}") from None
    if resp.status_code != 200:
        try:
            reason = resp.json()["error"]["message"]
        except Exception:  # noqa: BLE001
            reason = resp.text[:200]
        raise ToolError(f"YouTube search failed (HTTP {resp.status_code}): {reason}")
    items = resp.json().get("items", [])
    if not items:
        raise ToolError(f"No YouTube results for {query!r}")
    item = items[0]
    video_id = str(item.get("id", {}).get("videoId", ""))
    if not _VIDEO_ID.match(video_id):
        raise ToolError("YouTube returned an unexpected video id")
    snippet = item.get("snippet", {})
    return {
        "video_id": video_id,
        "title": snippet.get("title", ""),
        "channel": snippet.get("channelTitle", ""),
    }


class JsBlocked(ToolError):
    """Chrome's "Allow JavaScript from Apple Events" is off."""


_JS_BLOCKED_HINT = "Chrome blocks scripted playback control"

# Title of the first YouTube tab: works without the Chrome JS setting.
_YOUTUBE_TAB_TITLE = """
tell application "Google Chrome"
  repeat with w in windows
    repeat with t in tabs of w
      set u to URL of t
      if u contains "youtube.com/watch" or u contains "music.youtube.com" then
        return (title of t) & linefeed & u
      end if
    end repeat
  end repeat
end tell
return "NO_TAB"
"""


def _run_js(snippet: str) -> str:
    try:
        return osascript(_RUN_IN_YOUTUBE_TAB, snippet)
    except ToolError as exc:
        if _JS_BLOCKED_HINT in str(exc):
            raise JsBlocked(str(exc)) from None
        raise


def _state_path():
    from openjarvis.core.paths import get_config_dir

    return get_config_dir() / "claude_cli" / "youtube_state.json"


def _save_state(state: Dict[str, Any]) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def _load_state() -> Dict[str, Any]:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _tab_title_status() -> Optional[Dict[str, Any]]:
    out = osascript(_YOUTUBE_TAB_TITLE)
    if out in ("NO_TAB", ""):
        return None
    title, _, url = out.partition("\n")
    title = re.sub(r" - YouTube( Music)?$", "", title.strip())
    return {"title": title, "url": url.strip(), "playing": None}


def _youtube_status() -> Optional[Dict[str, Any]]:
    try:
        out = _run_js(_STATUS_JS)
    except JsBlocked:
        return _tab_title_status()
    if out in ("NO_TAB", "", "missing value"):
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def _open(url: str, title: str = "") -> str:
    tab = osascript(_OPEN_IN_CHROME, url)
    _save_state({"url": url, "title": title, "opened_at": time.time()})
    return tab


def tool_play_youtube(args: Dict[str, Any]) -> Dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("query is required")
    kind = str(args.get("kind") or "music").strip().lower()
    if kind not in ("music", "video"):
        raise ToolError("kind must be 'music' or 'video'")
    music = kind == "music"
    found = search_youtube(query[:200], music=music)
    host = "music.youtube.com" if music else "www.youtube.com"
    url = f"https://{host}/watch?v={found['video_id']}"
    tab = _open(url, found["title"])
    result: Dict[str, Any] = {"opened": url, "tab": tab, **found}
    # Autoplay can be blocked; nudge playback once the page has loaded.
    for _ in range(10):
        time.sleep(1.0)
        try:
            out = _run_js(_STATUS_JS)
        except JsBlocked:
            result["note"] = (
                "Opened; autoplay is up to Chrome (playback control needs Chrome's "
                "'Allow JavaScript from Apple Events')."
            )
            return result
        try:
            status = json.loads(out)
        except ValueError:
            continue
        if status.get("duration"):
            if not status.get("playing"):
                _run_js(_PLAYBACK_JS["play"])
                time.sleep(1.0)
                status = _youtube_status() or status
            result["status"] = status
            break
    return result


def tool_playback(args: Dict[str, Any]) -> Dict[str, Any]:
    action = str(args.get("action") or "").strip().lower()
    if action not in ("pause", "play", "next", "previous", "status", "close"):
        raise ToolError("action must be pause, play, next, previous, status or close")
    if not chrome_running():
        if action == "play" and _load_state().get("url"):
            return _resume_by_reopening()
        return {"action": action, "result": "nothing is playing (Chrome is closed)"}
    if action == "close":
        return {
            "action": action,
            "closed_tabs": int(osascript(_CLOSE_YOUTUBE_TABS) or 0),
        }
    if action == "status":
        return {
            "action": action,
            "status": _youtube_status() or "no YouTube tab is open",
        }
    try:
        out = _run_js(_PLAYBACK_JS[action])
    except JsBlocked:
        return _playback_without_js(action)
    if out == "NO_TAB":
        if action == "play" and _load_state().get("url"):
            return _resume_by_reopening()
        return {"action": action, "result": "no YouTube tab is open"}
    if out in ("NO_VIDEO", "NO_BUTTON"):
        raise ToolError(f"Could not {action}: the YouTube page has no player/button")
    time.sleep(1.5 if action in ("next", "previous") else 0.5)
    return {"action": action, "status": _youtube_status() or "no YouTube tab is open"}


def _resume_by_reopening() -> Dict[str, Any]:
    state = _load_state()
    url = state["url"]
    resumed_at = None
    if "www.youtube.com" in url and state.get("stopped_at") and state.get("opened_at"):
        # Approximate position: wall-clock time it was open.
        resumed_at = int(max(0, state["stopped_at"] - state["opened_at"] - 3))
        url = f"{url}&t={resumed_at}s"
    _open(state["url"] if resumed_at is None else url, state.get("title", ""))
    return {
        "action": "play",
        "result": "reopened the last YouTube item"
        + (f" near {resumed_at}s" if resumed_at else " from the start"),
        "title": state.get("title"),
    }


def _playback_without_js(action: str) -> Dict[str, Any]:
    """Fallbacks while Chrome's JavaScript-from-Apple-Events setting is off."""
    if action == "pause":
        state = _load_state()
        closed = int(osascript(_CLOSE_YOUTUBE_TABS) or 0)
        if state:
            state["stopped_at"] = time.time()
            _save_state(state)
        return {
            "action": "pause",
            "result": f"stopped by closing the YouTube tab ({closed})",
            "note": "Say 'play' to reopen it (true pause needs the Chrome setting).",
        }
    if action == "play":
        status = _tab_title_status()
        if status:
            return {
                "action": "play",
                "result": "a YouTube tab is already open",
                "status": status,
            }
        if _load_state().get("url"):
            return _resume_by_reopening()
        return {"action": "play", "result": "nothing to resume"}
    raise ToolError(
        f"'{action}' needs Chrome's 'Allow JavaScript from Apple Events' "
        "(Chrome → View → Developer, on the Mac mini)."
    )


# ---------------------------------------------------------------------------
# MCP
# ---------------------------------------------------------------------------

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "get_volume",
        "description": "Current Mac mini speaker volume (0-100) and mute state.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "set_volume",
        "description": "Set the Mac mini speaker volume to an absolute level 0-100.",
        "inputSchema": {
            "type": "object",
            "properties": {"level": {"type": "integer", "minimum": 0, "maximum": 100}},
            "required": ["level"],
        },
    },
    {
        "name": "change_volume",
        "description": (
            "Raise (+) or lower (-) the Mac mini volume by delta (default +10). "
            "Use for 'louder'/'quieter' requests."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "delta": {"type": "integer", "minimum": -100, "maximum": 100}
            },
        },
    },
    {
        "name": "set_mute",
        "description": "Mute (true) or unmute (false) the Mac mini speakers.",
        "inputSchema": {
            "type": "object",
            "properties": {"muted": {"type": "boolean"}},
            "required": ["muted"],
        },
    },
    {
        "name": "play_youtube",
        "description": (
            "Search YouTube and play the first result in Chrome on the Mac mini "
            "(sound comes from the Mac mini). kind='music' plays on YouTube Music "
            "(songs, artists, playlists of music); kind='video' plays a regular "
            "YouTube video. Reuses the open YouTube tab."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "kind": {"type": "string", "enum": ["music", "video"]},
            },
            "required": ["query"],
        },
    },
    {
        "name": "playback",
        "description": (
            "Control the YouTube / YouTube Music tab: pause ('stop', 'turn it "
            "off'), play (resume), next, previous, status (what is playing), "
            "close (close YouTube tabs)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["pause", "play", "next", "previous", "status", "close"],
                }
            },
            "required": ["action"],
        },
    },
]

HANDLERS: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
    "get_volume": tool_get_volume,
    "set_volume": tool_set_volume,
    "change_volume": tool_change_volume,
    "set_mute": tool_set_mute,
    "play_youtube": tool_play_youtube,
    "playback": tool_playback,
}
TOOL_NAMES = tuple(HANDLERS)


def handle(message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    method = message.get("method")
    msg_id = message.get("id")
    if msg_id is None:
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
        return ok({"tools": TOOLS})
    if method == "tools/call":
        params = message.get("params") or {}
        handler = HANDLERS.get(str(params.get("name")))
        if handler is None:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {
                    "code": -32602,
                    "message": f"Unknown tool: {params.get('name')}",
                },
            }
        try:
            text = json.dumps(
                handler(params.get("arguments") or {}), ensure_ascii=False
            )
            is_error = False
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
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    main()
