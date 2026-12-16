"""Multi-agent dispatch endpoints with per-step status tracking.

Besides the original create/list/get/advance/fail, the UI drives
``POST /dispatch/{id}/retry``, ``POST /dispatch/{id}/cancel`` and
``POST /dispatch/{id}/steps/{index}/note``; completing/failing/approving a
specific step and the summary/next-ready views are exposed too.  State
conflicts are 409, unknown steps 404, bad input 400.  All endpoints are
scoped to the authenticated user.
"""
from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.agents.definitions import (
    capability_redundancy,
    catalogue_summary,
    fallback_agents,
    find_agents,
    get_agent,
    grouped_capabilities,
    handoffs_from,
    handoffs_to,
    select_team,
    workload_estimate,
)
from nova_api.agents.planner import dependency_report, plan, schedule_estimate, validate_plan
from nova_api.db import get_db
from nova_api.models import AuditEvent, User
from nova_api.services import dispatch as dispatch_service
from nova_api.services.dependencies import current_user
from nova_api.services.dispatch import (
    DispatchError,
    DispatchNotFound,
    DispatchValidationError,
)

router = APIRouter()


class DispatchCreate(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)


class DispatchAdvance(BaseModel):
    result: str = Field(default="", max_length=2000)
    note: str = Field(default="", max_length=500)


class DispatchFail(BaseModel):
    reason: str = Field(default="", max_length=2000)
    index: int | None = None


class DispatchRetry(BaseModel):
    index: int | None = None
    force: bool = False


class DispatchCancel(BaseModel):
    reason: str = Field(default="", max_length=2000)


class StepNote(BaseModel):
    # The web UI sends both fields; accept either.
    note: str = Field(default="", max_length=500)
    text: str = Field(default="", max_length=500)


class StepComplete(BaseModel):
    result: str = Field(default="", max_length=2000)
    note: str = Field(default="", max_length=500)


class PlanPreview(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)


class BatchComplete(BaseModel):
    # Step index (as string, JSON object keys) -> recorded result.
    results: dict[str, str] = Field(default_factory=dict)
    note: str = Field(default="", max_length=500)


class BatchCreate(BaseModel):
    instructions: list[str] = Field(min_length=1, max_length=20)


class BatchNotes(BaseModel):
    # Step index (as string) -> note text.
    notes: dict[str, str] = Field(default_factory=dict)


def _own(db: Session, user: User, assignment_id: str):
    assignment = dispatch_service.get_dispatch(db, user.id, assignment_id)
    if assignment is None:
        raise HTTPException(status_code=404, detail="Assignment not found.")
    return assignment


def _audit(db: Session, user: User, event: str, assignment,
           **extra) -> None:
    db.add(AuditEvent(
        user_id=user.id, event_type=event,
        details={"assignment_id": assignment.id,
                 "status": assignment.status, **extra},
    ))
    db.commit()


def _run(db: Session, user: User, event: str, assignment, action,
         **extra):
    """Run a lifecycle action, mapping service errors to HTTP codes."""
    try:
        assignment = action()
    except DispatchNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DispatchValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except DispatchError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _audit(db, user, event, assignment, **extra)
    return dispatch_service.public(assignment)


