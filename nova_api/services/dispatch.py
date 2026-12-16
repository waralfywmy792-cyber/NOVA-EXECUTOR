"""Multi-agent dispatch: split a plan across agents and track each part.

The planner picks the specialist agents; dispatch turns that into ordered
steps, each owned by one agent, and tracks pending/running/done/failed
state plus overall progress. Steps run sequentially by dependency order:
a step can only complete after the steps before it.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from nova_api.agents.definitions import AGENTS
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


class DispatchError(ValueError):
    pass


def build_steps(instruction: str) -> list[dict]:
    planned = plan(instruction)
    steps = []
    for index, agent in enumerate(planned["agents"]):
        key = agent["key"]
        steps.append({
            "index": index,
            "agent": key,
            "agent_name": _CATALOGUE[key].name,
            "title": _STEP_TITLES.get(key, _CATALOGUE[key].purpose),
            "status": "running" if index == 0 else "pending",
            "depends_on": index - 1 if index else None,
            "result": None,
        })
    return steps


def public(assignment: AgentAssignment) -> dict:
    steps = assignment.steps or []
    done = sum(1 for step in steps if step["status"] == "done")
    return {
        "id": assignment.id,
        "instruction": assignment.instruction,
        "status": assignment.status,
        "steps": steps,
        "progress_percent": round(done * 100 / len(steps)) if steps else 100,
        "created_at": assignment.created_at.isoformat(),
        "updated_at": assignment.updated_at.isoformat(),
    }


def create_dispatch(db: Session, user_id: str, instruction: str) -> AgentAssignment:
    instruction = (instruction or "").strip()
    if not instruction or len(instruction) > 4000:
        raise DispatchError("instruction is required (max 4000 characters)")
    assignment = AgentAssignment(
        user_id=user_id, instruction=instruction,
        status="running", steps=build_steps(instruction),
    )
    db.add(assignment)
    db.commit()
    db.refresh(assignment)
    return assignment


def get_dispatch(db: Session, user_id: str, assignment_id: str) -> AgentAssignment | None:
    return db.scalar(select(AgentAssignment).where(
        AgentAssignment.id == assignment_id,
        AgentAssignment.user_id == user_id,
    ))


def list_dispatches(db: Session, user_id: str, limit: int = 20) -> list[AgentAssignment]:
    return db.scalars(
        select(AgentAssignment)
        .where(AgentAssignment.user_id == user_id)
        .order_by(AgentAssignment.updated_at.desc())
        .limit(max(1, min(limit, 100)))
    ).all()


def _save(db: Session, assignment: AgentAssignment, steps: list[dict]) -> AgentAssignment:
    # Reassign so SQLAlchemy notices the JSON change.
    assignment.steps = [dict(step) for step in steps]
    assignment.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(assignment)
    return assignment


def advance(db: Session, assignment: AgentAssignment, result: str = "") -> AgentAssignment:
    """Complete the currently running step and start the next one."""
    if assignment.status != "running":
        raise DispatchError(f"assignment is {assignment.status}, not running")
    steps = [dict(step) for step in (assignment.steps or [])]
    current = next((s for s in steps if s["status"] == "running"), None)
    if current is None:
        raise DispatchError("no running step to complete")
    current["status"] = "done"
    current["result"] = (result or "")[:2000] or None
    following = next((s for s in steps if s["status"] == "pending"), None)
    if following is None:
        assignment.status = "completed"
    else:
        following["status"] = "running"
    return _save(db, assignment, steps)


def fail(db: Session, assignment: AgentAssignment, reason: str = "") -> AgentAssignment:
    if assignment.status != "running":
        raise DispatchError(f"assignment is {assignment.status}, not running")
    steps = [dict(step) for step in (assignment.steps or [])]
    current = next((s for s in steps if s["status"] == "running"), None)
    if current is not None:
        current["status"] = "failed"
        current["result"] = (reason or "")[:2000] or None
    for step in steps:
        if step["status"] == "pending":
            step["status"] = "skipped"
    assignment.status = "failed"
    return _save(db, assignment, steps)
