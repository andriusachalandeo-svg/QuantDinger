import pytest

from app.services.agent_council import AGENT_BY_ID, AgentCouncilError
from app.services import agent_council_runner


def test_runner_calls_selected_specialist_and_normalizes_output(monkeypatch):
    calls = []
    def fake_call(self, system, prompt, default, **kwargs):
        calls.append((system, prompt, kwargs))
        return {"stance": "bullish", "confidence": 0.75, "finding": "Trend is positive.",
                "evidence": ["higher highs"], "limitations": ["limited sample"]}
    monkeypatch.setattr(agent_council_runner.LLMService, "safe_call_llm", fake_call)
    assignment = {"agent_id": "technical"}
    task = {"objective": "Analyze BTC", "market": "crypto", "symbol": "BTCUSDT"}
    result = agent_council_runner.execute_agent(assignment, task)
    assert result["agent_id"] == "technical"
    assert result["stance"] == "bullish"
    assert result["confidence"] == 0.75
    assert calls[0][2]["timeout_seconds"] == 90
    assert AGENT_BY_ID["technical"].mandate in calls[0][1]


@pytest.mark.parametrize("payload", [
    {"stance": "buy", "confidence": 0.9, "finding": "x", "evidence": [], "limitations": []},
    {"stance": "neutral", "confidence": 1.5, "finding": "x", "evidence": [], "limitations": []},
    {"stance": "neutral", "confidence": 0.5, "finding": "", "evidence": [], "limitations": []},
    {"stance": "neutral", "confidence": 0.5, "finding": "x", "evidence": "not-array", "limitations": []},
])
def test_runner_rejects_invalid_specialist_output(monkeypatch, payload):
    monkeypatch.setattr(agent_council_runner.LLMService, "safe_call_llm",
                        lambda *args, **kwargs: payload)
    with pytest.raises(AgentCouncilError):
        agent_council_runner.execute_agent({"agent_id": "technical"}, {"objective": "test"})


def test_runner_rejects_provider_or_json_failure(monkeypatch):
    monkeypatch.setattr(agent_council_runner.LLMService, "safe_call_llm",
                        lambda *args, **kwargs: {"error": True, "report": "failed"})
    with pytest.raises(AgentCouncilError):
        agent_council_runner.execute_agent({"agent_id": "technical"}, {"objective": "test"})
