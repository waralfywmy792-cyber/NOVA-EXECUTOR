"""Multi-agent dispatch: split a plan across agents and track each part.

The planner produces phases; dispatch turns them into steps (one per agent
assignment) carrying their phase, explicit dependencies, parallel group,
risk/approval metadata, attempt budget and timing.  Steps whose
dependencies are all done become ``running`` -- several at once inside a
parallel group.  The lifecycle operations are:

* ``advance``       -- complete the first running step (original contract)
* ``complete_step`` -- complete one specific step by index
* ``fail``          -- fail a running step; its pending dependents skip
* ``retry``         -- re-queue failed/skipped/cancelled steps (attempt
                       budget enforced unless ``force``)
* ``cancel``        -- cancel a running assignment
* ``add_note``      -- append a note to a step
* ``approve_step``  -- record human approval for an approval-gated step

Advancing/completing an approval-gated step is itself the human action, so
it records ``approval_status="approved"`` instead of blocking the UI.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.agents.definitions import AGENTS, max_risk
from nova_api.agents.planner import plan
from nova_api.models import AgentAssignment

_CATALOGUE = {agent.key: agent for agent in AGENTS}
_STEP_TITLES = {
    "brain": "Understand the request and coordinate the team",
    "research": "Collect and compare information",
    "coder": "Write or fix the code",
    "security": "Review risks and policy",
    "executor": "Run the approved action",
    "browser": "Navigate the approved website",
    "analyst": "Analyze findings and summarize",
    "tester": "Run tests and verify the result",
    "shadow": "Independently review the plan and result",
    "simulator": "Preview effects before execution",
}
STATUSES = ("pending", "running", "done", "failed", "skipped", "cancelled")
TERMINAL = ("done", "failed", "skipped", "cancelled")
MAX_NOTE = 500
MAX_RESULT = 2000


class DispatchError(ValueError):
    """State conflict (HTTP 409)."""


class DispatchNotFound(DispatchError):
    """Unknown step index (HTTP 404)."""


class DispatchValidationError(DispatchError):
    """Bad input such as an empty note (HTTP 400)."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _parse_iso(value) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _deps(step: dict) -> list[int]:
    """Dependency indices, accepting legacy scalar/None ``depends_on``."""
    raw = step.get("dependencies", step.get("depends_on"))
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return [int(item) for item in raw]
    return [int(raw)]


def _sync_depends_on(step: dict) -> None:
    """Keep the legacy ``depends_on`` shape (None / int / list) in sync
    with the always-a-list ``dependencies`` field."""
    deps = _deps(step)
    step["dependencies"] = deps
    step["depends_on"] = None if not deps else deps[0] if len(deps) == 1 else deps


def _event(step: dict, event: str, detail: str = "") -> None:
    history = step.setdefault("history", [])
    history.append({"event": event, "at": _iso(_now()), "detail": detail[:500]})
    del history[:-50]  # keep the JSON column bounded


# ---------------------------------------------------------------------------
# Step construction / validation
# ---------------------------------------------------------------------------

def build_steps(instruction: str) -> list[dict]:
    """Steps for ``instruction`` from the planner's phases."""
    planned = plan(instruction)
    now = _now()
    steps = []
    for planned_step in planned["steps"]:
        key = planned_step["agent"]
        definition = _CATALOGUE[key]
        deps = list(planned_step["depends_on"])
        running = not deps
        step = {
            "index": planned_step["index"],
            "agent": key,
            "agent_name": definition.name,
            "agent_name_ar": definition.name_ar,
            "title": _STEP_TITLES.get(key, definition.purpose),
            "phase": planned_step["phase"],
            "phase_index": planned_step["phase_index"],
            "phase_title": planned_step["phase_title"],
            "phase_title_ar": planned_step["phase_title_ar"],
            "intent": planned_step["intent"],
            "status": "running" if running else "pending",
            "dependencies": deps,
            "parallel_group": planned_step["parallel_group"],
            "risk_level": definition.risk_level,
            "requires_approval": definition.requires_approval,
            "approval_status": "pending" if definition.requires_approval
                               else "not_required",
            "acceptance_criteria": planned_step["acceptance_criteria"],
            "capabilities": list(definition.capabilities),
            "attempts": 1 if running else 0,
            "max_retries": definition.max_retries,
            "max_attempts": definition.max_attempts,
            "timeout_seconds": definition.timeout_seconds,
            "result": None,
            "evaluation": None,
            "error": None,
            "notes": [],
            "note": None,
            "started_at": _iso(now) if running else None,
            "completed_at": None,
            "duration_seconds": None,
            "history": [],
        }
        _sync_depends_on(step)
        _event(step, "started" if running else "queued",
               f"phase {step['phase']} ({step['phase_title']})")
        steps.append(step)
    errors = validate_steps(steps)
    if errors:  # planner bug; never persist a broken graph
        raise DispatchError("invalid step graph: " + "; ".join(errors))
    return steps


