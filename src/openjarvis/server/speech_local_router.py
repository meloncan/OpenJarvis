"""[custom] Speak replies on the Mac mini's own speaker.

The iPad is the microphone; with "Mac mini" chosen as voice output the web
app sends the reply text here instead of playing audio itself.

``POST /v1/speech/play-local`` synthesizes with the configured TTS backend
(ElevenLabs), lowers a playing YouTube tab while speaking ("ducking"), plays
the WAV with ``afplay`` and returns when playback has finished, so the iPad
knows when to start listening again. One utterance at a time: a new request
stops the previous one. ``POST /v1/speech/stop-local`` stops it.

No shell: ``afplay`` gets a fixed argv with a temp file path.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import tempfile
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

logger = logging.getLogger(__name__)

AFPLAY = "/usr/bin/afplay"
_MAX_CHARS = 5000
# Lower a playing YouTube video while Jarvis talks; restore afterwards.
_DUCK_JS = (
    "(()=>{const v=document.querySelector('video');if(!v)return 'NO_VIDEO';"
    "if(v.paused)return 'PAUSED';const p=v.volume;v.volume=Math.min(p,0.15);"
    "return String(p)})()"
)
_RESTORE_JS = (
    "(()=>{const v=document.querySelector('video');if(!v)return 'NO_VIDEO';"
    "v.volume=%s;return 'ok'})()"
)


class PlayLocalRequest(BaseModel):
    text: str


_lock = asyncio.Lock()
_current: Optional[asyncio.subprocess.Process] = None


def _duck() -> Optional[float]:
    """Lower YouTube in Chrome; return its previous volume, or None."""
    try:
        from openjarvis.mcp import mac_stdio as mac

        if not mac.chrome_running():
            return None
        out = mac._run_js(_DUCK_JS)
        return float(out)
    except Exception:  # noqa: BLE001 - ducking is best-effort
        return None


def _restore(volume: Optional[float]) -> None:
    if volume is None:
        return
    try:
        from openjarvis.mcp import mac_stdio as mac

        mac._run_js(_RESTORE_JS % max(0.0, min(1.0, float(volume))))
    except Exception:  # noqa: BLE001
        logger.debug("could not restore YouTube volume", exc_info=True)


async def _kill_current() -> None:
    """Stop the utterance in progress (signal by pid: works from any loop)."""
    proc = _current
    if proc is None or proc.returncode is not None:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(proc.pid, sig)
        except ProcessLookupError:
            return
        for _ in range(20):
            if proc.returncode is not None or _current is not proc:
                return
            await asyncio.sleep(0.05)


async def _play(path: str) -> int:
    global _current
    proc = await asyncio.create_subprocess_exec(
        AFPLAY,
        path,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    _current = proc
    try:
        return await proc.wait()
    finally:
        if proc.returncode is None:  # cancelled (client went away)
            proc.terminate()
        if _current is proc:
            _current = None


def create_speech_local_router() -> APIRouter:
    router = APIRouter(prefix="/v1/speech", tags=["speech"])

    @router.post("/play-local")
    async def play_local(request: Request, body: PlayLocalRequest) -> Dict[str, Any]:
        from openjarvis.server.api_routes import (
            _resolve_tts_backend,
            _tts_voice_and_speed,
        )

        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Missing 'text'")
        if len(text) > _MAX_CHARS:
            raise HTTPException(status_code=413, detail="Text too long")
        backend = await _resolve_tts_backend(request)
        if backend is None:
            raise HTTPException(status_code=501, detail="No TTS backend available")
        voice_id, speed = _tts_voice_and_speed(request, backend)
        try:
            result = await asyncio.to_thread(
                backend.synthesize,
                text,
                voice_id=voice_id,
                speed=speed,
                output_format="wav",
            )
        except Exception as exc:
            logger.exception("Speech synthesis failed")
            raise HTTPException(500, detail="Speech synthesis failed") from exc

        await _kill_current()  # newest reply wins
        fd, path = tempfile.mkstemp(prefix="jarvis-say-", suffix=".wav")
        started = time.monotonic()
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(result.audio)
            async with _lock:
                ducked = await asyncio.to_thread(_duck)
                try:
                    code = await _play(path)
                finally:
                    await asyncio.to_thread(_restore, ducked)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        return {
            "played": code == 0,
            "seconds": round(time.monotonic() - started, 2),
            "ducked": ducked is not None,
        }

    @router.post("/stop-local")
    async def stop_local() -> Dict[str, Any]:
        await _kill_current()
        return {"stopped": True}

    return router
