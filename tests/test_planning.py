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


# ---------------------------------------------------------------------------
# Capability policies, ranking and team selection (definitions)
# ---------------------------------------------------------------------------

from nova_api.agents.definitions import (
    agent_match, agent_policy, best_agent, capability_coverage,
    capability_policy, fallback_agents, missing_capabilities,
    normalize_capabilities, parallel_compatibility, rank_agents,
    select_team, team_policy,
)
from nova_api.agents.planner import (
    blocked_step_indices, compare_plans, dependency_layers,
    dependency_report, schedule_estimate, step_dependents,
    transitive_dependents,
)


def test_capability_policy_gates_sensitive_capabilities():
    booking = capability_policy("Booking")
    assert booking["requires_approval"] is True
    assert booking["risk_level"] == "high"
    assert booking["providers"] == ["browser"]
    assert booking["known"] is True
    unknown = capability_policy("teleportation")
    assert unknown["known"] is False and unknown["providers"] == []
    assert unknown["requires_approval"] is False
    # api_calls is approval-gated even though executor is the carrier.
    assert capability_policy("api_calls")["requires_approval"] is True
    assert capability_policy("summarization")["risk_level"] == "low"


def test_agent_policy_raises_risk_from_capabilities():
    from nova_api.agents.definitions import get_agent
    coder = agent_policy(get_agent("coder"))
    assert coder["risk_level"] == "medium"
    assert coder["requires_approval"] is False
    executor = agent_policy(get_agent("executor"))
    assert executor["risk_level"] == "high"
    assert executor["requires_approval"] is True
    assert set(executor["approval_capabilities"]) >= {
        "command_execution", "file_operations", "api_calls"}
    assert executor["worst_case_seconds"] == 1200


def test_rank_agents_prefers_safer_full_coverage():
    ranked = rank_agents(["risk_review"])
    # Shadow (low risk) outscores security (medium) at equal coverage.
    assert [item["agent"] for item in ranked[:2]] == ["shadow", "security"]
    assert ranked[0]["agent"] == "shadow"
    assert ranked[0]["coverage_percent"] == 100
    assert ranked[-1]["coverage_percent"] == 0
    approval_free = rank_agents(["booking"], approval_free=True)
    assert all(not item["requires_approval"] for item in approval_free)
    assert best_agent(["booking"], approval_free=True)["covered"] == []
    parallel = rank_agents(["verification"], parallel_only=True)
    assert parallel[0]["agent"] == "tester"
    assert all(item["parallel_safe"] for item in parallel)
    excluded = rank_agents(["risk_review"], exclude=["shadow"])
    assert excluded[0]["agent"] == "security"
    with pytest.raises(ValueError):
        rank_agents(["risk_review"], max_risk_level="extreme")


def test_agent_match_and_missing_capabilities():
    from nova_api.agents.definitions import get_agent
    match = agent_match(get_agent("tester"),
                        ["test_running", "code_writing"],
                        preferred=["verification"])
    assert match["covered"] == ["test_running"]
    assert match["missing"] == ["code_writing"]
    assert match["coverage_percent"] == 50
    assert match["preferred_covered"] == ["verification"]
    assert missing_capabilities(get_agent("tester"),
                                ["test_running", "booking"]) == ["booking"]
    assert normalize_capabilities([" Code ", "code", "", "API"]) == (
        "code", "api")


def test_capability_coverage_and_team_selection():
    coverage = capability_coverage(
        ["code_writing", "test_running", "teleportation"])
    assert coverage["covered"] == ["code_writing", "test_running"]
    assert coverage["missing"] == ["teleportation"]
    assert coverage["providers"]["code_writing"] == ["coder"]
    assert coverage["coverage_percent"] == 67

    team = select_team(["code_writing", "test_running", "risk_review"])
    assert team["complete"] is True and team["uncovered"] == []
    assert set(team["team"]) == {"coder", "tester", "shadow"}
    assert team["policy"]["requires_approval"] is False

    gated = select_team(["booking"], approval_free=True)
    assert gated["complete"] is False and gated["team"] == []
    assert gated["uncovered"] == ["booking"]
    allowed = select_team(["booking"])
    assert allowed["team"] == ["browser"]
    assert allowed["policy"]["approval_agents"] == ["browser"]
    capped = select_team(["code_writing", "test_running", "booking"],
                         max_agents=1)
    assert len(capped["team"]) == 1 and capped["uncovered"]
    with pytest.raises(ValueError):
        select_team(["code_writing"], max_agents=0)


