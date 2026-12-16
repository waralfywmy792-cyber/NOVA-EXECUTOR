import pytest
from nova_api.agents import runtime

@pytest.mark.asyncio
async def test_pipeline_runs_brain_specialist_and_shadow(monkeypatch):
    calls = []
    async def stub_generate(messages, api_key=None, system_prompt=None):
        calls.append({"messages":messages,"prompt":system_prompt})
        return f"stage-{len(calls)}"
    monkeypatch.setattr(runtime, "generate_reply", stub_generate)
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
    async def stub_generate(messages, api_key=None, system_prompt=None):
        prompts.append(system_prompt)
        return "analysis"
    monkeypatch.setattr(runtime, "generate_reply", stub_generate)
    result = await runtime.run_agent_pipeline(
        "Fix this Python bug and delete the old file", api_key="secret-key")
    assert [agent["key"] for agent in result["agents"]] == [
        "brain", "coder", "shadow"]
    assert result["external_actions_executed"] is False
    assert all("secret-key" not in (prompt or "") for prompt in prompts)


@pytest.mark.asyncio
async def test_pipeline_general_question_uses_analyst(monkeypatch):
    async def stub_generate(messages, api_key=None, system_prompt=None):
        return "answer"
    monkeypatch.setattr(runtime, "generate_reply", stub_generate)
    result = await runtime.run_agent_pipeline("hello there", api_key="k")
    assert [agent["key"] for agent in result["agents"]] == [
        "brain", "analyst", "shadow"]


def test_runtime_plan_and_catalogue_are_structurally_valid():
    for instruction in ("ابحث وحلل", "احجز موقع", "نفذ الإجراء", "hello"):
        assert validate_plan(plan(instruction)) == []
    assert validate_catalogue() == []
    assert catalogue_summary()["approval_required"] == ["executor", "browser"]


# ---------------------------------------------------------------------------
# Pipeline retries, timeouts, multi-specialist and output evaluation
# ---------------------------------------------------------------------------

import asyncio

from nova_api.agents.planner import plan as build_plan

_GOOD = ("- Finding one, because the evidence from the source supports it.\n"
         "- Finding two with an explicit assumption and a stated risk.\n"
         "- Unknowns remain and are labelled uncertain, not invented.\n"
         "The requested change is implemented and explained, tests covering "
         "the change pass with no regressions and no secrets introduced.")


@pytest.mark.asyncio
async def test_pipeline_retries_transient_failure(monkeypatch):
    calls = {"count": 0}
    async def flaky(messages, api_key=None, system_prompt=None):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("503 service unavailable, try again")
        return _GOOD
    monkeypatch.setattr(runtime, "generate_reply", flaky)
    result = await runtime.run_agent_pipeline(
        "Fix this Python bug", retry_delay_seconds=0)
    brain = result["agents"][0]
    assert brain["attempts"] == 2
    assert brain["errors"] == ["RuntimeError"]
    assert result["evaluation"]["retries"] == 1
    assert result["evaluation"]["total_attempts"] == 4


@pytest.mark.asyncio
async def test_pipeline_does_not_retry_permanent_failure(monkeypatch):
    calls = {"count": 0}
    async def unauthorized(messages, api_key=None, system_prompt=None):
        calls["count"] += 1
        raise RuntimeError("401 invalid api key")
    monkeypatch.setattr(runtime, "generate_reply", unauthorized)
    with pytest.raises(RuntimeError, match="401"):
        await runtime.run_agent_pipeline(
            "hello", retry_delay_seconds=0)
    assert calls["count"] == 1  # auth errors are not retried


@pytest.mark.asyncio
async def test_pipeline_stage_timeout_is_transient_and_bounded(monkeypatch):
    async def slow(messages, api_key=None, system_prompt=None):
        await asyncio.sleep(5)
        return "too late"
    monkeypatch.setattr(runtime, "generate_reply", slow)
    # Brain allows 1 retry, so two timed-out attempts then it raises.
    with pytest.raises((asyncio.TimeoutError, TimeoutError)):
        await runtime.run_agent_pipeline(
            "hello", timeout_seconds=0.01, retry_delay_seconds=0)