def validate_steps(steps: list[dict]) -> list[str]:
    """Structural problems in a step graph (empty list means valid)."""
    errors: list[str] = []
    indices = [step.get("index") for step in steps]
    if indices != list(range(len(steps))):
        errors.append("step indices are not contiguous from 0")
    known = set(indices)
    by_index = {step.get("index"): step for step in steps}
    for step in steps:
        index = step.get("index")
        if step.get("agent") not in _CATALOGUE:
            errors.append(f"step {index}: unknown agent {step.get('agent')!r}")
        if step.get("status") not in STATUSES:
            errors.append(f"step {index}: unknown status {step.get('status')!r}")
        for dep in _deps(step):
            if dep == index:
                errors.append(f"step {index}: depends on itself")
            elif dep not in known:
                errors.append(f"step {index}: depends on missing step {dep}")
        # Note: attempts may exceed max_attempts after a forced retry;
        # that is a budget decision, not a broken graph.
    # Cycle detection (iterative DFS over dependency edges).
    visiting, visited = set(), set()

    def visit(index: int, trail: list[int]) -> None:
        if index in visited or index not in by_index:
            return
        if index in visiting:
            errors.append("dependency cycle: "
                          + " -> ".join(map(str, trail + [index])))
            return
        visiting.add(index)
        for dep in _deps(by_index[index]):
            visit(dep, trail + [index])
        visiting.discard(index)
        visited.add(index)

    for index in indices:
        visit(index, [])
    groups: dict[str, list[dict]] = {}
    for step in steps:
        if step.get("parallel_group"):
            groups.setdefault(step["parallel_group"], []).append(step)
    for group, members in groups.items():
        member_indices = {member["index"] for member in members}
        for member in members:
            clash = member_indices & set(_deps(member))
            if clash:
                errors.append(f"parallel group {group}: step "
                              f"{member['index']} depends on group mate(s) "
                              f"{sorted(clash)}")
    return errors


def _normalize_steps(raw_steps) -> list[dict]:
    """Deep-copy stored steps, filling defaults for legacy rows."""
    steps = []
    for position, raw in enumerate(raw_steps or []):
        step = copy.deepcopy(raw)
        step.setdefault("index", position)
        definition = _CATALOGUE.get(step.get("agent"))
        step.setdefault("agent_name",
                        definition.name if definition else step.get("agent"))
        step.setdefault("agent_name_ar",
                        definition.name_ar if definition else "")
        step.setdefault("title", _STEP_TITLES.get(step.get("agent"), ""))
        step.setdefault("phase", f"phase-{position + 1}")
        step.setdefault("phase_index", position)
        step.setdefault("phase_title", "")
        step.setdefault("phase_title_ar", "")
        step.setdefault("intent", "general")
        step.setdefault("status", "pending")
        step.setdefault("parallel_group", None)
        step.setdefault("risk_level",
                        definition.risk_level if definition else "low")
        step.setdefault("requires_approval",
                        definition.requires_approval if definition else False)
        step.setdefault("approval_status",
                        "pending" if step["requires_approval"]
                        else "not_required")
        step.setdefault("acceptance_criteria", [])
        step.setdefault("capabilities",
                        list(definition.capabilities) if definition else [])
        step.setdefault("attempts", 1 if step["status"] == "running" else 0)
        step.setdefault("max_retries",
                        definition.max_retries if definition else 2)
        step.setdefault("max_attempts", 1 + step["max_retries"])
        step.setdefault("timeout_seconds",
                        definition.timeout_seconds if definition else 300)
        step.setdefault("result", None)
        step.setdefault("evaluation", None)
        step.setdefault("error", None)
        step.setdefault("notes", [step["note"]] if step.get("note") else [])
        step.setdefault("note", step["notes"][-1] if step["notes"] else None)
        step.setdefault("started_at", None)
        step.setdefault("completed_at", None)
        step.setdefault("duration_seconds", None)
        step.setdefault("history", [])
        _sync_depends_on(step)
        steps.append(step)
    steps.sort(key=lambda step: step["index"])
    return steps


