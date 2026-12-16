from nova_api.agents.planner import plan
from nova_api.services.approval import RiskLevel, assess_instruction

def test_code_request_routes_to_coder_and_tester():
    result = plan("Fix this Python bug")
    assert [agent["key"] for agent in result["agents"]] == ["coder", "tester", "security"]
    assert result["execution_enabled"] is False

def test_research_request_routes_to_research_team():
    result = plan("Research renewable energy")
    assert result["agents"][0]["key"] == "research"

def test_payment_requires_human_approval():
    decision = assess_instruction("Please send payment")
    assert decision.risk == RiskLevel.HIGH
    assert decision.requires_human is True

def test_normal_question_is_low_risk():
    decision = assess_instruction("Explain how solar panels work")
    assert decision.risk == RiskLevel.LOW
    assert decision.requires_human is False

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from nova_api.agents.definitions import (
    AgentDefinition, agent_retry_budget, catalogue, catalogue_summary,
    find_agents, shared_capabilities, validate_catalogue,
)
from nova_api.agents.planner import (
    explain_plan, plan_fingerprint, plan_metrics, ready_step_indices,
    validate_plan,
)
from nova_api.services.approval import (
    approval_seconds_left, assess_instruction_detailed, can_decide,
    can_execute, expiry_state, summarize_approvals,
)
import pytest


def test_assessment_categories_critical_medium_and_negation():
    critical = assess_instruction("wipe database now")
    assert critical.risk == RiskLevel.CRITICAL
    assert critical.requires_human is True
    assert critical.categories == ("destruction",)
    medium = assess_instruction("upload the report file")
    assert medium.risk == RiskLevel.MEDIUM
    assert medium.requires_human is False
    # Negated destructive phrasing alone must not demand approval.
    assert assess_instruction("do not delete anything").risk == RiskLevel.LOW
    assert assess_instruction("لا تحذف الملف").requires_human is False
    detailed = assess_instruction_detailed("send payment and publish it")
    assert detailed["risk"] == "high" and detailed["score"] == 2
    assert set(detailed["categories"]) == {"money", "publishing"}


def _approval(decision="pending", minutes=30, kind="task", executed=None):
    return SimpleNamespace(
        decision=decision, kind=kind, executed_at=executed,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=minutes))


def test_approval_expiry_states_and_summary():
    assert expiry_state(_approval(minutes=90)) == "open"
    assert expiry_state(_approval(minutes=5)) == "expiring_soon"
    assert expiry_state(_approval(minutes=-1)) == "expired"
    assert expiry_state(_approval(decision="approved")) == "decided"
    assert can_decide(_approval(minutes=5)) is True
    assert can_decide(_approval(minutes=-1)) is False
    assert approval_seconds_left(_approval(minutes=30)) > 0
    tool = _approval(decision="approved", kind="tool")
    assert can_execute(tool) is True
    tool.executed_at = datetime.now(timezone.utc)
    assert can_execute(tool) is False
    summary = summarize_approvals([
        _approval(), _approval(decision="approved"),
        _approval(decision="rejected"), _approval(minutes=-5),
        _approval(decision="expired")])
    assert summary["total"] == 5 and summary["pending"] == 2
    assert summary["expired_pending"] == 1
    assert summary["approval_rate"] == 0.5
    assert summary["next_expiry_at"] is not None


def test_agent_catalogue_search_summary_and_validation():
    assert validate_catalogue() == []
    assert [a.key for a in find_agents(capability="risk_review")] == [
        "security", "shadow"]
    assert {a.key for a in find_agents(max_risk_level="low",
                                       parallel_safe=True)} >= {"research"}
    assert all(a.requires_approval
               for a in find_agents(requires_approval=True))
    with pytest.raises(ValueError):
        find_agents(risk_level="extreme")
    summary = catalogue_summary()
    assert summary["total_agents"] == 10 and summary["valid"] is True
    assert summary["by_risk"] == {"low": 6, "medium": 2, "high": 2}
    assert "risk_review" in shared_capabilities()
    assert agent_retry_budget("coder")["max_attempts"] == 3
    assert agent_retry_budget("missing") is None
    assert catalogue()["summary"]["total_agents"] == 10
    # High-risk definitions are forced behind the approval gate.
    gated = AgentDefinition("x_agent", "X", "Does things.",
                            risk_level="high",
                            capabilities=("thing",),
                            inputs=("a",), outputs=("b",))
    assert gated.requires_approval is True
    with pytest.raises(ValueError):
        AgentDefinition("Bad Key", "X", "Does things.")


def test_plan_metrics_explain_fingerprint_and_ready_steps():
    result = plan("اكتب كود بايثون")
    metrics = plan_metrics(result)
    assert metrics == result["metrics"]
    assert metrics["step_count"] == 3 and metrics["phase_count"] == 2
    assert metrics["max_parallel_width"] == 2
    assert metrics["critical_path"][0] == 0
    assert metrics["critical_path_timeout_seconds"] <= \
        metrics["total_timeout_budget_seconds"]
    lines = explain_plan(result)
    assert len(lines) == 3 and "بالتوازي" in lines[1]
    assert plan_fingerprint("Fix Python") == plan_fingerprint("fix  python")
    assert plan_fingerprint("Fix Python") != plan_fingerprint("Fix Java")
    assert ready_step_indices(result, []) == [0]
    assert ready_step_indices(result, [0]) == [1, 2]
    assert ready_step_indices(result, [0, 1, 2]) == []
    step = result["steps"][0]
    assert step["inputs"] and step["outputs"] and step["goal"]
    assert step["retry_policy"]["max_attempts"] == step["max_attempts"]


def test_validate_plan_catches_roster_approval_and_risk_lies():
    broken = plan("احجز موقع على الإنترنت")
    broken["agents"] = broken["agents"][::-1]
    assert any("roster" in error for error in validate_plan(broken))
    broken = plan("اكتب كود")
    broken["approvals"] = [{"step_index": 0, "agent": "coder"}]
    broken["requires_approval"] = True
    assert any("not gated" in error for error in validate_plan(broken))
    broken = plan("احجز موقع على الإنترنت")
    broken["risk_level"] = "low"
    assert any("risk_level" in error for error in validate_plan(broken))
    broken = plan("اكتب كود")
    broken["phases"][0]["steps"] = [0, 0]
    assert validate_plan(broken)
