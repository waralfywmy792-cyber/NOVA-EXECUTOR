"""Deterministic multi-intent planner.

``plan(instruction)`` keeps its original contract (``agents`` in routing
order, ``execution_enabled=False``, the preview note) and adds the structure
the dispatcher and UI need:

* ``intents``  -- every intent detected, in the order it appears in the
  instruction, with the keywords that matched (Arabic and English).
* ``phases``   -- ordered work phases; each phase depends on the previous
  one, and agents inside a phase may form a parallel group.
* ``steps``    -- one step per agent assignment with explicit step-level
  dependencies, parallel group, risk/approval metadata (from the agent
  catalogue) and acceptance criteria.
* ``risk_level`` / ``requires_approval`` / ``approvals`` -- rolled up from
  the catalogue, and raised when the instruction itself touches sensitive
  ground (payments, passwords, deletion, ...).
* ``acceptance_criteria`` -- what "done" means for the whole plan.

This is still a planning preview: nothing here executes an external action.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata

from nova_api.agents.definitions import AGENT_BY_KEY, max_risk

# --------------------------------------------------------------------------
# Intent catalogue.  Keywords are matched on normalized text: keywords match
# token prefixes (``program`` -> ``programming``), short keywords (<= 3
# chars) must match a whole token so ``run`` does not fire on ``runtime``
# and ``دور`` does not fire on ``دورة``.  Multi-word keywords match as
# phrases.
# --------------------------------------------------------------------------

_INTENTS: dict[str, dict] = {
    "code": {
        "title": "Write or fix code",
        "title_ar": "كتابة أو إصلاح الكود",
        "keywords": (
            "code", "coding", "python", "bug", "program", "script",
            "function", "refactor", "debug", "api", "javascript",
            "برمج", "كود", "بايثون", "دالة", "سكريبت", "اصلح الكود",
            "إصلاح الكود", "خطأ برمجي",
        ),
        "phases": (
            {"key": "implementation", "title": "Implementation",
             "title_ar": "التنفيذ البرمجي", "agents": ("coder",),
             "parallel": False},
            {"key": "verification", "title": "Verification",
             "title_ar": "التحقق والمراجعة", "agents": ("tester", "security"),
             "parallel": True},
        ),
        "criteria": (
            "The requested code change is implemented and explained.",
            "Tests covering the change pass with no regressions.",
            "No secrets or unsafe patterns are introduced.",
        ),
    },
    "research": {
        "title": "Research and compare sources",
        "title_ar": "البحث ومقارنة المصادر",
        "keywords": (
            "search", "research", "find", "compare", "sources",
            "investigate", "lookup",
            "ابحث", "بحث", "دور", "قارن", "مصادر", "استقصي", "اجمع معلومات",
        ),
        "phases": (
            {"key": "collection", "title": "Source collection",
             "title_ar": "جمع المصادر", "agents": ("research",),
             "parallel": False},
            {"key": "synthesis", "title": "Synthesis and review",
             "title_ar": "التلخيص والمراجعة", "agents": ("analyst", "shadow"),
             "parallel": True},
        ),
        "criteria": (
            "Findings come from identifiable sources, not guesses.",
            "Conflicting claims are compared, not silently merged.",
            "The summary states what is still uncertain.",
        ),
    },
    "web": {
        "title": "Use a website",
        "title_ar": "استخدام موقع إلكتروني",
        "keywords": (
            "website", "browser", "book", "reserve", "booking",
            "احجز", "حجز", "موقع", "متصفح", "افتح الموقع",
        ),
        "phases": (
            {"key": "web_action", "title": "Website action",
             "title_ar": "إجراء الموقع", "agents": ("browser",),
             "parallel": False},
            {"key": "web_review", "title": "Safety review",
             "title_ar": "مراجعة الأمان", "agents": ("security", "shadow"),
             "parallel": True},
        ),
        "criteria": (
            "Only the approved website and workflow are used.",
            "Any booking or submission is confirmed back to the user.",
            "No payment or personal data is sent without approval.",
        ),
    },
    "data": {
        "title": "Analyze data",
        "title_ar": "تحليل البيانات",
        "keywords": (
            "data", "analyze", "analyse", "analysis", "report", "chart",
            "statistics", "spreadsheet",
            "بيانات", "حلل", "تحليل", "تقرير", "إحصائ", "احصائ", "جدول",
        ),
        "phases": (
            {"key": "analysis", "title": "Analysis",
             "title_ar": "التحليل", "agents": ("analyst",),
             "parallel": False},
            {"key": "data_review", "title": "Independent review",
             "title_ar": "مراجعة مستقلة", "agents": ("shadow",),
             "parallel": False},
        ),
        "criteria": (
            "Numbers are derived from the supplied data, with the method stated.",
            "Assumptions and missing data are called out explicitly.",
        ),
    },
    "security": {
        "title": "Security review",
        "title_ar": "مراجعة أمنية",
        "keywords": (
            "security", "vulnerability", "audit", "penetration",
            "أمن", "امان", "ثغرة", "ثغرات", "فحص أمني", "مراجعة أمنية",
            "اختراق",
        ),
        "phases": (
            {"key": "audit", "title": "Security audit",
             "title_ar": "الفحص الأمني", "agents": ("security",),
             "parallel": False},
            {"key": "audit_review", "title": "Independent review",
             "title_ar": "مراجعة مستقلة", "agents": ("shadow",),
             "parallel": False},
        ),
        "criteria": (
            "Findings are evidence-based and severity-ranked.",
            "Only authorized, passive checks are proposed or performed.",
            "Each finding has a concrete remediation step.",
        ),
    },
    "execution": {
        "title": "Execute an approved action",
        "title_ar": "تنفيذ إجراء معتمد",
        "keywords": (
            "execute", "run the", "install", "deploy", "delete the file",
            "نفذ", "شغل", "ثبت", "انشر", "احذف الملف",
        ),
        "phases": (
            {"key": "preview", "title": "Dry-run preview",
             "title_ar": "معاينة قبل التنفيذ", "agents": ("simulator",),
             "parallel": False},
            {"key": "execution", "title": "Approved execution",
             "title_ar": "التنفيذ المعتمد", "agents": ("executor",),
             "parallel": False},
            {"key": "execution_check", "title": "Result verification",
             "title_ar": "التحقق من النتيجة", "agents": ("tester",),
             "parallel": False},
        ),
        "criteria": (
            "Effects are previewed before anything runs.",
            "Execution happens only after explicit human approval.",
            "The result and logs are reported back verbatim.",
        ),
    },
    "general": {
        "title": "Understand and answer",
        "title_ar": "الفهم والإجابة",
        "keywords": (),
        "phases": (
            {"key": "understanding", "title": "Understanding",
             "title_ar": "الفهم والتنسيق", "agents": ("brain",),
             "parallel": False},
            {"key": "answer", "title": "Answer and review",
             "title_ar": "الإجابة والمراجعة", "agents": ("analyst", "shadow"),
             "parallel": True},
        ),
        "criteria": (
            "The answer addresses the actual request, in the user's language.",
            "Uncertainty is stated instead of invented detail.",
        ),
    },
}

# Intents whose work is already covered by another intent's phases, so a
# combined instruction does not get a duplicated phase (code verification
# already includes the security agent).
_COVERED_BY = {"security": "code"}

# Sensitive ground in the instruction itself raises the plan risk and forces
# a human approval gate even when every selected agent is low risk.
_SENSITIVE = (
    "payment", "pay ", "password", "credential", "secret", "delete",
    "transfer money", "bank",
    "دفع", "ادفع", "كلمة سر", "كلمة السر", "حذف", "احذف", "حول فلوس",
    "تحويل", "بنك", "سرية",
)

_ARABIC_MARKS = re.compile(r"[ً-ٰٟـ]")
_ARABIC_FOLD = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ة": "ه", "ى": "ي",
    "ؤ": "و", "ئ": "ي",
})


def _normalize(text: str) -> str:
    text = _ARABIC_MARKS.sub("", (text or "").casefold()).translate(_ARABIC_FOLD)
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _tokens(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", _normalize(text), flags=re.UNICODE)


def _token_variants(token: str) -> set[str]:
    """Token plus forms with common Arabic prefixes (و / ال / وال) stripped."""
    variants = {token}
    for prefix in ("وال", "ال", "و", "ف", "ب", "ل"):
        if token.startswith(prefix) and len(token) > len(prefix) + 2:
            variants.add(token[len(prefix):])
    return variants


def _keyword_position(keyword: str, tokens: list[str],
                      normalized: str) -> int | None:
    """Token index where ``keyword`` first matches, or None."""
    keyword = _normalize(keyword)
    if " " in keyword:
        pos = normalized.find(keyword)
        if pos < 0:
            return None
        return len(_tokens(normalized[:pos]))
    for index, token in enumerate(tokens):
        for variant in _token_variants(token):
            if len(keyword) <= 3:
                if variant == keyword:
                    return index
            elif variant.startswith(keyword):
                return index
    return None


def detect_intents(instruction: str) -> list[dict]:
    """All intents in ``instruction``, ordered by first appearance.

    Falls back to a single ``general`` intent when nothing matches.
    """
    tokens = _tokens(instruction)
    normalized = _normalize(instruction)
    found = []
    for key, spec in _INTENTS.items():
        if key == "general":
            continue
        matched, position = [], None
        for keyword in spec["keywords"]:
            pos = _keyword_position(keyword, tokens, normalized)
            if pos is not None:
                matched.append(keyword)
                position = pos if position is None else min(position, pos)
        if matched:
            found.append({
                "intent": key,
                "title": spec["title"],
                "title_ar": spec["title_ar"],
                "matched_keywords": matched,
                "position": position,
            })
    if not found:
        spec = _INTENTS["general"]
        return [{
            "intent": "general", "title": spec["title"],
            "title_ar": spec["title_ar"], "matched_keywords": [],
            "position": 0,
        }]
    found.sort(key=lambda item: (item["position"], item["intent"]))
    return found


def _sensitive_hits(instruction: str) -> list[str]:
    normalized = _normalize(instruction)
    return [word.strip() for word in _SENSITIVE
            if _normalize(word) in normalized]


def plan(instruction: str) -> dict:
    """Build the multi-phase plan for ``instruction`` (preview only)."""
    intents = detect_intents(instruction)
    intent_keys = [item["intent"] for item in intents]
    active = [key for key in intent_keys
              if _COVERED_BY.get(key) not in intent_keys]

    phases: list[dict] = []
    steps: list[dict] = []
    previous_phase_steps: list[int] = []
    parallel_counter = 0

    for intent in active:
        spec = _INTENTS[intent]
        for phase_spec in spec["phases"]:
            phase_index = len(phases)
            phase_id = f"phase-{phase_index + 1}"
            agents = list(phase_spec["agents"])
            parallel_group = None
            if phase_spec["parallel"] and len(agents) > 1:
                parallel_counter += 1
                parallel_group = f"parallel-{parallel_counter}"
            step_indices = []
            for agent_key in agents:
                definition = AGENT_BY_KEY[agent_key]
                step_indices.append(len(steps))
                steps.append({
                    "index": len(steps),
                    "agent": agent_key,
                    "agent_name": definition.name,
                    "agent_name_ar": definition.name_ar,
                    "phase": phase_id,
                    "phase_index": phase_index,
                    "phase_title": phase_spec["title"],
                    "phase_title_ar": phase_spec["title_ar"],
                    "intent": intent,
                    # Steps wait for every step of the previous phase;
                    # steps inside a parallel phase do not wait for
                    # each other.
                    "depends_on": list(previous_phase_steps),
                    "parallel_group": parallel_group,
                    "risk_level": definition.risk_level,
                    "requires_approval": definition.requires_approval,
                    "parallel_safe": definition.parallel_safe,
                    "max_retries": definition.max_retries,
                    "timeout_seconds": definition.timeout_seconds,
                    "capabilities": list(definition.capabilities),
                    "acceptance_criteria": list(spec["criteria"]),
                    "goal": f"{phase_spec['title']}: {spec['title']}",
                    "goal_ar": f"{phase_spec['title_ar']}: {spec['title_ar']}",
                    "inputs": list(definition.inputs),
                    "outputs": list(definition.outputs),
                    "retry_policy": definition.retry_policy(),
                    "max_attempts": definition.max_attempts,
                })
            phases.append({
                "id": phase_id,
                "index": phase_index,
                "key": phase_spec["key"],
                "intent": intent,
                "title": phase_spec["title"],
                "title_ar": phase_spec["title_ar"],
                "agents": agents,
                "steps": step_indices,
                "depends_on": [phases[-1]["id"]] if phases else [],
                "parallel_group": parallel_group,
                "parallel": bool(parallel_group),
                "risk_level": max_risk(
                    AGENT_BY_KEY[key].risk_level for key in agents),
                "requires_approval": any(
                    AGENT_BY_KEY[key].requires_approval for key in agents),
                "acceptance_criteria": list(spec["criteria"]),
            })
            previous_phase_steps = step_indices

    # Agent roster in first-appearance order (the original contract).
    roster: list[str] = []
    for step in steps:
        if step["agent"] not in roster:
            roster.append(step["agent"])
    agents = [{
        "key": key,
        "name": AGENT_BY_KEY[key].name,
        "name_ar": AGENT_BY_KEY[key].name_ar,
        "enabled": AGENT_BY_KEY[key].enabled,
        "risk_level": AGENT_BY_KEY[key].risk_level,
        "requires_approval": AGENT_BY_KEY[key].requires_approval,
        "parallel_safe": AGENT_BY_KEY[key].parallel_safe,
        "capabilities": list(AGENT_BY_KEY[key].capabilities),
    } for key in roster]

    sensitive = _sensitive_hits(instruction)
    risk = max_risk([step["risk_level"] for step in steps]
                    + (["high"] if sensitive else []))
    approvals = [{
        "step_index": step["index"],
        "agent": step["agent"],
        "phase": step["phase"],
        "reason": f"{step['agent_name']} is a "
                  f"{step['risk_level']}-risk agent and needs human approval.",
    } for step in steps if step["requires_approval"]]
    if sensitive and not approvals:
        approvals.append({
            "step_index": None,
            "agent": None,
            "phase": None,
            "reason": "Instruction touches sensitive ground: "
                      + ", ".join(sorted(set(sensitive))) + ".",
        })

    criteria: list[str] = []
    for intent in active:
        for item in _INTENTS[intent]["criteria"]:
            if item not in criteria:
                criteria.append(item)
    if approvals:
        criteria.append(
            "No approval-gated step completes without explicit human approval.")

    metrics = _plan_metrics(steps, phases, approvals)

    parallel_groups = [{
        "group": phase["parallel_group"],
        "phase": phase["id"],
        "steps": phase["steps"],
        "agents": phase["agents"],
    } for phase in phases if phase["parallel_group"]]

    return {
        "agents": agents,
        "execution_enabled": False,
        "note": "Planning preview only. No external action was executed.",
        "instruction": (instruction or "").strip(),
        "intents": intents,
        "intent_keys": intent_keys,
        "phases": phases,
        "steps": steps,
        "parallel_groups": parallel_groups,
        "risk_level": risk,
        "requires_approval": bool(approvals),
        "approvals": approvals,
        "sensitive_hits": sorted(set(sensitive)),
        "acceptance_criteria": criteria,
        "metrics": metrics,
        "fingerprint": plan_fingerprint(instruction),
        "summary": " → ".join(
            f"{phase['title']} ({', '.join(phase['agents'])})"
            for phase in phases),
    }



def plan_fingerprint(instruction: str) -> str:
    """Stable hash of the normalized instruction (dedupe/cache key).

    Arabic diacritics, letter folding and case are normalized away, so
    trivially retyped versions of the same request share a fingerprint.
    """
    normalized = " ".join(_tokens(instruction or ""))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _critical_path(steps: list[dict]) -> tuple[list[int], int]:
    """Longest dependency chain and its summed timeout budget.

    Steps are emitted in dependency order, so a single forward pass can
    extend the best chain ending at each dependency.
    """
    best: dict[int, tuple[list[int], int]] = {}
    overall: tuple[list[int], int] = ([], 0)
    for step in steps:
        index = step["index"]
        budget = int(step.get("timeout_seconds") or 0)
        candidates = [best[dep] for dep in step.get("depends_on") or []
                      if dep in best]
        if candidates:
            chain, total = max(candidates, key=lambda item: item[1])
            best[index] = (chain + [index], total + budget)
        else:
            best[index] = ([index], budget)
        if best[index][1] > overall[1]:
            overall = best[index]
    return overall


def _plan_metrics(steps, phases, approvals) -> dict:
    chain, chain_seconds = _critical_path(steps)
    risk_counts: dict[str, int] = {}
    for step in steps:
        level = step.get("risk_level") or "low"
        risk_counts[level] = risk_counts.get(level, 0) + 1
    widths = [len(phase.get("steps") or []) for phase in phases]
    return {
        "step_count": len(steps),
        "phase_count": len(phases),
        "agent_count": len({step["agent"] for step in steps}),
        "parallel_phase_count": sum(
            1 for phase in phases if phase.get("parallel")),
        "max_parallel_width": max(widths, default=0),
        "approval_step_count": len(
            [a for a in approvals if a.get("step_index") is not None]),
        "risk_counts": risk_counts,
        "critical_path": chain,
        "critical_path_timeout_seconds": chain_seconds,
        "total_timeout_budget_seconds": sum(
            int(step.get("timeout_seconds") or 0) for step in steps),
        "worst_case_seconds": sum(
            int((step.get("retry_policy") or {}).get(
                "worst_case_seconds", step.get("timeout_seconds") or 0))
            for step in steps),
    }


def plan_metrics(result: dict) -> dict:
    """Metrics for an existing plan dict (recomputed, never trusted)."""
    return _plan_metrics(result.get("steps") or [],
                         result.get("phases") or [],
                         result.get("approvals") or [])


def explain_plan(result: dict) -> list[str]:
    """Human-readable (Arabic-first) walkthrough of a plan's phases."""
    lines = []
    for phase in result.get("phases") or []:
        agents = "، ".join(phase.get("agents") or [])
        mode = "بالتوازي" if phase.get("parallel") else "بالتسلسل"
        gate = " — يحتاج موافقة بشرية" if phase.get("requires_approval") else ""
        lines.append(
            f"{phase.get('index', 0) + 1}. {phase.get('title_ar') or phase.get('title')}"
            f" ({agents}) {mode}{gate}")
    metrics = plan_metrics(result)
    lines.append(
        f"الإجمالي: {metrics['step_count']} خطوة في "
        f"{metrics['phase_count']} مرحلة، مستوى المخاطرة "
        f"{result.get('risk_level', 'low')}.")
    if result.get("requires_approval"):
        lines.append("لن تكتمل أي خطوة محمية بدون موافقة صريحة منك.")
    return lines