# ---------------------------------------------------------------------------
# Graph helpers / summary
# ---------------------------------------------------------------------------

def ready_steps(steps: list[dict]) -> list[dict]:
    """Pending steps whose dependencies are all done (next-ready)."""
    done = {step["index"] for step in steps if step["status"] == "done"}
    return [step for step in steps
            if step["status"] == "pending"
            and all(dep in done for dep in _deps(step))]


def blocked_by(step: dict, steps: list[dict]) -> list[int]:
    done = {item["index"] for item in steps if item["status"] == "done"}
    return [dep for dep in _deps(step) if dep not in done]


def _promote(steps: list[dict]) -> list[int]:
    """Start every ready pending step; returns promoted indices."""
    promoted = []
    for step in ready_steps(steps):
        step["status"] = "running"
        step["attempts"] = int(step.get("attempts") or 0) + 1
        step["started_at"] = _iso(_now())
        step["completed_at"] = None
        step["duration_seconds"] = None
        _event(step, "started", f"attempt {step['attempts']}")
        promoted.append(step["index"])
    return promoted


def _finish(step: dict, status: str) -> None:
    now = _now()
    step["status"] = status
    step["completed_at"] = _iso(now)
    started = _parse_iso(step.get("started_at"))
    if started:
        step["duration_seconds"] = round(
            max(0.0, (now - started).total_seconds()), 3)


def _refresh_status(assignment: AgentAssignment, steps: list[dict]) -> None:
    if not steps:
        assignment.status = "completed"
        return
    statuses = [step["status"] for step in steps]
    if all(status == "done" for status in statuses):
        assignment.status = "completed"
    elif any(status in ("running", "pending") for status in statuses):
        if assignment.status != "cancelled":
            assignment.status = "running"
    elif any(status == "failed" for status in statuses):
        assignment.status = "failed"
    elif any(status == "cancelled" for status in statuses) and not any(
            status == "done" for status in statuses):
        assignment.status = "cancelled"
    else:  # done + skipped/cancelled mix, nothing left to run
        assignment.status = "completed"


def dispatch_summary(assignment: AgentAssignment) -> dict:
    steps = _normalize_steps(assignment.steps)
    counts = {status: sum(1 for step in steps if step["status"] == status)
              for status in STATUSES}
    phases: dict[str, dict] = {}
    for step in steps:
        phase = phases.setdefault(step["phase"], {
            "phase": step["phase"],
            "phase_index": step["phase_index"],
            "title": step["phase_title"],
            "title_ar": step["phase_title_ar"],
            "intent": step["intent"],
            "steps": [],
            "agents": [],
            "parallel_group": step["parallel_group"],
        })
        phase["steps"].append(step["index"])
        phase["agents"].append(step["agent"])
    for phase in phases.values():
        member_statuses = [steps[i]["status"] for i in phase["steps"]
                           if i < len(steps)]
        if all(status == "done" for status in member_statuses):
            phase["status"] = "done"
        elif any(status == "running" for status in member_statuses):
            phase["status"] = "running"
        elif any(status == "failed" for status in member_statuses):
            phase["status"] = "failed"
        elif all(status in TERMINAL for status in member_statuses):
            phase["status"] = "skipped"
        else:
            phase["status"] = "pending"
    done = counts["done"]
    return {
        "id": assignment.id,
        "instruction": assignment.instruction,
        "status": assignment.status,
        "progress_percent": round(done * 100 / len(steps)) if steps else 100,
        "total_steps": len(steps),
        "counts": counts,
        "current_steps": [step["index"] for step in steps
                          if step["status"] == "running"],
        "next_ready": [step["index"] for step in ready_steps(steps)],
        "phases": sorted(phases.values(),
                         key=lambda phase: phase["phase_index"]),
        "risk_level": max_risk(step["risk_level"] for step in steps),
        "requires_approval": any(
            step["requires_approval"]
            and step["approval_status"] == "pending"
            and step["status"] not in TERMINAL for step in steps),
        "pending_approvals": [
            step["index"] for step in steps
            if step["requires_approval"]
            and step["approval_status"] == "pending"
            and step["status"] not in TERMINAL],
        "total_attempts": sum(int(step.get("attempts") or 0)
                              for step in steps),
        "notes_count": sum(len(step.get("notes") or []) for step in steps),
        "evaluated_steps": sum(
            1 for s in steps if (s.get("evaluation") or {}).get("score") is not None),
        "average_evaluation_score": _average_evaluation(steps),
        "retry_candidates": retry_candidates(steps),
        "blocked": blocked_map(steps),
        "graph_errors": validate_steps(steps),
        "created_at": assignment.created_at.isoformat(),
        "updated_at": assignment.updated_at.isoformat(),
    }


