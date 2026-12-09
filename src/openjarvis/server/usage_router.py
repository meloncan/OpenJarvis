"""[custom] Usage panel: Claude subscription limits and ElevenLabs credits.

``GET /v1/usage`` returns what the chat's right-hand panel shows:

* ``claude``: the last ``rate_limit_event`` the Claude Code CLI printed
  (5-hour and weekly utilization, reset times). It refreshes on every chat
  reply; nothing extra is sent to Anthropic.
* ``elevenlabs``: ``/v1/user/subscription`` (needs the key's "User: Read"
  permission), cached for a minute.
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
    global _eleven_cache
    with _cache_lock:
        _eleven_cache = None


def create_usage_router() -> APIRouter:
    router = APIRouter()

    @router.get("/v1/usage")
    def usage() -> Dict[str, Any]:
        return {"claude": claude_usage(), "elevenlabs": elevenlabs_usage()}

    return router