def ready_step_indices(result: dict, completed) -> list[int]:
    """Steps whose dependencies are all in ``completed`` and not done yet."""
    done = {int(index) for index in completed}
    return [step["index"] for step in result.get("steps") or []
            if step["index"] not in done
            and all(dep in done for dep in step.get("depends_on") or [])]


def validate_plan(result: dict) -> list[str]:
    """Structural problems in a plan dict (empty list means valid)."""
    errors: list[str] = []
    steps = result.get("steps") or []
    indices = [step.get("index") for step in steps]
    if indices != list(range(len(steps))):
        errors.append("step indices are not contiguous from 0")
    known = set(indices)
    for step in steps:
        if step.get("agent") not in AGENT_BY_KEY:
            errors.append(f"step {step.get('index')}: unknown agent "
                          f"{step.get('agent')!r}")
        for dep in step.get("depends_on") or []:
            if dep not in known:
                errors.append(f"step {step.get('index')}: depends on "
                              f"missing step {dep}")
            elif dep >= step.get("index", 0):
                errors.append(f"step {step.get('index')}: dependency {dep} "
                              "does not come before it")
    groups: dict[str, list[dict]] = {}
    for step in steps:
        if step.get("parallel_group"):
            groups.setdefault(step["parallel_group"], []).append(step)
    for group, members in groups.items():
        member_indices = {member["index"] for member in members}
        for member in members:
            clash = member_indices & set(member.get("depends_on") or [])
            if clash:
                errors.append(f"parallel group {group}: step "
                              f"{member['index']} depends on group mate(s) "
                              f"{sorted(clash)}")
    phase_ids = [phase.get("id") for phase in result.get("phases") or []]
    if len(phase_ids) != len(set(phase_ids)):
        errors.append("duplicate phase ids")
    # Phases must reference real steps, exactly once across the plan.
    phased: list[int] = []
    for phase in result.get("phases") or []:
        for index in phase.get("steps") or []:
            if index not in known:
                errors.append(f"phase {phase.get('id')}: missing step {index}")
            phased.append(index)
        phase_agents = [steps[i].get("agent")
                        for i in phase.get("steps") or [] if i in known
                        and i < len(steps)]
        if phase.get("agents") is not None and \
                list(phase["agents"]) != phase_agents:
            errors.append(f"phase {phase.get('id')}: agents do not match steps")
    if steps and sorted(phased) != sorted(known):
        errors.append("phases do not cover every step exactly once")
    # Roster must be the steps' agents in first-appearance order.
    roster = []
    for step in steps:
        if step.get("agent") not in roster:
            roster.append(step.get("agent"))
    declared = [agent.get("key") for agent in result.get("agents") or []]
    if declared and declared != roster:
        errors.append("agent roster does not match step agents")
    # Approvals must point at real, approval-gated steps (or be plan-wide).
    for approval in result.get("approvals") or []:
        index = approval.get("step_index")
        if index is None:
            continue
        if index not in known:
            errors.append(f"approval references missing step {index}")
        elif not steps[index].get("requires_approval"):
            errors.append(f"approval for step {index} which is not gated")
    if result.get("requires_approval") and not result.get("approvals"):
        errors.append("requires_approval set but no approvals listed")
    # Parallel groups may only contain parallel-safe agents.
    for group, members in groups.items():
        for member in members:
            definition = AGENT_BY_KEY.get(member.get("agent"))
            if definition is not None and not definition.parallel_safe:
                errors.append(
                    f"parallel group {group}: {member['agent']} "
                    "is not parallel-safe")
    # Declared risk must cover every step's risk.
    if steps and result.get("risk_level"):
        needed = max_risk(step.get("risk_level") or "low" for step in steps)
        from nova_api.agents.definitions import risk_rank
        if risk_rank(result["risk_level"]) < risk_rank(needed):
            errors.append("plan risk_level is below a step risk_level")
    return errors