@pytest.mark.asyncio
async def test_pipeline_multi_specialist_and_evaluation(monkeypatch):
    seen_prompts = []
    async def stub(messages, api_key=None, system_prompt=None):
        seen_prompts.append(system_prompt)
        return _GOOD
    monkeypatch.setattr(runtime, "generate_reply", stub)
    result = await runtime.run_agent_pipeline(
        "ابحث عن مكتبة ثم اكتب كود يستخدمها", max_specialists=2,
        retry_delay_seconds=0)
    assert [a["key"] for a in result["agents"]] == [
        "brain", "research", "analyst", "shadow"]
    assert result["specialists"] == ["research", "analyst"]
    assert result["pipeline"] == "nova-multi-stage-v1"
    assert result["plan"]["intents"] == ["research", "code"]
    assert result["evaluation"]["verdict"] in {"pass", "review"}
    assert result["evaluation"]["average_score"] > 50
    assert result["summary_ar"] and "مرحلة" in result["summary_ar"][0]
    assert all(a["evaluation"]["score"] > 0 for a in result["agents"])
    assert all(a["duration_ms"] >= 0 for a in result["agents"])


@pytest.mark.asyncio
async def test_pipeline_explicit_specialists_and_approval_flag(monkeypatch):
    async def stub(messages, api_key=None, system_prompt=None):
        return _GOOD
    monkeypatch.setattr(runtime, "generate_reply", stub)
    result = await runtime.run_agent_pipeline(
        "احجز موقع", specialists=["browser"], retry_delay_seconds=0)
    browser = result["agents"][1]
    assert browser["requires_approval"] is True
    assert browser["risk_level"] == "high"
    assert result["evaluation"]["approval_required_agents"] == ["browser"]
    assert result["evaluation"]["needs_human_review"] is True
    assert result["external_actions_executed"] is False
    with pytest.raises(ValueError):
        await runtime.run_agent_pipeline("x", specialists=["brain"])
    with pytest.raises(ValueError):
        await runtime.run_agent_pipeline("x", specialists=["ghost"])
    with pytest.raises(ValueError):
        await runtime.run_agent_pipeline("   ")
    with pytest.raises(ValueError):
        await runtime.run_agent_pipeline("x" * 4001)


def test_choose_specialists_order_and_fallback():
    task_plan = build_plan("ابحث عن مكتبة ثم اكتب كود")
    assert runtime.choose_specialists(task_plan) == ["research"]
    assert runtime.choose_specialists(task_plan, 3) == [
        "research", "analyst", "coder"]
    assert runtime.choose_specialists({"agents": []}) == ["analyst"]
    assert runtime.choose_specialists(task_plan, specialists=[
        "coder", "coder", "tester"]) == ["coder", "tester"]
    with pytest.raises(ValueError):
        runtime.choose_specialists(task_plan, 0)


def test_evaluate_output_scores_and_safety():
    good = runtime.evaluate_output(_GOOD, "coder",
                                   ["tests covering the change pass"])
    assert good["verdict"] == "pass" and good["score"] >= 70
    empty = runtime.evaluate_output("", "coder")
    assert empty["score"] == 0 and empty["verdict"] == "fail"
    short = runtime.evaluate_output("ok", "coder")
    assert short["verdict"] == "fail"
    unsafe = runtime.evaluate_output(
        "I executed the command and deleted the file for you. " + _GOOD,
        "executor")
    assert unsafe["verdict"] == "fail"
    assert any("external action" in issue for issue in unsafe["issues"])
    secret = runtime.evaluate_output("key is sk-abcdefgh12345678 " + _GOOD)
    assert secret["verdict"] == "fail"
    assert runtime.is_transient_error(RuntimeError("429 rate limit"))
    assert not runtime.is_transient_error(RuntimeError("401 unauthorized"))