def public(assignment: AgentAssignment) -> dict:
    steps = _normalize_steps(assignment.steps)
    summary = dispatch_summary(assignment)
    return {
        "id": assignment.id,
        "instruction": assignment.instruction,
        "status": assignment.status,
        "steps": steps,
        "progress_percent": summary["progress_percent"],
        "summary": summary,
        "current_steps": summary["current_steps"],
        "next_ready": summary["next_ready"],
        "phases": summary["phases"],
        "risk_level": summary["risk_level"],
        "requires_approval": summary["requires_approval"],
        "created_at": assignment.created_at.isoformat(),
        "updated_at": assignment.updated_at.isoformat(),
    }


# ---------------------------------------------------------------------------
# CRUD + lifecycle
# ---------------------------------------------------------------------------

def create_dispatch(db: Session, user_id: str,
                    instruction: str) -> AgentAssignment:
    instruction = (instruction or "").strip()
    if not instruction or len(instruction) > 4000:
        raise DispatchValidationError(
            "instruction is required (max 4000 characters)")
    assignment = AgentAssignment(
        user_id=user_id, instruction=instruction,
        status="running", steps=build_steps(instruction),
    )
    db.add(assignment)
    db.commit()
    db.refresh(assignment)
    return assignment


def get_dispatch(db: Session, user_id: str,
                 assignment_id: str) -> AgentAssignment | None:
    return db.scalar(select(AgentAssignment).where(
        AgentAssignment.id == assignment_id,
        AgentAssignment.user_id == user_id,
    ))


def list_dispatches(db: Session, user_id: str,
                    limit: int = 20) -> list[AgentAssignment]:
    return db.scalars(
        select(AgentAssignment)
        .where(AgentAssignment.user_id == user_id)
        .order_by(AgentAssignment.updated_at.desc())
        .limit(max(1, min(limit, 100)))
    ).all()


def _save(db: Session, assignment: AgentAssignment,
          steps: list[dict]) -> AgentAssignment:
    # Reassign so SQLAlchemy notices the JSON change.
    assignment.steps = [dict(step) for step in steps]
    assignment.updated_at = _now()
    db.commit()
    db.refresh(assignment)
    return assignment


def _step_at(steps: list[dict], index) -> dict:
    try:
        index = int(index)
    except (TypeError, ValueError):
        raise DispatchNotFound(f"step {index!r} not found") from None
    for step in steps:
        if step["index"] == index:
            return step
    raise DispatchNotFound(f"step {index} not found")


def _require_running(assignment: AgentAssignment) -> None:
    if assignment.status != "running":
        raise DispatchError(
            f"assignment is {assignment.status}, not running")