# ---------------------------------------------------------------------------
# Dependency graph analysis: waves, dependents, schedule, comparison.
# ---------------------------------------------------------------------------

def dependency_layers(result: dict) -> list[list[int]]:
    """Topological waves: steps in one wave may run in parallel.

    Wave 0 has no dependencies; a step joins the first wave after all of
    its dependencies.  Malformed graphs (missing/cyclic deps) degrade to
    placing the leftover steps in a final wave rather than looping.
    """
    steps = result.get("steps") or []
    placed: set[int] = set()
    layers: list[list[int]] = []
    remaining = [step["index"] for step in steps]
    deps = {step["index"]: set(step.get("depends_on") or [])
            for step in steps}
    while remaining:
        wave = [index for index in remaining if deps[index] <= placed]
        if not wave:  # cycle or missing dependency: stop, report as-is
            layers.append(sorted(remaining))
            break
        layers.append(sorted(wave))
        placed.update(wave)
        remaining = [index for index in remaining if index not in placed]
    return layers


def step_dependents(result: dict) -> dict[int, list[int]]:
    """Reverse adjacency: step index -> steps directly waiting on it."""
    dependents: dict[int, list[int]] = {
        step["index"]: [] for step in result.get("steps") or []}
    for step in result.get("steps") or []:
        for dep in step.get("depends_on") or []:
            if dep in dependents:
                dependents[dep].append(step["index"])
    return dependents