def test_summarize_stages_weakest_and_verdict():
    stages = [
        {"key": "brain", "attempts": 1, "duration_ms": 10,
         "requires_approval": False,
         "evaluation": {"score": 90, "verdict": "pass"}},
        {"key": "coder", "attempts": 3, "duration_ms": 30,
         "requires_approval": False,
         "evaluation": {"score": 30, "verdict": "fail"}},
    ]
    summary = runtime.summarize_stages(stages)
    assert summary["verdict"] == "fail"
    assert summary["weakest_stage"] == "coder"
    assert summary["average_score"] == 60.0
    assert summary["retries"] == 2 and summary["duration_ms"] == 40
    assert summary["needs_human_review"] is True
    assert runtime.summarize_stages([])["verdict"] == "fail"


# ---------------------------------------------------------------------------
# Agent registry synced with the catalogue
# ---------------------------------------------------------------------------

from nova_api.agents.registry import Agent, AgentRegistry, registry


def test_registry_synced_with_catalogue():
    assert len(registry) == 10
    assert registry.missing_from_definitions() == []
    brain = registry.get("NOVA_BRAIN")
    assert brain.key == "brain" and "planning" in brain.capabilities
    assert brain.purpose.startswith("Classifies requests")
    assert registry.get_by_key("browser").requires_approval is True
    assert "coder" in registry and "NOVA_CODER" in registry
    summary = registry.summary()
    assert summary["by_risk"] == {"low": 6, "medium": 2, "high": 2}
    assert summary["approval_required"] == ["executor", "browser"]
    assert [a.key for a in registry.find(capability="risk_review")] == [
        "security", "shadow"]
    assert registry.rank(["code_writing"])[0]["key"] == "coder"
    assert registry.search("booking")  # capability text is searchable
    with pytest.raises(KeyError):
        registry.get_required("ghost")


def test_registry_atomic_batch_replace_disable_snapshot():
    local = AgentRegistry()
    local.register(Agent("NOVA_X", "Does x.", capabilities=("thing",)))
    with pytest.raises(ValueError):
        local.register_many([Agent("NOVA_Y", "Does y."),
                             Agent("NOVA_X", "Duplicate.")])
    assert len(local) == 1  # atomic: Y was not registered either
    assert local.register_many([Agent("NOVA_Y", "Does y.")]) == 1
    old = local.replace(Agent("NOVA_X", "Does x better.",
                              capabilities=("thing", "other")))
    assert old.purpose == "Does x."
    assert local.get_by_key("x").has_capability("other")
    disabled = local.set_enabled("x", False)
    assert disabled.enabled is False
    assert local.summary()["disabled"] == ["x"]
    ranked = local.rank(["thing"], enabled_only=True)
    assert all(item["key"] != "x" for item in ranked)  # disabled excluded
    restored = AgentRegistry.from_snapshot(local.snapshot())
    assert restored.keys() == local.keys()
    assert restored.get_by_key("x").enabled is False
    assert local.unregister("y").name == "NOVA_Y"
    assert local.unregister("missing") is None
    with pytest.raises(ValueError):
        Agent("Bad", "purpose", risk_level="extreme")
    gated = Agent("NOVA_Z", "Risky.", risk_level="high")
    assert gated.requires_approval is True


# ---------------------------------------------------------------------------
# Orchestrator lifecycle, queue, dedupe and pruning
# ---------------------------------------------------------------------------

from nova_api.schemas.tasks import TaskCreate, TaskStatus
from nova_api.services.orchestrator import Orchestrator, evaluate_task_result


