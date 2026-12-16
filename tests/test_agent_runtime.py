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

from nova_api.agents.definitions import catalogue_summary, validate_catalogue
from nova_api.agents.planner import plan, validate_plan


@pytest.mark.asyncio
async def test_pipeline_picks_code_specialist_and_stays_analysis_only(monkeypatch):
    prompts = []
    async def fake_generate(messages, api_key=None, system_prompt=None):
        prompts.append(system_prompt)
        return "analysis"
    monkeypatch.setattr(runtime, "generate_reply", fake_generate)
    result = await runtime.run_agent_pipeline(
        "Fix this Python bug and delete the old file", api_key="secret-key")
    assert [agent["key"] for agent in result["agents"]] == [
        "brain", "coder", "shadow"]
    assert result["external_actions_executed"] is False
    assert all("secret-key" not in (prompt or "") for prompt in prompts)


@pytest.mark.asyncio
async def test_pipeline_general_question_uses_analyst(monkeypatch):
    async def fake_generate(messages, api_key=None, system_prompt=None):
        return "answer"
    monkeypatch.setattr(runtime, "generate_reply", fake_generate)
    result = await runtime.run_agent_pipeline("hello there", api_key="k")
    assert [agent["key"] for agent in result["agents"]] == [
        "brain", "analyst", "shadow"]


def test_runtime_plan_and_catalogue_are_structurally_valid():
    for instruction in ("ابحث وحلل", "احجز موقع", "نفذ الإجراء", "hello"):
        assert validate_plan(plan(instruction)) == []
    assert validate_catalogue() == []
    assert catalogue_summary()["approval_required"] == ["executor", "browser"]
