"""Canonical NOVA specialist-agent catalogue.

Roles are planning/tracking definitions, not autonomous workers: ``enabled``
stays False until a real worker backs the role.  Beyond key/name/purpose each
agent now carries machine-readable metadata the planner and dispatcher rely
on: what it can do (``capabilities``), how risky its work is
(``risk_level``), whether a human must approve before its step may complete
(``requires_approval``), whether it may run beside other steps
(``parallel_safe``), and its retry/timeout budget.
"""
from __future__ import annotations

from dataclasses import dataclass, field

RISK_LEVELS = ("low", "medium", "high")
_RISK_RANK = {name: rank for rank, name in enumerate(RISK_LEVELS)}


def risk_rank(level: str) -> int:
    """Numeric rank of a risk level; unknown levels rank as medium."""
    return _RISK_RANK.get(str(level).lower(), 1)


def max_risk(levels) -> str:
    """Highest risk level in ``levels`` (``low`` when empty)."""
    levels = [str(level).lower() for level in levels if level]
    if not levels:
        return "low"
    return max(levels, key=risk_rank)


@dataclass(frozen=True)
class AgentDefinition:
    key: str
    name: str
    purpose: str
    enabled: bool = False
    # --- capability / risk metadata (all optional, backward compatible) ---
    name_ar: str = ""
    capabilities: tuple[str, ...] = field(default_factory=tuple)
    risk_level: str = "low"
    requires_approval: bool = False
    parallel_safe: bool = True
    max_retries: int = 2
    timeout_seconds: int = 300
    inputs: tuple[str, ...] = field(default_factory=tuple)
    outputs: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.key or self.key != self.key.strip().lower() \
                or not all(ch.isalnum() or ch == "_" for ch in self.key):
            raise ValueError(f"agent key must be a lowercase slug: {self.key!r}")
        if not self.name.strip() or not self.purpose.strip():
            raise ValueError("agent name and purpose are required")
        for field_name in ("capabilities", "inputs", "outputs"):
            values = getattr(self, field_name)
            cleaned = tuple(str(v).strip().lower() for v in values if str(v).strip())
            if len(cleaned) != len(set(cleaned)):
                raise ValueError(f"duplicate {field_name} for agent {self.key!r}")
            object.__setattr__(self, field_name, cleaned)
        if self.risk_level not in RISK_LEVELS:
            raise ValueError(f"unknown risk_level: {self.risk_level!r}")
        if self.max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be > 0")
        # High-risk work must never slip through without a human gate.
        if self.risk_level == "high" and not self.requires_approval:
            object.__setattr__(self, "requires_approval", True)

    @property
    def max_attempts(self) -> int:
        """First try plus the configured retries."""
        return 1 + self.max_retries

    def has_capability(self, capability: str) -> bool:
        return capability.strip().lower() in self.capabilities

    def has_all_capabilities(self, capabilities) -> bool:
        return all(self.has_capability(cap) for cap in capabilities)

    def retry_policy(self) -> dict:
        """Retry/timeout budget as the dispatcher should apply it."""
        return {
            "max_retries": self.max_retries,
            "max_attempts": self.max_attempts,
            "timeout_seconds": self.timeout_seconds,
            # Worst case wall-clock if every attempt burns its full timeout.
            "worst_case_seconds": self.max_attempts * self.timeout_seconds,
        }

    def risk_at_least(self, level: str) -> bool:
        return risk_rank(self.risk_level) >= risk_rank(level)

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "name": self.name,
            "name_ar": self.name_ar,
            "purpose": self.purpose,
            "enabled": self.enabled,
            "capabilities": list(self.capabilities),
            "risk_level": self.risk_level,
            "requires_approval": self.requires_approval,
            "parallel_safe": self.parallel_safe,
            "max_retries": self.max_retries,
            "max_attempts": self.max_attempts,
            "timeout_seconds": self.timeout_seconds,
            "inputs": list(self.inputs),
            "outputs": list(self.outputs),
            "retry_policy": self.retry_policy(),
        }