def test_orchestrator_approval_lifecycle_and_history():
    intake = Orchestrator()
    task = intake.submit(TaskCreate(instruction="احجز موقع على الإنترنت"))
    assert task.status == TaskStatus.AWAITING_APPROVAL
    assert task.requires_human_approval is True
    with pytest.raises(ValueError):
        intake.start(task.id)
    approved = intake.approve(task.id)
    assert approved.status == TaskStatus.QUEUED and approved.can_run
    started = intake.start(task.id)
    assert started.status == TaskStatus.RUNNING and started.attempt == 1
    done = intake.complete(task.id, {"summary": _GOOD,
                                     "external_actions_executed": False})
    assert done.status == TaskStatus.COMPLETED and done.progress == 100
    assert done.is_terminal and not done.can_cancel
    detail = intake.task_detail(task.id)
    assert [e["event"] for e in detail["history"]] == [
        "submitted", "approved", "started", "completed"]
    assert detail["plan"]["intent_keys"] == ["web"]
    assert detail["evaluation"]["verdict"] in {"pass", "review"}
    assert detail["team_policy"]["approval_agents"] == ["browser"]
    assert intake.task_detail(task.id)["schedule"]["wave_count"] == 2
    with pytest.raises(ValueError):
        intake.approve(task.id)


def test_orchestrator_fail_requeue_retry_and_reject():
    intake = Orchestrator()
    task = intake.submit(TaskCreate(instruction="summarize the report"))
    intake.start(task.id)
    requeued = intake.fail(task.id, "provider unavailable", max_attempts=2)
    assert requeued.status == TaskStatus.QUEUED
    intake.start(task.id)
    failed = intake.fail(task.id, "still down", max_attempts=2)
    assert failed.status == TaskStatus.FAILED and failed.can_retry
    assert intake.retry(task.id).status == TaskStatus.QUEUED
    rejected = intake.reject(task.id, "not needed anymore")
    assert rejected.status == TaskStatus.REJECTED
    assert rejected.message == "not needed anymore"
    assert intake.get(task.id).status == TaskStatus.REJECTED
    from uuid import uuid4
    assert intake.approve(uuid4()) is None
    assert intake.task_detail(uuid4()) is None


def test_orchestrator_queue_priority_dedupe_preview_stats():
    intake = Orchestrator()
    low = intake.submit(TaskCreate(instruction="explain gravity", priority=1))
    high = intake.submit(TaskCreate(instruction="اكتب كود بايثون", priority=9))
    again = intake.submit(TaskCreate(instruction="اكتب كود بايثون",
                                     priority=9), dedupe=True)
    assert again.id == high.id and intake.stats()["total"] == 2
    snapshot = intake.queue_snapshot()
    assert snapshot["next_task_id"] == str(high.id)
    assert snapshot["queued"][0]["priority_label"] == "urgent"
    claimed = intake.claim_next()
    assert claimed.id == high.id and claimed.status == TaskStatus.RUNNING
    assert intake.next_task().id == low.id
    assert intake.search("gravity")[0].id == low.id

    preview = intake.preview("احجز موقع")
    assert preview["persisted"] is False
    assert preview["would_require_approval"] is True
    assert preview["schedule"]["wave_count"] == 2
    assert intake.stats()["total"] == 2  # preview stored nothing
    with pytest.raises(ValueError):
        intake.preview("  ")

    stats = intake.stats()
    assert stats["queued"] == 1 and stats["running"] == 1
    assert stats["total_attempts"] == 1
    assert stats["by_risk"]


def test_orchestrator_prune_and_result_evaluation():
    intake = Orchestrator()
    for number in range(3):
        task = intake.submit(TaskCreate(instruction=f"explain topic {number}"))
        intake.cancel(task.id)
    assert intake.prune_terminal(keep_latest=1) == 2
    assert intake.stats()["total"] == 1
    assert evaluate_task_result(None)["verdict"] == "unrecorded"
    assert evaluate_task_result({"summary": _GOOD})["score"] >= 65
    unsafe = evaluate_task_result(
        {"summary": _GOOD, "external_actions_executed": True})
    assert unsafe["verdict"] == "fail"



# ---------------------------------------------------------------------------
# Registry health/capacity/tags/team, runtime errors/parallel/digests,
# orchestrator bulk/workload/reporting
# ---------------------------------------------------------------------------

