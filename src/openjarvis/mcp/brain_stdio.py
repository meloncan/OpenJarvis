"""[custom] Life Brain MCP server: Jarvis's long-term memory in an Obsidian vault.

The vault (``JARVIS_BRAIN_DIR``, default ``~/Life_Brain``) follows its own
``CLAUDE.md``: ``Raw/`` holds untouched sources, ``Wiki/`` the pages Claude
compiled from them (``index.md`` = one line per page), ``Output/`` results.

Jarvis only *reads* the wiki and *adds* new memos to ``Raw/inbox/``; it never
edits or deletes. Compiling inbox memos into wiki pages is done by a Claude
Code session in the vault, under the vault's CLAUDE.md.

Token budget: search returns at most 5 hits with a short summary and two
matching lines each; a page read is capped. Nothing is loaded up front.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

PROTOCOL_VERSION = "2025-06-18"
SERVER_NAME = "jarvis-brain"

MAX_READ_CHARS = 4000
MAX_MEMO_CHARS = 2000
MAX_HITS = 5
_SNIPPET = 160

# Things that must never be stored, even if the user dictates them.
_SECRET_PATTERNS = (
    re.compile(r"\b\d{6}\s?-\s?[1-4]\d{6}\b"),  # 주민등록번호
    re.compile(r"\b(?:\d{4}[ -]?){3}\d{4}\b"),  # card number
    re.compile(r"(?i)\b(password|passwd|비밀번호|비번)\s*[:=]"),
)


class ToolError(Exception):
    """Reported to the model as a tool error."""


def vault() -> Path:
    raw = os.environ.get("JARVIS_BRAIN_DIR") or str(Path.home() / "Life_Brain")
    path = Path(raw).expanduser().resolve()
    if not (path / "Wiki").is_dir():
        raise ToolError(f"Life Brain vault not found at {path} (no Wiki/ folder).")
    return path


def _inside(root: Path, rel: str) -> Path:
    """Resolve a vault-relative .md path; refuse anything outside or hidden."""
    rel = rel.strip().lstrip("/")
    if not rel:
        raise ToolError("page is required")
    if not rel.endswith(".md"):
        rel += ".md"
    target = (root / rel).resolve()
    if root not in target.parents:
        raise ToolError("page must be inside the Life Brain vault")
    if any(part.startswith(".") for part in target.relative_to(root).parts):
        raise ToolError("hidden folders are not readable")
    return target


def _pages(root: Path, include_raw: bool) -> List[Path]:
    folders = ["Wiki"] + (["Raw"] if include_raw else [])
    out: List[Path] = []
    for folder in folders:
        base = root / folder
        if base.is_dir():
            out.extend(
                p
                for p in sorted(base.rglob("*.md"))
                if not any(s.startswith(".") for s in p.relative_to(root).parts)
            )
    return out


def _summary(text: str) -> str:
    """The '## 요약' section (or the first body lines), shortened."""
    body = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
    m = re.search(r"^##\s*요약\s*\n(.*?)(?=^#|\Z)", body, flags=re.M | re.S)
    chunk = m.group(1) if m else body
    lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
    lines = [ln for ln in lines if not ln.startswith(("#", ">"))]
    return " ".join(lines)[:300]


def _clip(line: str) -> str:
    line = line.strip()
    return line if len(line) <= _SNIPPET else line[: _SNIPPET - 1] + "…"


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


def tool_brain_search(args: Dict[str, Any]) -> Dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("query is required")
    terms = [t.lower() for t in re.split(r"\s+", query) if len(t) >= 1][:8]
    include_raw = bool(args.get("include_raw"))
    root = vault()
    hits = []
    for path in _pages(root, include_raw):
        try:
            text = path.read_text("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        lower = text.lower()
        name = path.stem.lower()
        score = sum(lower.count(t) for t in terms) + sum(5 for t in terms if t in name)
        if not score:
            continue
        lines = [
            _clip(ln)
            for ln in text.splitlines()
            if ln.strip() and any(t in ln.lower() for t in terms)
        ][:2]
        hits.append(
            (
                score,
                {
                    "page": str(path.relative_to(root)),
                    "summary": _summary(text),
                    "lines": lines,
                },
            )
        )
    hits.sort(key=lambda h: -h[0])
    return {
        "query": query,
        "results": [h[1] for h in hits[:MAX_HITS]],
        "more": max(0, len(hits) - MAX_HITS),
    }


def tool_brain_read(args: Dict[str, Any]) -> Dict[str, Any]:
    root = vault()
    rel = str(args.get("page") or "")
    if "/" not in rel.strip().lstrip("/"):
        rel = f"Wiki/{rel.strip()}"  # bare page name -> Wiki page
    path = _inside(root, rel)
    if not path.is_file():
        raise ToolError(f"No such page: {path.relative_to(root)}")
    text = path.read_text("utf-8", errors="replace")
    return {
        "page": str(path.relative_to(root)),
        "text": text[:MAX_READ_CHARS],
        "truncated": len(text) > MAX_READ_CHARS,
    }


def tool_brain_index(args: Dict[str, Any]) -> Dict[str, Any]:
    return tool_brain_read({"page": "Wiki/index.md"})


def _slug(title: str) -> str:
    title = re.sub(r"[^\w가-힣 -]", "", title).strip()
    return re.sub(r"[\s_]+", "-", title)[:40] or "memo"


def tool_brain_remember(args: Dict[str, Any]) -> Dict[str, Any]:
    text = str(args.get("text") or "").strip()
    if not text:
        raise ToolError("text is required")
    if len(text) > MAX_MEMO_CHARS:
        raise ToolError(f"text is longer than {MAX_MEMO_CHARS} characters")
    if any(p.search(text) for p in _SECRET_PATTERNS):
        raise ToolError(
            "This looks like a password, ID or card number. Life Brain does not "
            "store those; tell the user to keep it somewhere safer."
        )
    title = str(args.get("title") or "").strip() or text.splitlines()[0][:30]
    root = vault()
    inbox = root / "Raw" / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    now = datetime.now().astimezone()
    stem = f"{now:%Y-%m-%d-%H%M}-{_slug(title)}"
    body = (
        f"---\nsource: jarvis-chat\ncreated: {now.isoformat(timespec='seconds')}\n"
        f"---\n# {title}\n\n{text}\n"
    )
    for n in range(100):
        path = inbox / (f"{stem}.md" if n == 0 else f"{stem}-{n}.md")
        try:
            with open(path, "x", encoding="utf-8") as fh:  # never overwrite
                fh.write(body)
            break
        except FileExistsError:
            continue
    else:
        raise ToolError("could not pick a new file name")
    return {"saved": str(path.relative_to(root))}


TOOLS: List[Dict[str, Any]] = [
    {
        "name": "brain_search",
        "description": (
            "Search the user's long-term memory (Life Brain wiki) by keywords. "
            "Use ONLY for personal questions: the user, family, people, "
            "preferences, health, past decisions, plans. Returns up to 5 pages "
            "with a short summary and matching lines; usually enough to answer."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Korean or English keywords",
                },
                "include_raw": {
                    "type": "boolean",
                    "description": "Also search raw source notes (slower, noisier)",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "brain_read",
        "description": (
            "Read one Life Brain page when its search summary is not enough. "
            "'page' is a wiki page name (e.g. '건강') or a vault path."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"page": {"type": "string"}},
            "required": ["page"],
        },
    },
    {
        "name": "brain_index",
        "description": "The wiki's table of contents (one line per page).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "brain_remember",
        "description": (
            "Save a new memo to the user's long-term memory inbox when the user "
            'asks you to remember something ("기억해줘", "메모해둬"). Write '
            "the fact as a clear standalone sentence with absolute dates. Never "
            "store passwords, ID or card numbers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "title": {"type": "string", "description": "Short title"},
            },
            "required": ["text"],
        },
    },
]

HANDLERS: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
    "brain_search": tool_brain_search,
    "brain_read": tool_brain_read,
    "brain_index": tool_brain_index,
    "brain_remember": tool_brain_remember,
}
TOOL_NAMES = tuple(HANDLERS)


def core_profile(root: Optional[Path] = None, limit: int = 1500) -> str:
    """``Wiki/me.md`` body for the system prompt (empty if missing/blank)."""
    try:
        root = root or vault()
        text = (root / "Wiki" / "me.md").read_text("utf-8")
    except (ToolError, OSError, UnicodeDecodeError):
        return ""
    body = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S).strip()
    body = "\n".join(ln for ln in body.splitlines() if not ln.startswith(">"))
    if "아직 비어 있음" in body:
        return ""
    return body[:limit]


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
            continue
        response = handle(message)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
