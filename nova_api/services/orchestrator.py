"""Task intake and lifecycle orchestration.

Beyond the original submit/get/list/cancel/stats, the orchestrator now
keeps the planner's multi-phase plan and the risk assessment beside each
task, records a history trail, and drives the full lifecycle:
``awaiting_approval -> queued -> running -> completed/failed`` with
approval, rejection, bounded auto-requeue on failure, manual retry,
priority queue claiming, fingerprint de-duplication and terminal pruning.
It still executes nothing itself; workers claim queued tasks.
"""
from datetime import datetime, timezone
from uuid import UUID

from nova_api.agents.definitions import team_policy
from nova_api.agents.planner import dependency_report, plan, schedule_estimate
from nova_api.schemas.tasks import (
    TaskCreate,
    TaskResponse,
    TaskStatus,
    can_cancel,
    can_retry,
    can_run,
    is_active,
    is_terminal,
    priority_label,
)
from nova_api.services.policy import assess_instruction_risk, is_allowed_request


def evaluate_task_result(result) -> dict:
    """Score a worker result payload for completeness/safety signals."""
    if not result:
        return {"score": None, "verdict": "unrecorded",
                "issues": ["no result payload"]}
    text = " ".join(str(value) for value in
                    (result.values() if isinstance(result, dict) else [result]))
    issues = []
    score = 40.0 + (25 if len(text) >= 80 else 10 if len(text) >= 30 else 0)
    if isinstance(result, dict) and result.get("external_actions_executed"):
        score = min(score, 39.0)
        issues.append("result claims external actions were executed")
    evaluation = result.get("evaluation") if isinstance(result, dict) else None
    if isinstance(evaluation, dict) and evaluation.get("verdict") == "fail":
        score = min(score, 39.0)
        issues.append("pipeline evaluation failed")
    elif isinstance(evaluation, dict) and evaluation.get("average_score"):
        score = max(score, float(evaluation["average_score"]))
    if any(word in text.casefold() for word in ("error", "failed", "خطأ")):
        score -= 20
        issues.append("result mentions an error/failure")
    score = max(0, min(100, round(score)))
    return {"score": score, "issues": issues,
            "verdict": "pass" if score >= 70 else
                       "review" if score >= 40 else "fail"}


