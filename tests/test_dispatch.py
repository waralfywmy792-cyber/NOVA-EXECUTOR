"""Multi-agent dispatch + planner: multi-intent phases, dependencies,
parallel groups, approvals, advance/complete/fail/retry/cancel/note,
summary/next-ready, graph validation, per-user isolation."""
from uuid import uuid4

from fastapi.testclient import TestClient

from nova_api.agents.planner import detect_intents, plan, validate_plan
from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.main import app
from nova_api.services.dispatch import build_steps, validate_steps

settings.auth_secret = "test-secret-for-dispatch-tests-0123456789"
initialize_database()
client = TestClient(app)


def _headers():
    response = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "NOVA-test-password-2026!",
    })
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def _create(headers, instruction):
    response = client.post("/v1/dispatch", json={"instruction": instruction},
                           headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def _post(headers, path, payload=None):
    return client.post(path, json=payload or {}, headers=headers)


# ---------------------------------------------------------------------------
# Planner: compatibility + multi-intent phases
# ---------------------------------------------------------------------------

def test_plan_code_compatibility():
    result = plan("Fix this Python bug")
    assert [agent["key"] for agent in result["agents"]] == [
        "coder", "tester", "security"]
    assert result["execution_enabled"] is False
    assert result["note"] == (
        "Planning preview only. No external action was executed.")
    assert validate_plan(result) == []


def test_plan_research_and_general_compatibility():
    assert [a["key"] for a in plan("ابحث عن أفضل طريقة")["agents"]] == [
        "research", "analyst", "shadow"]
    assert [a["key"] for a in plan("hello there")["agents"]] == [
        "brain", "analyst", "shadow"]
    # دورة (a course) must not trigger the research intent via دور.
    assert plan("دورة إيطالية جديدة")["intent_keys"] == ["general"]


def test_plan_multi_intent_phases_in_appearance_order():
    result = plan("ابحث عن مكتبة ثم اكتب كود يستخدمها وحلل النتائج")
    assert result["intent_keys"] == ["research", "code", "data"]
    assert [phase["intent"] for phase in result["phases"]] == [
        "research", "research", "code", "code", "data", "data"]
    # Each phase depends on the previous one; ids are sequential.
    for previous, phase in zip(result["phases"], result["phases"][1:]):
        assert phase["depends_on"] == [previous["id"]]
    assert result["acceptance_criteria"]
    assert validate_plan(result) == []


def test_plan_parallel_groups_and_step_dependencies():
    result = plan("اكتب كود بايثون")
    assert len(result["parallel_groups"]) == 1
    group = result["parallel_groups"][0]
    assert group["agents"] == ["tester", "security"]
    steps = {step["agent"]: step for step in result["steps"]}
    assert steps["coder"]["depends_on"] == []
    # Parallel mates both wait for the coder, not for each other.
    assert steps["tester"]["depends_on"] == [steps["coder"]["index"]]
    assert steps["security"]["depends_on"] == [steps["coder"]["index"]]
    assert steps["tester"]["parallel_group"] == group["group"]


def test_plan_risk_and_approvals_from_catalogue_and_instruction():
    web = plan("احجز موقع على الإنترنت")
    assert web["risk_level"] == "high"
    assert web["requires_approval"] is True
    assert [item["agent"] for item in web["approvals"]] == ["browser"]

    payment = plan("Please send payment to the bank")
    assert payment["risk_level"] == "high"
    assert payment["requires_approval"] is True
    assert payment["sensitive_hits"]

    code = plan("اكتب كود")
    assert code["risk_level"] == "medium"
    assert code["requires_approval"] is False


def test_plan_security_intent_covered_by_code():
    result = plan("راجع أمن الكود وابحث عن ثغرات")
    assert "security" in result["intent_keys"]
    # No duplicated standalone audit phase: verification already covers it.
    assert [phase["key"] for phase in result["phases"]] == [
        "implementation", "verification", "collection", "synthesis"]


def test_detect_intents_reports_matched_keywords():
    intents = detect_intents("search the web then write python code")
    assert [item["intent"] for item in intents] == ["research", "code"]
    assert intents[0]["matched_keywords"]
    assert intents[0]["position"] < intents[1]["position"]


def test_validate_plan_catches_broken_graph():
    broken = plan("اكتب كود")
    broken["steps"][1]["depends_on"] = [99]
    broken["steps"][2]["agent"] = "ghost"
    errors = validate_plan(broken)
    assert any("missing step 99" in error for error in errors)
    assert any("unknown agent" in error for error in errors)


# ---------------------------------------------------------------------------
# Step construction / graph validation
# ---------------------------------------------------------------------------

def test_code_instruction_dispatches_coder_tester_security():
    steps = build_steps("اكتب كود بايثون يصلح البق")
    assert [s["agent"] for s in steps] == ["coder", "tester", "security"]
    assert steps[0]["status"] == "running"
    assert steps[1]["depends_on"] == 0
    assert steps[2]["depends_on"] == 0  # parallel with tester
    assert steps[1]["parallel_group"] == steps[2]["parallel_group"]
    assert steps[0]["phase"] == "phase-1"
    assert steps[0]["attempts"] == 1 and steps[1]["attempts"] == 0
    assert steps[0]["max_attempts"] == 3  # coder: 1 + 2 retries
    assert steps[0]["started_at"] and steps[1]["started_at"] is None
    assert validate_steps(steps) == []


def test_build_steps_approval_metadata_for_browser():
    steps = build_steps("احجز موقع على الإنترنت")
    browser = steps[0]
    assert browser["agent"] == "browser"
    assert browser["requires_approval"] is True
    assert browser["approval_status"] == "pending"
    assert browser["risk_level"] == "high"
    assert steps[1]["approval_status"] == "not_required"


def test_validate_steps_catches_cycle_and_parallel_clash():
    steps = build_steps("اكتب كود")
    steps[0]["dependencies"] = [1]
    steps[0]["depends_on"] = 1
    errors = validate_steps(steps)
    assert any("cycle" in error for error in errors)

    steps = build_steps("اكتب كود")
    steps[2]["dependencies"] = [1]  # security depends on parallel mate
    steps[2]["depends_on"] = 1
    errors = validate_steps(steps)
    assert any("parallel group" in error for error in errors)

    steps = build_steps("اكتب كود")
    steps[1]["status"] = "bogus"
    assert any("unknown status" in error
               for error in validate_steps(steps))


# ---------------------------------------------------------------------------
# Lifecycle (original contract)
# ---------------------------------------------------------------------------

def test_dispatch_lifecycle_and_progress():
    headers = _headers()
    created = client.post("/v1/dispatch", json={
        "instruction": "ابحث عن أفضل طريقة لتعلم الإيطالية",
    }, headers=headers)
    assert created.status_code == 201
    assignment = created.json()
    assert assignment["status"] == "running"
    assert assignment["progress_percent"] == 0
    total = len(assignment["steps"])

    for i in range(total):
        advanced = client.post(
            f"/v1/dispatch/{assignment['id']}/advance",
            json={"result": f"step {i} done"}, headers=headers,
        )
        assert advanced.status_code == 200
    final = advanced.json()
    assert final["status"] == "completed"
    assert final["progress_percent"] == 100
    assert all(s["status"] == "done" for s in final["steps"])

    again = client.post(f"/v1/dispatch/{assignment['id']}/advance",
                        json={}, headers=headers)
    assert again.status_code == 409


def test_dispatch_failure_skips_remaining_steps():
    headers = _headers()
    created = client.post("/v1/dispatch", json={
        "instruction": "احجز موقع على الإنترنت",
    }, headers=headers).json()
    failed = client.post(f"/v1/dispatch/{created['id']}/fail",
                         json={"reason": "site unavailable"}, headers=headers)
    assert failed.status_code == 200
    body = failed.json()
    assert body["status"] == "failed"
    assert body["steps"][0]["status"] == "failed"
    assert body["steps"][0]["error"] == "site unavailable"
    assert all(s["status"] == "skipped" for s in body["steps"][1:])


def test_dispatch_is_isolated_per_user():
    owner = _headers()
    created = client.post("/v1/dispatch", json={
        "instruction": "حلل البيانات",
    }, headers=owner).json()
    stranger = _headers()
    assert client.get(f"/v1/dispatch/{created['id']}",
                      headers=stranger).status_code == 404


# ---------------------------------------------------------------------------
# Parallel promotion + completing specific steps
# ---------------------------------------------------------------------------

def test_parallel_steps_run_together_and_complete_by_index():
    headers = _headers()
    created = _create(headers, "اكتب كود بايثون")
    url = f"/v1/dispatch/{created['id']}"

    blocked = _post(headers, f"{url}/steps/1/complete", {"result": "x"})
    assert blocked.status_code == 409
    assert "blocked" in blocked.json()["detail"]

    advanced = _post(headers, f"{url}/advance", {"result": "code written"})
    steps = advanced.json()["steps"]
    assert [s["status"] for s in steps] == ["done", "running", "running"]
    assert advanced.json()["current_steps"] == [1, 2]
    assert steps[0]["completed_at"] and steps[0]["duration_seconds"] is not None
    assert steps[0]["result"] == "code written"

    # Complete security (2) before tester (1): order inside group is free.
    done_security = _post(headers, f"{url}/steps/2/complete",
                          {"result": "no risks"})
    assert done_security.status_code == 200
    assert done_security.json()["status"] == "running"
    again = _post(headers, f"{url}/steps/2/complete", {})
    assert again.status_code == 409

    final = _post(headers, f"{url}/steps/1/complete",
                  {"result": "tests pass", "note": "12 passed"})
    body = final.json()
    assert body["status"] == "completed"
    assert body["progress_percent"] == 100
    assert body["steps"][1]["notes"] == ["12 passed"]
    assert any(event["event"] == "completed"
               for event in body["steps"][1]["history"])


def test_complete_unknown_step_is_404():
    headers = _headers()
    created = _create(headers, "اكتب كود")
    response = _post(headers, f"/v1/dispatch/{created['id']}/steps/99/complete")
    assert response.status_code == 404


def test_fail_one_parallel_branch_keeps_other_running_then_retry():
    headers = _headers()
    created = _create(headers, "اكتب كود بايثون")
    url = f"/v1/dispatch/{created['id']}"
    _post(headers, f"{url}/advance", {"result": "code"})

    failed = _post(headers, f"{url}/steps/1/fail", {"reason": "tests red"})
    body = failed.json()
    assert body["steps"][1]["status"] == "failed"
    assert body["steps"][2]["status"] == "running"  # security unaffected
    assert body["status"] == "running"

    done = _post(headers, f"{url}/steps/2/complete", {"result": "ok"})
    assert done.json()["status"] == "failed"  # nothing left, one failure

    retried = _post(headers, f"{url}/retry", {"index": 1})
    body = retried.json()
    assert body["status"] == "running"
    assert body["steps"][1]["status"] == "running"
    assert body["steps"][1]["attempts"] == 2
    assert body["steps"][1]["error"] is None

    final = _post(headers, f"{url}/steps/1/complete", {"result": "green"})
    assert final.json()["status"] == "completed"


# ---------------------------------------------------------------------------
# Retry / cancel / notes / approval (UI endpoints)
# ---------------------------------------------------------------------------

def test_retry_after_failure_resumes_whole_dispatch():
    headers = _headers()
    created = _create(headers, "احجز موقع على الإنترنت")
    url = f"/v1/dispatch/{created['id']}"
    _post(headers, f"{url}/fail", {"reason": "site down"})

    retried = _post(headers, f"{url}/retry")  # UI sends {}
    assert retried.status_code == 200
    body = retried.json()
    assert body["status"] == "running"
    assert [s["status"] for s in body["steps"]] == [
        "running", "pending", "pending"]
    assert body["steps"][0]["attempts"] == 2
    assert body["steps"][0]["approval_status"] == "pending"

    for _ in range(3):
        advanced = _post(headers, f"{url}/advance", {"result": "done"})
        assert advanced.status_code == 200
    assert advanced.json()["status"] == "completed"
    # Advancing the approval-gated browser step recorded the approval.
    assert advanced.json()["steps"][0]["approval_status"] == "approved"

    assert _post(headers, f"{url}/retry").status_code == 409


def test_retry_attempt_budget_and_force_override():
    headers = _headers()
    created = _create(headers, "احجز موقع")  # browser max_attempts = 3
    url = f"/v1/dispatch/{created['id']}"
    for _ in range(2):
        _post(headers, f"{url}/fail", {"reason": "down"})
        assert _post(headers, f"{url}/retry").status_code == 200
    _post(headers, f"{url}/fail", {"reason": "down again"})
    exhausted = _post(headers, f"{url}/retry")
    assert exhausted.status_code == 409
    assert "attempts" in exhausted.json()["detail"]
    forced = _post(headers, f"{url}/retry", {"force": True})
    assert forced.status_code == 200
    assert forced.json()["steps"][0]["attempts"] == 4


def test_cancel_preserves_done_steps_and_can_retry():
    headers = _headers()
    created = _create(headers, "اكتب كود بايثون")
    url = f"/v1/dispatch/{created['id']}"
    _post(headers, f"{url}/advance", {"result": "code"})

    cancelled = _post(headers, f"{url}/cancel", {"reason": "changed mind"})
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert [s["status"] for s in body["steps"]] == [
        "done", "cancelled", "cancelled"]
    assert body["steps"][0]["result"] == "code"
    assert _post(headers, f"{url}/advance").status_code == 409
    assert _post(headers, f"{url}/cancel").status_code == 409

    retried = _post(headers, f"{url}/retry")
    body = retried.json()
    assert body["status"] == "running"
    assert [s["status"] for s in body["steps"]] == [
        "done", "running", "running"]


def test_step_notes_accept_note_or_text_and_validate():
    headers = _headers()
    created = _create(headers, "ابحث عن مصادر")
    url = f"/v1/dispatch/{created['id']}"
    noted = _post(headers, f"{url}/steps/0/note",
                  {"note": "found 3 sources", "text": "found 3 sources"})
    assert noted.status_code == 200
    step = noted.json()["steps"][0]
    assert step["notes"] == ["found 3 sources"]
    assert step["note"] == "found 3 sources"

    noted = _post(headers, f"{url}/steps/0/note", {"text": "second note"})
    assert noted.json()["steps"][0]["notes"] == [
        "found 3 sources", "second note"]
    assert _post(headers, f"{url}/steps/0/note", {}).status_code == 400
    assert _post(headers, f"{url}/steps/99/note",
                 {"note": "x"}).status_code == 404


def test_approve_step_endpoint():
    headers = _headers()
    created = _create(headers, "احجز موقع على الإنترنت")
    url = f"/v1/dispatch/{created['id']}"
    assert created["requires_approval"] is True
    approved = _post(headers, f"{url}/steps/0/approve")
    assert approved.status_code == 200
    assert approved.json()["steps"][0]["approval_status"] == "approved"
    assert approved.json()["requires_approval"] is False
    assert _post(headers, f"{url}/steps/0/approve").status_code == 409
    assert _post(headers, f"{url}/steps/1/approve").status_code == 409


def test_summary_and_next_ready_endpoints():
    headers = _headers()
    created = _create(headers, "ابحث عن مكتبة ثم اكتب كود يستخدمها")
    url = f"/v1/dispatch/{created['id']}"
    assert [s["agent"] for s in created["steps"]] == [
        "research", "analyst", "shadow", "coder", "tester", "security"]
    assert len(created["phases"]) == 4

    summary = client.get(f"{url}/summary", headers=headers).json()
    assert summary["total_steps"] == 6
    assert summary["counts"]["running"] == 1
    assert summary["counts"]["pending"] == 5
    assert summary["current_steps"] == [0]
    assert summary["next_ready"] == []
    assert summary["graph_errors"] == []
    assert summary["phases"][0]["status"] == "running"
    assert summary["phases"][1]["status"] == "pending"

    _post(headers, f"{url}/advance", {"result": "sources"})
    ready = client.get(f"{url}/next-ready", headers=headers).json()
    assert ready["running"] == [1, 2]  # parallel synthesis phase
    assert ready["next_ready"] == []
    summary = client.get(f"{url}/summary", headers=headers).json()
    assert summary["progress_percent"] == 17
    assert summary["phases"][0]["status"] == "done"


def test_dispatch_actions_isolated_per_user():
    owner = _headers()
    created = _create(owner, "اكتب كود")
    stranger = _headers()
    url = f"/v1/dispatch/{created['id']}"
    assert _post(stranger, f"{url}/retry").status_code == 404
    assert _post(stranger, f"{url}/cancel").status_code == 404
    assert _post(stranger, f"{url}/steps/0/note",
                 {"note": "x"}).status_code == 404
    assert client.get(f"{url}/summary",
                      headers=stranger).status_code == 404
    assert client.get(f"{url}/next-ready",
                      headers=stranger).status_code == 404


def test_dispatch_list_filters_and_stats_isolation():
    owner, stranger = _headers(), _headers()
    code = _create(owner, "اكتب كود بايثون وحلل النتائج")
    web = _create(owner, "احجز موقع على الإنترنت")
    assert code["status"] == "running"

    all_rows = client.get("/v1/dispatch", headers=owner).json()
    assert all_rows["count"] == 2
    by_agent = client.get("/v1/dispatch?agent=browser",
                          headers=owner).json()["assignments"]
    assert [row["id"] for row in by_agent] == [web["id"]]
    gated = client.get("/v1/dispatch?requires_approval=true",
                       headers=owner).json()["assignments"]
    assert [row["id"] for row in gated] == [web["id"]]
    high = client.get("/v1/dispatch?risk_level=high",
                      headers=owner).json()["assignments"]
    assert [row["id"] for row in high] == [web["id"]]
    searched = client.get("/v1/dispatch?search=بايثون",
                          headers=owner).json()["assignments"]
    assert [row["id"] for row in searched] == [code["id"]]
    assert client.get("/v1/dispatch?status=bogus",
                      headers=owner).status_code == 400
    assert client.get("/v1/dispatch?risk_level=extreme",
                      headers=owner).status_code == 400
    limited = client.get("/v1/dispatch?limit=1", headers=owner).json()
    assert limited["count"] == 1

    stats = client.get("/v1/dispatch/stats", headers=owner).json()
    assert stats["total_assignments"] == 2
    assert stats["by_status"]["running"] == 2
    assert stats["total_steps"] == len(code["steps"]) + len(web["steps"])
    assert stats["agents_used"]["browser"] == 1
    assert stats["approval_gated_steps"] >= 1
    assert stats["approval_pending_steps"] >= 1
    assert 0 <= stats["average_progress_percent"] <= 100

    # Isolation: the stranger sees an empty list and zeroed stats.
    assert client.get("/v1/dispatch", headers=stranger).json()["count"] == 0
    stranger_stats = client.get("/v1/dispatch/stats",
                                headers=stranger).json()
    assert stranger_stats["total_assignments"] == 0
    assert stranger_stats["total_steps"] == 0


# ---------------------------------------------------------------------------
# Result evaluation, report, timeline, catalogue, preview, batch complete
# ---------------------------------------------------------------------------

from nova_api.services.dispatch import (
    blocked_map, evaluate_step_result, retry_candidates,
)

_LONG_RESULT = (
    "The requested code change is implemented and explained in detail. "
    "Tests covering the change pass with no regressions, and no secrets "
    "or unsafe patterns were introduced anywhere in the new code path.")


def test_evaluate_step_result_scoring():
    steps = build_steps("اكتب كود بايثون")
    good = evaluate_step_result(steps[0], _LONG_RESULT)
    assert good["verdict"] == "pass" and good["score"] >= 70
    empty = evaluate_step_result(steps[0], "")
    assert empty["score"] is None and empty["verdict"] == "unrecorded"
    bad = evaluate_step_result(steps[0], "error: it failed badly")
    assert bad["score"] < good["score"]
    assert any("error" in issue for issue in bad["issues"])
    assert steps[0]["evaluation"] is None  # slot exists before completion


def test_retry_candidates_and_blocked_map_pure():
    steps = build_steps("اكتب كود بايثون")
    assert blocked_map(steps) == {"1": [0], "2": [0]}
    assert retry_candidates(steps) == []
    steps[0]["status"] = "failed"
    steps[0]["attempts"] = steps[0]["max_attempts"]
    steps[1]["status"] = "skipped"
    candidates = {c["index"]: c for c in retry_candidates(steps)}
    assert candidates[0]["needs_force"] is True
    assert candidates[0]["budget_left"] == 0
    assert candidates[1]["needs_force"] is False


def test_dispatch_report_evaluations_and_next_actions():
    headers = _headers()
    created = _create(headers, "اكتب كود بايثون")
    url = f"/v1/dispatch/{created['id']}"
    report = client.get(f"{url}/report", headers=headers).json()
    assert report["average_evaluation_score"] is None
    assert report["blocked"] == {"1": [0], "2": [0]}
    assert any("الجارية" in action for action in report["next_actions_ar"])

    _post(headers, f"{url}/advance", {"result": _LONG_RESULT})
    report = client.get(f"{url}/report", headers=headers).json()
    assert report["evaluated_steps"] == 1
    assert report["average_evaluation_score"] >= 70
    assert report["weakest_step"]["index"] == 0
    assert report["evaluations"][0]["evaluation"]["verdict"] == "pass"
    assert report["evaluations"][1]["evaluation"] is None
    # Summary carries the same rollups.
    summary = client.get(f"{url}/summary", headers=headers).json()
    assert summary["evaluated_steps"] == 1
    assert summary["retry_candidates"] == []


def test_dispatch_report_after_failure_suggests_retry():
    headers = _headers()
    created = _create(headers, "احجز موقع على الإنترنت")
    url = f"/v1/dispatch/{created['id']}"
    _post(headers, f"{url}/fail", {"reason": "site down"})
    report = client.get(f"{url}/report", headers=headers).json()
    assert report["retry_candidates"][0]["index"] == 0
    assert report["retry_candidates"][0]["budget_left"] == 2
    assert any("أعد محاولة" in action for action in report["next_actions_ar"])


def test_step_detail_and_timeline_endpoints():
    headers = _headers()
    created = _create(headers, "اكتب كود بايثون")
    url = f"/v1/dispatch/{created['id']}"
    detail = client.get(f"{url}/steps/1", headers=headers).json()
    assert detail["step"]["agent"] == "tester"
    assert detail["blocked_by"] == [0]
    assert detail["dependents"] == []
    assert detail["retry_candidate"] is None
    assert client.get(f"{url}/steps/99", headers=headers).status_code == 404

    _post(headers, f"{url}/steps/0/note", {"note": "starting now"})
    _post(headers, f"{url}/advance", {"result": _LONG_RESULT})
    timeline = client.get(f"{url}/timeline", headers=headers).json()
    events = [event["event"] for event in timeline["events"]]
    assert timeline["count"] == len(events)
    assert "completed" in events and "note" in events
    assert timeline["by_event"]["started"] >= 3  # coder + parallel pair
    stamps = [event["at"] for event in timeline["events"]]
    assert stamps == sorted(stamps)
    detail = client.get(f"{url}/steps/0", headers=headers).json()
    assert detail["dependents"] == [1, 2]
    assert detail["evaluation"]["verdict"] == "pass"


def test_retry_specific_step_endpoint():
    headers = _headers()
    created = _create(headers, "اكتب كود بايثون")
    url = f"/v1/dispatch/{created['id']}"
    _post(headers, f"{url}/advance", {"result": _LONG_RESULT})
    _post(headers, f"{url}/steps/1/fail", {"reason": "tests red"})
    retried = _post(headers, f"{url}/steps/1/retry")
    assert retried.status_code == 200
    assert retried.json()["steps"][1]["status"] == "running"
    assert retried.json()["steps"][1]["attempts"] == 2
    # A running step cannot be retried; unknown step is 404.
    assert _post(headers, f"{url}/steps/1/retry").status_code == 409
    assert _post(headers, f"{url}/steps/99/retry").status_code == 404


def test_complete_ready_batch_is_all_or_nothing():
    headers = _headers()
    created = _create(headers, "اكتب كود بايثون")
    url = f"/v1/dispatch/{created['id']}"
    # Step 1 is pending, so the whole batch is refused, step 0 untouched.
    refused = _post(headers, f"{url}/complete-ready",
                    {"results": {"0": _LONG_RESULT, "1": "tests pass"}})
    assert refused.status_code == 409
    after = client.get(url, headers=headers).json()
    assert after["steps"][0]["status"] == "running"
    assert _post(headers, f"{url}/complete-ready",
                 {"results": {}}).status_code == 400
    assert _post(headers, f"{url}/complete-ready",
                 {"results": {"99": "x"}}).status_code == 404
    assert _post(headers, f"{url}/complete-ready",
                 {"results": {"soon": "x"}}).status_code == 400

    _post(headers, f"{url}/advance", {"result": _LONG_RESULT})
    done = _post(headers, f"{url}/complete-ready", {
        "results": {"1": _LONG_RESULT, "2": _LONG_RESULT},
        "note": "batch verified"})
    assert done.status_code == 200
    body = done.json()
    assert body["status"] == "completed" and body["progress_percent"] == 100
    assert body["steps"][1]["notes"] == ["batch verified"]
    assert body["summary"]["evaluated_steps"] == 3


def test_agent_catalogue_endpoint_filters_and_team():
    headers = _headers()
    catalogue = client.get("/v1/dispatch/catalogue", headers=headers).json()
    assert catalogue["count"] == 10
    assert catalogue["summary"]["total_agents"] == 10
    assert catalogue["team"] is None
    reviewers = client.get(
        "/v1/dispatch/catalogue?capability=risk_review",
        headers=headers).json()
    assert [a["key"] for a in reviewers["agents"]] == ["security", "shadow"]
    gated = client.get("/v1/dispatch/catalogue?requires_approval=true",
                       headers=headers).json()
    assert {a["key"] for a in gated["agents"]} == {"executor", "browser"}
    team = client.get(
        "/v1/dispatch/catalogue?capabilities=code_writing,test_running",
        headers=headers).json()["team"]
    assert set(team["team"]) == {"coder", "tester"}
    assert team["complete"] is True
    assert client.get("/v1/dispatch/catalogue?risk_level=extreme",
                      headers=headers).status_code == 400
    # Catalogue route must not be swallowed by /dispatch/{assignment_id}.
    assert client.get("/v1/dispatch/catalogue").status_code in (401, 403)


def test_plan_preview_does_not_persist():
    headers = _headers()
    preview = client.post("/v1/dispatch/plan-preview", json={
        "instruction": "ابحث عن مكتبة ثم اكتب كود يستخدمها"},
        headers=headers)
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["persisted"] is False
    assert body["validation_errors"] == []
    assert body["plan"]["intent_keys"] == ["research", "code"]
    assert [s["agent"] for s in body["steps"]] == [
        "research", "analyst", "shadow", "coder", "tester", "security"]
    assert body["schedule"]["wave_count"] == 4
    assert body["dependency_report_ar"]
    # Nothing was stored for this user.
    assert client.get("/v1/dispatch", headers=headers).json()["count"] == 0
    blank = client.post("/v1/dispatch/plan-preview",
                        json={"instruction": "   "}, headers=headers)
    assert blank.status_code in (400, 422)


def test_new_dispatch_endpoints_isolated_per_user():
    owner, stranger = _headers(), _headers()
    created = _create(owner, "اكتب كود")
    url = f"/v1/dispatch/{created['id']}"
    assert client.get(f"{url}/report", headers=stranger).status_code == 404
    assert client.get(f"{url}/timeline", headers=stranger).status_code == 404
    assert client.get(f"{url}/steps/0", headers=stranger).status_code == 404
    assert _post(stranger, f"{url}/steps/0/retry").status_code == 404
    assert _post(stranger, f"{url}/complete-ready",
                 {"results": {"0": "x"}}).status_code == 404


# ---------------------------------------------------------------------------
# Batch create, approvals/workload/retry-queue, per-assignment views
# ---------------------------------------------------------------------------
def test_batch_create_and_cross_assignment_views():
    headers = _headers()
    response = _post(headers, "/v1/dispatch/batch-create", {
        "instructions": ["اكتب كود بايثون", "احجز موقع على الإنترنت", ""]})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["count"] == 2 and body["invalid"] == [""]
    approvals = client.get("/v1/dispatch/approvals", headers=headers)
    assert approvals.status_code == 200 and approvals.json()["count"] == 1
    pending = approvals.json()["pending"]
    assert pending[0]["agent"] == "browser" and pending[0]["risk_level"] == "high"
    workload = client.get("/v1/dispatch/workload", headers=headers).json()
    agents = {entry["agent"]: entry for entry in workload["agents"]}
    assert agents["coder"]["running"] == agents["browser"]["running"] == 1
    assert agents["security"]["assignment_count"] == 2
    assert workload["busiest"] and "engineering" in workload["capability_groups"]
    queue = client.get("/v1/dispatch/retry-queue", headers=headers).json()
    assert queue == {"queue": [], "count": 0, "needs_force_count": 0}
    empty = _post(headers, "/v1/dispatch/batch-create",
                  {"instructions": ["", "  "]})
    assert empty.status_code == 400
def test_dispatch_agent_detail_endpoint():
    headers = _headers()
    detail = client.get("/v1/dispatch/agents/browser", headers=headers)
    assert detail.status_code == 200
    body = detail.json()
    assert body["requires_approval"] is True and body["workload"]["risk_level"] == "high"
    assert isinstance(body["fallbacks"], list)
    assert client.get("/v1/dispatch/agents/nope",
                      headers=headers).status_code == 404
    assert client.get("/v1/dispatch/agents/browser").status_code == 401
def test_assignment_phase_acceptance_risk_parallel_views():
    headers = _headers()
    created = _create(headers, "احجز موقع على الإنترنت")
    url = f"/v1/dispatch/{created['id']}"
    phases = client.get(f"{url}/phases", headers=headers).json()
    assert phases["phase_count"] == 2 and phases["current_phase"] == "phase-1"
    assert phases["phases"][0]["pending_approvals"] == [0]
    assert phases["phases"][1]["parallel_group"] == "parallel-1"
    acceptance = client.get(f"{url}/acceptance", headers=headers).json()
    assert acceptance["total_criteria"] == 3 and acceptance["satisfied"] == 0
    assert acceptance["all_satisfied"] is False
    risk = client.get(f"{url}/risk", headers=headers).json()
    assert risk["risk_level"] == "high" and risk["pending_approvals"] == [0]
    assert risk["gates"][0]["agent"] == "browser" and risk["gates"][0]["action_ar"]
    parallel = client.get(f"{url}/parallel", headers=headers).json()
    assert len(parallel["groups"]) == 1; group = parallel["groups"][0]
    assert group["agents"] == ["security", "shadow"]
    assert group["workload"]["parallel_possible"] is True and parallel["running_now"] == [0]
def test_assignment_results_retry_plan_and_export_after_failure():
    headers = _headers()
    created = _create(headers, "اكتب كود بايثون")
    url = f"/v1/dispatch/{created['id']}"
    failed = _post(headers, f"{url}/steps/0/fail",
                   {"reason": "syntax error in generated code"})
    assert failed.status_code == 200, failed.text
    results = client.get(f"{url}/results", headers=headers).json()
    assert results["results"][0]["status"] == "failed"
    assert "syntax error" in results["results"][0]["error"]
    assert results["lines_ar"]
    retry_plan = client.get(f"{url}/retry-plan", headers=headers).json()
    assert retry_plan["assignment_status"] == "failed"
    assert 0 in retry_plan["retryable_without_force"] and retry_plan["suggested_order"][0] == 0
    queue = client.get("/v1/dispatch/retry-queue", headers=headers).json()
    assert queue["count"] >= 1
    assert any(item["assignment_id"] == created["id"]
               for item in queue["queue"])
    export = client.get(f"{url}/export", headers=headers).json()
    assert export["assignment"]["id"] == created["id"]
    assert export["phases"] and export["acceptance"]["criteria"]
    assert export["report"]["next_actions_ar"] and export["retry_plan"]["candidates"]
def test_approve_all_and_batch_notes():
    headers = _headers()
    created = _create(headers, "احجز موقع على الإنترنت")
    url = f"/v1/dispatch/{created['id']}"
    approved = _post(headers, f"{url}/approve-all")
    assert approved.status_code == 200, approved.text
    assert approved.json()["approved_steps"] == [0]
    assert approved.json()["requires_approval"] is False
    assert _post(headers, f"{url}/approve-all").status_code == 409
    notes = _post(headers, f"{url}/notes",
                  {"notes": {"0": "تمت الموافقة", "1": "راجع الأمان"}})
    assert notes.status_code == 200, notes.text
    assert notes.json()["noted_steps"] == [0, 1]
    steps = {s["index"]: s for s in notes.json()["steps"]}
    assert "تمت الموافقة" in steps[0]["notes"]
    assert _post(headers, f"{url}/notes", {"notes": {"99": "x"}}).status_code == 404
    assert _post(headers, f"{url}/notes", {"notes": {"0": "  "}}).status_code == 400
    assert _post(headers, f"{url}/notes", {"notes": {}}).status_code == 400
def test_results_digest_after_completion_and_view_isolation():
    owner, stranger = _headers(), _headers()
    created = _create(owner, "اكتب كود بايثون")
    url = f"/v1/dispatch/{created['id']}"
    done = _post(owner, f"{url}/steps/0/complete", {
        "result": "Implemented the code change and explained it; tests "
                  "covering the change pass with no regressions and no "
                  "secrets or unsafe patterns were introduced."})
    assert done.status_code == 200, done.text
    results = client.get(f"{url}/results", headers=owner).json()
    assert results["recorded"] == 1 and results["average_evaluation_score"] is not None
    assert results["weakest_step"]["step_index"] == 0
    acceptance = client.get(f"{url}/acceptance", headers=owner).json()
    assert acceptance["progress_percent"] == 33
    for suffix in ("phases", "acceptance", "risk", "parallel", "results",
                   "retry-plan", "export"):
        assert client.get(f"{url}/{suffix}",
                          headers=stranger).status_code == 404
    assert _post(stranger, f"{url}/approve-all").status_code == 404
    assert _post(stranger, f"{url}/notes",
                 {"notes": {"0": "x"}}).status_code == 404
    approvals = client.get("/v1/dispatch/approvals",
                           headers=stranger).json()
    assert approvals["count"] == 0
