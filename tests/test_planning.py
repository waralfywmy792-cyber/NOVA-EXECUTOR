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
