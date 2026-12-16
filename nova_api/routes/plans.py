"""Planning endpoints: multi-phase plans, agents, capabilities, risk.

``POST /plan`` keeps its original contract (plan + approval/risk fields).
The rest are preview/analysis only -- nothing here executes an external
action or persists state: schedule and dependency views, plan comparison
and validation, capability/team selection, acceptance checklists,
what-if agent removal, batch planning and pipeline-result digests.
"""
from collections import Counter

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from nova_api.agents.definitions import (
    AGENT_BY_KEY,
    AGENTS,
    agent_policy,
    capability_coverage,
    capability_group,
    capability_policy,
    capability_redundancy,
    catalogue,
    catalogue_health,
    catalogue_summary,
    fallback_agents,
    find_agents,
    get_agent,
    grouped_capabilities,
    handoff_chain,
    handoffs_from,
    handoffs_to,
    parallel_compatibility,
    rank_agents,
    risk_rank,
    select_team,
    team_policy,
    workload_estimate,
)
from nova_api.agents.planner import (
    acceptance_checklist,
    blocked_step_indices,
    compare_plans,
    dependency_layers,
    dependency_report,
    detect_intents,
    explain_plan,
    plan,
    plan_fingerprint,
    plan_metrics,
    ready_step_indices,
    schedule_estimate,
    transitive_dependents,
    validate_plan,
)
from nova_api.agents.registry import registry
from nova_api.agents.runtime import (
    criteria_coverage,
    output_digest,
    pipeline_preview,
    stage_timeline,
    summarize_stages,
)
from nova_api.services.approval import assess_instruction
from nova_api.services.orchestrator import Orchestrator
from nova_api.services.policy import assess_instruction_risk

router = APIRouter()
_RISK_LEVELS = ("low", "medium", "high")


class PlanRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)


class PlanCompareRequest(BaseModel):
    before: str = Field(min_length=1, max_length=4000)
    after: str = Field(min_length=1, max_length=4000)


class PlanValidateRequest(BaseModel):
    plan: dict


class TeamRequest(BaseModel):
    capabilities: list[str] = Field(default_factory=list, max_length=40)
    max_agents: int = Field(default=4, ge=1, le=10)
    max_risk_level: str | None = None
    approval_free: bool = False
    parallel_only: bool = False


class BatchPlanRequest(BaseModel):
    instructions: list[str] = Field(min_length=1, max_length=20)


class AcceptanceRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)
    completed_steps: list[int] = Field(default_factory=list, max_length=100)
    failed_steps: list[int] = Field(default_factory=list, max_length=100)


class WhatIfRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)
    exclude_agents: list[str] = Field(default_factory=list, max_length=10)


class PipelineDigestRequest(BaseModel):
    result: dict


class RankRequest(BaseModel):
    required: list[str] = Field(default_factory=list, max_length=40)
    preferred: list[str] = Field(default_factory=list, max_length=40)
    max_risk_level: str | None = None
    approval_free: bool = False
    parallel_only: bool = False


def _clean(instruction: str) -> str:
    text = (instruction or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="instruction is required")
    return text


def _risk_gate(level: str | None) -> str | None:
    if level is not None and level.lower() not in _RISK_LEVELS:
        raise HTTPException(
            status_code=400,
            detail="max_risk_level must be low, medium or high")
    return level.lower() if level else None


def risk_register(result: dict) -> list[dict]:
    """Per-step risk entries with the mitigation the plan applies."""
    register = []
    for step in result.get("steps") or []:
        if step["risk_level"] == "low" and not step["requires_approval"]:
            continue
        register.append({
            "step_index": step["index"], "agent": step["agent"],
            "phase": step["phase"], "risk_level": step["risk_level"],
            "requires_approval": step["requires_approval"],
            "mitigation": ("Explicit human approval before completion."
                           if step["requires_approval"] else
                           "Reviewed by the verification/review phase."),
            "max_attempts": step["max_attempts"],
            "timeout_seconds": step["timeout_seconds"]})
    for hit in result.get("sensitive_hits") or []:
        register.append({
            "step_index": None, "agent": None, "phase": None,
            "risk_level": "high", "requires_approval": True,
            "mitigation": f"Instruction mentions '{hit}'; human approval "
                          "is required for the whole plan.",
            "max_attempts": None, "timeout_seconds": None})
    return register


