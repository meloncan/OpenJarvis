"""[custom] /v1/speech/play-local: synthesize, duck YouTube, play with afplay."""

from __future__ import annotations

import stat
import sys
import threading
import time

import pytest

from openjarvis.server import speech_local_router as sl


class _Result:
    audio = b"RIFFfake"
    voice_id = "v"
    sample_rate = 24000


class _Backend:
    backend_id = "elevenlabs"

    def __init__(self):
        self.texts = []

    def synthesize(self, text, **kw):
        self.texts.append((text, kw))
        return _Result()


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    player = tmp_path / "afplay"
    log = tmp_path / "played.txt"
    player.write_text(
        f"#!{sys.executable}\n"
        "import sys, time, pathlib\n"
        f"pathlib.Path({str(log)!r}).write_text(sys.argv[1] + ' ' + "
        "str(pathlib.Path(sys.argv[1]).exists()))\n"
        "time.sleep(float(open(sys.argv[1], 'rb').read() == b'LONG' and 30 or 0.2))\n"
    )
    player.chmod(player.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(sl, "AFPLAY", str(player))
    ducks = []
    monkeypatch.setattr(sl, "_duck", lambda: ducks.append("duck") or 0.8)
    monkeypatch.setattr(sl, "_restore", lambda v: ducks.append(("restore", v)))
    backend = _Backend()

    async def resolve(request):
        return backend

    monkeypatch.setattr("openjarvis.server.api_routes._resolve_tts_backend", resolve)
    monkeypatch.setattr(
        "openjarvis.server.api_routes._tts_voice_and_speed", lambda r, b: ("v", 1.0)
    )
    app = FastAPI()
    app.include_router(sl.create_speech_local_router())
    return TestClient(app), backend, log, ducks


def test_play_local_synthesizes_ducks_plays_and_cleans_up(client):
    tc, backend, log, ducks = client
    resp = tc.post("/v1/speech/play-local", json={"text": " 안녕하세요 "})
    assert resp.status_code == 200
    body = resp.json()
    assert body["played"] is True and body["ducked"] is True and body["seconds"] >= 0.2
    assert backend.texts[0][0] == "안녕하세요"
    assert backend.texts[0][1]["output_format"] == "wav"
    path, existed = log.read_text().split()
    assert existed == "True"
    import os

    assert not os.path.exists(path)  # temp file removed
    assert ducks == ["duck", ("restore", 0.8)]


def test_play_local_rejects_empty(client):
    tc, *_ = client
    assert tc.post("/v1/speech/play-local", json={"text": "  "}).status_code == 400


def test_stop_local_interrupts_playback(client, monkeypatch):
    tc, backend, _, _ = client
    _Result.audio = b"LONG"
    try:
        result = {}

        def play():
            result["r"] = tc.post("/v1/speech/play-local", json={"text": "길게"})

        t = threading.Thread(target=play)
        t.start()
        for _ in range(50):
            if sl._current is not None:
                break
            time.sleep(0.1)
        assert tc.post("/v1/speech/stop-local").json() == {"stopped": True}
        t.join(10)
        assert not t.is_alive()
        assert result["r"].json()["played"] is False
    finally:
        _Result.audio = b"RIFFfake"