AGENTS = (
    AgentDefinition(
        "brain", "NOVA BRAIN",
        "Understand requests and coordinate specialist agents.",
        name_ar="العقل المنسّق",
        capabilities=("planning", "coordination", "intent_detection",
                      "summarization"),
        risk_level="low", parallel_safe=False, max_retries=1,
        timeout_seconds=120,
        inputs=("instruction",), outputs=("plan", "acceptance_criteria"),
    ),
    AgentDefinition(
        "research", "RESEARCH",
        "Collect and compare information from approved sources.",
        name_ar="الباحث",
        capabilities=("web_research", "source_comparison", "fact_checking"),
        risk_level="low", parallel_safe=True, max_retries=2,
        timeout_seconds=600,
        inputs=("question", "sources"), outputs=("findings", "citations"),
    ),
    AgentDefinition(
        "coder", "CODER",
        "Create, review, and explain code changes.",
        name_ar="المبرمج",
        capabilities=("code_writing", "code_review", "debugging",
                      "refactoring"),
        risk_level="medium", parallel_safe=False, max_retries=2,
        timeout_seconds=900,
        inputs=("instruction", "codebase"), outputs=("code_changes", "notes"),
    ),
    AgentDefinition(
        "security", "SECURITY",
        "Review risks and enforce security policy.",
        name_ar="الأمن",
        capabilities=("risk_review", "policy_check", "secret_scanning",
                      "permission_audit"),
        risk_level="medium", parallel_safe=True, max_retries=1,
        timeout_seconds=300,
        inputs=("plan", "code_changes"), outputs=("risk_report", "verdict"),
    ),
    AgentDefinition(
        "executor", "EXECUTOR",
        "Run approved actions inside isolated workers.",
        name_ar="المنفّذ",
        capabilities=("command_execution", "file_operations",
                      "api_calls"),
        risk_level="high", requires_approval=True, parallel_safe=False,
        max_retries=1, timeout_seconds=600,
        inputs=("approved_action",), outputs=("execution_result", "logs"),
    ),
    AgentDefinition(
        "browser", "BROWSER",
        "Navigate approved websites and workflows.",
        name_ar="المتصفح",
        capabilities=("web_navigation", "form_filling", "booking",
                      "page_extraction"),
        risk_level="high", requires_approval=True, parallel_safe=False,
        max_retries=2, timeout_seconds=600,
        inputs=("url", "workflow"), outputs=("page_result", "confirmation"),
    ),
    AgentDefinition(
        "analyst", "ANALYST",
        "Analyze data and produce structured findings.",
        name_ar="المحلل",
        capabilities=("data_analysis", "summarization", "reporting",
                      "comparison"),
        risk_level="low", parallel_safe=True, max_retries=2,
        timeout_seconds=600,
        inputs=("data", "findings"), outputs=("analysis", "report"),
    ),
    AgentDefinition(
        "tester", "TESTER",
        "Run tests and verify outputs.",
        name_ar="المختبِر",
        capabilities=("test_writing", "test_running", "verification",
                      "regression_check"),
        risk_level="low", parallel_safe=True, max_retries=2,
        timeout_seconds=900,
        inputs=("code_changes", "acceptance_criteria"),
        outputs=("test_results", "verdict"),
    ),
    AgentDefinition(
        "shadow", "SHADOW",
        "Independently review proposed plans and results.",
        name_ar="المراجع المستقل",
        capabilities=("independent_review", "risk_review",
                      "assumption_checking"),
        risk_level="low", parallel_safe=True, max_retries=1,
        timeout_seconds=300,
        inputs=("plan", "result"), outputs=("review", "objections"),
    ),
    AgentDefinition(
        "simulator", "SIMULATOR",
        "Preview effects before execution.",
        name_ar="المحاكي",
        capabilities=("dry_run", "impact_preview", "scenario_testing"),
        risk_level="low", parallel_safe=True, max_retries=2,
        timeout_seconds=300,
        inputs=("proposed_action",), outputs=("preview", "side_effects"),
    ),
)

AGENT_BY_KEY = {agent.key: agent for agent in AGENTS}


def get_agent(key: str) -> AgentDefinition | None:
    return AGENT_BY_KEY.get(str(key).strip().lower())


def agents_by_capability(capability: str) -> list[AgentDefinition]:
    return [agent for agent in AGENTS if agent.has_capability(capability)]


def agents_by_risk(level: str) -> list[AgentDefinition]:
    level = str(level).lower()
    if level not in RISK_LEVELS:
        raise ValueError(f"unknown risk_level: {level!r}")
    return [agent for agent in AGENTS if agent.risk_level == level]


