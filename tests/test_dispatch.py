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