@router.post("/dispatch", status_code=201)
def create(payload: DispatchCreate, user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    try:
        assignment = dispatch_service.create_dispatch(
            db, user.id, payload.instruction)
    except DispatchError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(db, user, "dispatch.created", assignment,
           agents=[step["agent"] for step in assignment.steps])
    return dispatch_service.public(assignment)


_DISPATCH_STATUSES = ("running", "completed", "failed", "cancelled")


def _filtered_public(db: Session, user: User, *, status_filter=None,
                     agent=None, search=None, risk_level=None,
                     requires_approval=None, limit=20):
    """Public assignments for the user after route-level filtering."""
    rows = dispatch_service.list_dispatches(db, user.id, limit=100)
    public_rows = [dispatch_service.public(row) for row in rows]
    if status_filter is not None:
        public_rows = [row for row in public_rows
                       if row["status"] == status_filter]
    if agent:
        public_rows = [row for row in public_rows if any(
            step["agent"] == agent for step in row["steps"])]
    if search:
        needle = search.strip().lower()
        public_rows = [row for row in public_rows
                       if needle in row["instruction"].lower()]
    if risk_level is not None:
        public_rows = [row for row in public_rows
                       if row["risk_level"] == risk_level]
    if requires_approval is not None:
        public_rows = [row for row in public_rows
                       if bool(row["requires_approval"]) is requires_approval]
    return public_rows[:limit]


@router.get("/dispatch")
def list_all(status_filter: str | None = Query(default=None, alias="status"),
             agent: str | None = Query(default=None, max_length=40),
             search: str | None = Query(default=None, max_length=200),
             risk_level: str | None = Query(default=None),
             requires_approval: bool | None = Query(default=None),
             limit: int = Query(default=20, ge=1, le=100),
             user: User = Depends(current_user),
             db: Session = Depends(get_db)):
    """Own assignments, optionally filtered (defaults unchanged)."""
    if status_filter is not None and status_filter not in _DISPATCH_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"status must be one of {', '.join(_DISPATCH_STATUSES)}")
    if risk_level is not None and risk_level not in {"low", "medium", "high"}:
        raise HTTPException(status_code=400,
                            detail="risk_level must be low, medium or high")
    assignments = _filtered_public(
        db, user, status_filter=status_filter, agent=agent, search=search,
        risk_level=risk_level, requires_approval=requires_approval,
        limit=limit)
    return {"assignments": assignments, "count": len(assignments)}