def approval_required_agents() -> list[AgentDefinition]:
    return [agent for agent in AGENTS if agent.requires_approval]


def catalogue() -> dict:
    """Serializable catalogue for API responses."""
    return {
        "agents": [agent.to_dict() for agent in AGENTS],
        "risk_levels": list(RISK_LEVELS),
        "capabilities": sorted(
            {cap for agent in AGENTS for cap in agent.capabilities}
        ),
        "approval_required": [a.key for a in approval_required_agents()],
        "summary": catalogue_summary(),
    }


def parallel_safe_agents() -> list[AgentDefinition]:
    return [agent for agent in AGENTS if agent.parallel_safe]


def find_agents(*, capability: str | None = None,
                capabilities=(), risk_level: str | None = None,
                max_risk_level: str | None = None,
                requires_approval: bool | None = None,
                parallel_safe: bool | None = None,
                enabled: bool | None = None) -> list[AgentDefinition]:
    """Catalogue search combining every metadata filter (AND semantics)."""
    wanted = list(capabilities) + ([capability] if capability else [])
    if risk_level is not None and risk_level.lower() not in RISK_LEVELS:
        raise ValueError(f"unknown risk_level: {risk_level!r}")
    if max_risk_level is not None and max_risk_level.lower() not in RISK_LEVELS:
        raise ValueError(f"unknown risk_level: {max_risk_level!r}")
    result = []
    for agent in AGENTS:
        if wanted and not agent.has_all_capabilities(wanted):
            continue
        if risk_level is not None and agent.risk_level != risk_level.lower():
            continue
        if max_risk_level is not None and \
                risk_rank(agent.risk_level) > risk_rank(max_risk_level):
            continue
        if requires_approval is not None and \
                agent.requires_approval is not requires_approval:
            continue
        if parallel_safe is not None and agent.parallel_safe is not parallel_safe:
            continue
        if enabled is not None and agent.enabled is not enabled:
            continue
        result.append(agent)
    return result


def capability_index() -> dict[str, list[str]]:
    """Capability -> agent keys providing it, catalogue order preserved."""
    index: dict[str, list[str]] = {}
    for agent in AGENTS:
        for capability in agent.capabilities:
            index.setdefault(capability, []).append(agent.key)
    return dict(sorted(index.items()))


def shared_capabilities() -> dict[str, list[str]]:
    """Capabilities more than one agent can cover (fallback options)."""
    return {cap: keys for cap, keys in capability_index().items()
            if len(keys) > 1}


def agent_retry_budget(key: str) -> dict | None:
    agent = get_agent(key)
    return agent.retry_policy() if agent else None


def validate_catalogue(agents=AGENTS) -> list[str]:
    """Structural problems in a catalogue (empty list means valid)."""
    errors: list[str] = []
    keys = [agent.key for agent in agents]
    if len(keys) != len(set(keys)):
        errors.append("duplicate agent keys")
    for agent in agents:
        if agent.risk_level == "high" and not agent.requires_approval:
            errors.append(f"{agent.key}: high risk without approval gate")
        if not agent.capabilities:
            errors.append(f"{agent.key}: no capabilities declared")
        if not agent.inputs or not agent.outputs:
            errors.append(f"{agent.key}: inputs/outputs not declared")
        if agent.parallel_safe and agent.risk_level == "high":
            errors.append(f"{agent.key}: high-risk agent marked parallel-safe")
    return errors


def catalogue_summary() -> dict:
    """Counts and budgets for dashboards; no per-agent bodies."""
    by_risk = {level: len(agents_by_risk(level)) for level in RISK_LEVELS}
    return {
        "total_agents": len(AGENTS),
        "enabled_agents": sum(1 for agent in AGENTS if agent.enabled),
        "by_risk": by_risk,
        "approval_required": [a.key for a in approval_required_agents()],
        "parallel_safe": [a.key for a in parallel_safe_agents()],
        "capabilities": sorted(capability_index()),
        "shared_capabilities": shared_capabilities(),
        "total_timeout_budget_seconds": sum(
            a.timeout_seconds for a in AGENTS),
        "max_worst_case_seconds": max(
            (a.retry_policy()["worst_case_seconds"] for a in AGENTS),
            default=0),
        "valid": not validate_catalogue(),
    }