def plan_overview(result: dict) -> dict:
    """One-screen summary of a plan for dashboards and chat replies."""
    metrics, schedule = plan_metrics(result), schedule_estimate(result)
    return {
        "summary": result.get("summary"),
        "intents": result.get("intent_keys"),
        "agents": [agent["key"] for agent in result.get("agents") or []],
        "risk_level": result.get("risk_level"),
        "requires_approval": result.get("requires_approval"),
        "phase_count": metrics["phase_count"],
        "step_count": metrics["step_count"],
        "parallel_phase_count": metrics["parallel_phase_count"],
        "max_parallel_width": metrics["max_parallel_width"],
        "critical_path": metrics["critical_path"],
        "parallel_timeout_seconds": schedule["parallel_timeout_seconds"],
        "sequential_timeout_seconds": schedule["sequential_timeout_seconds"],
        "fingerprint": result.get("fingerprint"),
        "explain_ar": explain_plan(result),
    }


def agent_card(key: str) -> dict | None:
    """Full card for one agent: policy, groups, fallbacks, handoffs."""
    agent = get_agent(key)
    if agent is None:
        return None
    card = agent.to_dict()
    card["policy"] = agent_policy(agent)
    card["capability_groups"] = sorted(
        {capability_group(cap) or "other" for cap in agent.capabilities})
    card["fallbacks"] = fallback_agents(agent.key)
    card["hands_off_to"] = handoffs_from(agent.key)
    card["receives_from"] = handoffs_to(agent.key)
    card["summary_ar"] = (
        f"{agent.name_ar or agent.name}: مخاطرة {agent.risk_level}، "
        f"{len(agent.capabilities)} قدرة، "
        f"{'يحتاج موافقة بشرية' if agent.requires_approval else 'بدون موافقة'}، "
        f"{'آمن بالتوازي' if agent.parallel_safe else 'يعمل منفردًا'}، "
        f"حتى {agent.max_attempts} محاولات.")
    return card


def search_agents_text(query: str) -> list[dict]:
    """Free-text agent search over names, purposes and capabilities."""
    needle = str(query or "").strip().casefold()
    if not needle:
        return [agent_card(agent.key) for agent in AGENTS]
    results = []
    for agent in AGENTS:
        haystacks = {
            "key": agent.key, "name": agent.name.casefold(),
            "name_ar": agent.name_ar, "purpose": agent.purpose.casefold(),
        }
        matched = [field for field, text in haystacks.items()
                   if needle in text]
        matched += [f"capability:{cap}" for cap in agent.capabilities
                    if needle in cap]
        if matched:
            results.append({"agent": agent.key, "matched_on": matched,
                            "risk_level": agent.risk_level,
                            "requires_approval": agent.requires_approval})
    results.sort(key=lambda item: (-len(item["matched_on"]), item["agent"]))
    return results


def compare_agents(first: str, second: str) -> dict:
    """Side-by-side diff of two catalogue agents."""
    a, b = get_agent(first), get_agent(second)
    if a is None or b is None:
        raise ValueError(f"unknown agent: {first!r} or {second!r}")
    return {
        "agents": [a.key, b.key],
        "shared_capabilities": sorted(
            set(a.capabilities) & set(b.capabilities)),
        "only_first": sorted(set(a.capabilities) - set(b.capabilities)),
        "only_second": sorted(set(b.capabilities) - set(a.capabilities)),
        "risk_levels": [a.risk_level, b.risk_level],
        "safer": (a.key if risk_rank(a.risk_level) < risk_rank(b.risk_level)
                  else b.key if risk_rank(b.risk_level)
                  < risk_rank(a.risk_level) else None),
        "timeout_seconds": [a.timeout_seconds, b.timeout_seconds],
        "max_attempts": [a.max_attempts, b.max_attempts],
        "both_parallel_safe": a.parallel_safe and b.parallel_safe,
        "either_requires_approval":
            a.requires_approval or b.requires_approval,
        "can_hand_off": [edge["agent"] for edge in handoffs_from(a.key)
                         if edge["agent"] == b.key] != [],
    }


