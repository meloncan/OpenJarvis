"""Per-request ``think`` toggle (custom): local Ollama models only.

The web UI can send ``think: true|false`` with a chat request. The server
forwards it to the engine only when the model is served by the local Ollama
engine, and raises the token budget when thinking is on so the reasoning
trace cannot consume the whole budget and leave the visible answer empty.
"""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")

from openjarvis.agents._stubs import AgentResult  # noqa: E402
from openjarvis.server.models import ChatCompletionRequest, ChatMessage  # noqa: E402
from openjarvis.server.routes import (  # noqa: E402
    _THINK_MIN_MAX_TOKENS,
    _handle_agent,
    _handle_direct,
    _resolve_think,
)


def _req(think=None, max_tokens=1024, model="qwen3.5:9b") -> ChatCompletionRequest:
    return ChatCompletionRequest(
        model=model,
        messages=[ChatMessage(role="user", content="hi")],
        max_tokens=max_tokens,
        think=think,
    )


class _Engine:
    def __init__(self, engine_id: str) -> None:
        self.engine_id = engine_id
        self.calls: list[dict] = []

    def generate(self, messages, **kwargs):
        self.calls.append(kwargs)
        return {"content": "ok", "usage": {}}


class _Agent:
    def __init__(self, engine) -> None:
        self._model = "qwen3.5:9b"
        self._engine = engine
        self._engine_options: dict = {"num_ctx": 4096}
        self._max_tokens = 1024
        self.seen: dict = {}

    def run(self, input_text, context=None) -> AgentResult:
        self.seen = {
            "options": dict(self._engine_options),
            "max_tokens": self._max_tokens,
        }
        return AgentResult(content="ok", turns=1)


def test_request_model_defaults_think_to_none():
    assert _req().think is None


@pytest.mark.parametrize("think", [True, False])
def test_resolve_think_forwards_for_ollama(think):
    assert _resolve_think(_Engine("ollama"), "qwen3.5:9b", _req(think)) is think


@pytest.mark.parametrize("engine_id", ["cloud", "vllm", "nim", "litellm"])
def test_resolve_think_ignored_for_non_ollama(engine_id):
    assert _resolve_think(_Engine(engine_id), "m", _req(True)) is None


def test_resolve_think_none_when_not_requested():
    assert _resolve_think(_Engine("ollama"), "qwen3.5:9b", _req(None)) is None


def test_agent_think_on_sets_option_and_budget_then_restores():
    agent = _Agent(_Engine("ollama"))
    _handle_agent(agent, "qwen3.5:9b", _req(True))
    assert agent.seen["options"] == {"num_ctx": 4096, "think": True}
    assert agent.seen["max_tokens"] >= _THINK_MIN_MAX_TOKENS
    # restored for the next request on the shared agent
    assert agent._engine_options == {"num_ctx": 4096}
    assert agent._max_tokens == 1024


def test_agent_think_off_forwards_false_without_budget_bump():
    agent = _Agent(_Engine("ollama"))
    _handle_agent(agent, "qwen3.5:9b", _req(False))
    assert agent.seen["options"]["think"] is False
    assert agent.seen["max_tokens"] == 1024


def test_agent_think_ignored_for_cloud_engine():
    agent = _Agent(_Engine("cloud"))
    _handle_agent(agent, "claude-x", _req(True, model="claude-x"))
    assert "think" not in agent.seen["options"]
    assert agent.seen["max_tokens"] == 1024


def test_agent_without_engine_attrs_still_works():
    class _Bare:
        _model = "m"

        def run(self, input_text, context=None):
            return AgentResult(content="ok", turns=1)

    resp = _handle_agent(_Bare(), "m", _req(True))
    assert resp.choices[0].message.content == "ok"


def test_direct_forwards_think_and_bumps_budget_for_ollama():
    engine = _Engine("ollama")
    _handle_direct(engine, "qwen3.5:9b", _req(True))
    assert engine.calls[0]["think"] is True
    assert engine.calls[0]["max_tokens"] >= _THINK_MIN_MAX_TOKENS


def test_direct_omits_think_for_cloud():
    engine = _Engine("cloud")
    _handle_direct(engine, "claude-x", _req(True, model="claude-x"))
    assert "think" not in engine.calls[0]
    assert engine.calls[0]["max_tokens"] == 1024
