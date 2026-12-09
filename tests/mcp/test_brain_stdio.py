"""[custom] Life Brain MCP server: read the wiki, add memos to Raw/inbox only."""

from __future__ import annotations

import json

import pytest

from openjarvis.mcp import brain_stdio as brain


@pytest.fixture
def vault(tmp_path, monkeypatch):
    root = tmp_path / "Life_Brain"
    (root / "Wiki").mkdir(parents=True)
    (root / "Raw" / "inbox").mkdir(parents=True)
    (root / ".obsidian").mkdir()
    (root / ".obsidian" / "secret.md").write_text("hidden 하늘이")
    (root / "Wiki" / "index.md").write_text("# Wiki 목차\n- [[하늘이]] — 딸\n")
    (root / "Wiki" / "하늘이.md").write_text(
        "---\ntype: person\n---\n# 하늘이\n\n## 요약\n"
        "- 2025년생 딸\n- 좋아하는 음식: 딸기\n\n"
        "## 건강\n- 2026-12-12 영유아 검진\n"
    )
    (root / "Wiki" / "me.md").write_text(
        "---\ntype: core\n---\n# me\n\n> 안내문\n\n## 요약\n- 이름: 홍길동\n"
    )
    (root / "Raw" / "note.md").write_text("딸기 케이크 가게 메모")
    monkeypatch.setenv("JARVIS_BRAIN_DIR", str(root))
    return root


def _call(name, arguments=None):
    resp = brain.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
    )["result"]
    text = resp["content"][0]["text"]
    return resp["isError"], (text if resp["isError"] else json.loads(text))


def test_tool_list():
    tools = brain.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = tuple(t["name"] for t in tools["result"]["tools"])
    assert (
        names
        == brain.TOOL_NAMES
        == (
            "brain_search",
            "brain_read",
            "brain_index",
            "brain_remember",
        )
    )


def test_search_returns_short_hits_from_wiki_only(vault):
    err, data = _call("brain_search", {"query": "딸기"})
    assert not err
    assert [r["page"] for r in data["results"]] == ["Wiki/하늘이.md"]
    hit = data["results"][0]
    assert "2025년생 딸" in hit["summary"] and len(hit["lines"]) <= 2
    _, with_raw = _call("brain_search", {"query": "딸기", "include_raw": True})
    assert "Raw/note.md" in [r["page"] for r in with_raw["results"]]
    _, hidden = _call("brain_search", {"query": "hidden"})
    assert hidden["results"] == []  # .obsidian never searched


def test_read_by_name_and_caps(vault):
    err, data = _call("brain_read", {"page": "하늘이"})
    assert not err and data["page"] == "Wiki/하늘이.md" and "검진" in data["text"]
    (vault / "Wiki" / "long.md").write_text("가" * 10000)
    _, long = _call("brain_read", {"page": "long"})
    assert long["truncated"] and len(long["text"]) == brain.MAX_READ_CHARS
    _, index = _call("brain_index")
    assert "[[하늘이]]" in index["text"]


@pytest.mark.parametrize(
    "page", ["../../etc/passwd", "/etc/hosts", ".obsidian/secret", "Wiki/../../x"]
)
def test_read_refuses_outside_or_hidden(vault, page):
    err, text = _call("brain_read", {"page": page})
    assert err


def test_remember_adds_new_inbox_files_never_overwrites(vault):
    err, a = _call(
        "brain_remember",
        {"text": "하늘이는 블루베리도 좋아한다.", "title": "하늘이 간식"},
    )
    err2, b = _call("brain_remember", {"text": "두 번째", "title": "하늘이 간식"})
    assert not err and not err2 and a["saved"] != b["saved"]
    assert a["saved"].startswith("Raw/inbox/") and "하늘이-간식" in a["saved"]
    body = (vault / a["saved"]).read_text()
    assert "source: jarvis-chat" in body and "블루베리" in body
    before = (vault / "Wiki" / "하늘이.md").read_text()
    assert "블루베리" not in before  # the wiki itself is not edited


@pytest.mark.parametrize(
    "text",
    ["주민번호 900101-1234567", "카드 1234 5678 9012 3456", "와이파이 비밀번호: abc"],
)
def test_remember_refuses_secrets(vault, text):
    err, msg = _call("brain_remember", {"text": text})
    assert err and "does not store" in msg
    assert list((vault / "Raw" / "inbox").iterdir()) == []


def test_core_profile(vault):
    assert brain.core_profile(vault) == "# me\n\n\n## 요약\n- 이름: 홍길동"
    (vault / "Wiki" / "me.md").write_text("# me\n## 요약\n- (아직 비어 있음.)\n")
    assert brain.core_profile(vault) == ""


def test_missing_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_BRAIN_DIR", str(tmp_path / "nope"))
    err, text = _call("brain_search", {"query": "x"})
    assert err and "not found" in text