def acceptance_report(stages: list[dict], criteria) -> dict:
    """Whether the pipeline output addresses every acceptance criterion."""
    combined = "\n".join(str(stage.get("output") or "") for stage in stages)
    coverage = criteria_coverage(combined, criteria)
    addressed = [item for item in coverage if item["addressed"]]
    return {
        "criteria": coverage,
        "addressed_count": len(addressed),
        "total_criteria": len(coverage),
        "all_addressed": len(addressed) == len(coverage),
        "average_coverage_percent": (
            round(sum(item["coverage_percent"] for item in coverage)
                  / len(coverage)) if coverage else 100),
        "unaddressed": [item["criterion"] for item in coverage
                        if not item["addressed"]],
    }


def summarize_pipeline_result(result: dict) -> dict:
    """Compact Arabic-first digest of a finished pipeline run."""
    stages = result.get("stages") or result.get("agents") or []
    evaluation = result.get("evaluation") or summarize_stages(stages)
    criteria = (result.get("plan") or {}).get("acceptance_criteria") or []
    acceptance = acceptance_report(stages, criteria)
    return {
        "specialists": result.get("specialists") or
                       [stage["key"] for stage in stages[1:-1]],
        "verdict": evaluation.get("verdict"),
        "average_score": evaluation.get("average_score"),
        "weakest_stage": evaluation.get("weakest_stage"),
        "total_attempts": evaluation.get("total_attempts"),
        "retries": evaluation.get("retries"),
        "needs_human_review": evaluation.get("needs_human_review"),
        "acceptance": {
            "addressed": acceptance["addressed_count"],
            "total": acceptance["total_criteria"],
            "all_addressed": acceptance["all_addressed"],
        },
        "stage_digests": [
            {"agent": stage.get("key"),
             **output_digest(stage.get("output") or "", max_lines=3)}
            for stage in stages],
        "timeline": stage_timeline(stages),
        "lines_ar": evaluation.get("lines_ar") or [],
        "external_actions_executed": False,
    }


def validate_pipeline_result(result: dict) -> list[str]:
    """Structural problems in a pipeline result (empty means valid)."""
    errors: list[str] = []
    stages = result.get("stages") or result.get("agents") or []
    if not stages:
        return ["no stages recorded"]
    keys = [stage.get("key") for stage in stages]
    if keys[0] != "brain":
        errors.append("first stage is not brain")
    if keys[-1] != "shadow":
        errors.append("last stage is not shadow")
    for stage in stages:
        if stage.get("key") not in AGENT_BY_KEY:
            errors.append(f"unknown stage agent: {stage.get('key')!r}")
        if not str(stage.get("output") or "").strip():
            errors.append(f"stage {stage.get('key')}: empty output")
        if int(stage.get("attempts") or 0) < 1:
            errors.append(f"stage {stage.get('key')}: attempts < 1")
        evaluation = stage.get("evaluation") or {}
        if evaluation.get("verdict") not in {"pass", "review", "fail"}:
            errors.append(f"stage {stage.get('key')}: bad verdict")
    if result.get("external_actions_executed"):
        errors.append("result claims external actions were executed")
    return errors


@router.post("/plan")
def create_plan(payload: PlanRequest) -> dict:
    decision = assess_instruction(payload.instruction)
    result = plan(payload.instruction)
    result["risk"] = decision.risk.value
    result["requires_human_approval"] = decision.requires_human
    result["approval_reason"] = decision.reason
    risk = assess_instruction_risk(payload.instruction)
    result["risk_level"] = risk["risk_level"]
    result["allowed"] = risk["allowed"]
    result["matched_risk_terms"] = risk["matched_terms"]
    if risk["requires_approval"]:
        result["requires_human_approval"] = True
    result["overview"] = plan_overview(result)
    result["risk_register"] = risk_register(result)
    result["acceptance_checklist"] = acceptance_checklist(result)
    return result


@router.post("/plan/preview")
def plan_preview(payload: PlanRequest) -> dict:
    """Full preview: phases, schedule, dependencies, risk, acceptance."""
    instruction = _clean(payload.instruction)
    result = plan(instruction)
    preview = Orchestrator().preview(instruction)
    return {
        "instruction": instruction,
        "plan": result,
        "overview": plan_overview(result),
        "schedule": schedule_estimate(result),
        "dependency_layers": dependency_layers(result),
        "dependency_report_ar": dependency_report(result),
        "explain_ar": explain_plan(result),
        "risk_register": risk_register(result),
        "acceptance_checklist": acceptance_checklist(result),
        "validation_errors": validate_plan(result),
        "allowed": preview["allowed"],
        "policy_risk": preview["risk"],
        "team_policy": preview["team_policy"],
        "would_require_approval": preview["would_require_approval"],
        "persisted": False,
        "execution_enabled": False,
    }


