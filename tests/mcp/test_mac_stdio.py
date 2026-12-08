"""[custom] Mac control MCP server: fixed actions, validated args, no shell.

osascript and the YouTube API are faked, so nothing on the Mac is touched.
"""

from __future__ import annotations

import json

import httpx
import pytest

from openjarvis.mcp import mac_stdio as mac


class FakeMac:
    """Records osascript calls and simulates volume + a YouTube tab."""

    def __init__(self):
        self.volume, self.muted = 33, False
        self.calls = []
        self.tab = None  # None | {"url":..., "playing": bool}
        self.js_allowed = True

    def __call__(self, script, *args, timeout=15.0):
        self.calls.append((script, args))
        if script is mac._GET_VOLUME:
            return f"{self.volume},{str(self.muted).lower()}"
        if script is mac._SET_VOLUME:
            self.volume = int(args[0])
            return ""
        if script is mac._SET_MUTED:
            self.muted = args[0] == "true"
            return ""
        if script is mac._OPEN_IN_CHROME:
            self.tab = {"url": args[0], "playing": False}
            return "new"
        if script is mac._CLOSE_YOUTUBE_TABS:
            n, self.tab = (1 if self.tab else 0), None
            return str(n)
        if script is mac._YOUTUBE_TAB_TITLE:
            if self.tab is None:
                return "NO_TAB"
            return "Song - YouTube Music\n" + self.tab["url"]
        if script is mac._RUN_IN_YOUTUBE_TAB:
            if not self.js_allowed:
                raise mac.ToolError("Chrome blocks scripted playback control.")
            if self.tab is None:
                return "NO_TAB"
            js = args[0]
            if js == mac._STATUS_JS:
                return json.dumps(
                    {"title": "Song", "playing": self.tab["playing"], "duration": 200}
                )
            if js == mac._PLAYBACK_JS["pause"]:
                self.tab["playing"] = False
            elif js == mac._PLAYBACK_JS["play"]:
                self.tab["playing"] = True
            return "ok"
        raise AssertionError("unexpected script")


@pytest.fixture
def fake(monkeypatch, tmp_path):
    fm = FakeMac()
    monkeypatch.setattr(mac, "osascript", fm)
    monkeypatch.setattr(mac, "chrome_running", lambda: True)
    monkeypatch.setattr(mac.time, "sleep", lambda s: None)
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    return fm


def _call(name, arguments=None):
    resp = mac.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
    )["result"]
    text = resp["content"][0]["text"]
    return resp["isError"], (text if resp["isError"] else json.loads(text))


def test_tool_list_is_fixed():
    tools = mac.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = [t["name"] for t in tools["result"]["tools"]]
    assert tuple(names) == mac.TOOL_NAMES


def test_volume_set_change_mute(fake):
    assert _call("get_volume") == (False, {"volume": 33, "muted": False})
    assert _call("set_volume", {"level": 60})[1]["volume"] == 60
    err, data = _call("change_volume", {"delta": -15})
    assert not err and data == {"previous": 60, "volume": 45, "muted": False}
    assert _call("change_volume")[1]["volume"] == 55  # default +10
    assert _call("change_volume", {"delta": 90})[1]["volume"] == 100  # clamped
    assert _call("set_mute", {"muted": True})[1]["muted"] is True
    assert _call("change_volume", {"delta": 5})[1]["muted"] is False  # louder unmutes


@pytest.mark.parametrize(
    "args", [{"level": 101}, {"level": -1}, {"level": "loud"}, {"level": True}, {}]
)
def test_volume_rejects_bad_levels(fake, args):
    err, text = _call("set_volume", args)
    assert err and "level" in text
    assert all(call[0] is not mac._SET_VOLUME for call in fake.calls)


def test_volume_value_reaches_applescript_only_as_argv(fake):
    _call("set_volume", {"level": 42})
    script, args = next(c for c in fake.calls if c[0] is mac._SET_VOLUME)
    assert args == ("42",) and "42" not in script


