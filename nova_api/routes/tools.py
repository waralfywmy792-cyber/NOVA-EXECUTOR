"""Authenticated Tool Registry endpoints with a full audit trail.

GET /v1/tools lists the registry and accepts q/category/risk/
requires_approval filters, sorting and pagination, plus a summary block,
so the UI can search and group without recomputing semantics. GET
/v1/tools/summary, /categories and /stats return counts only. GET
/v1/tools/recommend ranks tools for a free-text need (Arabic synonyms
included). GET /v1/tools/{name} returns one tool's public contract with
related tools. POST /v1/tools/{name}/run executes safe tools immediately
and turns high-risk tools into a pending human approval; POST
/v1/tools/batch runs up to 20 safe tools in one call and reports
approval-gated items without executing them; POST
/v1/tools/{name}/example/run runs the tool's own documented example.
Every outcome is audited with argument *keys* only, never values, so a
secret passed as an argument cannot land in the audit log.
"""
import re
import time
from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from nova_api.db import get_db
from nova_api.models import Approval, AuditEvent, User
from nova_api.services.approval import new_approval_expiry
from nova_api.services.dependencies import current_user
from nova_api.services.tools import (
    TOOLS,
    ToolApprovalRequired,
    ToolError,
    _check_args,
    list_tools,
    run_tool,
    search_tools,
    tool_categories,
    tool_stats,
)

router = APIRouter()

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_RISKS = {"low", "medium", "high"}


class ToolRunRequest(BaseModel):
    args: dict = Field(default_factory=dict)