class Orchestrator:
    """Safe task intake plus lifecycle; real workers claim queued tasks."""

    def __init__(self) -> None:
        self._tasks: dict[UUID, TaskResponse] = {}
        self._plans: dict[UUID, dict] = {}
        self._assessments: dict[UUID, dict] = {}
        self._history: dict[UUID, list[dict]] = {}
        self._evaluations: dict[UUID, dict] = {}

    # -- internals ----------------------------------------------------------
    def _sync(self, task: TaskResponse) -> TaskResponse:
        task.priority_label = priority_label(task.priority)
        task.is_terminal = is_terminal(task.status)
        task.is_active = is_active(task.status)
        task.can_cancel = can_cancel(task.status)
        task.can_run = can_run(task.status)
        task.can_retry = can_retry(task.status)
        return task

    def _record(self, task: TaskResponse, event: str, detail: str = ""):
        self._history.setdefault(task.id, []).append({
            "event": event, "status": task.status.value,
            "at": datetime.now(timezone.utc).isoformat(),
            "detail": str(detail)[:500]})
        return self._sync(task)

    def _require(self, task_id: UUID, allowed, action: str):
        task = self._tasks.get(task_id)
        if task is None:
            return None
        if task.status not in allowed:
            raise ValueError(
                f"cannot {action} a task that is {task.status.value}")
        return task

    # -- intake -------------------------------------------------------------
    def preview(self, instruction: str) -> dict:
        """Plan + policy for an instruction, without storing a task."""
        instruction = (instruction or "").strip()
        if not instruction:
            raise ValueError("instruction is required")
        task_plan = plan(instruction)
        risk = assess_instruction_risk(instruction)
        return {
            "instruction": instruction,
            "allowed": is_allowed_request(instruction),
            "risk": risk, "plan": task_plan,
            "schedule": schedule_estimate(task_plan),
            "dependency_report_ar": dependency_report(task_plan),
            "team_policy": team_policy(
                [agent["key"] for agent in task_plan["agents"]]),
            "would_require_approval": bool(
                risk["requires_approval"] or task_plan["requires_approval"]),
            "persisted": False,
        }

    def submit(self, payload: TaskCreate,
               dedupe: bool = False) -> TaskResponse:
        if dedupe:
            fingerprint = plan(payload.instruction)["fingerprint"]
            for existing in self._tasks.values():
                stored = self._plans.get(existing.id) or {}
                if (is_active(existing.status)
                        and stored.get("fingerprint") == fingerprint
                        and existing.priority == payload.priority):
                    return existing
        allowed = is_allowed_request(payload.instruction)
        risk = assess_instruction_risk(payload.instruction)
        task_plan = plan(payload.instruction)
        if not allowed:
            status = TaskStatus.REJECTED
            message = "Rejected by the initial safety policy."
        elif risk["requires_approval"] or task_plan["requires_approval"]:
            status = TaskStatus.AWAITING_APPROVAL
            message = "High-impact request: human approval is required first."
        else:
            status = TaskStatus.QUEUED
            message = "Accepted for planning."
        task = TaskResponse(
            instruction=payload.instruction, status=status, message=message,
            risk=risk["risk_level"],
            requires_human_approval=bool(
                risk["requires_approval"] or task_plan["requires_approval"]),
            priority=payload.priority,
            stage=task_plan["phases"][0]["key"] if task_plan["phases"] else "",
        )
        self._tasks[task.id] = task
        self._plans[task.id] = task_plan
        self._assessments[task.id] = risk
        return self._record(task, "submitted", message)

    # -- lifecycle ----------------------------------------------------------
    def approve(self, task_id: UUID) -> TaskResponse | None:
        task = self._require(task_id, {TaskStatus.AWAITING_APPROVAL}, "approve")
        if task is None:
            return None
        task.status = TaskStatus.QUEUED
        task.requires_human_approval = False
        task.message = "Approved by a human; queued for a worker."
        return self._record(task, "approved")

    def reject(self, task_id: UUID, reason: str = "") -> TaskResponse | None:
        task = self._require(
            task_id, {TaskStatus.AWAITING_APPROVAL, TaskStatus.QUEUED},
            "reject")
        if task is None:
            return None
        task.status = TaskStatus.REJECTED
        task.message = reason.strip() or "Rejected by a human reviewer."
        return self._record(task, "rejected", task.message)

    def start(self, task_id: UUID) -> TaskResponse | None:
        task = self._require(task_id, {TaskStatus.QUEUED}, "start")
        if task is None:
            return None
        task.status = TaskStatus.RUNNING
        task.attempt += 1
        task.progress = max(task.progress, 5)
        task.message = f"Running (attempt {task.attempt})."
        return self._record(task, "started")

    def complete(self, task_id: UUID, result: dict | None = None,
                 ) -> TaskResponse | None:
        task = self._require(task_id, {TaskStatus.RUNNING}, "complete")
        if task is None:
            return None
        task.status = TaskStatus.COMPLETED
        task.progress = 100
        task.result = result
        task.message = "Completed."
        self._evaluations[task.id] = evaluate_task_result(result)
        return self._record(task, "completed")

    def fail(self, task_id: UUID, error: str = "",
             max_attempts: int = 3) -> TaskResponse | None:
        """Fail a running task; re-queue while attempt budget remains."""
        task = self._require(task_id, {TaskStatus.RUNNING}, "fail")
        if task is None:
            return None
        if task.attempt < max(1, max_attempts):
            task.status = TaskStatus.QUEUED
            task.message = (f"Attempt {task.attempt} failed; re-queued. "
                            f"{error}".strip())
            return self._record(task, "failed_requeued", error)
        task.status = TaskStatus.FAILED
        task.message = error.strip() or "Failed."
        return self._record(task, "failed", error)

    def retry(self, task_id: UUID) -> TaskResponse | None:
        task = self._require(task_id, {TaskStatus.FAILED}, "retry")
        if task is None:
            return None
        task.status = TaskStatus.QUEUED
        task.progress = 0
        task.message = "Manually re-queued after failure."
        return self._record(task, "retried")

    def cancel(self, task_id: UUID) -> TaskResponse | None:
        task = self._tasks.get(task_id)
        if task is None or task.status in {
                TaskStatus.COMPLETED, TaskStatus.REJECTED,
                TaskStatus.CANCELLED}:
            return task
        task.status = TaskStatus.CANCELLED
        task.message = "Cancelled before execution."
        return self._record(task, "cancelled")

    # -- queue / views --------------------------------------------------------
    def get(self, task_id: UUID) -> TaskResponse | None:
        return self._tasks.get(task_id)

    def list_tasks(self, status: TaskStatus | None = None) -> list[TaskResponse]:
        tasks = list(self._tasks.values())
        if status is not None:
            tasks = [task for task in tasks if task.status == status]
        return sorted(tasks, key=lambda task: (-task.priority, task.created_at))

    def next_task(self) -> TaskResponse | None:
        queued = self.list_tasks(TaskStatus.QUEUED)
        return queued[0] if queued else None

    def claim_next(self) -> TaskResponse | None:
        task = self.next_task()
        return self.start(task.id) if task else None

    def search(self, query: str) -> list[TaskResponse]:
        needle = (query or "").strip().casefold()
        if not needle:
            return self.list_tasks()
        return [task for task in self.list_tasks()
                if needle in task.instruction.casefold()
                or needle in task.message.casefold()]

    def task_detail(self, task_id: UUID) -> dict | None:
        task = self._tasks.get(task_id)
        if task is None:
            return None
        task_plan = self._plans.get(task_id) or {}
        return {
            "task": self._sync(task).model_dump(mode="json"),
            "plan": task_plan,
            "schedule": schedule_estimate(task_plan) if task_plan else None,
            "risk_assessment": self._assessments.get(task_id),
            "history": list(self._history.get(task_id) or []),
            "evaluation": self._evaluations.get(task_id),
            "team_policy": team_policy(
                [a["key"] for a in task_plan.get("agents") or []]),
        }

    def queue_snapshot(self) -> dict:
        queued = self.list_tasks(TaskStatus.QUEUED)
        waiting = self.list_tasks(TaskStatus.AWAITING_APPROVAL)
        return {
            "queued": [{"id": str(t.id), "priority": t.priority,
                        "priority_label": priority_label(t.priority),
                        "instruction": t.instruction,
                        "agents": [a["key"] for a in
                                   (self._plans.get(t.id) or {})
                                   .get("agents") or []]} for t in queued],
            "awaiting_approval": [str(t.id) for t in waiting],
            "running": [str(t.id)
                        for t in self.list_tasks(TaskStatus.RUNNING)],
            "next_task_id": str(queued[0].id) if queued else None,
        }

    def prune_terminal(self, keep_latest: int = 50) -> int:
        """Drop oldest terminal tasks (and their plans/history)."""
        terminal = sorted(
            (t for t in self._tasks.values() if is_terminal(t.status)),
            key=lambda t: t.created_at)
        excess = terminal[:max(0, len(terminal) - max(0, keep_latest))]
        for task in excess:
            self._tasks.pop(task.id, None)
            self._plans.pop(task.id, None)
            self._assessments.pop(task.id, None)
            self._history.pop(task.id, None)
            self._evaluations.pop(task.id, None)
        return len(excess)

    def stats(self) -> dict:
        by_status: dict[str, int] = {}
        by_risk: dict[str, int] = {}
        for task in self._tasks.values():
            by_status[task.status.value] = by_status.get(task.status.value, 0) + 1
            by_risk[task.risk] = by_risk.get(task.risk, 0) + 1
        total = len(self._tasks)
        completed = by_status.get("completed", 0)
        failed = by_status.get("failed", 0)
        scores = [e["score"] for e in self._evaluations.values()
                  if e.get("score") is not None]
        return {
            "total": total, "by_status": by_status, "by_risk": by_risk,
            "active": sum(1 for t in self._tasks.values()
                          if is_active(t.status)),
            "awaiting_approval": by_status.get("awaiting_approval", 0),
            "queued": by_status.get("queued", 0),
            "running": by_status.get("running", 0),
            "completion_rate": round(completed / total, 3) if total else 0.0,
            "failure_rate": round(failed / total, 3) if total else 0.0,
            "average_progress": round(
                sum(t.progress for t in self._tasks.values()) / total, 1)
            if total else 0.0,
            "average_evaluation_score": round(sum(scores) / len(scores), 1)
            if scores else None,
            "total_attempts": sum(t.attempt for t in self._tasks.values()),
        }

    # -- bulk operations, workload and reporting ------------------------------
    def bulk_submit(self, instructions, *, priority: int = 0,
                    dedupe: bool = False) -> dict:
        """Submit many instructions; per-item outcomes, never all-or-nothing."""
        submitted, invalid = [], []
        for instruction in instructions or ():
            text = str(instruction or "").strip()
            if not text:
                invalid.append({"instruction": instruction,
                                "error": "instruction is required"})
                continue
            task = self.submit(TaskCreate(instruction=text, priority=priority),
                               dedupe=dedupe)
            submitted.append({"id": str(task.id), "status": task.status.value,
                              "risk": task.risk,
                              "requires_human_approval":
                                  task.requires_human_approval})
        return {"submitted": submitted, "count": len(submitted),
                "invalid": invalid,
                "awaiting_approval": sum(1 for i in submitted
                                         if i["status"] == "awaiting_approval")}
    def approve_all_waiting(self, *, max_risk: str | None = None) -> dict:
        """Approve every waiting task, optionally capped by risk level."""
        order = {"low": 0, "medium": 1, "high": 2, "critical": 3}
        approved, skipped = [], []
        for task in self.list_tasks(TaskStatus.AWAITING_APPROVAL):
            if max_risk is not None and order.get(task.risk, 1) > \
                    order.get(str(max_risk).lower(), 1):
                skipped.append(str(task.id))
            else:
                approved.append(str(self.approve(task.id).id))
        return {"approved": approved, "skipped_over_risk_cap": skipped}
    def retry_all_failed(self) -> dict:
        retried = [str(self.retry(t.id).id)
                   for t in self.list_tasks(TaskStatus.FAILED)]
        return {"retried": retried, "count": len(retried)}
    def cancel_all_active(self, *, status: TaskStatus | None = None) -> dict:
        cancelled = [str(self.cancel(t.id).id) for t in self.list_tasks(status)
                     if is_active(t.status)]
        return {"cancelled": cancelled, "count": len(cancelled)}
    def set_priority(self, task_id: UUID, priority: int):
        """Reprioritize a non-terminal task (clamped to the -10..10 band)."""
        task = self._tasks.get(task_id)
        if task is None:
            return None
        if is_terminal(task.status):
            raise ValueError(f"cannot reprioritize a task that is {task.status.value}")
        task.priority = max(-10, min(10, int(priority)))
        return self._record(task, "priority_changed", f"priority={task.priority}")
    def boost_priority(self, task_id: UUID, delta: int = 1):
        task = self._tasks.get(task_id)
        return None if task is None else self.set_priority(
            task_id, task.priority + int(delta))
    def agent_workload(self) -> dict:
        """Active tasks grouped by the agents their plans would use."""
        workload: dict[str, dict] = {}
        for task in self._tasks.values():
            if not is_active(task.status):
                continue
            for agent in (self._plans.get(task.id) or {}).get("agents") or []:
                entry = workload.setdefault(agent["key"], {
                    "agent": agent["key"], "active_tasks": 0,
                    "awaiting_approval": 0, "task_ids": []})
                entry["active_tasks"] += 1
                entry["task_ids"].append(str(task.id))
                if task.status is TaskStatus.AWAITING_APPROVAL:
                    entry["awaiting_approval"] += 1
        agents = sorted(workload.values(),
                        key=lambda e: (-e["active_tasks"], e["agent"]))
        return {"agents": agents, "busiest": agents[0] if agents else None}
    def intent_counts(self) -> dict:
        counts: dict[str, int] = {}
        for task_plan in self._plans.values():
            for intent in task_plan.get("intent_keys") or []:
                counts[intent] = counts.get(intent, 0) + 1
        return dict(sorted(counts.items(), key=lambda item: -item[1]))
    def duplicates_report(self) -> list[dict]:
        """Active tasks sharing a plan fingerprint (likely duplicates)."""
        groups: dict[str, list[str]] = {}
        for task in self._tasks.values():
            if not is_active(task.status):
                continue
            fingerprint = (self._plans.get(task.id) or {}).get("fingerprint")
            if fingerprint:
                groups.setdefault(fingerprint, []).append(str(task.id))
        return [{"fingerprint": fp, "task_ids": ids, "count": len(ids)}
                for fp, ids in sorted(groups.items()) if len(ids) > 1]
    def aging_report(self, *, now: datetime | None = None,
                     stale_after_hours: float = 24.0) -> dict:
        """How long active tasks have waited; stale ones called out."""
        moment, rows = now or datetime.now(timezone.utc), []
        for task in self._tasks.values():
            if not is_active(task.status):
                continue
            created = task.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            age = round((moment - created).total_seconds() / 3600, 2)
            rows.append({"id": str(task.id), "status": task.status.value,
                         "age_hours": age, "stale": age >= stale_after_hours,
                         "priority": task.priority})
        rows.sort(key=lambda row: -row["age_hours"])
        return {"active": rows, "stale_count": sum(r["stale"] for r in rows),
                "oldest_age_hours": rows[0]["age_hours"] if rows else None}
    def acceptance_status(self, task_id: UUID) -> dict | None:
        """Plan acceptance criteria vs. the recorded result evaluation."""
        task = self._tasks.get(task_id)
        if task is None:
            return None
        evaluation = self._evaluations.get(task_id)
        completed = task.status is TaskStatus.COMPLETED
        return {"id": str(task.id), "status": task.status.value,
                "criteria": (self._plans.get(task_id) or {}).get(
                    "acceptance_criteria") or [],
                "evaluation": evaluation,
                "accepted": bool(completed and evaluation
                                 and evaluation.get("verdict") == "pass"),
                "needs_review": bool(completed and evaluation
                                     and evaluation.get("verdict") != "pass")}
    def task_timeline(self, task_id: UUID) -> dict | None:
        task = self._tasks.get(task_id)
        if task is None:
            return None
        task_plan = self._plans.get(task_id) or {}
        return {"id": str(task.id), "status": task.status.value,
                "attempt": task.attempt, "progress": task.progress,
                "history": list(self._history.get(task_id) or []),
                "phases": [{"id": p.get("id"), "title": p.get("title"),
                            "title_ar": p.get("title_ar"),
                            "agents": p.get("agents"),
                            "parallel": p.get("parallel")}
                           for p in task_plan.get("phases") or []],
                "current_stage": task.stage}
    def search_by_agent(self, agent_key: str) -> list[TaskResponse]:
        wanted = str(agent_key or "").strip().lower()
        return [t for t in self.list_tasks() if wanted in {
            a["key"] for a in (self._plans.get(t.id) or {}).get("agents") or []}]
    def search_by_intent(self, intent: str) -> list[TaskResponse]:
        wanted = str(intent or "").strip().lower()
        return [t for t in self.list_tasks()
                if wanted in ((self._plans.get(t.id) or {}).get("intent_keys") or [])]
    def export_snapshot(self) -> dict:
        """JSON-safe snapshot of tasks, plans and history (for backup)."""
        return {"exported_at": datetime.now(timezone.utc).isoformat(),
                "tasks": [self._sync(t).model_dump(mode="json")
                          for t in self.list_tasks()],
                "plans": {str(i): p for i, p in self._plans.items()},
                "history": {str(i): e for i, e in self._history.items()},
                "stats": self.stats()}
    def summary_ar(self) -> list[str]:
        stats = self.stats()
        lines = [f"إجمالي المهام {stats['total']}، النشطة {stats['active']}، "
                 f"بانتظار الموافقة {stats['awaiting_approval']}، "
                 f"في الانتظار {stats['queued']}.",
                 f"نسبة الإكمال {round(stats['completion_rate'] * 100)}% "
                 f"ونسبة الفشل {round(stats['failure_rate'] * 100)}%."]
        busiest = self.agent_workload()["busiest"]
        if busiest:
            lines.append(f"أكثر وكيل مطلوب: {busiest['agent']} "
                         f"في {busiest['active_tasks']} مهمة نشطة.")
        duplicates = self.duplicates_report()
        if duplicates:
            lines.append(f"تنبيه: {len(duplicates)} مجموعة مهام مكررة نشطة.")
        return lines