def test_play_youtube_music(fake, respx_mock, tmp_path):
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "youtube_api_key").write_text("KEY\n")
    route = respx_mock.get(mac._YT_SEARCH).mock(
        return_value=httpx.Response(
            200,
            json={
                "items": [
                    {
                        "id": {"videoId": "abcDEF12345"},
                        "snippet": {"title": "좋은 날", "channelTitle": "IU"},
                    }
                ]
            },
        )
    )
    err, data = _call("play_youtube", {"query": "아이유 좋은 날"})
    assert not err
    assert data["opened"] == "https://music.youtube.com/watch?v=abcDEF12345"
    assert data["status"]["playing"] is True  # autoplay nudged
    params = route.calls[0].request.url.params
    assert params["q"] == "아이유 좋은 날" and params["videoCategoryId"] == "10"
    assert params["key"] == "KEY"
    _, video = _call("play_youtube", {"query": "강아지 영상", "kind": "video"})
    assert video["opened"].startswith("https://www.youtube.com/watch?v=")
    assert "videoCategoryId" not in route.calls[1].request.url.params


def test_play_youtube_rejects_odd_video_ids(fake, respx_mock, tmp_path):
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "youtube_api_key").write_text("KEY")
    respx_mock.get(mac._YT_SEARCH).mock(
        return_value=httpx.Response(
            200, json={"items": [{"id": {"videoId": 'x"; do shell script "rm'}}]}
        )
    )
    err, text = _call("play_youtube", {"query": "x"})
    assert err and "unexpected video id" in text
    assert all(c[0] is not mac._OPEN_IN_CHROME for c in fake.calls)


def test_play_youtube_without_key(fake):
    err, text = _call("play_youtube", {"query": "x"})
    assert err and "not set up" in text


def test_playback_pause_play_close(fake):
    fake.tab = {"url": "https://music.youtube.com/watch?v=abcDEF12345", "playing": True}
    err, data = _call("playback", {"action": "pause"})
    assert not err and data["status"]["playing"] is False
    assert _call("playback", {"action": "play"})[1]["status"]["playing"] is True
    assert _call("playback", {"action": "close"})[1] == {
        "action": "close",
        "closed_tabs": 1,
    }
    assert (
        _call("playback", {"action": "pause"})[1]["result"] == "no YouTube tab is open"
    )
    err, text = _call("playback", {"action": "rm -rf"})
    assert err and "action must be" in text


def test_playback_when_chrome_closed(fake, monkeypatch):
    monkeypatch.setattr(mac, "chrome_running", lambda: False)
    err, data = _call("playback", {"action": "pause"})
    assert not err and "nothing is playing" in data["result"]
    assert fake.calls == []  # does not launch Chrome


def test_without_chrome_js_setting_pause_closes_and_play_reopens(
    fake, respx_mock, tmp_path
):
    """Chrome's 'Allow JavaScript from Apple Events' could not be enabled
    remotely (VNC clicks are ignored), so these fallbacks are what runs."""
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "youtube_api_key").write_text("KEY")
    respx_mock.get(mac._YT_SEARCH).mock(
        return_value=httpx.Response(
            200,
            json={
                "items": [
                    {"id": {"videoId": "abcDEF12345"}, "snippet": {"title": "좋은 날"}}
                ]
            },
        )
    )
    fake.js_allowed = False
    err, played = _call("play_youtube", {"query": "아이유"})
    assert not err and "Allow JavaScript" in played["note"]
    err, status = _call("playback", {"action": "status"})
    assert not err and status["status"]["title"] == "Song"  # from the tab title
    err, paused = _call("playback", {"action": "pause"})
    assert not err and "closing the YouTube tab" in paused["result"]
    assert fake.tab is None
    err, resumed = _call("playback", {"action": "play"})
    assert not err and resumed["title"] == "좋은 날"
    assert fake.tab["url"] == "https://music.youtube.com/watch?v=abcDEF12345"
    err, text = _call("playback", {"action": "next"})
    assert err and "Allow JavaScript from Apple Events" in text


def test_osascript_error_mapping(monkeypatch):
    class P:
        returncode = 1
        stdout = ""
        stderr = (
            "execution error: Not authorized to send Apple events to Google "
            "Chrome. (-1743)"
        )

    monkeypatch.setattr(mac.subprocess, "run", lambda *a, **k: P())
    with pytest.raises(mac.ToolError, match="Automation"):
        mac.osascript("x")
    P.stderr = "Executing JavaScript through AppleScript is turned off."
    with pytest.raises(mac.ToolError, match="Allow JavaScript from Apple Events"):
        mac.osascript("x")
    # Korean macOS/Chrome (seen live on this Mac mini)
    P.stderr = (
        "execution error: Google Chrome에 오류 발생: AppleScript를 통한 자바스크립트 "
        "실행 기능이 꺼져 있습니다. (12)"
    )
    with pytest.raises(mac.ToolError, match="Allow JavaScript from Apple Events"):
        mac.osascript("x")