def transitive_dependents(result: dict, index: int) -> list[int]:
    """Every step that (in)directly waits on ``index``, sorted."""
    dependents = step_dependents(result)
    seen: set[int] = set()
    stack = list(dependents.get(index, []))
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(dependents.get(current, []))
    return sorted(seen)


def blocked_step_indices(result: dict, completed, failed) -> list[int]:
    """Unfinished steps that can never run because a dependency failed."""
    done = {int(i) for i in completed}
    dead = {int(i) for i in failed}
    blocked = []
    by_index = {s["index"]: s for s in result.get("steps") or []}
    for step in result.get("steps") or []:
        index = step["index"]
        if index in done or index in dead:
            continue
        ancestors, stack = set(), list(step.get("depends_on") or [])
        while stack:
            current = stack.pop()
            if current in ancestors:
                continue
            ancestors.add(current)
            stack.extend(by_index.get(current, {}).get("depends_on") or [])
        if ancestors & dead:
            blocked.append(index)
    return blocked


def schedule_estimate(result: dict) -> dict:
    """Wall-clock estimate: parallel waves vs. fully sequential.

    Each wave costs its slowest step's timeout (steps in a wave run side
    by side); the retry worst case multiplies every step by its attempt
    budget.  These are budgets, not predictions of model latency.
    """
    steps = {step["index"]: step for step in result.get("steps") or []}
    waves = []
    for layer in dependency_layers(result):
        timeouts = [int(steps[i].get("timeout_seconds") or 0) for i in layer]
        waves.append({
            "steps": layer,
            "agents": [steps[i]["agent"] for i in layer],
            "parallel": len(layer) > 1,
            "timeout_seconds": max(timeouts, default=0),
            "worst_case_seconds": max(
                (int((steps[i].get("retry_policy") or {}).get(
                    "worst_case_seconds", timeouts[pos]))
                 for pos, i in enumerate(layer)), default=0),
        })
    sequential = sum(int(s.get("timeout_seconds") or 0)
                     for s in steps.values())
    parallel_total = sum(wave["timeout_seconds"] for wave in waves)
    return {
        "waves": waves,
        "wave_count": len(waves),
        "parallel_timeout_seconds": parallel_total,
        "sequential_timeout_seconds": sequential,
        "parallel_saving_seconds": sequential - parallel_total,
        "worst_case_seconds": sum(w["worst_case_seconds"] for w in waves),
        "critical_path": _critical_path(list(steps.values()))[0],
    }