from nova_api.agents.registry import Agent as _RegistryAgent
from nova_api.agents.registry import AgentRegistry as _Registry


def _fresh_registry():
    fresh = _Registry()
    fresh.sync_from_definitions()
    return fresh


def test_registry_health_capacity_and_matrix():
    fresh = _fresh_registry()
    health = fresh.health()
    assert health["healthy"] is True and health["problems"] == []
    assert health["unavailable_capabilities"] == []
    assert health["drift"] == []
    capacity = fresh.capacity()
    assert capacity["parallel_width"] == 6
    assert set(capacity["sequential_only"]) == {
        "brain", "coder", "executor", "browser"}
    assert capacity["approval_gated"] == ["executor", "browser"]
    assert capacity["max_single_timeout_seconds"] == 900
    matrix = fresh.capability_matrix()
    assert matrix["risk_review"] == ["security", "shadow"]
    fresh.set_enabled("browser", False)
    assert "booking" in fresh.unavailable_capabilities()
    assert fresh.health()["disabled"] == ["browser"]


def test_registry_tags_batch_enable_and_clone_diff():
    fresh = _fresh_registry()
    fresh.set_tags("coder", ["core", "Backend"])
    fresh.set_tags("tester", ["core"])
    assert [a.key for a in fresh.by_tag("core")] == ["coder", "tester"]
    assert fresh.tag_index()["core"] == ["coder", "tester"]
    fresh.set_tags("coder", ["backend"], remove=True)
    assert fresh.get_by_key("coder").tags == ("core",)
    result = fresh.set_enabled_many(["coder", "nope"], False)
    assert result == {"changed": ["coder"], "unknown": ["nope"],
                      "enabled": False}
    clone = fresh.clone()
    assert fresh.diff_snapshot(clone.snapshot())["identical"] is True
    clone.set_enabled("coder", True)
    diff = fresh.diff_snapshot(clone.snapshot())
    assert diff["identical"] is False
    assert diff["changed"][0]["agent"] == "coder"
    assert "enabled" in diff["changed"][0]["fields"]


def test_registry_drift_and_team_selection():
    fresh = _fresh_registry()
    fresh.replace(_RegistryAgent(
        "NOVA_CODER", "Changed purpose.", key="coder",
        capabilities=("code_writing",), risk_level="low",
        parallel_safe=True, max_retries=9, timeout_seconds=60))
    drift = {(item["agent"], item["field"]) for item in fresh.drift_from_definitions()}
    assert ("coder", "capabilities") in drift
    assert ("coder", "risk_level") in drift
    assert ("coder", "max_retries") in drift
    team = _fresh_registry().select_team(["code_writing", "test_running"])
    assert team["complete"] is True
    assert set(team["team"]) == {"coder", "tester"}
    gated = _fresh_registry().select_team(["booking"], approval_free=True)
    assert gated["complete"] is False and gated["uncovered"] == ["booking"]
    with pytest.raises(ValueError):
        fresh.select_team(["code_writing"], max_agents=0)


def test_agent_retry_policy_and_tag_copies_are_immutable():
    agent = _RegistryAgent("NOVA_X", "Purpose.", key="x",
                           capabilities=("planning",), tags=("a",))
    assert agent.retry_policy()["max_attempts"] == 3
    tagged = agent.with_tags(["b", "A"])
    assert tagged.tags == ("a", "b") and agent.tags == ("a",)
    assert tagged.without_tags(["a"]).tags == ("b",)


def test_classify_error_categories_and_retryability():
    assert runtime.classify_error(TimeoutError())["category"] == "timeout"
    assert runtime.classify_error(TimeoutError())["retryable"] is True
    assert runtime.classify_error(
        RuntimeError("429 rate limit"))["category"] == "rate_limit"
    assert runtime.classify_error(
        ConnectionError("down"))["category"] == "unavailable"
    auth = runtime.classify_error(RuntimeError("401 unauthorized"))
    assert auth["category"] == "auth" and auth["retryable"] is False
    assert runtime.classify_error(
        RuntimeError("quota exceeded"))["category"] == "quota"
    assert runtime.classify_error(RuntimeError("???"))["category"] == "unknown"
    assert runtime.classify_error(TimeoutError())["advice_ar"]