@router.get("/dispatch/stats")
def dispatch_stats(user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    """Aggregate view over the user's recent assignments and their steps."""
    rows = _filtered_public(db, user, limit=100)
    by_status = Counter(row["status"] for row in rows)
    by_risk = Counter(row["risk_level"] for row in rows)
    step_statuses: Counter = Counter()
    agents_used: Counter = Counter()
    approval_pending = approval_gated = total_steps = 0
    for row in rows:
        for step in row["steps"]:
            total_steps += 1
            step_statuses[step["status"]] += 1
            agents_used[step["agent"]] += 1
            if step.get("requires_approval"):
                approval_gated += 1
                if step.get("approval_status") == "pending":
                    approval_pending += 1
    progress = [row["progress_percent"] for row in rows]
    return {
        "total_assignments": len(rows),
        "based_on_recent": len(rows),
        "by_status": {status: by_status.get(status, 0)
                      for status in _DISPATCH_STATUSES},
        "by_risk_level": dict(by_risk),
        "total_steps": total_steps,
        "steps_by_status": dict(step_statuses),
        "agents_used": dict(agents_used.most_common()),
        "approval_gated_steps": approval_gated,
        "approval_pending_steps": approval_pending,
        "average_progress_percent": (
            round(sum(progress) / len(progress), 2) if progress else 0.0),
        "completed_assignments": by_status.get("completed", 0),
    }


@router.get("/dispatch/catalogue")
def agent_catalogue(capability: str | None = Query(default=None, max_length=60),
                    capabilities: str | None = Query(default=None, max_length=300),
                    risk_level: str | None = Query(default=None),
                    parallel_safe: bool | None = Query(default=None),
                    requires_approval: bool | None = Query(default=None),
                    user: User = Depends(current_user)):
    """Agent catalogue with capability/risk filters and optional team pick."""
    if risk_level is not None and risk_level not in {"low", "medium", "high"}:
        raise HTTPException(status_code=400,
                            detail="risk_level must be low, medium or high")
    wanted = [c.strip() for c in (capabilities or "").split(",") if c.strip()]
    agents = find_agents(capability=capability, capabilities=wanted,
                         risk_level=risk_level, parallel_safe=parallel_safe,
                         requires_approval=requires_approval)
    return {"agents": [agent.to_dict() for agent in agents],
            "count": len(agents), "summary": catalogue_summary(),
            "team": select_team(wanted) if wanted else None}


@router.post("/dispatch/plan-preview")
def plan_preview(payload: PlanPreview,
                 user: User = Depends(current_user)):
    """Preview phases/steps/schedule without persisting a dispatch."""
    instruction = payload.instruction.strip()
    if not instruction:
        raise HTTPException(status_code=400, detail="instruction is required")
    result = plan(instruction)
    return {"instruction": instruction, "plan": result,
            "steps": dispatch_service.build_steps(instruction),
            "schedule": schedule_estimate(result),
            "dependency_report_ar": dependency_report(result),
            "validation_errors": validate_plan(result),
            "persisted": False}


def _phase_rollup(public: dict) -> list[dict]:
    """Per-phase progress, risk and approval state for one assignment."""
    steps = {step["index"]: step for step in public["steps"]}
    rollup = []
    for phase in public["phases"]:
        members = [steps[index] for index in phase["steps"] if index in steps]
        rollup.append({
            **phase,
            "done": sum(1 for s in members if s["status"] == "done"),
            "running": [s["index"] for s in members
                        if s["status"] == "running"],
            "failed": [s["index"] for s in members
                       if s["status"] == "failed"],
            "progress_percent": (
                round(100 * sum(1 for s in members if s["status"] == "done")
                      / len(members)) if members else 100),
            "pending_approvals": [
                s["index"] for s in members if s["requires_approval"]
                and s["approval_status"] == "pending"
                and s["status"] not in dispatch_service.TERMINAL],
            "attempts": sum(int(s.get("attempts") or 0) for s in members),
        })
    return rollup

def _acceptance_view(public: dict) -> dict:
    """Acceptance criteria with the steps that must satisfy each one."""
    criteria: dict[str, list[dict]] = {}
    for step in public["steps"]:
        for criterion in step.get("acceptance_criteria") or []:
            criteria.setdefault(criterion, []).append(step)
    items = []
    for criterion, owners in criteria.items():
        items.append({
            "criterion": criterion,
            "step_indices": [s["index"] for s in owners],
            "agents": sorted({s["agent"] for s in owners}),
            "satisfied": all(s["status"] == "done" for s in owners),
            "evaluations": [(s.get("evaluation") or {}).get("verdict")
                            for s in owners],
        })
    return {"criteria": items,
            "satisfied": sum(1 for item in items if item["satisfied"]),
            "total_criteria": len(items),
            "all_satisfied": bool(items) and all(
                item["satisfied"] for item in items),
            "progress_percent": public["progress_percent"]}

def _risk_view(public: dict) -> dict:
    """Approval gates and risky steps, with what unblocks each one."""
    gates = []
    for step in public["steps"]:
        if not step["requires_approval"] and step["risk_level"] == "low":
            continue
        gates.append({
            "step_index": step["index"], "agent": step["agent"],
            "phase": step["phase"], "risk_level": step["risk_level"],
            "status": step["status"],
            "approval_status": step["approval_status"],
            "blocked_by": public["summary"]["blocked"].get(
                str(step["index"]), []),
            "action_ar": (
                "وافق على الخطوة أو أكملها بنفسك لتسجيل الموافقة."
                if step["approval_status"] == "pending"
                and step["status"] not in dispatch_service.TERMINAL
                else "لا إجراء مطلوب لهذه الخطوة."),
        })
    return {"risk_level": public["risk_level"],
            "requires_approval": public["requires_approval"],
            "pending_approvals": public["summary"]["pending_approvals"],
            "gates": gates}

def _results_digest(public: dict) -> dict:
    """Recorded results per step, weakest first, with evaluations."""
    rows = [{
        "step_index": step["index"], "agent": step["agent"],
        "phase": step["phase"], "status": step["status"],
        "result": step.get("result"), "error": step.get("error"),
        "evaluation": step.get("evaluation"),
        "attempts": step.get("attempts"),
        "duration_seconds": step.get("duration_seconds"),
        "notes": step.get("notes") or [],
    } for step in public["steps"]]
    scored = [row for row in rows
              if (row["evaluation"] or {}).get("score") is not None]
    return {"results": rows,
            "recorded": sum(1 for row in rows if row["result"]),
            "average_evaluation_score":
                public["summary"]["average_evaluation_score"],
            "weakest_step": (min(scored, key=lambda r: r["evaluation"]["score"])
                             if scored else None),
            "lines_ar": [
                f"اكتملت {public['summary']['counts']['done']} من "
                f"{public['summary']['total_steps']} خطوة "
                f"({public['progress_percent']}%).",
                ("متوسط تقييم النتائج "
                 f"{public['summary']['average_evaluation_score']}/100."
                 if public["summary"]["average_evaluation_score"] is not None
                 else "لا نتائج مقيّمة بعد.")]}

def _retry_plan(public: dict) -> dict:
    """Exactly which steps can retry, their budget and the order to use."""
    candidates = public["summary"]["retry_candidates"]
    return {"assignment_status": public["status"],
            "candidates": candidates,
            "retryable_without_force": [c["index"] for c in candidates
                                        if not c["needs_force"]],
            "needs_force": [c["index"] for c in candidates
                            if c["needs_force"]],
            "suggested_order": [c["index"] for c in sorted(
                candidates, key=lambda c: (c["needs_force"], c["index"]))],
            "blocked": public["summary"]["blocked"]}

def _parallel_view(public: dict) -> dict:
    """Parallel groups with live member states and workload estimate."""
    steps = {step["index"]: step for step in public["steps"]}
    groups: dict[str, list[dict]] = {}
    for step in public["steps"]:
        if step.get("parallel_group"):
            groups.setdefault(step["parallel_group"], []).append(step)
    return {
        "groups": [{
            "group": name,
            "steps": [s["index"] for s in members],
            "agents": [s["agent"] for s in members],
            "statuses": {str(s["index"]): s["status"] for s in members},
            "all_running": all(s["status"] == "running" for s in members),
            "all_done": all(s["status"] == "done" for s in members),
            "workload": workload_estimate([s["agent"] for s in members],
                                          parallel=True),
        } for name, members in sorted(groups.items())],
        "running_now": public["current_steps"],
        "next_ready": public["next_ready"],
        "step_count": len(steps),
    }

@router.get("/dispatch/approvals")
def pending_approvals(user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    """Every approval-gated step waiting on this user, across assignments."""
    pending = []
    for row in _filtered_public(db, user, limit=100):
        for step in row["steps"]:
            if step["requires_approval"] \
                    and step["approval_status"] == "pending" \
                    and step["status"] not in dispatch_service.TERMINAL:
                pending.append({
                    "assignment_id": row["id"],
                    "instruction": row["instruction"],
                    "step_index": step["index"], "agent": step["agent"],
                    "phase": step["phase"], "status": step["status"],
                    "risk_level": step["risk_level"]})
    return {"pending": pending, "count": len(pending)}

@router.get("/dispatch/workload")
def dispatch_workload(user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    """Active steps per agent across the user's recent assignments."""
    workload: dict[str, dict] = {}
    for row in _filtered_public(db, user, limit=100):
        for step in row["steps"]:
            entry = workload.setdefault(step["agent"], {
                "agent": step["agent"], "running": 0, "pending": 0,
                "done": 0, "failed": 0, "assignments": set()})
            if step["status"] in entry:
                entry[step["status"]] += 1
            entry["assignments"].add(row["id"])
    agents = [{**entry, "assignments": sorted(entry["assignments"]),
               "assignment_count": len(entry["assignments"])}
              for entry in workload.values()]
    agents.sort(key=lambda e: (-(e["running"] + e["pending"]), e["agent"]))
    return {"agents": agents,
            "busiest": agents[0]["agent"] if agents else None,
            "capability_groups": {group: len(items) for group, items
                                  in grouped_capabilities().items()},
            "redundancy_percent":
                capability_redundancy()["redundancy_percent"]}

@router.get("/dispatch/retry-queue")
def dispatch_retry_queue(user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    """Failed/skipped steps across assignments that could be retried."""
    queue = []
    for row in _filtered_public(db, user, limit=100):
        for candidate in row["summary"]["retry_candidates"]:
            queue.append({"assignment_id": row["id"],
                          "instruction": row["instruction"], **candidate})
    queue.sort(key=lambda item: (item["needs_force"], item["assignment_id"],
                                 item["index"]))
    return {"queue": queue, "count": len(queue),
            "needs_force_count": sum(1 for item in queue
                                     if item["needs_force"])}

@router.post("/dispatch/batch-create", status_code=201)
def batch_create(payload: BatchCreate, user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    """Create several dispatches at once; invalid items are reported."""
    created, invalid = [], []
    for instruction in payload.instructions:
        text = str(instruction or "").strip()
        if not text:
            invalid.append(instruction)
            continue
        assignment = dispatch_service.create_dispatch(db, user.id, text)
        _audit(db, user, "dispatch.created", assignment,
               agents=[step["agent"] for step in assignment.steps],
               batch=True)
        created.append(dispatch_service.public(assignment))
    if not created:
        raise HTTPException(status_code=400,
                            detail="no valid instruction in batch")
    return {"assignments": created, "count": len(created),
            "invalid": invalid}

@router.get("/dispatch/agents/{key}")
def dispatch_agent_detail(key: str, user: User = Depends(current_user)):
    agent = get_agent(key)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"unknown agent: {key}")
    return {**agent.to_dict(), "fallbacks": fallback_agents(key),
            "hands_off_to": handoffs_from(key),
            "receives_from": handoffs_to(key),
            "workload": workload_estimate([key])}

@router.get("/dispatch/{assignment_id}")
def get_one(assignment_id: str, user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    return dispatch_service.public(_own(db, user, assignment_id))

@router.get("/dispatch/{assignment_id}/summary")
def summary(assignment_id: str, user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    return dispatch_service.dispatch_summary(_own(db, user, assignment_id))

@router.get("/dispatch/{assignment_id}/next-ready")
def next_ready(assignment_id: str, user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    return dispatch_service.next_ready(_own(db, user, assignment_id))

@router.post("/dispatch/{assignment_id}/advance")
def advance(assignment_id: str, payload: DispatchAdvance,
            user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.advanced", assignment,
                lambda: dispatch_service.advance(
                    db, assignment, payload.result))

@router.post("/dispatch/{assignment_id}/fail")
def fail(assignment_id: str, payload: DispatchFail,
         user: User = Depends(current_user), db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.failed", assignment,
                lambda: dispatch_service.fail(
                    db, assignment, payload.reason, index=payload.index))

@router.post("/dispatch/{assignment_id}/retry")
def retry(assignment_id: str, payload: DispatchRetry = DispatchRetry(),
          user: User = Depends(current_user), db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.retried", assignment,
                lambda: dispatch_service.retry(
                    db, assignment, index=payload.index,
                    force=payload.force),
                index=payload.index)

@router.post("/dispatch/{assignment_id}/cancel")
def cancel(assignment_id: str, payload: DispatchCancel = DispatchCancel(),
           user: User = Depends(current_user),
           db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.cancelled", assignment,
                lambda: dispatch_service.cancel(
                    db, assignment, payload.reason))

@router.post("/dispatch/{assignment_id}/steps/{index}/complete")
def complete_step(assignment_id: str, index: int, payload: StepComplete,
                  user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.step_completed", assignment,
                lambda: dispatch_service.complete_step(
                    db, assignment, index, result=payload.result,
                    note=payload.note),
                index=index)

@router.post("/dispatch/{assignment_id}/steps/{index}/fail")
def fail_step(assignment_id: str, index: int, payload: DispatchFail,
              user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.step_failed", assignment,
                lambda: dispatch_service.fail(
                    db, assignment, payload.reason, index=index),
                index=index)

@router.post("/dispatch/{assignment_id}/steps/{index}/note")
def step_note(assignment_id: str, index: int, payload: StepNote,
              user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.step_note", assignment,
                lambda: dispatch_service.add_note(
                    db, assignment, index, payload.note or payload.text),
                index=index)

@router.post("/dispatch/{assignment_id}/steps/{index}/approve")
def approve_step(assignment_id: str, index: int,
                 user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.step_approved", assignment,
                lambda: dispatch_service.approve_step(db, assignment, index),
                index=index)

@router.get("/dispatch/{assignment_id}/report")
def dispatch_report(assignment_id: str, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    """Summary + per-step evaluations, weakest step and next actions."""
    return dispatch_service.dispatch_report(_own(db, user, assignment_id))

@router.get("/dispatch/{assignment_id}/timeline")
def dispatch_timeline(assignment_id: str, user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    """Every step history event flattened in chronological order."""
    assignment = _own(db, user, assignment_id)
    events = []
    for step in dispatch_service.public(assignment)["steps"]:
        for event in step.get("history") or []:
            events.append({"step_index": step["index"], "agent": step["agent"],
                           "event": event.get("event"), "at": event.get("at"),
                           "detail": event.get("detail", "")})
    events.sort(key=lambda item: (item["at"] or "", item["step_index"]))
    return {"id": assignment.id, "status": assignment.status,
            "events": events, "count": len(events),
            "by_event": dict(Counter(e["event"] for e in events))}

@router.get("/dispatch/{assignment_id}/steps/{index}")
def step_detail(assignment_id: str, index: int,
                user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    """One step with its blockers, dependents and result evaluation."""
    assignment = _own(db, user, assignment_id)
    public = dispatch_service.public(assignment)
    step = next((s for s in public["steps"] if s["index"] == index), None)
    if step is None:
        raise HTTPException(status_code=404, detail=f"step {index} not found")
    dependents = [s["index"] for s in public["steps"]
                  if index in (s.get("dependencies") or [])]
    return {"assignment_id": assignment.id, "step": step,
            "blocked_by": public["summary"]["blocked"].get(str(index), []),
            "dependents": dependents,
            "evaluation": step.get("evaluation"),
            "retry_candidate": next(
                (c for c in public["summary"]["retry_candidates"]
                 if c["index"] == index), None)}

@router.post("/dispatch/{assignment_id}/steps/{index}/retry")
def retry_step(assignment_id: str, index: int,
               payload: DispatchRetry = DispatchRetry(),
               user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    assignment = _own(db, user, assignment_id)
    return _run(db, user, "dispatch.step_retried", assignment,
                lambda: dispatch_service.retry(
                    db, assignment, index=index, force=payload.force),
                index=index)

@router.post("/dispatch/{assignment_id}/complete-ready")
def complete_ready(assignment_id: str, payload: BatchComplete,
                   user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    """Complete several running steps at once (all-or-nothing validation).

    Every listed step must currently be running; if any is not, nothing
    is completed.  Steps promoted by this batch are not auto-completed.
    """
    assignment = _own(db, user, assignment_id)
    if not payload.results:
        raise HTTPException(status_code=400, detail="results is required")
    try:
        wanted = {int(index): str(result)[:2000]
                  for index, result in payload.results.items()}
    except (TypeError, ValueError):
        raise HTTPException(status_code=400,
                            detail="step indices must be integers") from None
    steps = {s["index"]: s
             for s in dispatch_service.public(assignment)["steps"]}
    for index in wanted:
        if index not in steps:
            raise HTTPException(status_code=404,
                                detail=f"step {index} not found")
        if steps[index]["status"] != "running":
            raise HTTPException(
                status_code=409,
                detail=f"step {index} is {steps[index]['status']}, not running")

    def action():
        current = assignment
        for index in sorted(wanted):
            current = dispatch_service.complete_step(
                db, current, index, result=wanted[index], note=payload.note)
        return current

    return _run(db, user, "dispatch.batch_completed", assignment, action,
                indices=sorted(wanted))

@router.get("/dispatch/{assignment_id}/phases")
def dispatch_phases(assignment_id: str, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    public = dispatch_service.public(_own(db, user, assignment_id))
    phases = _phase_rollup(public)
    return {"id": public["id"], "status": public["status"],
            "phases": phases, "phase_count": len(phases),
            "current_phase": next(
                (phase["phase"] for phase in phases
                 if phase["status"] == "running"), None),
            "progress_percent": public["progress_percent"]}

@router.get("/dispatch/{assignment_id}/acceptance")
def dispatch_acceptance(assignment_id: str,
                        user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    public = dispatch_service.public(_own(db, user, assignment_id))
    return {"id": public["id"], "status": public["status"],
            **_acceptance_view(public)}

@router.get("/dispatch/{assignment_id}/risk")
def dispatch_risk(assignment_id: str, user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    public = dispatch_service.public(_own(db, user, assignment_id))
    return {"id": public["id"], "status": public["status"],
            **_risk_view(public)}

@router.get("/dispatch/{assignment_id}/parallel")
def dispatch_parallel(assignment_id: str, user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    public = dispatch_service.public(_own(db, user, assignment_id))
    return {"id": public["id"], "status": public["status"],
            **_parallel_view(public)}

@router.get("/dispatch/{assignment_id}/results")
def dispatch_results(assignment_id: str, user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    public = dispatch_service.public(_own(db, user, assignment_id))
    return {"id": public["id"], "status": public["status"],
            **_results_digest(public)}

@router.get("/dispatch/{assignment_id}/retry-plan")
def dispatch_retry_plan(assignment_id: str,
                        user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    public = dispatch_service.public(_own(db, user, assignment_id))
    return {"id": public["id"], **_retry_plan(public)}

@router.post("/dispatch/{assignment_id}/approve-all")
def approve_all(assignment_id: str, user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    """Record human approval for every pending gated step at once."""
    assignment = _own(db, user, assignment_id)
    pending = dispatch_service.public(assignment)["summary"][
        "pending_approvals"]
    if not pending:
        raise HTTPException(status_code=409,
                            detail="no pending approval steps")

    def action():
        current = assignment
        for index in pending:
            current = dispatch_service.approve_step(db, current, index)
        return current

    result = _run(db, user, "dispatch.approved_all", assignment, action,
                  indices=pending)
    return {**result, "approved_steps": pending}

@router.post("/dispatch/{assignment_id}/notes")
def batch_notes(assignment_id: str, payload: BatchNotes,
                user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    """Attach notes to several steps; all indices validated first."""
    assignment = _own(db, user, assignment_id)
    if not payload.notes:
        raise HTTPException(status_code=400, detail="notes is required")
    try:
        wanted = {int(index): str(text) for index, text
                  in payload.notes.items()}
    except (TypeError, ValueError):
        raise HTTPException(status_code=400,
                            detail="step indices must be integers") from None
    known = {step["index"]
             for step in dispatch_service.public(assignment)["steps"]}
    for index, text in wanted.items():
        if index not in known:
            raise HTTPException(status_code=404,
                                detail=f"step {index} not found")
        if not text.strip() or len(text) > 500:
            raise HTTPException(
                status_code=400,
                detail=f"note for step {index} must be 1-500 characters")

    def action():
        current = assignment
        for index in sorted(wanted):
            current = dispatch_service.add_note(
                db, current, index, wanted[index])
        return current

    result = _run(db, user, "dispatch.batch_notes", assignment, action,
                  indices=sorted(wanted))
    return {**result, "noted_steps": sorted(wanted)}

@router.get("/dispatch/{assignment_id}/export")
def dispatch_export(assignment_id: str, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    """Everything about one assignment in a single JSON document."""
    assignment = _own(db, user, assignment_id)
    public = dispatch_service.public(assignment)
    return {
        "assignment": public,
        "phases": _phase_rollup(public),
        "acceptance": _acceptance_view(public),
        "risk": _risk_view(public),
        "parallel": _parallel_view(public),
        "results": _results_digest(public),
        "retry_plan": _retry_plan(public),
        "report": dispatch_service.dispatch_report(assignment),
    }
