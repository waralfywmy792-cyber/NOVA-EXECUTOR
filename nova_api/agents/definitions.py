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