def test_team_policy_parallel_and_fallbacks():
    policy = team_policy(["coder", "executor", "ghost"])
    assert policy["risk_level"] == "high"
    assert policy["approval_agents"] == ["executor"]
    assert policy["unknown_agents"] == ["ghost"]
    assert policy["all_parallel_safe"] is False
    assert "command_execution" in policy["capabilities"]

    assert parallel_compatibility(["tester", "security"])["compatible"]
    clash = parallel_compatibility(["coder", "tester"])
    assert clash["compatible"] is False and clash["blockers"] == ["coder"]
    assert parallel_compatibility(["ghost"])["compatible"] is False

    fallbacks = fallback_agents("security")
    assert fallbacks[0]["agent"] == "shadow"
    assert fallbacks[0]["shared_capabilities"] == ["risk_review"]
    assert fallback_agents("coder") == []  # unique capabilities, no fallback
    with pytest.raises(ValueError):
        fallback_agents("ghost")


# ---------------------------------------------------------------------------
# Dependency graph analysis (planner)
# ---------------------------------------------------------------------------

def test_dependency_layers_waves_and_dependents():
    result = plan("ابحث عن مكتبة ثم اكتب كود يستخدمها وحلل النتائج")
    layers = dependency_layers(result)
    assert layers[0] == [0]
    assert layers[1] == [1, 2]  # analyst + shadow in parallel
    assert sorted(i for layer in layers for i in layer) == list(
        range(len(result["steps"])))
    dependents = step_dependents(result)
    assert dependents[0] == [1, 2]
    assert transitive_dependents(result, 0) == list(
        range(1, len(result["steps"])))
    assert transitive_dependents(result, len(result["steps"]) - 1) == []


def test_blocked_steps_after_failure():
    result = plan("اكتب كود بايثون")
    assert blocked_step_indices(result, [], [0]) == [1, 2]
    assert blocked_step_indices(result, [0], [1]) == []
    assert blocked_step_indices(result, [], []) == []
    multi = plan("ابحث ثم اكتب كود")
    assert 3 in blocked_step_indices(multi, [], [0])


def test_schedule_estimate_parallel_saving():
    result = plan("اكتب كود بايثون")
    schedule = schedule_estimate(result)
    assert schedule["wave_count"] == 2
    assert schedule["waves"][1]["parallel"] is True
    assert schedule["parallel_timeout_seconds"] < \
        schedule["sequential_timeout_seconds"]
    assert schedule["parallel_saving_seconds"] == (
        schedule["sequential_timeout_seconds"]
        - schedule["parallel_timeout_seconds"])
    assert schedule["worst_case_seconds"] >= \
        schedule["parallel_timeout_seconds"]
    assert schedule["critical_path"][0] == 0
    lines = dependency_report(result)
    assert len(lines) == 3 and "بالتوازي" in lines[1]
    assert "موافقة" in dependency_report(plan("احجز موقع"))[-1]


def test_compare_plans_diff():
    diff = compare_plans(plan("اكتب كود"), plan("احجز موقع على الإنترنت"))
    assert "browser" in diff["agents_added"]
    assert "coder" in diff["agents_removed"]
    assert diff["risk_increased"] is True
    assert diff["approval_newly_required"] is True
    assert diff["same_fingerprint"] is False
    same = compare_plans(plan("اكتب كود"), plan("اكتب كود"))
    assert same["agents_added"] == [] and same["step_delta"] == 0
    assert same["same_fingerprint"] is True



# ---------------------------------------------------------------------------
# Capability groups, handoffs, workload, catalogue health, checklist
# ---------------------------------------------------------------------------