# ---------------------------------------------------------------------------
# Capability policies, ranking and team selection.
#
# A capability can be sensitive even when the agent carrying it is only
# medium risk overall (for example ``api_calls``).  The policy table is the
# single place that says so; ranking/team selection below consult it so a
# caller asking for "no approval needed" never silently receives an agent
# whose capability requires a human gate.
# ---------------------------------------------------------------------------

CAPABILITY_POLICIES: dict[str, dict] = {
    "command_execution": {"risk_level": "high", "requires_approval": True,
                          "reason": "Runs commands on a worker."},
    "file_operations": {"risk_level": "high", "requires_approval": True,
                        "reason": "Creates, moves or deletes files."},
    "api_calls": {"risk_level": "medium", "requires_approval": True,
                  "reason": "Calls external services as the user."},
    "booking": {"risk_level": "high", "requires_approval": True,
                "reason": "Commits the user to a reservation or purchase."},
    "form_filling": {"risk_level": "high", "requires_approval": True,
                     "reason": "Submits personal data to a website."},
    "web_navigation": {"risk_level": "medium", "requires_approval": False,
                       "reason": "Reads pages; submissions stay gated."},
    "code_writing": {"risk_level": "medium", "requires_approval": False,
                     "reason": "Produces a diff a human can review."},
    "secret_scanning": {"risk_level": "medium", "requires_approval": False,
                        "reason": "Reads code looking for leaked secrets."},
}
_DEFAULT_CAPABILITY_POLICY = {"risk_level": "low", "requires_approval": False,
                              "reason": "Read-only analysis capability."}


def normalize_capabilities(capabilities) -> tuple[str, ...]:
    """Lower-cased, de-duplicated capability names, order preserved."""
    seen: list[str] = []
    for capability in capabilities or ():
        name = str(capability).strip().lower()
        if name and name not in seen:
            seen.append(name)
    return tuple(seen)


def capability_policy(capability: str) -> dict:
    """Policy for one capability (a copy; mutating it is harmless)."""
    name = str(capability).strip().lower()
    policy = dict(CAPABILITY_POLICIES.get(name, _DEFAULT_CAPABILITY_POLICY))
    policy["capability"] = name
    policy["known"] = name in capability_index()
    policy["providers"] = capability_index().get(name, [])
    return policy


def capability_risk(capability: str) -> str:
    return capability_policy(capability)["risk_level"]


def agent_policy(agent: AgentDefinition) -> dict:
    """Effective policy: agent risk raised by its sensitive capabilities."""
    policies = [capability_policy(cap) for cap in agent.capabilities]
    gated = [p["capability"] for p in policies if p["requires_approval"]]
    return {
        "agent": agent.key,
        "risk_level": max_risk([agent.risk_level]
                               + [p["risk_level"] for p in policies]),
        "declared_risk_level": agent.risk_level,
        "requires_approval": bool(agent.requires_approval or gated),
        "approval_capabilities": gated,
        "parallel_safe": agent.parallel_safe,
        "max_attempts": agent.max_attempts,
        "timeout_seconds": agent.timeout_seconds,
        "worst_case_seconds": agent.retry_policy()["worst_case_seconds"],
    }


def missing_capabilities(agent: AgentDefinition, required) -> list[str]:
    return [cap for cap in normalize_capabilities(required)
            if not agent.has_capability(cap)]


def agent_match(agent: AgentDefinition, required=(), preferred=()) -> dict:
    """Explainable match score of ``agent`` against wanted capabilities.

    Required coverage dominates (100 points split evenly); each preferred
    capability adds 10, approval gating costs 15 and each risk rank above
    low costs 5, so ties break toward the safer, simpler agent.
    """
    required = normalize_capabilities(required)
    preferred = normalize_capabilities(preferred)
    covered = [cap for cap in required if agent.has_capability(cap)]
    bonus = [cap for cap in preferred if agent.has_capability(cap)]
    score = (100.0 * len(covered) / len(required)) if required else 0.0
    score += 10.0 * len(bonus)
    policy = agent_policy(agent)
    if policy["requires_approval"]:
        score -= 15.0
    score -= 5.0 * risk_rank(policy["risk_level"])
    return {
        "agent": agent.key,
        "score": round(score, 2),
        "covered": covered,
        "missing": [cap for cap in required if cap not in covered],
        "preferred_covered": bonus,
        "coverage_percent": (round(100 * len(covered) / len(required))
                             if required else 100),
        "risk_level": policy["risk_level"],
        "requires_approval": policy["requires_approval"],
        "parallel_safe": agent.parallel_safe,
    }