def complete_step(db: Session, assignment: AgentAssignment, index,
                  result: str = "", note: str = "") -> AgentAssignment:
    """Complete one specific step, then promote newly-ready steps."""
    _require_running(assignment)
    steps = _normalize_steps(assignment.steps)
    step = _step_at(steps, index)
    if step["status"] == "done":
        raise DispatchError(f"step {step['index']} is already done")
    if step["status"] in TERMINAL:
        raise DispatchError(
            f"step {step['index']} is {step['status']}; retry it first")
    blockers = blocked_by(step, steps)
    if blockers:
        raise DispatchError(
            f"step {step['index']} is blocked by step(s) {blockers}")
    if step["status"] == "pending":  # ready but not yet promoted
        step["attempts"] = int(step.get("attempts") or 0) + 1
        step["started_at"] = _iso(_now())
    if note and str(note).strip():
        _append_note(step, str(note))
    if step["requires_approval"] and step["approval_status"] == "pending":
        step["approval_status"] = "approved"
        _event(step, "approved", "approved by completing the step")
    step["result"] = (result or "")[:MAX_RESULT] or None
    step["error"] = None
    step["evaluation"] = evaluate_step_result(step, step["result"])
    _finish(step, "done")
    _event(step, "completed", step["result"] or "")
    _promote(steps)
    _refresh_status(assignment, steps)
    return _save(db, assignment, steps)


def advance(db: Session, assignment: AgentAssignment,
            result: str = "") -> AgentAssignment:
    """Complete the currently running step and start the next ready ones."""
    _require_running(assignment)
    steps = _normalize_steps(assignment.steps)
    current = next((step for step in steps if step["status"] == "running"),
                   None)
    if current is None:
        # Nothing running but work is ready (e.g. legacy rows): start it.
        if _promote(steps):
            assignment.steps = steps
            return advance(db, assignment, result)
        raise DispatchError("no running step to complete")
    return complete_step(db, assignment, current["index"], result=result)


def fail(db: Session, assignment: AgentAssignment, reason: str = "",
         index=None) -> AgentAssignment:
    """Fail a running step (default: first running); dependents skip.

    Parallel steps that do not depend on the failed one keep running, so
    the assignment only becomes ``failed`` once nothing else can proceed.
    """
    _require_running(assignment)
    steps = _normalize_steps(assignment.steps)
    if index is None:
        current = next((step for step in steps
                        if step["status"] == "running"), None)
        if current is None:
            raise DispatchError("no running step to fail")
    else:
        current = _step_at(steps, index)
        if current["status"] != "running":
            raise DispatchError(
                f"step {current['index']} is {current['status']}, "
                "not running")
    current["error"] = (reason or "")[:MAX_RESULT] or None
    current["result"] = current["error"]  # legacy field the UI reads
    _finish(current, "failed")
    _event(current, "failed", current["error"] or "")
    # Skip every pending step that (transitively) depends on a failed or
    # skipped step; independent parallel work is left alone.
    changed = True
    while changed:
        changed = False
        dead = {step["index"] for step in steps
                if step["status"] in ("failed", "skipped", "cancelled")}
        for step in steps:
            if step["status"] == "pending" and dead & set(_deps(step)):
                _finish(step, "skipped")
                _event(step, "skipped", "a dependency did not complete")
                changed = True
    _promote(steps)
    _refresh_status(assignment, steps)
    return _save(db, assignment, steps)


def retry(db: Session, assignment: AgentAssignment, index=None,
          force: bool = False) -> AgentAssignment:
    """Re-queue failed/skipped/cancelled steps and resume the assignment.

    With ``index`` only that step (plus its skipped dependents) is reset.
    A step that exhausted its attempt budget needs ``force=True``.
    """
    steps = _normalize_steps(assignment.steps)
    if index is not None:
        target = _step_at(steps, index)
        if target["status"] not in ("failed", "skipped", "cancelled"):
            raise DispatchError(
                f"step {target['index']} is {target['status']}; "
                "only failed, skipped or cancelled steps can retry")
        reset = {target["index"]}
        changed = True
        while changed:  # skipped dependents come back with it
            changed = False
            for step in steps:
                if (step["status"] == "skipped"
                        and step["index"] not in reset
                        and reset & set(_deps(step))):
                    reset.add(step["index"])
                    changed = True
    else:
        if assignment.status == "completed":
            raise DispatchError("assignment is completed; nothing to retry")
        reset = {step["index"] for step in steps
                 if step["status"] in ("failed", "skipped", "cancelled")}
        if not reset:
            raise DispatchError("no failed, skipped or cancelled steps "
                                "to retry")
    for step in steps:
        if step["index"] not in reset:
            continue
        if (not force and step["status"] == "failed"
                and int(step.get("attempts") or 0)
                >= int(step.get("max_attempts") or 1)):
            raise DispatchError(
                f"step {step['index']} exhausted its "
                f"{step['max_attempts']} attempts; retry with force to "
                "override")
    for step in steps:
        if step["index"] in reset:
            step["status"] = "pending"
            step["error"] = None
            step["result"] = None
            step["started_at"] = None
            step["completed_at"] = None
            step["duration_seconds"] = None
            if step["requires_approval"]:
                step["approval_status"] = "pending"
            _event(step, "retried", "re-queued by retry")
    assignment.status = "running"
    _promote(steps)
    _refresh_status(assignment, steps)
    return _save(db, assignment, steps)


