import pytest
from nova_api.agents import runtime

@pytest.mark.asyncio
async def test_pipeline_runs_brain_specialist_and_shadow(monkeypatch):
    calls = []
    async def fake_generate(messages, api_key=None, system_prompt=None):
        calls.append({"messages":messages,"prompt":system_prompt})
        return f"stage-{len(calls)}"
    monkeypatch.setattr(runtime, "generate_reply", fake_generate)
    result = await runtime.run_agent_pipeline("Research renewable energy", api_key="private-key")
    assert len(calls) == 3
    assert [agent["key"] for agent in result["agents"]] == ["brain", "research", "shadow"]
    assert result["external_actions_executed"] is False
    assert all(call["messages"] for call in calls)
    assert "private-key" not in str(result)