@router.post("/plan/intents")
def plan_intents(payload: PlanRequest) -> dict:
    instruction = _clean(payload.instruction)
    intents = detect_intents(instruction)
    return {"instruction": instruction, "intents": intents,
            "intent_keys": [item["intent"] for item in intents],
            "fingerprint": plan_fingerprint(instruction),
            "multi_intent": len(intents) > 1}


@router.post("/plan/compare")
def plan_compare(payload: PlanCompareRequest) -> dict:
    before, after = plan(_clean(payload.before)), plan(_clean(payload.after))
    return {"before": plan_overview(before), "after": plan_overview(after),
            "diff": compare_plans(before, after)}


@router.post("/plan/validate")
def plan_validate(payload: PlanValidateRequest) -> dict:
    errors = validate_plan(payload.plan)
    return {"valid": not errors, "errors": errors,
            "metrics": plan_metrics(payload.plan),
            "schedule": schedule_estimate(payload.plan)}


@router.post("/plan/schedule")
def plan_schedule(payload: PlanRequest) -> dict:
    result = plan(_clean(payload.instruction))
    return {"instruction": result["instruction"],
            "schedule": schedule_estimate(result),
            "dependency_layers": dependency_layers(result),
            "dependency_report_ar": dependency_report(result),
            "metrics": plan_metrics(result)}


@router.post("/plan/acceptance")
def plan_acceptance(payload: AcceptanceRequest) -> dict:
    """Checklist + ready/blocked steps for a given completion state."""
    result = plan(_clean(payload.instruction))
    known = {step["index"] for step in result["steps"]}
    completed = sorted(set(payload.completed_steps) & known)
    failed = sorted(set(payload.failed_steps) & known)
    checklist = acceptance_checklist(result, completed)
    return {
        "instruction": result["instruction"],
        "checklist": checklist,
        "satisfied": sum(1 for item in checklist if item["satisfied"]),
        "total_criteria": len(checklist),
        "completed_steps": completed, "failed_steps": failed,
        "ready_steps": ready_step_indices(result, completed),
        "blocked_steps": blocked_step_indices(result, completed, failed),
        "progress_percent": (round(100 * len(completed) / len(known))
                             if known else 100),
    }


@router.post("/plan/what-if")
def plan_what_if(payload: WhatIfRequest) -> dict:
    """Impact of removing agents: orphaned steps and lost capabilities."""
    result = plan(_clean(payload.instruction))
    excluded = {str(key).strip().lower() for key in payload.exclude_agents}
    unknown = sorted(excluded - set(AGENT_BY_KEY))
    removed = [step for step in result["steps"] if step["agent"] in excluded]
    orphaned = sorted({index for step in removed
                       for index in transitive_dependents(
                           result, step["index"])
                       if result["steps"][index]["agent"] not in excluded})
    remaining_agents = [agent["key"] for agent in result["agents"]
                        if agent["key"] not in excluded]
    lost = sorted({cap for step in removed for cap in step["capabilities"]}
                  - {cap for key in remaining_agents
                     for cap in AGENT_BY_KEY[key].capabilities})
    return {
        "instruction": result["instruction"],
        "excluded_agents": sorted(excluded & set(AGENT_BY_KEY)),
        "unknown_agents": unknown,
        "removed_steps": [step["index"] for step in removed],
        "orphaned_steps": orphaned,
        "remaining_agents": remaining_agents,
        "lost_capabilities": lost,
        "still_requires_approval": any(
            step["requires_approval"] for step in result["steps"]
            if step["agent"] not in excluded),
        "viable": not orphaned and not lost,
    }


@router.post("/plan/batch")
def plan_batch(payload: BatchPlanRequest) -> dict:
    """Plan many instructions at once with aggregate risk/agent counts."""
    overviews, invalid = [], []
    for instruction in payload.instructions:
        if not str(instruction or "").strip():
            invalid.append(instruction)
            continue
        overviews.append(plan_overview(plan(str(instruction).strip())))
    risks = Counter(item["risk_level"] for item in overviews)
    agents = Counter(agent for item in overviews for agent in item["agents"])
    intents = Counter(intent for item in overviews
                      for intent in item["intents"] or [])
    return {
        "plans": overviews, "count": len(overviews), "invalid": invalid,
        "by_risk_level": dict(risks),
        "approval_required_count": sum(
            1 for item in overviews if item["requires_approval"]),
        "agents_used": dict(agents.most_common()),
        "intents_used": dict(intents.most_common()),
        "total_steps": sum(item["step_count"] for item in overviews),
        "total_phases": sum(item["phase_count"] for item in overviews),
    }