def cancel(db: Session, assignment: AgentAssignment,
           reason: str = "") -> AgentAssignment:
    """Cancel a running assignment; done steps keep their results."""
    _require_running(assignment)
    steps = _normalize_steps(assignment.steps)
    for step in steps:
        if step["status"] in ("running", "pending"):
            if reason:
                step["error"] = str(reason)[:MAX_RESULT]
            _finish(step, "cancelled")
            _event(step, "cancelled", str(reason or "")[:500])
    assignment.status = "cancelled"
    return _save(db, assignment, steps)


def _append_note(step: dict, note: str) -> str:
    text = str(note or "").strip()
    if not text:
        raise DispatchValidationError("note is required")
    if len(text) > MAX_NOTE:
        raise DispatchValidationError(
            f"note is too long (max {MAX_NOTE} characters)")
    step.setdefault("notes", []).append(text)
    del step["notes"][:-100]
    step["note"] = text
    _event(step, "note", text)
    return text


def add_note(db: Session, assignment: AgentAssignment, index,
             note: str) -> AgentAssignment:
    steps = _normalize_steps(assignment.steps)
    step = _step_at(steps, index)
    _append_note(step, note)
    return _save(db, assignment, steps)


def approve_step(db: Session, assignment: AgentAssignment,
                 index) -> AgentAssignment:
    steps = _normalize_steps(assignment.steps)
    step = _step_at(steps, index)
    if not step["requires_approval"]:
        raise DispatchError(
            f"step {step['index']} does not require approval")
    if step["approval_status"] == "approved":
        raise DispatchError(f"step {step['index']} is already approved")
    step["approval_status"] = "approved"
    _event(step, "approved", "human approval recorded")
    return _save(db, assignment, steps)


def next_ready(assignment: AgentAssignment) -> dict:
    steps = _normalize_steps(assignment.steps)
    ready = ready_steps(steps)
    return {
        "id": assignment.id,
        "status": assignment.status,
        "running": [step["index"] for step in steps
                    if step["status"] == "running"],
        "next_ready": [step["index"] for step in ready],
        "steps": ready,
    }


def dispatch_stats(db: Session, user_id: str) -> dict:
    """Aggregate dispatch outcomes for one user, without other users' data."""
    rows = db.scalars(select(AgentAssignment).where(
        AgentAssignment.user_id == user_id)).all()
    by_status: dict[str, int] = {}
    steps_total = steps_done = steps_failed = steps_waiting_approval = 0
    progress_values = []
    for assignment in rows:
        by_status[assignment.status] = by_status.get(assignment.status, 0) + 1
        steps = _normalize_steps(assignment.steps)
        steps_total += len(steps)
        steps_done += sum(1 for step in steps if step["status"] == "done")
        steps_failed += sum(1 for step in steps if step["status"] == "failed")
        steps_waiting_approval += sum(
            1 for step in steps
            if step.get("requires_approval")
            and step.get("approval_status") == "pending"
            and step["status"] not in {"done", "failed", "skipped"})
        progress_values.append(dispatch_summary(assignment)["progress_percent"])
    return {
        "total": len(rows),
        "by_status": by_status,
        "steps_total": steps_total,
        "steps_done": steps_done,
        "steps_failed": steps_failed,
        "steps_waiting_approval": steps_waiting_approval,
        "average_progress_percent": round(
            sum(progress_values) / len(progress_values), 1)
        if progress_values else 0.0,
    }