from nova_api.agents.definitions import (
    capability_group, capability_redundancy, catalogue_health,
    grouped_capabilities, handoff_chain, handoff_graph, handoffs_from,
    handoffs_to, workload_estimate,
)
from nova_api.agents.planner import acceptance_checklist


def test_capability_groups_cover_catalogue():
    assert capability_group("code_writing") == "engineering"
    assert capability_group("booking") == "web"
    assert capability_group("command_execution") == "execution"
    assert capability_group("not_a_capability") is None
    grouped = grouped_capabilities()
    assert "other" not in grouped  # every capability is grouped
    total = sum(len(items) for items in grouped.values())
    assert total == len(catalogue_summary()["capabilities"])
    booking = next(item for item in grouped["web"]
                   if item["capability"] == "booking")
    assert booking["providers"] == ["browser"]
    assert booking["requires_approval"] is True


def test_handoff_graph_follows_outputs_to_inputs():
    coder_out = {edge["agent"] for edge in handoffs_from("coder")}
    assert {"tester", "security"} <= coder_out
    via = next(edge["via"] for edge in handoffs_from("coder")
               if edge["agent"] == "tester")
    assert via == ["code_changes"]
    brain_in = {edge["agent"] for edge in handoffs_to("security")}
    assert "brain" in brain_in and "coder" in brain_in
    graph = handoff_graph()
    assert set(graph) == {agent["key"] for agent in catalogue()["agents"]}
    chains = handoff_chain("brain", max_depth=3)
    assert chains and all(chain[0] == "brain" for chain in chains)
    assert all(len(chain) == len(set(chain)) for chain in chains)
    with pytest.raises(ValueError):
        handoffs_from("nope")
    with pytest.raises(ValueError):
        handoff_chain("brain", max_depth=0)


def test_capability_redundancy_and_catalogue_health():
    redundancy = capability_redundancy()
    assert redundancy["single_provider"]["booking"] == "browser"
    assert "risk_review" in redundancy["shared"]
    assert redundancy["shared"]["risk_review"] == ["security", "shadow"]
    assert 0 < redundancy["redundancy_percent"] < 100
    health = catalogue_health()
    assert health["healthy"] is True and health["errors"] == []
    assert health["total_agents"] == 10
    assert health["ungrouped_capabilities"] == []
    assert health["handoff_edges"] > 0
    assert health["approval_required"] == ["executor", "browser"]


def test_workload_estimate_sequential_parallel_and_blockers():
    sequential = workload_estimate(["tester", "security"])
    assert sequential["sequential_seconds"] == 1200
    assert sequential["parallel_seconds"] == 900
    assert sequential["parallel_possible"] is True
    parallel = workload_estimate(["tester", "security"], parallel=True)
    assert parallel["timeout_budget_seconds"] == 900
    blocked = workload_estimate(["coder", "tester"], parallel=True)
    assert blocked["parallel_possible"] is False
    assert blocked["parallel_blockers"] == ["coder"]
    risky = workload_estimate(["executor", "nope"])
    assert risky["unknown_agents"] == ["nope"]
    assert risky["risk_level"] == "high"
    assert risky["requires_approval"] is True
    assert workload_estimate([])["timeout_budget_seconds"] == 0


def test_acceptance_checklist_tracks_completion():
    result = plan("اكتب كود بايثون")
    checklist = acceptance_checklist(result)
    assert len(checklist) == len(result["acceptance_criteria"])
    assert all(not item["satisfied"] for item in checklist)
    assert checklist[0]["step_indices"] == [0, 1, 2]
    assert set(checklist[0]["agents"]) == {"coder", "tester", "security"}
    done = acceptance_checklist(result, completed=[0, 1, 2])
    assert all(item["satisfied"] for item in done)
    partial = acceptance_checklist(result, completed=[0])
    assert not any(item["satisfied"] for item in partial)


# ---------------------------------------------------------------------------
# Planning endpoints (preview only, no persistence)
# ---------------------------------------------------------------------------

from fastapi.testclient import TestClient