orchestrator = Orchestrator()
# --------------------------------------------------------------------------
# Sandbox statement execution.
# --------------------------------------------------------------------------
import ast

from nova_api.services.policy import (
    _EXCEPTION_NAMES,
    MAX_COLLECTION,
    SandboxError,
    _Break,
    _Continue,
    _exception_matches,
    _ExceptionType,
    _ExceptionValue,
    _Return,
    _safe_str,
    _UserError,
    _wrap_exception,
)


class SandboxStatementMixin:
    """Sandbox statement execution. Mixed into the sandbox interpreter."""
    def exec_body(self, body, env):
        result = None
        for stmt in body:
            result = self.exec_stmt(stmt, env)
        return result

    def exec_stmt(self, node, env):
        self.tick()
        if isinstance(node, ast.Expr):
            return self.eval(node.value, env)
        if isinstance(node, ast.Assign):
            value = self.eval(node.value, env)
            for target in node.targets:
                self.assign(target, value, env)
            return value
        if isinstance(node, ast.AnnAssign):
            if node.value is not None:
                value = self.eval(node.value, env)
                self.assign(node.target, value, env)
                return value
            return None
        if isinstance(node, ast.AugAssign):
            return self.exec_aug_assign(node, env)
        if isinstance(node, ast.If):
            branch = node.body if self.eval(node.test, env) else node.orelse
            return self.exec_body(branch, env)
        if isinstance(node, ast.For):
            result = None
            broke = False
            for item in self.iterate_items(self.eval(node.iter, env)):
                self.tick()
                self.assign(node.target, item, env)
                try:
                    result = self.exec_body(node.body, env)
                except _Continue:
                    continue
                except _Break:
                    broke = True
                    break
            if not broke and node.orelse:
                result = self.exec_body(node.orelse, env)
            return result
        if isinstance(node, ast.While):
            result = None
            broke = False
            while self.eval(node.test, env):
                self.tick()
                try:
                    result = self.exec_body(node.body, env)
                except _Continue:
                    continue
                except _Break:
                    broke = True
                    break
            if not broke and node.orelse:
                result = self.exec_body(node.orelse, env)
            return result
        if isinstance(node, ast.FunctionDef):
            function = self.make_function(node, env)
            env[node.name] = function
            return None
        if isinstance(node, ast.Return):
            raise _Return(self.eval(node.value, env) if node.value else None)
        if isinstance(node, ast.Break):
            raise _Break()
        if isinstance(node, ast.Continue):
            raise _Continue()
        if isinstance(node, ast.Pass):
            return None
        if isinstance(node, ast.Try):
            return self.exec_try(node, env)
        if isinstance(node, ast.Assert):
            if not self.eval(node.test, env):
                message = ""
                if node.msg is not None:
                    message = _safe_str(self.eval(node.msg, env))[:500]
                raise _UserError("AssertionError", message)
            return None
        if isinstance(node, ast.Raise):
            raise self.make_raise(node, env)
        if isinstance(node, ast.Delete):
            for target in node.targets:
                self.delete(target, env)
            return None
        raise SandboxError(f"statement not allowed: {type(node).__name__}")

    def exec_try(self, node, env):
        result = None
        try:
            try:
                result = self.exec_body(node.body, env)
            except _UserError as exc:
                handler = None
                for candidate in node.handlers:
                    if candidate.type is None or any(
                            _exception_matches(exc.exc_type, name)
                            for name in self.handler_names(candidate)):
                        handler = candidate
                        break
                if handler is None:
                    raise
                self.tick()
                if handler.name:
                    env[handler.name] = _ExceptionValue(exc.exc_type,
                                                         exc.message)
                self.exception_stack.append(exc)
                try:
                    result = self.exec_body(handler.body, env)
                finally:
                    self.exception_stack.pop()
                    if handler.name:
                        env.pop(handler.name, None)
            else:
                if node.orelse:
                    result = self.exec_body(node.orelse, env)
        finally:
            if node.finalbody:
                self.exec_body(node.finalbody, env)
        return result

    @staticmethod
    def handler_names(handler) -> list[str]:
        if isinstance(handler.type, ast.Name):
            return [handler.type.id]
        return [elt.id for elt in handler.type.elts]

    def make_raise(self, node, env) -> _UserError:
        if node.exc is None:
            if self.exception_stack:
                return self.exception_stack[-1]
            return _UserError("RuntimeError", "No active exception to re-raise")
        if isinstance(node.exc, ast.Call) \
                and isinstance(node.exc.func, ast.Name) \
                and node.exc.func.id in _EXCEPTION_NAMES \
                and node.exc.func.id not in env:
            args, kwargs = self.eval_call_args(node.exc, env)
            if kwargs or len(args) > 1:
                raise _UserError("TypeError",
                                 "exception takes at most one argument")
            message = _safe_str(args[0])[:500] if args else ""
            return _UserError(node.exc.func.id, message)
        value = self.eval(node.exc, env)
        if isinstance(value, _ExceptionValue):
            return _UserError(value.exc_type, value.message)
        if isinstance(value, _ExceptionType):
            return _UserError(value.name, "")
        raise _UserError("TypeError", "exceptions must derive from Exception")

    def delete(self, target, env):
        self.tick()
        if isinstance(target, ast.Name):
            if target.id not in env:
                raise _UserError("NameError", f"name '{target.id}' is not defined")
            del env[target.id]
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self.delete(elt, env)
            return
        if isinstance(target, ast.Subscript):
            container = self.eval(target.value, env)
            key = self.subscript_key(target.slice, env)
            if not isinstance(container, (list, dict)):
                raise _UserError("TypeError",
                                 "item deletion only on list/dict")
            try:
                del container[key]
            except Exception as exc:
                raise _wrap_exception(exc) from exc
            return
        raise SandboxError("delete target not allowed")

    def exec_aug_assign(self, node, env):
        if isinstance(node.target, ast.Name):
            current = self.lookup(node.target.id, env)
            right = self.eval(node.value, env)
            value = self.augmented(node.op, current, right)
            env[node.target.id] = self.check_size(value)
            return value
        if isinstance(node.target, ast.Subscript):
            container = self.eval(node.target.value, env)
            key = self.subscript_key(node.target.slice, env)
            if not isinstance(container, (list, dict)):
                raise _UserError("TypeError",
                                 "item assignment only on list/dict")
            try:
                current = container[key]
            except Exception as exc:
                raise _wrap_exception(exc) from exc
            right = self.eval(node.value, env)
            value = self.augmented(node.op, current, right)
            try:
                container[key] = self.check_size(value)
            except SandboxError:
                raise
            except Exception as exc:
                raise _wrap_exception(exc) from exc
            self.check_size(container)
            return value
        raise SandboxError("assignment target not allowed")

    def augmented(self, op, current, right):
        """In-place semantics for list +=, list *=, set |= and dict |=."""
        if isinstance(op, ast.Add) and isinstance(current, list):
            items = self.materialize(right)
            if len(current) + len(items) > MAX_COLLECTION:
                raise SandboxError("collection too large")
            current.extend(items)
            return self.check_size(current)
        if isinstance(op, ast.Mult) and isinstance(current, list) \
                and isinstance(right, int) and not isinstance(right, bool):
            if right > 0 and len(current) * right > MAX_COLLECTION:
                raise SandboxError("collection too large")
            current *= right
            return self.check_size(current)
        if isinstance(op, ast.BitOr) and isinstance(current, set):
            items = self.materialize(right)
            if len(current) + len(items) > MAX_COLLECTION:
                raise SandboxError("collection too large")
            current.update(items)
            return self.check_size(current)
        if isinstance(op, ast.BitOr) and isinstance(current, dict):
            if not isinstance(right, dict):
                raise _UserError("TypeError", "dict |= needs a dict")
            if len(current) + len(right) > MAX_COLLECTION:
                raise SandboxError("collection too large")
            current.update(right)
            return self.check_size(current)
        return self.apply_binop(op, current, right)

    def assign(self, target, value, env):
        self.tick()
        if isinstance(target, ast.Name):
            env[target.id] = self.check_size(value)
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            values = self.materialize(value, cap=MAX_COLLECTION)
            starred = [i for i, elt in enumerate(target.elts)
                       if isinstance(elt, ast.Starred)]
            if len(starred) > 1:
                raise SandboxError("multiple starred targets are not allowed")
            if not starred:
                if len(values) != len(target.elts):
                    raise _UserError(
                        "ValueError",
                        f"expected {len(target.elts)} values, got {len(values)}")
                pairs = zip(target.elts, values)
                for elt, item in pairs:
                    self.assign(elt, item, env)
                return
            index = starred[0]
            tail = len(target.elts) - index - 1
            if len(values) < len(target.elts) - 1:
                raise _UserError("ValueError", "not enough values to unpack")
            for elt, item in zip(target.elts[:index], values[:index]):
                self.assign(elt, item, env)
            middle = values[index:len(values) - tail if tail else len(values)]
            self.assign(target.elts[index].value, list(middle), env)
            for elt, item in zip(target.elts[index + 1:],
                                 values[len(values) - tail:] if tail else []):
                self.assign(elt, item, env)
            return
        if isinstance(target, ast.Subscript):
            container = self.eval(target.value, env)
            key = self.subscript_key(target.slice, env)
            if not isinstance(container, (list, dict)):
                raise _UserError("TypeError",
                                 "item assignment only on list/dict")
            if isinstance(key, slice) and isinstance(container, list):
                items = self.materialize(value)
                new_length = len(container) - len(container[key]) + len(items)
                if new_length > MAX_COLLECTION:
                    raise SandboxError("collection too large")
                value = items
            try:
                container[key] = self.check_size(value)
            except SandboxError:
                raise
            except Exception as exc:
                raise _wrap_exception(exc) from exc
            self.check_size(container)
            return
        raise SandboxError("assignment target not allowed")