# --- Result evaluation, retry candidates and the dispatch report. ---------

_ERROR_MARKERS = ("failed", "error", "exception", "فشل", "خطأ", "استثناء")

def evaluate_step_result(step: dict, result) -> dict:
    """Score a completed step's result (score None when unrecorded).

    Substance/criteria coverage earn points; error language in a supposedly
    successful result costs them (flags done steps that read like failures).
    """
    text = str(result or "").strip()
    if not text:
        return {"score": None, "verdict": "unrecorded", "issues": ["no result recorded"]}
    score = 30.0 + (20 if len(text) >= 80 else 10 if len(text) >= 30 else 0)
    words = {word for item in step.get("acceptance_criteria") or []
             for word in str(item).casefold().split() if len(word) > 3}
    coverage = (round(100 * sum(1 for w in words if w in text.casefold())
                      / len(words)) if words else 100)
    score += 30.0 * coverage / 100 + (10 if step.get("notes") else 0)
    issues = []
    if any(marker in text.casefold() for marker in _ERROR_MARKERS):
        score -= 30
        issues.append("result mentions an error/failure")
    if coverage < 15 and words:
        issues.append("acceptance criteria barely addressed")
    score = max(0, min(100, round(score)))
    return {"score": score, "issues": issues, "chars": len(text),
            "verdict": "pass" if score >= 70 else "review" if score >= 40 else "fail",
            "criteria_coverage_percent": coverage}

def _average_evaluation(steps: list[dict]) -> float | None:
    scores = [s for s in ((step.get("evaluation") or {}).get("score")
                          for step in steps) if s is not None]
    return round(sum(scores) / len(scores), 1) if scores else None

def retry_candidates(steps: list[dict]) -> list[dict]:
    """Failed/skipped/cancelled steps and whether attempt budget remains."""
    candidates = []
    for step in steps:
        if step["status"] not in ("failed", "skipped", "cancelled"):
            continue
        attempts = int(step.get("attempts") or 0)
        maximum = int(step.get("max_attempts") or 1)
        candidates.append({"index": step["index"], "agent": step["agent"],
            "status": step["status"], "attempts": attempts, "max_attempts": maximum,
            "budget_left": max(0, maximum - attempts),
            "needs_force": step["status"] == "failed" and attempts >= maximum})
    return candidates
def blocked_map(steps: list[dict]) -> dict[str, list[int]]:
    """Pending step index (str for JSON) -> unfinished dependencies."""
    return {str(step["index"]): blocked_by(step, steps) for step in steps
            if step["status"] == "pending" and blocked_by(step, steps)}

def dispatch_report(assignment: AgentAssignment) -> dict:
    """Summary plus per-step evaluations and concrete next actions."""
    steps = _normalize_steps(assignment.steps)
    summary = dispatch_summary(assignment)
    scored = [s for s in steps if (s.get("evaluation") or {}).get("score") is not None]
    weakest = min(scored, key=lambda s: s["evaluation"]["score"], default=None)
    actions = []
    if summary["pending_approvals"]:
        actions.append(f"وافق على الخطوات المحمية: {summary['pending_approvals']} أو ألغِ التوزيع.")
    if summary["current_steps"]:
        actions.append(f"أكمل أو أفشل الخطوات الجارية: {summary['current_steps']}.")
    for candidate in summary["retry_candidates"]:
        force = " (تحتاج force لتجاوز الميزانية)" if candidate["needs_force"] else ""
        actions.append(f"أعد محاولة الخطوة {candidate['index']} ({candidate['agent']}){force}.")
    if assignment.status == "completed":
        actions.append("اكتمل التوزيع؛ راجع تقييم كل خطوة قبل الاعتماد.")
    return {**summary,
            "evaluations": [{"index": s["index"], "agent": s["agent"], "status": s["status"],
                             "evaluation": s.get("evaluation")} for s in steps],
            "weakest_step": ({"index": weakest["index"], "agent": weakest["agent"],
                              "score": weakest["evaluation"]["score"]} if weakest else None),
            "next_actions_ar": actions or ["لا إجراء مطلوب الآن."]}