def rank_agents(required=(), preferred=(), *, max_risk_level=None,
                parallel_only=False, approval_free=False, exclude=(),
                agents=AGENTS) -> list[dict]:
    """Agents ranked for a capability request, best first (deterministic)."""
    if max_risk_level is not None and \
            str(max_risk_level).lower() not in RISK_LEVELS:
        raise ValueError(f"unknown risk_level: {max_risk_level!r}")
    excluded = {str(key).strip().lower() for key in exclude or ()}
    ranked = []
    for agent in agents:
        if agent.key in excluded:
            continue
        policy = agent_policy(agent)
        if max_risk_level is not None and risk_rank(policy["risk_level"]) \
                > risk_rank(max_risk_level):
            continue
        if parallel_only and not agent.parallel_safe:
            continue
        if approval_free and policy["requires_approval"]:
            continue
        ranked.append(agent_match(agent, required, preferred))
    ranked.sort(key=lambda item: (-item["score"], item["agent"]))
    return ranked


def best_agent(required=(), preferred=(), **filters) -> dict | None:
    ranked = rank_agents(required, preferred, **filters)
    return ranked[0] if ranked else None


def capability_coverage(required, agents=AGENTS) -> dict:
    """Which required capabilities a pool of agents can/cannot cover."""
    required = normalize_capabilities(required)
    providers = {
        cap: [agent.key for agent in agents if agent.has_capability(cap)]
        for cap in required
    }
    return {
        "required": list(required),
        "covered": [cap for cap in required if providers[cap]],
        "missing": [cap for cap in required if not providers[cap]],
        "providers": providers,
        "coverage_percent": (
            round(100 * sum(1 for cap in required if providers[cap])
                  / len(required)) if required else 100),
        "policies": [capability_policy(cap) for cap in required],
    }


def select_team(required, *, max_agents=4, max_risk_level=None,
                approval_free=False, parallel_only=False) -> dict:
    """Greedy smallest team covering ``required`` capabilities.

    Each round picks the agent covering the most still-uncovered
    capabilities (ties: higher match score, then key).  Capabilities no
    eligible agent provides are reported in ``uncovered`` instead of
    silently widening the risk/approval filters.
    """
    if max_agents < 1:
        raise ValueError("max_agents must be >= 1")
    uncovered = list(normalize_capabilities(required))
    team: list[str] = []
    while uncovered and len(team) < max_agents:
        ranked = rank_agents(uncovered, exclude=team,
                             max_risk_level=max_risk_level,
                             approval_free=approval_free,
                             parallel_only=parallel_only)
        candidates = [item for item in ranked if item["covered"]]
        if not candidates:
            break
        chosen = max(candidates,
                     key=lambda item: (len(item["covered"]),
                                       item["score"]))
        team.append(chosen["agent"])
        uncovered = [cap for cap in uncovered
                     if cap not in chosen["covered"]]
    return {
        "team": team,
        "covered": [cap for cap in normalize_capabilities(required)
                    if cap not in uncovered],
        "uncovered": uncovered,
        "complete": not uncovered,
        "policy": team_policy(team),
    }


def team_policy(keys) -> dict:
    """Rolled-up risk/approval/budget for a set of agent keys."""
    agents = [AGENT_BY_KEY[key] for key in keys if key in AGENT_BY_KEY]
    unknown = [key for key in keys if key not in AGENT_BY_KEY]
    policies = [agent_policy(agent) for agent in agents]
    return {
        "agents": [agent.key for agent in agents],
        "unknown_agents": unknown,
        "risk_level": max_risk(p["risk_level"] for p in policies),
        "requires_approval": any(p["requires_approval"] for p in policies),
        "approval_agents": [p["agent"] for p in policies
                            if p["requires_approval"]],
        "all_parallel_safe": all(agent.parallel_safe for agent in agents),
        "total_timeout_seconds": sum(a.timeout_seconds for a in agents),
        "worst_case_seconds": sum(p["worst_case_seconds"] for p in policies),
        "capabilities": sorted(
            {cap for agent in agents for cap in agent.capabilities}),
    }


