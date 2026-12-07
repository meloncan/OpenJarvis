"""[custom] Preserve Qwen-style ``thinking`` across agent tool turns.

With ``think=True``, dropping the previous assistant turn's ``thinking`` from
the follow-up request makes qwen3.5 intermittently return an empty answer
after a tool result. The Ollama adapter must surface ``thinking`` from the
response and send it back on assistant messages that carry it in metadata.
"""

from __future__ import annotations

import json

import httpx
import pytest

from openjarvis.core.registry import EngineRegistry
from openjarvis.core.types import Message, Role, ToolCall
from openjarvis.engine.ollama import OllamaEngine

respx = pytest.importorskip("respx")

URL = "http://testhost:11434/api/chat"


@pytest.fixture()
def engine() -> OllamaEngine:
    EngineRegistry.register_value("ollama", OllamaEngine)
    return OllamaEngine(host="http://testhost:11434")


def _ok(message: dict) -> httpx.Response:
    return httpx.Response(
        200, json={"message": message, "model": "qwen3.5:9b", "eval_count": 3}
    )


def test_generate_surfaces_thinking(engine):
    with respx.mock:
        respx.post(URL).mock(
            return_value=_ok(
                {"role": "assistant", "content": "391", "thinking": "17*23..."}
            )
        )
        result = engine.generate(
            [Message(role=Role.USER, content="17*23?")], model="qwen3.5:9b", think=True
        )
    assert result["thinking"] == "17*23..."


def test_generate_omits_thinking_key_when_absent(engine):
    with respx.mock:
        respx.post(URL).mock(return_value=_ok({"role": "assistant", "content": "hi"}))
        result = engine.generate(
            [Message(role=Role.USER, content="hi")], model="qwen3.5:9b"
        )
    assert "thinking" not in result


def test_assistant_thinking_metadata_is_sent_back(engine):
    msgs = [
        Message(role=Role.USER, content="17*23?"),
        Message(
            role=Role.ASSISTANT,
            content="",
            tool_calls=[ToolCall(id="c1", name="calculator", arguments="{}")],
            metadata={"thinking": "use the calculator"},
        ),
        Message(role=Role.TOOL, content="391", tool_call_id="c1", name="calculator"),
    ]
    with respx.mock:
        route = respx.post(URL).mock(
            return_value=_ok({"role": "assistant", "content": "391"})
        )
        engine.generate(msgs, model="qwen3.5:9b", think=True)
    sent = json.loads(route.calls.last.request.content)["messages"]
    assert sent[1]["thinking"] == "use the calculator"
    assert "thinking" not in sent[0]
    assert "thinking" not in sent[2]
