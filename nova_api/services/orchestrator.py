from uuid import UUID

from nova_api.schemas.tasks import TaskCreate, TaskResponse, TaskStatus
from nova_api.services.policy import assess_instruction_risk, is_allowed_request


class Orchestrator:
    """Safe initial task intake; real agent workers are added in later phases."""
    def __init__(self) -> None:
        self._tasks: dict[UUID, TaskResponse] = {}

    def submit(self, payload: TaskCreate) -> TaskResponse:
        allowed = is_allowed_request(payload.instruction)
        risk = assess_instruction_risk(payload.instruction)
        if not allowed:
            status = TaskStatus.REJECTED
            message = "Rejected by the initial safety policy."
        elif risk["requires_approval"]:
            status = TaskStatus.AWAITING_APPROVAL
            message = "High-impact request: human approval is required first."
        else:
            status = TaskStatus.QUEUED
            message = "Accepted for planning."
        task = TaskResponse(
            instruction=payload.instruction,
            status=status,
            message=message,
            risk=risk["risk_level"],
            requires_human_approval=bool(risk["requires_approval"]),
            priority=payload.priority,
        )
        self._tasks[task.id] = task
        return task

    def get(self, task_id: UUID) -> TaskResponse | None:
        return self._tasks.get(task_id)

    def list_tasks(self, status: TaskStatus | None = None) -> list[TaskResponse]:
        tasks = list(self._tasks.values())
        if status is not None:
            tasks = [task for task in tasks if task.status == status]
        return sorted(tasks, key=lambda task: (-task.priority, task.created_at))

    def cancel(self, task_id: UUID) -> TaskResponse | None:
        task = self._tasks.get(task_id)
        if task is None or task.status in {
                TaskStatus.COMPLETED, TaskStatus.REJECTED,
                TaskStatus.CANCELLED}:
            return task
        task.status = TaskStatus.CANCELLED
        task.message = "Cancelled before execution."
        return task

    def stats(self) -> dict:
        by_status: dict[str, int] = {}
        for task in self._tasks.values():
            by_status[task.status.value] = by_status.get(task.status.value, 0) + 1
        return {"total": len(self._tasks), "by_status": by_status}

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