def parallel_compatibility(keys) -> dict:
    """Whether ``keys`` may run side by side, and exactly who blocks it."""
    agents = [AGENT_BY_KEY[key] for key in keys if key in AGENT_BY_KEY]
    blockers = [agent.key for agent in agents if not agent.parallel_safe]
    shared_inputs = sorted(
        {name for agent in agents for name in agent.inputs
         if sum(name in other.inputs for other in agents) > 1})
    return {
        "agents": [agent.key for agent in agents],
        "compatible": not blockers and len(agents) == len(list(keys)),
        "blockers": blockers,
        "unknown_agents": [key for key in keys if key not in AGENT_BY_KEY],
        "shared_inputs": shared_inputs,
    }


def fallback_agents(key: str, *, approval_free=False) -> list[dict]:
    """Agents sharing a capability with ``key``, safest overlap first."""
    agent = get_agent(key)
    if agent is None:
        raise ValueError(f"unknown agent: {key!r}")
    fallbacks = []
    for other in AGENTS:
        if other.key == agent.key:
            continue
        shared = sorted(set(agent.capabilities) & set(other.capabilities))
        if not shared:
            continue
        policy = agent_policy(other)
        if approval_free and policy["requires_approval"]:
            continue
        fallbacks.append({
            "agent": other.key,
            "shared_capabilities": shared,
            "risk_level": policy["risk_level"],
            "requires_approval": policy["requires_approval"],
            "parallel_safe": other.parallel_safe,
        })
    fallbacks.sort(key=lambda item: (-len(item["shared_capabilities"]),
                                     risk_rank(item["risk_level"]),
                                     item["agent"]))
    return fallbacks


# ---------------------------------------------------------------------------
# Capability groups, handoffs, workload and catalogue health.
#
# Capabilities are flat strings in the catalogue; the groups below give the
# UI/planner a taxonomy, and the handoff graph (one agent's outputs feeding
# another's inputs) shows how work can flow between specialists without the
# planner hard-coding every edge.
# ---------------------------------------------------------------------------

CAPABILITY_GROUPS: dict[str, tuple[str, ...]] = {
    "planning": ("planning", "coordination", "intent_detection"),
    "research": ("web_research", "source_comparison", "fact_checking"),
    "engineering": ("code_writing", "code_review", "debugging",
                    "refactoring"),
    "quality": ("test_writing", "test_running", "verification",
                "regression_check", "independent_review",
                "assumption_checking"),
    "safety": ("risk_review", "policy_check", "secret_scanning",
               "permission_audit", "dry_run", "impact_preview",
               "scenario_testing"),
    "execution": ("command_execution", "file_operations", "api_calls"),
    "web": ("web_navigation", "form_filling", "booking",
            "page_extraction"),
    "analysis": ("data_analysis", "summarization", "reporting",
                 "comparison"),
}


def capability_group(capability: str) -> str | None:
    """Taxonomy group of ``capability`` (None when ungrouped)."""
    name = str(capability).strip().lower()
    for group, members in CAPABILITY_GROUPS.items():
        if name in members:
            return group
    return None


def grouped_capabilities() -> dict[str, list[dict]]:
    """Every catalogue capability bucketed by group, with providers."""
    index = capability_index()
    grouped: dict[str, list[dict]] = {}
    for capability in sorted(index):
        group = capability_group(capability) or "other"
        grouped.setdefault(group, []).append({
            "capability": capability,
            "providers": index[capability],
            "risk_level": capability_risk(capability),
            "requires_approval":
                capability_policy(capability)["requires_approval"],
        })
    return grouped


def handoffs_from(key: str) -> list[dict]:
    """Agents that can consume this agent's outputs, and via what."""
    agent = get_agent(key)
    if agent is None:
        raise ValueError(f"unknown agent: {key!r}")
    edges = []
    for other in AGENTS:
        if other.key == agent.key:
            continue
        shared = sorted(set(agent.outputs) & set(other.inputs))
        if shared:
            edges.append({"agent": other.key, "via": shared})
    return edges