from nova_api.main import app as _app

_plan_client = TestClient(_app)


def test_plan_endpoint_keeps_contract_and_adds_views():
    response = _plan_client.post(
        "/v1/plan", json={"instruction": "ابحث ثم اكتب كود وحلل النتائج"})
    assert response.status_code == 200
    body = response.json()
    assert body["execution_enabled"] is False
    assert body["overview"]["intents"] == ["research", "code", "data"]
    assert body["overview"]["phase_count"] == 6
    assert body["acceptance_checklist"]
    assert isinstance(body["risk_register"], list)


def test_plan_preview_schedule_and_intents_endpoints():
    preview = _plan_client.post(
        "/v1/plan/preview", json={"instruction": "احجز موقع وادفع"})
    assert preview.status_code == 200
    body = preview.json()
    assert body["persisted"] is False and body["execution_enabled"] is False
    assert body["validation_errors"] == []
    assert body["would_require_approval"] is True
    assert any(item["agent"] == "browser" for item in body["risk_register"])
    assert body["schedule"]["waves"]
    intents = _plan_client.post(
        "/v1/plan/intents", json={"instruction": "search then write code"})
    assert intents.json()["intent_keys"] == ["research", "code"]
    assert intents.json()["multi_intent"] is True
    schedule = _plan_client.post(
        "/v1/plan/schedule", json={"instruction": "اكتب كود"})
    assert schedule.json()["dependency_layers"] == [[0], [1, 2]]
    blank = _plan_client.post("/v1/plan/preview",
                              json={"instruction": "   "})
    assert blank.status_code in (400, 422)


def test_plan_compare_validate_and_acceptance_endpoints():
    compared = _plan_client.post("/v1/plan/compare", json={
        "before": "hello there", "after": "اكتب كود بايثون"})
    assert compared.status_code == 200
    assert "coder" in compared.json()["diff"]["agents_added"]
    good = _plan_client.post("/v1/plan/validate",
                             json={"plan": plan("اكتب كود")})
    assert good.json()["valid"] is True
    broken_plan = plan("اكتب كود")
    broken_plan["steps"][1]["depends_on"] = [99]
    broken = _plan_client.post("/v1/plan/validate",
                               json={"plan": broken_plan})
    assert broken.json()["valid"] is False and broken.json()["errors"]
    acceptance = _plan_client.post("/v1/plan/acceptance", json={
        "instruction": "اكتب كود", "completed_steps": [0],
        "failed_steps": []})
    body = acceptance.json()
    assert body["ready_steps"] == [1, 2]
    assert body["progress_percent"] == 33
    failed = _plan_client.post("/v1/plan/acceptance", json={
        "instruction": "اكتب كود", "completed_steps": [],
        "failed_steps": [0]})
    assert failed.json()["blocked_steps"] == [1, 2]


def test_plan_what_if_and_batch_endpoints():
    what_if = _plan_client.post("/v1/plan/what-if", json={
        "instruction": "اكتب كود", "exclude_agents": ["coder", "nope"]})
    body = what_if.json()
    assert body["removed_steps"] == [0]
    assert body["orphaned_steps"] == [1, 2]
    assert body["unknown_agents"] == ["nope"]
    assert "code_writing" in body["lost_capabilities"]
    assert body["viable"] is False
    harmless = _plan_client.post("/v1/plan/what-if", json={
        "instruction": "hello there", "exclude_agents": ["executor"]})
    assert harmless.json()["viable"] is True
    batch = _plan_client.post("/v1/plan/batch", json={
        "instructions": ["اكتب كود", "ابحث عن شيء", "احجز موقع", ""]})
    body = batch.json()
    assert body["count"] == 3 and body["invalid"] == [""]
    assert body["approval_required_count"] >= 1
    assert body["agents_used"]["shadow"] == 2
    assert body["total_steps"] == sum(
        item["step_count"] for item in body["plans"])