def dependency_report(result: dict) -> list[str]:
    """Arabic lines explaining what waits for what, wave by wave."""
    steps = {step["index"]: step for step in result.get("steps") or []}
    lines = []
    for number, layer in enumerate(dependency_layers(result), start=1):
        names = "، ".join(
            f"{steps[i]['agent']} (خطوة {i})" for i in layer if i in steps)
        mode = "بالتوازي" if len(layer) > 1 else "منفردة"
        waits = sorted({dep for i in layer
                        for dep in steps.get(i, {}).get("depends_on") or []})
        suffix = (f" بعد اكتمال الخطوات {waits}" if waits
                  else " بدون اعتماديات سابقة")
        lines.append(f"الموجة {number}: {names} — {mode}{suffix}.")
    blocked_note = ("توجد خطوات محمية بموافقة بشرية."
                    if result.get("requires_approval") else
                    "لا خطوات تحتاج موافقة بشرية.")
    lines.append(blocked_note)
    return lines


def compare_plans(before: dict, after: dict) -> dict:
    """Diff two plans (e.g. after the user edits the instruction)."""
    def agents(p): return [a["key"] for a in p.get("agents") or []]
    def intents(p): return list(p.get("intent_keys") or [])
    from nova_api.agents.definitions import risk_rank
    return {
        "agents_added": [k for k in agents(after) if k not in agents(before)],
        "agents_removed": [k for k in agents(before)
                           if k not in agents(after)],
        "intents_added": [k for k in intents(after)
                          if k not in intents(before)],
        "intents_removed": [k for k in intents(before)
                            if k not in intents(after)],
        "step_delta": len(after.get("steps") or [])
                      - len(before.get("steps") or []),
        "phase_delta": len(after.get("phases") or [])
                       - len(before.get("phases") or []),
        "risk_before": before.get("risk_level", "low"),
        "risk_after": after.get("risk_level", "low"),
        "risk_increased": risk_rank(after.get("risk_level", "low"))
                          > risk_rank(before.get("risk_level", "low")),
        "approval_newly_required": bool(after.get("requires_approval"))
                                   and not before.get("requires_approval"),
        "same_fingerprint": before.get("fingerprint")
                            == after.get("fingerprint"),
    }


def acceptance_checklist(result: dict, completed=()) -> list[dict]:
    """Acceptance criteria as a checklist tied to phases and progress."""
    done = {int(index) for index in completed}
    steps = result.get("steps") or []
    checklist = []
    for number, criterion in enumerate(
            result.get("acceptance_criteria") or [], start=1):
        owners = [step["index"] for step in steps
                  if criterion in (step.get("acceptance_criteria") or [])]
        checklist.append({
            "number": number, "criterion": criterion,
            "step_indices": owners,
            "agents": sorted({steps[i]["agent"] for i in owners
                              if i < len(steps)}),
            "satisfied": bool(owners) and all(i in done for i in owners),
        })
    return checklist