@router.post("/plan/team")
def plan_team(payload: TeamRequest) -> dict:
    """Smallest team covering the capabilities, under risk/approval caps."""
    max_risk = _risk_gate(payload.max_risk_level)
    team = select_team(payload.capabilities, max_agents=payload.max_agents,
                       max_risk_level=max_risk,
                       approval_free=payload.approval_free,
                       parallel_only=payload.parallel_only)
    return {**team, "team_policy": team_policy(team["team"]),
            "coverage": capability_coverage(payload.capabilities),
            "workload": workload_estimate(team["team"]),
            "parallel_workload": workload_estimate(team["team"],
                                                   parallel=True),
            "parallel_compatibility": parallel_compatibility(team["team"])}


@router.post("/plan/rank-agents")
def plan_rank_agents(payload: RankRequest) -> dict:
    ranked = rank_agents(payload.required, payload.preferred,
                         max_risk_level=_risk_gate(payload.max_risk_level),
                         approval_free=payload.approval_free,
                         parallel_only=payload.parallel_only)
    return {"ranked": ranked, "count": len(ranked),
            "best": ranked[0] if ranked else None}


@router.post("/plan/pipeline-preview")
def plan_pipeline_preview(payload: PlanRequest,
                          max_specialists: int = Query(default=1, ge=1, le=6),
                          ) -> dict:
    return pipeline_preview(_clean(payload.instruction),
                            max_specialists=max_specialists)


@router.post("/plan/pipeline-digest")
def plan_pipeline_digest(payload: PipelineDigestRequest) -> dict:
    errors = validate_pipeline_result(payload.result)
    return {"valid": not errors, "errors": errors,
            "digest": summarize_pipeline_result(payload.result)}


@router.get("/plan/agents")
def plan_agents(capability: str | None = Query(default=None, max_length=60),
                risk_level: str | None = Query(default=None),
                parallel_safe: bool | None = Query(default=None),
                requires_approval: bool | None = Query(default=None),
                search: str | None = Query(default=None, max_length=100),
                ) -> dict:
    if risk_level is not None and risk_level not in _RISK_LEVELS:
        raise HTTPException(status_code=400,
                            detail="risk_level must be low, medium or high")
    if search:
        return {"results": search_agents_text(search),
                "summary": catalogue_summary()}
    agents = find_agents(capability=capability, risk_level=risk_level,
                         parallel_safe=parallel_safe,
                         requires_approval=requires_approval)
    return {"agents": [agent_card(agent.key) for agent in agents],
            "count": len(agents), "summary": catalogue_summary(),
            "health": catalogue_health()}


@router.get("/plan/agents/{key}")
def plan_agent_detail(key: str) -> dict:
    card = agent_card(key)
    if card is None:
        raise HTTPException(status_code=404, detail=f"unknown agent: {key}")
    return {**card, "handoff_chains": handoff_chain(key),
            "registry": (registry.get_by_key(key).to_dict()
                         if registry.get_by_key(key) else None)}


@router.get("/plan/agents/{key}/compare/{other}")
def plan_agent_compare(key: str, other: str) -> dict:
    try:
        return compare_agents(key, other)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/plan/capabilities")
def plan_capabilities() -> dict:
    return {"grouped": grouped_capabilities(),
            "redundancy": capability_redundancy(),
            "catalogue": catalogue()}


@router.get("/plan/capabilities/{capability}")
def plan_capability_detail(capability: str) -> dict:
    policy = capability_policy(capability)
    if not policy["known"]:
        raise HTTPException(status_code=404,
                            detail=f"unknown capability: {capability}")
    return {**policy, "group": capability_group(capability),
            "providers_detail": [agent_card(key)
                                 for key in policy["providers"]]}


@router.get("/plan/registry")
def plan_registry() -> dict:
    """Runtime registry health/capacity beside the static catalogue."""
    return {"summary": registry.summary(), "health": registry.health(),
            "capacity": registry.capacity(),
            "tags": registry.tag_index(),
            "capability_matrix": registry.capability_matrix()}