def handoffs_to(key: str) -> list[dict]:
    """Agents whose outputs this agent can consume, and via what."""
    agent = get_agent(key)
    if agent is None:
        raise ValueError(f"unknown agent: {key!r}")
    edges = []
    for other in AGENTS:
        if other.key == agent.key:
            continue
        shared = sorted(set(other.outputs) & set(agent.inputs))
        if shared:
            edges.append({"agent": other.key, "via": shared})
    return edges


def handoff_graph() -> dict[str, list[str]]:
    """Adjacency list of the whole output->input handoff graph."""
    return {agent.key: [edge["agent"] for edge in handoffs_from(agent.key)]
            for agent in AGENTS}


def handoff_chain(start: str, *, max_depth: int = 4) -> list[list[str]]:
    """Breadth-first handoff paths from ``start`` (shortest first).

    Each path is a list of agent keys; cycles are cut by never revisiting
    an agent already on the path, and ``max_depth`` bounds path length.
    """
    if get_agent(start) is None:
        raise ValueError(f"unknown agent: {start!r}")
    if max_depth < 1:
        raise ValueError("max_depth must be >= 1")
    graph = handoff_graph()
    paths: list[list[str]] = []
    frontier = [[start]]
    while frontier:
        path = frontier.pop(0)
        if len(path) > 1:
            paths.append(path)
        if len(path) > max_depth:
            continue
        for nxt in graph.get(path[-1], []):
            if nxt not in path:
                frontier.append(path + [nxt])
    return paths


def capability_redundancy() -> dict:
    """Single-provider capabilities are a bus-factor risk; list them."""
    index = capability_index()
    single = {cap: keys[0] for cap, keys in index.items() if len(keys) == 1}
    shared = {cap: keys for cap, keys in index.items() if len(keys) > 1}
    return {
        "single_provider": single,
        "shared": shared,
        "single_provider_count": len(single),
        "shared_count": len(shared),
        "redundancy_percent": (
            round(100 * len(shared) / len(index)) if index else 100),
    }


def workload_estimate(keys, *, parallel: bool = False) -> dict:
    """Time/risk budget for running ``keys`` sequentially or side by side.

    Parallel mode is only honest when every agent is parallel-safe; the
    estimate says so instead of silently assuming the saving.
    """
    agents = [AGENT_BY_KEY[key] for key in keys if key in AGENT_BY_KEY]
    unknown = [key for key in keys if key not in AGENT_BY_KEY]
    sequential = sum(agent.timeout_seconds for agent in agents)
    parallel_seconds = max((agent.timeout_seconds for agent in agents),
                           default=0)
    blockers = [agent.key for agent in agents if not agent.parallel_safe]
    return {
        "agents": [agent.key for agent in agents],
        "unknown_agents": unknown,
        "mode": "parallel" if parallel else "sequential",
        "timeout_budget_seconds":
            parallel_seconds if parallel else sequential,
        "sequential_seconds": sequential,
        "parallel_seconds": parallel_seconds,
        "parallel_possible": not blockers and not unknown,
        "parallel_blockers": blockers,
        "worst_case_seconds": sum(
            agent.retry_policy()["worst_case_seconds"] for agent in agents),
        "total_attempts_budget": sum(agent.max_attempts for agent in agents),
        "risk_level": max_risk(agent_policy(a)["risk_level"] for a in agents),
        "requires_approval": any(
            agent_policy(a)["requires_approval"] for a in agents),
    }


def catalogue_health() -> dict:
    """Structural health: validation, redundancy, groups, handoff reach."""
    errors = validate_catalogue()
    redundancy = capability_redundancy()
    grouped = grouped_capabilities()
    graph = handoff_graph()
    isolated = [key for key, edges in graph.items() if not edges
                and not handoffs_to(key)]
    ungrouped = [item["capability"] for item in grouped.get("other", [])]
    return {
        "healthy": not errors,
        "errors": errors,
        "total_agents": len(AGENTS),
        "capability_groups": {group: len(items)
                              for group, items in grouped.items()},
        "ungrouped_capabilities": ungrouped,
        "single_provider_capabilities":
            sorted(redundancy["single_provider"]),
        "redundancy_percent": redundancy["redundancy_percent"],
        "isolated_agents": isolated,
        "handoff_edges": sum(len(edges) for edges in graph.values()),
        "approval_required": [a.key for a in approval_required_agents()],
        "parallel_safe": [a.key for a in parallel_safe_agents()],
    }
