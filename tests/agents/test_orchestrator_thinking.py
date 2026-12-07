"""[custom] Orchestrator keeps a tool-call turn's ``thinking`` for the next turn."""

from __future__ import annotations

from openjarvis.agents.orchestrator import OrchestratorAgent
from openjarvis.core.types import Role
from tests.agents.test_orchestrator import (
    _CalculatorStub,
    _make_engine_with_tool_call,
)


def _assistant_msgs_sent_on_second_call(engine):
    second_call_messages = engine.generate.call_args_list[1].args[0]
    return [m for m in second_call_messages if m.role == Role.ASSISTANT]


def test_thinking_is_attached_to_tool_call_turn():
    engine = _make_engine_with_tool_call()
    tool_turn, final_turn = list(engine.generate.side_effect)
    tool_turn["thinking"] = "need the calculator"
    engine.generate.side_effect = [tool_turn, final_turn]
    agent = OrchestratorAgent(engine, "test-model", tools=[_CalculatorStub()])

    result = agent.run("What is 2+2?")

    assert result.content == "The answer is 4."
    (assistant,) = _assistant_msgs_sent_on_second_call(engine)
    assert assistant.metadata == {"thinking": "need the calculator"}


def test_no_thinking_leaves_metadata_empty():
    engine = _make_engine_with_tool_call()
    agent = OrchestratorAgent(engine, "test-model", tools=[_CalculatorStub()])

    agent.run("What is 2+2?")

    (assistant,) = _assistant_msgs_sent_on_second_call(engine)
    assert assistant.metadata == {}
