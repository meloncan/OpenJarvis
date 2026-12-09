"""[custom] Usage panel: Claude subscription limits and ElevenLabs credits.

``GET /v1/usage`` returns what the chat's right-hand panel shows:

* ``claude``: the last ``rate_limit_event`` the Claude Code CLI printed
  (5-hour and weekly utilization, reset times). It refreshes on every chat
  reply; nothing extra is sent to Anthropic.
* ``elevenlabs``: ``/v1/user/subscription`` (needs the key's "User: Read"
  permission), cached for a minute.
* ``google``: when the Calendar consent runs out (Testing mode: 7 days) and
  whether the refresh token still works (checked at most every 30 minutes).
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Dict, Optional

import httpx
from fastapi import APIRouter

_ELEVENLABS_SUBSCRIPTION = "https://api.elevenlabs.io/v1/user/subscription"
_CACHE_SECONDS = 60.0

_cache_lock = threading.Lock()
_eleven_cache: Optional[tuple[float, Dict[str, Any]]] = None


def claude_usage() -> Dict[str, Any]:
    from openjarvis.engine.claude_cli import load_rate_limits, load_settings

    data = load_rate_limits(load_settings().work_dir)
    if data is None:
        return {"available": False, "reason": "no_data"}
    info = data["info"]
    windows = []
    unified = info.get("unifiedWindows")
    if isinstance(unified, dict):
        for name, window in unified.items():
            if isinstance(window, dict) and "utilization" in window:
                windows.append(
                    {
                        "name": str(name),
                        "utilization": float(window.get("utilization") or 0.0),
                        "resets_at": window.get("resetsAt"),
                        "status": window.get("status"),
                    }
                )
    return {
        "available": True,
        "seen_at": data.get("seen_at"),
        "status": info.get("status"),
        "windows": windows,
    }


def _fetch_elevenlabs(api_key: str) -> Dict[str, Any]:
    try:
        resp = httpx.get(
            _ELEVENLABS_SUBSCRIPTION, headers={"xi-api-key": api_key}, timeout=10.0
        )
    except httpx.HTTPError as exc:
        return {"available": False, "reason": f"network ({type(exc).__name__})"}
    if resp.status_code in (401, 403):
        try:
            status = resp.json().get("detail", {}).get("status", "")
        except (ValueError, AttributeError):
            status = ""
        reason = "permission" if status == "missing_permissions" else "unauthorized"
        return {"available": False, "reason": reason}
    if resp.status_code != 200:
        return {"available": False, "reason": f"HTTP {resp.status_code}"}
    try:
        body = resp.json()
        used = int(body["character_count"])
        limit = int(body["character_limit"])
    except (ValueError, KeyError, TypeError):
        return {"available": False, "reason": "unexpected response"}
    return {
        "available": True,
        "used": used,
        "limit": limit,
        "remaining": max(0, limit - used),
        "resets_at": body.get("next_character_count_reset_unix"),
        "tier": body.get("tier"),
    }


def elevenlabs_usage() -> Dict[str, Any]:
    global _eleven_cache
    api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not api_key:
        return {"available": False, "reason": "no_key"}
    with _cache_lock:
        if _eleven_cache and time.monotonic() - _eleven_cache[0] < _CACHE_SECONDS:
            return _eleven_cache[1]
    result = _fetch_elevenlabs(api_key)
    with _cache_lock:
        _eleven_cache = (time.monotonic(), result)
    return result


def reset_cache() -> None:
    global _eleven_cache, _google_check
    with _cache_lock:
        _eleven_cache = None
        _google_check = None


_GOOGLE_CHECK_SECONDS = 30 * 60
_WARN_BEFORE_SECONDS = 24 * 3600
_REAUTH_PATH = "/v1/connectors/gcalendar/oauth/start"
_google_check: Optional[tuple[float, Optional[str]]] = None


def _refresh_error() -> Optional[str]:
    """Return None if the stored refresh token works, else a short reason."""
    global _google_check
    with _cache_lock:
        if (
            _google_check
            and time.monotonic() - _google_check[0] < _GOOGLE_CHECK_SECONDS
        ):
            return _google_check[1]
    from openjarvis.connectors.google_auth import GoogleAuthError, refresh_access_token
    from openjarvis.connectors.oauth import _CONNECTORS_DIR

    error: Optional[str]
    try:
        refresh_access_token(str(_CONNECTORS_DIR / "gcalendar.json"))
        error = None
    except GoogleAuthError as exc:
        # Never echo Google's body (it can quote the request); keep the status.
        text = str(exc)
        error = "rejected" if "failed (4" in text else "missing"
    except httpx.HTTPError:
        return "network"  # not cached: retry on the next poll
    with _cache_lock:
        _google_check = (time.monotonic(), error)
    return error


def google_status(now: Optional[float] = None) -> Dict[str, Any]:
    from openjarvis.connectors.consent import TESTING_TOKEN_LIFETIME_S, load_consents
    from openjarvis.connectors.oauth import _CONNECTORS_DIR

    if not (_CONNECTORS_DIR / "gcalendar.json").exists():
        return {
            "connected": False,
            "state": "not_connected",
            "reauth_path": _REAUTH_PATH,
        }
    now = time.time() if now is None else now
    consented = load_consents(_CONNECTORS_DIR).get("gcalendar")
    expires_at = consented + TESTING_TOKEN_LIFETIME_S if consented else None
    error = _refresh_error()
    if error in ("rejected", "missing"):
        state = "expired"
    elif expires_at is not None and expires_at - now <= _WARN_BEFORE_SECONDS:
        state = "expiring"  # only a rejected refresh means it is really gone
    else:
        state = "ok"
    return {
        "connected": True,
        "state": state,
        "consented_at": consented,
        "expires_at": expires_at,
        "check": error or "ok",
        "reauth_path": _REAUTH_PATH,
    }


def create_usage_router() -> APIRouter:
    router = APIRouter()

    @router.get("/v1/usage")
    def usage() -> Dict[str, Any]:
        return {
            "claude": claude_usage(),
            "elevenlabs": elevenlabs_usage(),
            "google": google_status(),
        }

    return router