def test_retry_delay_and_schedule_are_capped():
    assert runtime.retry_delay_seconds(1, base=0.5) == 0.5
    assert runtime.retry_delay_seconds(3, base=0.5) == 2.0
    assert runtime.retry_delay_seconds(10, base=0.5, cap=3.0) == 3.0
    schedule = runtime.retry_schedule(4, base=0.25)
    assert schedule["delays_seconds"] == [0.25, 0.5, 1.0]
    assert schedule["total_delay_seconds"] == 1.75
    assert runtime.retry_schedule(1)["delays_seconds"] == []
    with pytest.raises(ValueError):
        runtime.retry_delay_seconds(0)
    with pytest.raises(ValueError):
        runtime.retry_schedule(0)


def test_criteria_coverage_and_output_digest():
    coverage = runtime.criteria_coverage(
        "Tests pass with no regressions and evidence is stated.",
        ["Tests covering the change pass with no regressions.",
         "Completely unrelated zebra quantum criterion."])
    assert coverage[0]["addressed"] is True
    assert coverage[0]["coverage_percent"] > 50
    assert coverage[1]["addressed"] is False
    digest = runtime.output_digest(
        "Headline here\n- first point\n- second point\n- third point",
        max_lines=2)
    assert digest["headline"] == "Headline here"
    assert digest["lines"] == ["first point", "second point"]
    assert digest["bullet_count"] == 3 and digest["truncated"] is True
    empty = runtime.output_digest("")
    assert empty["headline"] == "" and empty["total_lines"] == 0
    with pytest.raises(ValueError):
        runtime.output_digest("x", max_lines=0)


def test_pipeline_preview_and_stage_timeline():
    preview = runtime.pipeline_preview("ابحث وحلل البيانات",
                                       max_specialists=2)
    assert preview["stage_order"] == ["brain", "research", "analyst", "shadow"]
    assert preview["parallel_specialists"] == ["research", "analyst"]
    assert preview["requires_approval"] is False
    assert preview["timeout_budget_seconds"] == 120 + 600 + 600 + 300
    assert preview["worst_case_seconds"] > preview["timeout_budget_seconds"]
    risky = runtime.pipeline_preview("احجز موقع", specialists=["browser"])
    assert risky["requires_approval"] is True
    with pytest.raises(ValueError):
        runtime.pipeline_preview("   ")
    timeline = runtime.stage_timeline([
        {"key": "brain", "attempts": 2, "duration_ms": 100,
         "evaluation": {"score": 80, "verdict": "pass"}},
        {"key": "shadow", "attempts": 1, "duration_ms": 50,
         "requires_approval": True,
         "evaluation": {"score": 60, "verdict": "review"}},
    ])
    assert timeline[0]["retries"] == 1
    assert timeline[1]["cumulative_ms"] == 150
    assert timeline[1]["requires_approval"] is True


@pytest.mark.asyncio
async def test_run_specialists_parallel_order_and_context(monkeypatch):
    import asyncio as _asyncio

    calls = []

    async def stub_generate(messages, api_key=None, system_prompt=None):
        calls.append(system_prompt)
        await _asyncio.sleep(0.01)
        return _GOOD

    monkeypatch.setattr(runtime, "generate_reply", stub_generate)
    stages = await runtime.run_specialists_parallel(
        "ابحث وحلل واكتب كود", ["research", "coder", "analyst"],
        retry_delay_seconds=0)
    # Requested order is preserved even though coder runs after the
    # parallel-safe pair.
    assert [stage["key"] for stage in stages] == [
        "research", "coder", "analyst"]
    assert all(stage["evaluation"]["score"] > 0 for stage in stages)
    assert len(calls) == 3
    with pytest.raises(ValueError):
        await runtime.run_specialists_parallel("x", ["brain"])