def test_plan_team_rank_and_pipeline_endpoints():
    team = _plan_client.post("/v1/plan/team", json={
        "capabilities": ["code_writing", "test_running"]})
    body = team.json()
    assert body["complete"] is True
    assert set(body["team"]) == {"coder", "tester"}
    assert body["parallel_compatibility"]["compatible"] is False
    gated = _plan_client.post("/v1/plan/team", json={
        "capabilities": ["booking"], "approval_free": True})
    assert gated.json()["complete"] is False
    assert gated.json()["uncovered"] == ["booking"]
    bad_risk = _plan_client.post("/v1/plan/team", json={
        "capabilities": [], "max_risk_level": "extreme"})
    assert bad_risk.status_code == 400
    ranked = _plan_client.post("/v1/plan/rank-agents", json={
        "required": ["risk_review"], "approval_free": True})
    assert ranked.json()["best"]["agent"] in {"security", "shadow"}
    preview = _plan_client.post(
        "/v1/plan/pipeline-preview?max_specialists=2",
        json={"instruction": "ابحث وحلل البيانات"})
    assert preview.json()["stage_order"] == [
        "brain", "research", "analyst", "shadow"]
    assert preview.json()["external_actions_executed"] is False


def test_plan_agents_capabilities_and_registry_endpoints():
    agents = _plan_client.get("/v1/plan/agents")
    assert agents.json()["count"] == 10
    assert agents.json()["health"]["healthy"] is True
    filtered = _plan_client.get(
        "/v1/plan/agents", params={"capability": "risk_review"})
    assert {a["key"] for a in filtered.json()["agents"]} == {
        "security", "shadow"}
    searched = _plan_client.get("/v1/plan/agents",
                                params={"search": "المبرمج"})
    assert searched.json()["results"][0]["agent"] == "coder"
    detail = _plan_client.get("/v1/plan/agents/coder")
    assert detail.status_code == 200
    assert detail.json()["summary_ar"]
    assert detail.json()["registry"]["key"] == "coder"
    assert _plan_client.get("/v1/plan/agents/nope").status_code == 404
    compared = _plan_client.get("/v1/plan/agents/coder/compare/tester")
    assert compared.json()["safer"] == "tester"
    assert _plan_client.get(
        "/v1/plan/agents/coder/compare/nope").status_code == 404
    capabilities = _plan_client.get("/v1/plan/capabilities")
    assert "engineering" in capabilities.json()["grouped"]
    detail = _plan_client.get("/v1/plan/capabilities/booking")
    assert detail.json()["group"] == "web"
    assert detail.json()["providers_detail"][0]["key"] == "browser"
    assert _plan_client.get(
        "/v1/plan/capabilities/nope").status_code == 404
    registry_view = _plan_client.get("/v1/plan/registry")
    assert registry_view.json()["health"]["healthy"] is True
    assert registry_view.json()["capacity"]["parallel_width"] >= 5


def test_plan_pipeline_digest_endpoint():
    result = {
        "stages": [
            {"key": "brain", "output": "- Plan because evidence matters.",
             "attempts": 1, "duration_ms": 10,
             "evaluation": {"score": 80, "verdict": "pass"}},
            {"key": "analyst", "output": "- Analysis with a stated risk.",
             "attempts": 2, "duration_ms": 20,
             "evaluation": {"score": 75, "verdict": "pass"}},
            {"key": "shadow", "output": "- Review: unknowns labelled.",
             "attempts": 1, "duration_ms": 5,
             "evaluation": {"score": 70, "verdict": "pass"}},
        ],
        "specialists": ["analyst"],
        "plan": {"acceptance_criteria": ["Evidence is stated."]},
        "external_actions_executed": False,
    }
    response = _plan_client.post("/v1/plan/pipeline-digest",
                                 json={"result": result})
    body = response.json()
    assert body["valid"] is True and body["errors"] == []
    assert body["digest"]["specialists"] == ["analyst"]
    assert body["digest"]["retries"] == 1
    assert len(body["digest"]["timeline"]) == 3
    broken = _plan_client.post("/v1/plan/pipeline-digest", json={
        "result": {"stages": [], "external_actions_executed": True}})
    assert broken.json()["valid"] is False