class ToolBatchItem(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    args: dict = Field(default_factory=dict)


class ToolBatchRequest(BaseModel):
    items: list[ToolBatchItem] = Field(min_length=1, max_length=20)
    stop_on_error: bool = False


# Arabic words a user might type, mapped to registry vocabulary, so
# "أداة تحويل تاريخ هجري" finds hijri_convert without knowing its name.
_SYNONYMS = {
    "تاريخ": ("date",), "تواريخ": ("date",), "هجري": ("hijri",),
    "عربي": ("arabic",), "عربية": ("arabic",), "حساب": ("calc", "math"),
    "رياضيات": ("math",), "تحويل": ("convert",), "تحقق": ("validate",),
    "نص": ("text",), "بيانات": ("data", "json", "csv"),
    "شبكة": ("subnet", "ip"), "بطاقة": ("card",), "كلمة": ("password", "word"),
    "وقت": ("time", "date"), "عملة": ("finance", "percentage"),
    "فرق": ("diff",), "مقارنة": ("diff", "similarity"),
    "أرقام": ("number", "digits"), "رقم": ("number",),
    "إحصاء": ("descriptive_stats", "statistics", "histogram"),
    "احصاء": ("descriptive_stats", "histogram"),
    "ارتباط": ("correlation",), "متوسط": ("moving_average", "average"),
    "نمو": ("cagr_growth", "growth"), "كلمات": ("extract_keywords",),
    "مفتاحية": ("extract_keywords", "keywords"),
    "مدة": ("duration_format",), "أسبوع": ("week_dates", "week"),
    "تنسيق": ("format_number", "format"), "محور": ("pivot_table",),
    "مخطط": ("json_schema", "schema"), "جدول": ("pivot_table", "table"),
}


def _recommend(query: str, limit: int) -> list[dict]:
    """Rank tools for a free-text need; every point carries its reason."""
    tokens = [token for token in re.split(r"[\s,،/]+", query.casefold())
              if len(token) >= 2]
    expanded: list[str] = []
    for token in tokens:
        expanded.append(token)
        expanded.extend(_SYNONYMS.get(token, ()))
    scored = []
    for tool in list_tools():
        score, reasons = 0, []
        name, description = tool["name"], tool["description"].casefold()
        for token in expanded:
            if token == name:
                score += 50
                reasons.append("exact name match")
            elif token in name:
                score += 20
                reasons.append(f"name contains '{token}'")
            elif token == tool["category"]:
                score += 15
                reasons.append(f"category is {token}")
            elif token in description:
                score += 8
                reasons.append(f"description mentions '{token}'")
            elif token in tool["permission"]:
                score += 4
                reasons.append(f"permission mentions '{token}'")
        if score:
            scored.append({**tool, "score": score,
                           "reasons": sorted(set(reasons))})
    scored.sort(key=lambda item: (-item["score"], item["name"]))
    return scored[:limit]


def _run_batch(items: list[ToolBatchItem], stop_on_error: bool) -> dict:
    """Run safe tools in order; approval-gated items are never executed."""
    results = []
    for index, item in enumerate(items):
        started = time.perf_counter()
        entry: dict = {"index": index, "tool": item.name}
        if not _NAME_RE.match(item.name):
            entry.update({"ok": False, "error": "invalid tool name"})
        else:
            try:
                outcome = run_tool(item.name, item.args, approved=False)
                entry.update({"ok": True, "permission": outcome["permission"],
                              "output": outcome["output"]})
            except ToolApprovalRequired:
                entry.update({"ok": False, "approval_required": True,
                              "error": "requires human approval; "
                                       "run it individually to request one"})
            except ToolError as exc:
                entry.update({"ok": False, "error": str(exc)})
        entry["duration_ms"] = round((time.perf_counter() - started) * 1000, 2)
        results.append(entry)
        if stop_on_error and not entry["ok"]:
            break
    succeeded = sum(1 for entry in results if entry["ok"])
    return {"results": results,
            "summary": {"requested": len(items), "executed": len(results),
                        "succeeded": succeeded,
                        "failed": len(results) - succeeded,
                        "approval_required": sum(
                            1 for entry in results
                            if entry.get("approval_required")),
                        "stopped_early": len(results) < len(items),
                        "total_duration_ms": round(sum(
                            entry["duration_ms"] for entry in results), 2)}}


def _summary(tools: list[dict]) -> dict:
    return {
        "total": len(tools),
        "by_category": dict(sorted(Counter(
            tool["category"] for tool in tools).items())),
        "by_risk": {risk: sum(1 for tool in tools if tool["risk"] == risk)
                    for risk in ("low", "medium", "high")},
        "approval_required": sum(
            1 for tool in tools if tool["requires_approval"]),
        "runs_immediately": sum(
            1 for tool in tools if not tool["requires_approval"]),
    }


def _audit(db: Session, user: User, event_type: str, details: dict) -> None:
    db.add(AuditEvent(user_id=user.id, event_type=event_type, details=details))
    db.commit()


def tool_coverage() -> dict:
    """Category-by-risk matrix and example/permission coverage."""
    matrix: dict[str, dict[str, int]] = {}; permissions: dict[str, int] = {}
    for tool in TOOLS.values():
        row = matrix.setdefault(tool.category, {"low": 0, "medium": 0, "high": 0})
        row[tool.risk] += 1
        permissions[tool.permission] = permissions.get(tool.permission, 0) + 1
    with_examples = sum(1 for tool in TOOLS.values() if tool.examples)
    return {"total": len(TOOLS), "matrix": dict(sorted(matrix.items())),
            "permissions": dict(sorted(permissions.items())),
            "permission_count": len(permissions), "with_examples": with_examples,
            "example_coverage_percent": round(
                with_examples * 100 / len(TOOLS), 2) if TOOLS else 0.0,
            "approval_required": sum(1 for t in TOOLS.values() if t.requires_approval),
            "runs_immediately": sum(1 for t in TOOLS.values()
                                    if not t.requires_approval)}

def related_tools(name: str, limit: int = 8) -> list[dict]:
    """Tools sharing a category or permission family, best first."""
    tool = TOOLS.get(name)
    if tool is None:
        raise ToolError(f"unknown tool: {name}")
    family = tool.permission.rsplit(".", 1)[0]
    scored = []
    for other in TOOLS.values():
        if other.name == name:
            continue
        score = ((2 if other.category == tool.category else 0)
                 + (1 if other.permission.rsplit(".", 1)[0] == family else 0))
        if score:
            scored.append((score, other))
    scored.sort(key=lambda item: (-item[0], item[1].name))
    return [{**other.public(), "relation_score": score}
            for score, other in scored[:max(1, min(limit, 50))]]

def validate_tool_call(name: str, args: dict) -> dict:
    """Dry-run check of a tool call shape without executing it."""
    if not isinstance(name, str) or name not in TOOLS:
        raise ToolError(f"unknown tool: {name}")
    if not isinstance(args, dict):
        raise ToolError("args must be an object")
    _check_args(args)
    tool = TOOLS[name]
    return {"tool": name, "permission": tool.permission,
            "risk": tool.risk, "requires_approval": tool.requires_approval,
            "args_keys": sorted(args), "valid_shape": True,
            "args_types": {key: type(value).__name__
                           for key, value in sorted(args.items())},
            "example_keys": sorted(tool.examples[0]) if tool.examples else []}

_SORTS = {"", "name", "category", "risk"}  # "" keeps registry order
_RISK_ORDER = {"low": 0, "medium": 1, "high": 2}


@router.get("/tools")
def tools(
    q: str = Query(default="", max_length=120),
    category: str = Query(default="", max_length=60),
    risk: str = Query(default="", max_length=10),
    requires_approval: bool | None = Query(default=None),
    sort: str = Query(default="", max_length=10),
    limit: int | None = Query(default=None, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(current_user),
):
    if risk and risk not in _RISKS:
        raise HTTPException(
            status_code=400,
            detail="risk must be one of: low, medium, high")
    if sort not in _SORTS:
        raise HTTPException(
            status_code=400,
            detail="sort must be one of: name, category, risk")
    all_tools = list_tools()
    needle = q.strip().lower()
    selected = [
        tool for tool in all_tools
        if (not needle or needle in " ".join((
            tool["name"], tool["description"], tool["category"],
            tool["permission"], tool["risk"])).lower())
        and (not category or tool["category"] == category)
        and (not risk or tool["risk"] == risk)
        and (requires_approval is None
             or tool["requires_approval"] is requires_approval)
    ]
    if sort == "name":
        selected.sort(key=lambda tool: tool["name"])
    elif sort == "category":
        selected.sort(key=lambda tool: (tool["category"], tool["name"]))
    else:
        selected.sort(key=lambda tool: (_RISK_ORDER[tool["risk"]],
                                        tool["name"]))
    total_matching = len(selected)
    page = selected[offset:offset + limit] if limit else selected[offset:]
    return {
        "tools": page,
        "count": len(page),
        "total_matching": total_matching,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(page) < total_matching,
        "summary": _summary(all_tools),
        "filters": {"q": q, "category": category, "risk": risk,
                    "requires_approval": requires_approval, "sort": sort},
    }


@router.get("/tools/summary")
def tools_summary(user: User = Depends(current_user)):
    return {"summary": _summary(list_tools())}


@router.get("/tools/categories")
def tools_categories(user: User = Depends(current_user)):
    categories = tool_categories()
    return {"categories": categories, "count": len(categories),
            "total_tools": sum(entry["tools"] for entry in categories)}


@router.get("/tools/stats")
def tools_stats(user: User = Depends(current_user)):
    return {"stats": tool_stats()}


@router.get("/tools/recommend")
def tools_recommend(
    q: str = Query(min_length=2, max_length=200),
    limit: int = Query(default=5, ge=1, le=20),
    user: User = Depends(current_user),
):
    recommendations = _recommend(q, limit)
    return {"query": q, "recommendations": recommendations,
            "count": len(recommendations)}


@router.get("/tools/search")
def tools_search(
    q: str = Query(default="", max_length=120),
    category: str = Query(default="", max_length=60),
    risk: str = Query(default="", max_length=10),
    requires_approval: bool | None = Query(default=None),
    user: User = Depends(current_user),
):
    if risk and risk not in _RISKS:
        raise HTTPException(
            status_code=400,
            detail="risk must be one of: low, medium, high")
    found = search_tools(q, category=category or None, risk=risk or None,
                         approval=requires_approval)
    return {"tools": found, "count": len(found)}


@router.post("/tools/batch")
def tools_batch(
    payload: ToolBatchRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    outcome = _run_batch(payload.items, payload.stop_on_error)
    _audit(db, user, "tool.batch_executed", {
        "tools": [item.name[:64] for item in payload.items],
        "args_keys": [sorted(item.args)[:30] for item in payload.items],
        **outcome["summary"],
    })
    return outcome


@router.post("/tools/{name}/example/run")
def tool_example_run(
    name: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Run the tool's documented example so users see a real result shape."""
    tool = next((t for t in list_tools() if t["name"] == name), None)
    if tool is None:
        raise HTTPException(status_code=404, detail=f"unknown tool: {name}")
    if tool["requires_approval"]:
        raise HTTPException(status_code=403, detail={
            "message": f"tool {name} requires human approval; "
                       "its example is not run automatically",
            "approval_required": True,
            "example_args": tool["examples"][0] if tool["examples"] else {},
        })
    example = dict(tool["examples"][0]) if tool["examples"] else {}
    started = time.perf_counter()
    try:
        result = run_tool(name, example, approved=False)
    except ToolError as exc:  # a broken example is a registry bug; surface it
        _audit(db, user, "tool.example_failed",
               {"tool": name, "error": str(exc)})
        raise HTTPException(status_code=500,
                            detail=f"example for {name} failed: {exc}") from exc
    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    _audit(db, user, "tool.example_executed",
           {"tool": name, "duration_ms": duration_ms})
    return {**result, "example_args": example, "duration_ms": duration_ms}


class ToolChainStep(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    args: dict = Field(default_factory=dict)


class ToolChainRequest(BaseModel):
    steps: list[ToolChainStep] = Field(min_length=1, max_length=10)
    stop_on_error: bool = True


class ToolValidateRequest(BaseModel):
    items: list[ToolBatchItem] = Field(min_length=1, max_length=20)


class ToolBenchmarkRequest(BaseModel):
    iterations: int = Field(default=10, ge=1, le=50)


def _resolve_chain_args(args: dict, outputs: list[dict]) -> dict:
    """Replace ``{"$from": "0.field"}`` placeholders with prior outputs.

    Only a whole-value placeholder is resolved, and only into an
    earlier step's output, so a chain can never reach outside its
    own results or smuggle a reference into a nested structure.
    """
    resolved = {}
    for key, value in args.items():
        if isinstance(value, dict) and set(value) == {"$from"}:
            reference = str(value["$from"])
            index_text, _, field = reference.partition(".")
            if not index_text.isdigit() or not field:
                raise ToolError(f"invalid $from reference: {reference}")
            index = int(index_text)
            if index >= len(outputs):
                raise ToolError(f"$from step {index} has not run yet")
            output = outputs[index]
            for part in field.split("."):
                if not isinstance(output, dict) or part not in output:
                    raise ToolError(f"$from field not found: {reference}")
                output = output[part]
            resolved[key] = output
        else:
            resolved[key] = value
    return resolved


def _run_chain(steps: list[ToolChainStep], stop_on_error: bool) -> dict:
    """Run safe tools in sequence, feeding outputs forward."""
    results: list[dict] = []
    outputs: list[dict] = []
    for index, step in enumerate(steps):
        started = time.perf_counter()
        entry: dict = {"index": index, "tool": step.name}
        if not _NAME_RE.match(step.name):
            entry.update({"ok": False, "error": "invalid tool name"})
            outputs.append({})
        else:
            try:
                args = _resolve_chain_args(step.args, outputs)
                outcome = run_tool(step.name, args, approved=False)
                entry.update({"ok": True, "permission": outcome["permission"],
                              "output": outcome["output"]})
                outputs.append(outcome["output"])
            except ToolApprovalRequired:
                entry.update({"ok": False, "approval_required": True,
                              "error": "requires human approval; "
                                       "chains never execute gated tools"})
                outputs.append({})
            except ToolError as exc:
                entry.update({"ok": False, "error": str(exc)})
                outputs.append({})
        entry["duration_ms"] = round((time.perf_counter() - started) * 1000, 2)
        results.append(entry)
        if stop_on_error and not entry["ok"]:
            break
    succeeded = sum(1 for entry in results if entry["ok"])
    return {"results": results,
            "final_output": results[-1].get("output") if results else None,
            "summary": {"requested": len(steps), "executed": len(results),
                        "succeeded": succeeded,
                        "failed": len(results) - succeeded,
                        "approval_required": sum(
                            1 for entry in results
                            if entry.get("approval_required")),
                        "stopped_early": len(results) < len(steps),
                        "total_duration_ms": round(sum(
                            entry["duration_ms"] for entry in results), 2)}}


@router.post("/tools/chain")
def tools_chain(payload: ToolChainRequest,
                user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    """Pipeline safe tools, e.g. extract keywords then count them."""
    outcome = _run_chain(payload.steps, payload.stop_on_error)
    _audit(db, user, "tool.chain_executed", {
        "tools": [step.name[:64] for step in payload.steps],
        "args_keys": [sorted(step.args)[:30] for step in payload.steps],
        **outcome["summary"],
    })
    return outcome


@router.post("/tools/validate")
def tools_validate(payload: ToolValidateRequest,
                   user: User = Depends(current_user)):
    """Dry-run shape check for a batch; nothing is executed."""
    results = []
    for index, item in enumerate(payload.items):
        entry: dict = {"index": index, "tool": item.name}
        try:
            entry.update({"ok": True, **validate_tool_call(item.name,
                                                           item.args)})
        except ToolError as exc:
            entry.update({"ok": False, "error": str(exc)})
        results.append(entry)
    valid = sum(1 for entry in results if entry["ok"])
    return {"results": results,
            "summary": {"requested": len(payload.items), "valid": valid,
                        "invalid": len(results) - valid,
                        "approval_required": sum(
                            1 for entry in results
                            if entry.get("requires_approval"))}}


@router.get("/tools/coverage")
def tools_coverage(user: User = Depends(current_user)):
    """Category-by-risk matrix plus example/permission coverage."""
    return {"coverage": tool_coverage()}


@router.get("/tools/permissions")
def tools_permissions(user: User = Depends(current_user)):
    """Every permission with the tools that need it and their risks."""
    grouped: dict[str, dict] = {}
    for tool in list_tools():
        entry = grouped.setdefault(tool["permission"], {
            "permission": tool["permission"], "tools": [],
            "by_risk": {"low": 0, "medium": 0, "high": 0},
            "approval_required": 0})
        entry["tools"].append(tool["name"])
        entry["by_risk"][tool["risk"]] += 1
        entry["approval_required"] += bool(tool["requires_approval"])
    permissions = [grouped[name] for name in sorted(grouped)]
    for entry in permissions:
        entry["tools"].sort()
        entry["count"] = len(entry["tools"])
    return {"permissions": permissions, "count": len(permissions),
            "total_tools": sum(entry["count"] for entry in permissions)}


@router.get("/tools/audit-summary")
def tools_audit_summary(limit: int = Query(default=200, ge=1, le=1000),
                        user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    """The caller's own recent tool activity, counts only.

    Argument values are never stored in the audit trail, so this
    summary can only ever show tool names, outcomes and timings.
    """
    events = (db.query(AuditEvent)
              .filter(AuditEvent.user_id == user.id,
                      AuditEvent.event_type.like("tool.%"))
              .order_by(AuditEvent.id.desc()).limit(limit).all())
    by_event: Counter = Counter()
    by_tool: Counter = Counter()
    durations = []
    for event in events:
        by_event[event.event_type] += 1
        details = event.details or {}
        names = details.get("tools") or (
            [details["tool"]] if details.get("tool") else [])
        by_tool.update(str(name) for name in names)
        if isinstance(details.get("duration_ms"), (int, float)):
            durations.append(float(details["duration_ms"]))
    return {
        "events_considered": len(events),
        "by_event": dict(sorted(by_event.items())),
        "by_tool": [{"tool": name, "count": count}
                    for name, count in by_tool.most_common(20)],
        "executed": by_event.get("tool.executed", 0),
        "failed": by_event.get("tool.failed", 0),
        "approval_required": by_event.get("tool.approval_required", 0),
        "average_duration_ms": (round(sum(durations) / len(durations), 2)
                                if durations else None),
        "last_event_at": (events[0].created_at.isoformat()
                          if events and events[0].created_at else None),
    }


@router.get("/tools/categories/{category}")
def tools_in_category(category: str,
                      user: User = Depends(current_user)):
    """All tools in one category with its risk/approval summary."""
    selected = [tool for tool in list_tools()
                if tool["category"] == category]
    if not selected:
        raise HTTPException(status_code=404,
                            detail=f"unknown category: {category}")
    return {"category": category, "tools": selected,
            "count": len(selected), "summary": _summary(selected)}


@router.get("/tools/{name}/related")
def tool_related(name: str,
                 limit: int = Query(default=8, ge=1, le=50),
                 user: User = Depends(current_user)):
    try:
        related = related_tools(name, limit=limit)
    except ToolError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"tool": name, "related_tools": related,
            "count": len(related)}


@router.post("/tools/{name}/benchmark")
def tool_benchmark(name: str, payload: ToolBenchmarkRequest,
                   user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    """Time a safe tool's documented example over N iterations."""
    tool = next((t for t in list_tools() if t["name"] == name), None)
    if tool is None:
        raise HTTPException(status_code=404, detail=f"unknown tool: {name}")
    if tool["requires_approval"]:
        raise HTTPException(status_code=403, detail={
            "message": f"tool {name} requires human approval; "
                       "it is never benchmarked automatically",
            "approval_required": True})
    example = dict(tool["examples"][0]) if tool["examples"] else {}
    durations = []
    for _ in range(payload.iterations):
        started = time.perf_counter()
        try:
            run_tool(name, dict(example), approved=False)
        except ToolError as exc:
            raise HTTPException(
                status_code=500,
                detail=f"example for {name} failed: {exc}") from exc
        durations.append((time.perf_counter() - started) * 1000)
    ordered = sorted(durations)
    result = {
        "tool": name, "iterations": payload.iterations,
        "example_args": example,
        "min_ms": round(ordered[0], 3), "max_ms": round(ordered[-1], 3),
        "average_ms": round(sum(durations) / len(durations), 3),
        "median_ms": round(ordered[len(ordered) // 2], 3),
        "total_ms": round(sum(durations), 3),
    }
    _audit(db, user, "tool.benchmarked",
           {"tool": name, "iterations": payload.iterations,
            "average_ms": result["average_ms"]})
    return result


@router.get("/tools/{name}")
def tool_detail(name: str, user: User = Depends(current_user)):
    all_tools = list_tools()
    for tool in all_tools:
        if tool["name"] == name:
            related = [other["name"] for other in all_tools
                       if other["category"] == tool["category"]
                       and other["name"] != name]
            return {"tool": tool, "related_tools": related,
                    "example_args": tool["examples"][0]
                    if tool["examples"] else {}}
    raise HTTPException(status_code=404, detail=f"unknown tool: {name}")


@router.post("/tools/{name}/run")
def run(
    name: str,
    payload: ToolRunRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    if not _NAME_RE.match(name):
        _audit(db, user, "tool.failed",
               {"tool": name[:80], "error": "invalid tool name"})
        raise HTTPException(status_code=400, detail="invalid tool name")
    started = time.perf_counter()
    try:
        result = run_tool(name, payload.args, approved=False)
    except ToolApprovalRequired as exc:
        approval = Approval(
            user_id=user.id, kind="tool", tool_name=name,
            tool_args=payload.args,
            reason=f"High-risk tool {name} requires explicit human approval.",
            expires_at=new_approval_expiry(),
        )
        db.add(approval)
        db.flush()
        _audit(db, user, "tool.approval_required", {
            "tool": name, "approval_id": approval.id,
            "args_keys": sorted(payload.args)[:30],
        })
        raise HTTPException(status_code=403, detail={
            "message": str(exc),
            "approval_id": approval.id,
            "expires_at": approval.expires_at.isoformat(),
            "execute_via": f"/v1/approvals/{approval.id}/execute",
        }) from exc
    except ToolError as exc:
        _audit(db, user, "tool.failed", {
            "tool": name, "error": str(exc),
            "args_keys": sorted(payload.args)[:30],
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        })
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    _audit(db, user, "tool.executed", {
        "tool": name, "permission": result["permission"],
        "args_keys": sorted(payload.args)[:30],
        "duration_ms": duration_ms,
    })
    return {**result, "duration_ms": duration_ms}