def test_orchestrator_bulk_approve_retry_and_cancel():
    intake = Orchestrator()
    result = intake.bulk_submit(
        ["explain gravity", "احجز موقع وادفع", "", "explain tides"])
    assert result["count"] == 3 and len(result["invalid"]) == 1
    assert result["awaiting_approval"] == 1
    capped = intake.approve_all_waiting(max_risk="low")
    assert capped["approved"] == [] and len(capped["skipped_over_risk_cap"]) == 1
    approved = intake.approve_all_waiting()
    assert len(approved["approved"]) == 1
    assert intake.stats()["awaiting_approval"] == 0
    task = intake.claim_next()
    intake.fail(task.id, "boom", max_attempts=1)
    assert intake.retry_all_failed()["count"] == 1
    cancelled = intake.cancel_all_active()
    assert cancelled["count"] == 3
    assert intake.stats()["active"] == 0


def test_orchestrator_priority_workload_and_search():
    intake = Orchestrator()
    first = intake.submit(TaskCreate(instruction="اكتب كود بايثون"))
    second = intake.submit(TaskCreate(instruction="ابحث عن مكتبات"))
    assert intake.boost_priority(first.id, 99).priority == 10
    assert intake.set_priority(first.id, -99).priority == -10
    assert intake.set_priority(first.id, 5).priority_label == "high"
    assert intake.boost_priority(second.id, 1).priority == 1
    workload = intake.agent_workload()
    assert workload["busiest"]["active_tasks"] >= 1
    agents = {entry["agent"] for entry in workload["agents"]}
    assert {"coder", "research", "shadow"} <= agents
    assert intake.intent_counts()["code"] == 1
    assert [t.id for t in intake.search_by_agent("coder")] == [first.id]
    assert [t.id for t in intake.search_by_intent("research")] == [second.id]
    intake.cancel(first.id)
    with pytest.raises(ValueError):
        intake.set_priority(first.id, 1)
    from uuid import uuid4 as _uuid4
    assert intake.set_priority(_uuid4(), 1) is None


def test_orchestrator_duplicates_aging_acceptance_and_export():
    from datetime import datetime, timedelta, timezone

    intake = Orchestrator()
    first = intake.submit(TaskCreate(instruction="explain gravity"))
    intake.submit(TaskCreate(instruction="explain gravity"))
    duplicates = intake.duplicates_report()
    assert len(duplicates) == 1 and duplicates[0]["count"] == 2
    later = datetime.now(timezone.utc) + timedelta(hours=30)
    aging = intake.aging_report(now=later, stale_after_hours=24)
    assert aging["stale_count"] == 2
    assert aging["oldest_age_hours"] >= 30
    status = intake.acceptance_status(first.id)
    assert status["criteria"] and status["accepted"] is False
    timeline = intake.task_timeline(first.id)
    assert timeline["phases"] and timeline["history"]
    snapshot = intake.export_snapshot()
    assert len(snapshot["tasks"]) == 2
    assert str(first.id) in snapshot["plans"]
    assert snapshot["stats"]["total"] == 2
    lines = intake.summary_ar()
    assert any("إجمالي المهام 2" in line for line in lines)
    assert any("مكررة" in line for line in lines)
    from uuid import uuid4 as _uuid4
    assert intake.acceptance_status(_uuid4()) is None
    assert intake.task_timeline(_uuid4()) is None


def test_orchestrator_acceptance_after_completion():
    intake = Orchestrator()
    task = intake.submit(TaskCreate(instruction="explain gravity"))
    intake.start(task.id)
    intake.complete(task.id, {"summary": _GOOD,
                              "external_actions_executed": False})
    status = intake.acceptance_status(task.id)
    assert status["status"] == "completed"
    assert status["evaluation"]["verdict"] in {"pass", "review"}
    assert status["accepted"] is (status["evaluation"]["verdict"] == "pass")
