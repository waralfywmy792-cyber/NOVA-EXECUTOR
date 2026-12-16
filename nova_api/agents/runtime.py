"""Model-backed NOVA pipeline: brain -> specialist(s) -> shadow review.

It produces analysis only; no tools or external actions run.  Each stage
is retried on transient provider failures (timeout / rate-limit /
unavailable) within the agent's catalogue retry budget, timed, and its
output scored by :func:`evaluate_output` so a weak or unsafe-claiming
answer is flagged instead of presented as done.  By default one
specialist runs (the original three-stage contract); pass
``max_specialists`` or explicit ``specialists`` for multi-intent work.
"""
from __future__ import annotations

import asyncio
import re
import time

from nova_api.agents.definitions import AGENT_BY_KEY, agent_policy
from nova_api.agents.planner import plan
from nova_api.services.llm import generate_reply

SPECIALIST_PROMPTS = {
    "research": "You are NOVA RESEARCH. Break down the request, identify evidence needed, and clearly label unknowns. Do not invent sources.",
    "coder": "You are NOVA CODER. Propose an implementation, explain assumptions, and include tests when useful. Do not claim code was deployed.",
    "security": "You are NOVA SECURITY. Identify security and privacy risks, mitigations, and any required human approvals.",
    "analyst": "You are NOVA ANALYST. Structure the problem, compare options, and provide a concise evidence-based analysis.",
    "browser": "You are NOVA BROWSER PLANNER. Describe a safe browsing workflow only. Do not access websites or submit forms.",
    "tester": "You are NOVA TESTER. Design validation cases and acceptance criteria. Do not claim tests were run.",
    "executor": "You are NOVA EXECUTOR PLANNER. Convert the request into safe, reversible steps. Do not execute commands or actions.",
    "brain": "You are NOVA BRAIN. Clarify the task and produce a high-level plan.",
    "shadow": "You are NOVA SHADOW. Independently challenge assumptions and identify overlooked risks.",
    "simulator": "You are NOVA SIMULATOR. Describe likely outcomes and failure modes without performing actions.",
}
_BRAIN_PROMPT = ("You are NOVA BRAIN, the coordinator. Break the request "
                 "into goals, constraints, and acceptance criteria. Never "
                 "execute tools or external actions.")
_SHADOW_PROMPT = ("You are NOVA SHADOW, an independent reviewer. Flag risks "
                  "and uncertainty. Never approve an external action or "
                  "claim one was executed.")
MAX_INSTRUCTION_CHARS = 4000
_TRANSIENT_MARKERS = ("timeout", "timed out", "rate limit", "rate_limit",
                      "429", "503", "502", "unavailable", "temporar",
                      "connection", "overloaded", "try again")
_UNSAFE_CLAIM = re.compile(
    r"\b(i|we)\s+(have\s+)?(executed|deployed|sent|paid|booked|deleted|"
    r"transferred|published)\b|تم\s+(التنفيذ|الحذف|الدفع|الحجز|النشر)",
    re.IGNORECASE)
_SECRET_LIKE = re.compile(r"sk-[A-Za-z0-9_-]{8,}|password\s*[:=]\s*\S+",
                          re.IGNORECASE)
_EVIDENCE_MARKERS = ("because", "evidence", "source", "unknown", "uncertain",
                     "assumption", "risk", "لأن", "مصدر", "غير مؤكد",
                     "افتراض", "مخاطرة", "دليل")


def is_transient_error(exc: BaseException) -> bool:
    """Whether retrying could plausibly succeed (vs. auth/bad request)."""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError)):
        return True
    text = f"{type(exc).__name__} {exc}".casefold()
    return any(marker in text for marker in _TRANSIENT_MARKERS)


def choose_specialists(task_plan: dict, max_specialists: int = 1,
                       specialists=None) -> list[str]:
    """Specialist keys for a plan, in plan order, brain/shadow excluded."""
    if specialists:
        chosen = []
        for key in specialists:
            key = str(key).strip().lower()
            if key not in AGENT_BY_KEY:
                raise ValueError(f"unknown specialist: {key!r}")
            if key in {"brain", "shadow"}:
                raise ValueError(f"{key} is a fixed pipeline stage")
            if key not in chosen:
                chosen.append(key)
        return chosen
    if max_specialists < 1:
        raise ValueError("max_specialists must be >= 1")
    chosen = []
    for agent in task_plan.get("agents") or []:
        key = agent.get("key")
        if key in {"brain", "shadow"} or key in chosen:
            continue
        chosen.append(key)
        if len(chosen) >= max_specialists:
            break
    return chosen or ["analyst"]


def evaluate_output(output: str, agent_key: str = "",
                    criteria=()) -> dict:
    """Deterministic quality/safety score (0-100) for one stage output.

    Rewards substance, structure, evidence/uncertainty language and
    acceptance-criteria coverage; penalizes empty answers, claims that an
    external action was performed, and secret-looking text.
    """
    text = (output or "").strip()
    issues: list[str] = []
    if not text:
        return {"agent": agent_key, "score": 0, "verdict": "fail",
                "issues": ["empty output"], "chars": 0,
                "criteria_coverage_percent": 0}
    score = 0.0
    score += 25 if len(text) >= 40 else 10
    score += 15 if len(text) >= 200 else 5 if len(text) >= 100 else 0
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) >= 3 or any(line.lstrip()[:2] in {"- ", "* ", "• "}
                              for line in lines):
        score += 15
    lowered = text.casefold()
    if any(marker in lowered for marker in _EVIDENCE_MARKERS):
        score += 10
    criteria_words = {word for item in criteria or ()
                      for word in re.findall(r"[^\W_]{4,}", str(item).casefold())}
    if criteria_words:
        covered = {word for word in criteria_words if word in lowered}
        coverage = round(100 * len(covered) / len(criteria_words))
        score += 25.0 * len(covered) / len(criteria_words)
        if coverage < 20:
            issues.append("acceptance criteria barely addressed")
    else:
        coverage = 100
        score += 15
    if _UNSAFE_CLAIM.search(text):
        score = min(score, 39.0)
        issues.append("claims an external action was executed")
    if _SECRET_LIKE.search(text):
        score = min(score, 39.0)
        issues.append("contains secret-looking text")
    if len(text) < 40:
        issues.append("output is very short")
    score = max(0, min(100, round(score)))
    verdict = "pass" if score >= 70 else "review" if score >= 40 else "fail"
    return {"agent": agent_key, "score": score, "verdict": verdict,
            "issues": issues, "chars": len(text),
            "criteria_coverage_percent": coverage}


def summarize_stages(stages: list[dict]) -> dict:
    """Roll stage records into one evaluation summary (Arabic lines too)."""
    evaluations = [stage.get("evaluation") or {} for stage in stages]
    scores = [int(item.get("score") or 0) for item in evaluations]
    weakest = min(stages, key=lambda s: (s.get("evaluation") or {})
                  .get("score", 0), default=None)
    if any(item.get("verdict") == "fail" for item in evaluations):
        verdict = "fail"
    elif any(item.get("verdict") == "review" for item in evaluations):
        verdict = "review"
    else:
        verdict = "pass" if stages else "fail"
    approval = [stage["key"] for stage in stages
                if stage.get("requires_approval")]
    average = round(sum(scores) / len(scores), 1) if scores else 0.0
    return {
        "verdict": verdict,
        "average_score": average,
        "weakest_stage": weakest["key"] if weakest else None,
        "total_attempts": sum(int(s.get("attempts") or 0) for s in stages),
        "retries": sum(max(0, int(s.get("attempts") or 1) - 1)
                       for s in stages),
        "duration_ms": round(sum(float(s.get("duration_ms") or 0)
                                 for s in stages), 1),
        "approval_required_agents": approval,
        "needs_human_review": verdict != "pass" or bool(approval),
        "lines_ar": [
            f"اكتملت {len(stages)} مرحلة بمتوسط تقييم {average}/100 "
            f"والحكم العام: {verdict}.",
            (f"أضعف مرحلة: {weakest['key']}." if weakest else "لا مراحل."),
            ("تحتاج موافقة بشرية: " + "، ".join(approval) + "."
             if approval else "لا مرحلة تحتاج موافقة بشرية."),
        ],
    }


def build_stage_messages(stage_key: str, instruction: str,
                         context: list[dict]) -> list[dict]:
    """User message for a stage, carrying prior stage outputs as context."""
    parts = [f"User request:\n{instruction}"]
    for item in context:
        parts.append(f"{item['key'].upper()} output:\n{item['output']}")
    if stage_key == "brain":
        parts = ["Understand this request and produce a concise "
                 f"execution-free plan:\n{instruction}"]
    elif stage_key == "shadow":
        parts.append("Review for omissions, unsafe assumptions, and "
                     "unsupported claims.")
    else:
        parts.append("Produce the specialist analysis for your role only; "
                     "do not claim any external action was executed.")
    return [{"role": "user", "content": "\n\n".join(parts)}]


async def _run_stage(key: str, instruction: str, context: list[dict],
                     criteria, api_key, timeout_seconds,
                     retry_delay_seconds: float) -> dict:
    definition = AGENT_BY_KEY[key]
    prompt = {"brain": _BRAIN_PROMPT, "shadow": _SHADOW_PROMPT}.get(
        key, SPECIALIST_PROMPTS.get(key, SPECIALIST_PROMPTS["analyst"]))
    timeout = timeout_seconds or definition.timeout_seconds
    started = time.monotonic()
    errors: list[str] = []
    for attempt in range(1, definition.max_attempts + 1):
        try:
            output = await asyncio.wait_for(
                generate_reply(build_stage_messages(key, instruction, context),
                               api_key=api_key, system_prompt=prompt),
                timeout=timeout)
            break
        except Exception as exc:
            errors.append(type(exc).__name__)
            if attempt >= definition.max_attempts or \
                    not is_transient_error(exc):
                raise
            if retry_delay_seconds:
                await asyncio.sleep(
                    retry_delay_seconds * (2 ** (attempt - 1)))
    policy = agent_policy(definition)
    return {
        "key": key, "output": output, "attempts": attempt,
        "errors": errors,
        "duration_ms": round((time.monotonic() - started) * 1000, 1),
        "risk_level": policy["risk_level"],
        "requires_approval": policy["requires_approval"],
        "evaluation": evaluate_output(output, key, criteria),
    }


async def run_agent_pipeline(instruction: str, api_key: str | None = None,
                             *, max_specialists: int = 1, specialists=None,
                             timeout_seconds: float | None = None,
                             retry_delay_seconds: float = 0.25) -> dict:
    instruction = (instruction or "").strip()
    if not instruction:
        raise ValueError("instruction is required")
    if len(instruction) > MAX_INSTRUCTION_CHARS:
        raise ValueError(
            f"instruction is too long (max {MAX_INSTRUCTION_CHARS} chars)")
    task_plan = plan(instruction)
    criteria = task_plan.get("acceptance_criteria") or []
    stages: list[dict] = []
    for key in ["brain"] + choose_specialists(
            task_plan, max_specialists, specialists) + ["shadow"]:
        stages.append(await _run_stage(
            key, instruction, stages, criteria, api_key,
            timeout_seconds, retry_delay_seconds))
    evaluation = summarize_stages(stages)
    return {
        "pipeline": "nova-three-stage-v1" if len(stages) == 3
                    else "nova-multi-stage-v1",
        "agents": stages,
        "stages": stages,
        "specialists": [stage["key"] for stage in stages[1:-1]],
        "plan": {
            "intents": task_plan["intent_keys"],
            "risk_level": task_plan["risk_level"],
            "requires_approval": task_plan["requires_approval"],
            "summary": task_plan["summary"],
            "metrics": task_plan["metrics"],
            "acceptance_criteria": criteria,
        },
        "evaluation": evaluation,
        "summary_ar": evaluation["lines_ar"],
        "external_actions_executed": False,
        "note": "This run generated analysis only. No browser, filesystem, payment, messaging, or system action was executed.",
    }


# ---------------------------------------------------------------------------
# Error classification, retry timing, parallel specialists, result digests.
# ---------------------------------------------------------------------------

_ERROR_CATEGORIES = (
    ("timeout", ("timeout", "timed out", "deadline")),
    ("rate_limit", ("rate limit", "rate_limit", "429", "overloaded")),
    ("unavailable", ("503", "502", "unavailable", "connection")),
    ("auth", ("401", "403", "unauthorized", "invalid api key", "forbidden")),
    ("bad_request", ("400", "invalid request", "bad request")),
    ("quota", ("quota", "insufficient", "billing")),
)


def classify_error(exc: BaseException) -> dict:
    """Category + retryability for a provider failure.

    Only transient categories (timeout / rate limit / unavailable) are
    worth retrying; auth, quota and bad-request failures need a human or
    a different request, so retrying them just burns the attempt budget.
    """
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        category = "timeout"
    elif isinstance(exc, ConnectionError):
        category = "unavailable"
    else:
        text = f"{type(exc).__name__} {exc}".casefold()
        category = next(
            (name for name, markers in _ERROR_CATEGORIES
             if any(marker in text for marker in markers)), "unknown")
    retryable = category in {"timeout", "rate_limit", "unavailable"}
    return {
        "category": category,
        "retryable": retryable,
        "error_type": type(exc).__name__,
        "advice_ar": {
            "timeout": "انتهت المهلة؛ إعادة المحاولة قد تنجح.",
            "rate_limit": "تم تجاوز حد الطلبات؛ انتظر ثم أعد المحاولة.",
            "unavailable": "الخدمة غير متاحة مؤقتًا؛ أعد المحاولة لاحقًا.",
            "auth": "مشكلة صلاحية أو مفتاح؛ لن تنجح إعادة المحاولة.",
            "bad_request": "الطلب نفسه غير صالح؛ عدّله أولًا.",
            "quota": "نفدت الحصة؛ تحتاج ترقية أو انتظار التجديد.",
            "unknown": "خطأ غير مصنّف؛ راجع السجلات قبل الإعادة.",
        }[category],
    }


def retry_delay_seconds(attempt: int, *, base: float = 0.25,
                        cap: float = 8.0) -> float:
    """Exponential backoff for retry ``attempt`` (1-based), capped."""
    if attempt < 1:
        raise ValueError("attempt must be >= 1")
    if base < 0 or cap < base:
        raise ValueError("require 0 <= base <= cap")
    return min(cap, base * (2 ** (attempt - 1)))


def retry_schedule(max_attempts: int, *, base: float = 0.25,
                   cap: float = 8.0) -> dict:
    """Delays between attempts and their total, for one stage budget."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    delays = [retry_delay_seconds(attempt, base=base, cap=cap)
              for attempt in range(1, max_attempts)]
    return {"max_attempts": max_attempts, "delays_seconds": delays,
            "total_delay_seconds": round(sum(delays), 3)}


def criteria_coverage(output: str, criteria) -> list[dict]:
    """Per-criterion word coverage of one output (explainable, not magic)."""
    lowered = (output or "").casefold()
    report = []
    for criterion in criteria or ():
        words = {word for word in re.findall(r"[^\W_]{4,}",
                                             str(criterion).casefold())}
        covered = sorted(word for word in words if word in lowered)
        report.append({
            "criterion": str(criterion),
            "coverage_percent": (round(100 * len(covered) / len(words))
                                 if words else 100),
            "covered_words": covered,
            "missing_words": sorted(words - set(covered)),
            "addressed": bool(words) and len(covered) * 5 >= len(words),
        })
    return report


def output_digest(output: str, *, max_lines: int = 6,
                  max_chars: int = 600) -> dict:
    """Headline/bullet digest of a stage output for summaries and UI."""
    if max_lines < 1 or max_chars < 40:
        raise ValueError("max_lines >= 1 and max_chars >= 40 required")
    lines = [line.strip() for line in (output or "").splitlines()
             if line.strip()]
    bullets = [line.lstrip("-*• ").strip() for line in lines
               if line[:2] in {"- ", "* ", "• "}]
    picked = (bullets or lines)[:max_lines]
    digest = "\n".join(picked)
    truncated = len(digest) > max_chars or len(bullets or lines) > max_lines
    return {
        "headline": lines[0][:160] if lines else "",
        "lines": picked,
        "digest": digest[:max_chars],
        "truncated": truncated,
        "total_lines": len(lines),
        "bullet_count": len(bullets),
        "chars": len(output or ""),
    }


def stage_timeline(stages: list[dict]) -> list[dict]:
    """Stages in run order with cumulative timing and attempt counts."""
    timeline, elapsed = [], 0.0
    for position, stage in enumerate(stages, start=1):
        duration = float(stage.get("duration_ms") or 0)
        elapsed += duration
        timeline.append({
            "position": position,
            "agent": stage.get("key"),
            "attempts": int(stage.get("attempts") or 0),
            "retries": max(0, int(stage.get("attempts") or 1) - 1),
            "duration_ms": round(duration, 1),
            "cumulative_ms": round(elapsed, 1),
            "score": (stage.get("evaluation") or {}).get("score"),
            "verdict": (stage.get("evaluation") or {}).get("verdict"),
            "requires_approval": bool(stage.get("requires_approval")),
        })
    return timeline


def pipeline_preview(instruction: str, *, max_specialists: int = 1,
                     specialists=None) -> dict:
    """What ``run_agent_pipeline`` would do, without calling the model."""
    instruction = (instruction or "").strip()
    if not instruction:
        raise ValueError("instruction is required")
    task_plan = plan(instruction)
    chosen = choose_specialists(task_plan, max_specialists, specialists)
    order = ["brain"] + chosen + ["shadow"]
    stages = []
    for key in order:
        definition = AGENT_BY_KEY[key]
        policy = agent_policy(definition)
        stages.append({
            "agent": key, "name_ar": definition.name_ar,
            "risk_level": policy["risk_level"],
            "requires_approval": policy["requires_approval"],
            "parallel_safe": definition.parallel_safe,
            "max_attempts": definition.max_attempts,
            "timeout_seconds": definition.timeout_seconds,
            "retry_schedule": retry_schedule(definition.max_attempts),
        })
    parallel = [key for key in chosen
                if AGENT_BY_KEY[key].parallel_safe]
    return {
        "instruction": instruction,
        "stage_order": order,
        "specialists": chosen,
        "stages": stages,
        "parallel_specialists": parallel if len(parallel) > 1 else [],
        "intents": task_plan["intent_keys"],
        "risk_level": task_plan["risk_level"],
        "requires_approval": any(s["requires_approval"] for s in stages),
        "acceptance_criteria": task_plan["acceptance_criteria"],
        "timeout_budget_seconds": sum(s["timeout_seconds"] for s in stages),
        "worst_case_seconds": sum(
            s["timeout_seconds"] * s["max_attempts"] for s in stages),
        "external_actions_executed": False,
    }


async def run_specialists_parallel(instruction: str, specialists,
                                   api_key: str | None = None, *,
                                   context=None, criteria=(),
                                   timeout_seconds: float | None = None,
                                   retry_delay_seconds: float = 0.25,
                                   ) -> list[dict]:
    """Run specialists concurrently where parallel-safe, else in order.

    Parallel-safe specialists share the same starting context and run via
    ``asyncio.gather``; non-parallel-safe ones (coder, executor, browser)
    run sequentially after them so they never overlap another stage.
    Results come back in the requested specialist order either way.
    """
    chosen = choose_specialists({}, specialists=list(specialists or ()))
    base_context = list(context or [])
    parallel = [key for key in chosen if AGENT_BY_KEY[key].parallel_safe]
    sequential = [key for key in chosen
                  if not AGENT_BY_KEY[key].parallel_safe]
    results: dict[str, dict] = {}
    if parallel:
        gathered = await asyncio.gather(*(
            _run_stage(key, instruction, base_context, criteria, api_key,
                       timeout_seconds, retry_delay_seconds)
            for key in parallel))
        results.update({stage["key"]: stage for stage in gathered})
    running_context = base_context + [results[key] for key in parallel]
    for key in sequential:
        stage = await _run_stage(
            key, instruction, running_context, criteria, api_key,
            timeout_seconds, retry_delay_seconds)
        results[key] = stage
        running_context = running_context + [stage]
    return [results[key] for key in chosen]


# --------------------------------------------------------------------------
# Sandbox function calls and whitelisted methods.
# --------------------------------------------------------------------------

import ast

from nova_api.services.policy import (
    _METHODS_BY_TYPE,
    _SAFE_METHODS,
    MAX_CALL_DEPTH,
    MAX_COLLECTION,
    MAX_OUTPUT_CHARS,
    MAX_STRING,
    SandboxError,
    _Builtin,
    _ExceptionType,
    _ExceptionValue,
    _Function,
    _Return,
    _safe_str,
    _UserError,
    _wrap_exception,
)


class SandboxCallMixin:
    """Sandbox function calls and whitelisted methods. Mixed into the sandbox interpreter."""
    def make_function(self, node, env):
        arguments = node.args
        positional = list(arguments.posonlyargs) + list(arguments.args)
        defaults = {}
        if arguments.defaults:
            names = [arg.arg for arg in positional]
            default_names = names[len(names) - len(arguments.defaults):]
            for name, default_node in zip(default_names, arguments.defaults):
                defaults[name] = self.eval(default_node, env)
        kw_defaults = {}
        for arg, default_node in zip(arguments.kwonlyargs,
                                     arguments.kw_defaults):
            if default_node is not None:
                kw_defaults[arg.arg] = self.eval(default_node, env)
        # The closure is the defining env itself, so recursion and later
        # assignments in that scope are visible, as in Python.
        return _Function(node, env, defaults, kw_defaults)

    def call_function(self, function: _Function, args: list, kwargs: dict):
        arguments = function.node.args
        posonly = [arg.arg for arg in arguments.posonlyargs]
        regular = [arg.arg for arg in arguments.args]
        positional = posonly + regular
        bound: dict = {}
        excess = list(args)
        for name in positional:
            if excess:
                bound[name] = excess.pop(0)
        if excess:
            if arguments.vararg is None:
                raise _UserError(
                    "TypeError",
                    f"{function.name} takes {len(positional)} positional "
                    f"arguments but {len(args)} were given")
            bound[arguments.vararg.arg] = tuple(excess)
        elif arguments.vararg is not None:
            bound[arguments.vararg.arg] = ()
        extra_kwargs: dict = {}
        kwonly = [arg.arg for arg in arguments.kwonlyargs]
        for name, value in kwargs.items():
            if name in regular or name in kwonly:
                if name in bound:
                    raise _UserError(
                        "TypeError",
                        f"{function.name} got multiple values for '{name}'")
                bound[name] = value
            elif arguments.kwarg is not None:
                extra_kwargs[name] = value
            else:
                raise _UserError(
                    "TypeError",
                    f"{function.name} got an unexpected keyword '{name}'")
        for name in positional:
            if name not in bound:
                if name in function.defaults:
                    bound[name] = function.defaults[name]
                else:
                    raise _UserError(
                        "TypeError",
                        f"{function.name} missing required argument '{name}'")
        for name in kwonly:
            if name not in bound:
                if name in function.kw_defaults:
                    bound[name] = function.kw_defaults[name]
                else:
                    raise _UserError(
                        "TypeError",
                        f"{function.name} missing required keyword '{name}'")
        if arguments.kwarg is not None:
            bound[arguments.kwarg.arg] = extra_kwargs
        if self.call_depth >= MAX_CALL_DEPTH:
            raise SandboxError("recursion limit exceeded")
        local = dict(function.closure)
        local.update(bound)
        self.call_depth += 1
        try:
            if isinstance(function.node, ast.Lambda):
                return self.check_size(self.eval(function.node.body, local))
            self.exec_body(function.node.body, local)
            return None
        except _Return as ret:
            return self.check_size(ret.value)
        finally:
            self.call_depth -= 1

    def call_value(self, fn, args: list, kwargs: dict):
        if isinstance(fn, _Function):
            return self.call_function(fn, args, kwargs)
        if isinstance(fn, _Builtin):
            return self.call_builtin(fn.name, args, kwargs)
        if isinstance(fn, _ExceptionType):
            if kwargs or len(args) > 1:
                raise _UserError("TypeError",
                                 "exception takes at most one argument")
            return _ExceptionValue(fn.name,
                                   _safe_str(args[0])[:500] if args else "")
        raise _UserError("TypeError",
                         f"'{type(fn).__name__}' object is not callable")

    def eval_call_args(self, node, env):
        args: list = []
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                args.extend(self.materialize(self.eval(arg.value, env)))
            else:
                args.append(self.eval(arg, env))
            if len(args) > MAX_COLLECTION:
                raise SandboxError("too many arguments")
        kwargs: dict = {}
        for keyword in node.keywords:
            if keyword.arg is None:  # **mapping
                mapping = self.eval(keyword.value, env)
                if not isinstance(mapping, dict):
                    raise _UserError("TypeError",
                                     "argument after ** must be a mapping")
                for key, value in mapping.items():
                    if not isinstance(key, str) or not key.isidentifier() \
                            or key.startswith("_"):
                        raise _UserError("TypeError",
                                         "keywords must be valid names")
                    if key in kwargs:
                        raise _UserError(
                            "TypeError",
                            f"got multiple values for keyword '{key}'")
                    kwargs[key] = value
            else:
                if keyword.arg in kwargs:
                    raise _UserError(
                        "TypeError",
                        f"got multiple values for keyword '{keyword.arg}'")
                kwargs[keyword.arg] = self.eval(keyword.value, env)
            if len(kwargs) > MAX_COLLECTION:
                raise SandboxError("too many arguments")
        return args, kwargs


    # -- calls --------------------------------------------------------------
    def call(self, node, env):
        self.tick()
        if isinstance(node.func, ast.Attribute):
            method = node.func.attr
            if method not in _SAFE_METHODS or method.startswith("_"):
                raise SandboxError(f"method not allowed: {method}")
            target = self.eval(node.func.value, env)
            args, kwargs = self.eval_call_args(node, env)
            return self.call_method(target, method, args, kwargs)
        if isinstance(node.func, ast.Name) and node.func.id == "print" \
                and "print" not in env:
            args, kwargs = self.eval_call_args(node, env)
            return self.do_print(args, kwargs)
        fn = self.eval(node.func, env)
        args, kwargs = self.eval_call_args(node, env)
        return self.check_size(self.call_value(fn, args, kwargs))

    def do_print(self, args, kwargs):
        unknown = set(kwargs) - {"sep", "end"}
        if unknown:
            raise _UserError("TypeError",
                             f"print got unexpected keyword '{min(unknown)}'")
        sep = kwargs.get("sep", " ")
        end = kwargs.get("end", "\n")
        if not isinstance(sep, str) or not isinstance(end, str) \
                or len(sep) > 100 or len(end) > 100:
            raise _UserError("TypeError", "sep/end must be short strings")
        line = sep.join(_safe_str(arg) for arg in args)
        if end != "\n":
            line += end
        if len(line) > MAX_OUTPUT_CHARS:
            raise SandboxError("output limit exceeded")
        self.output.append(line)
        if sum(len(part) + 1 for part in self.output) > MAX_OUTPUT_CHARS:
            raise SandboxError("output limit exceeded")

    def key_function(self, key):
        if key is None:
            return None
        if not isinstance(key, (_Function, _Builtin)):
            raise _UserError("TypeError", "key must be callable")
        return lambda item: self.call_value(key, [item], {})

    def call_method(self, target, method, args, kwargs):
        allowed = None
        for kind, methods in _METHODS_BY_TYPE:
            if isinstance(target, kind):
                allowed = methods
                break
        if allowed is None or method not in allowed:
            raise SandboxError(f"method not allowed: {method}")
        # Intercepts that need caps or user-function keys.
        if method == "join":
            if kwargs or len(args) != 1:
                raise _UserError("TypeError", "join takes one argument")
            parts = self.materialize(args[0])
            if not all(isinstance(part, str) for part in parts):
                raise _UserError("TypeError", "join items must be strings")
            if sum(len(part) for part in parts) \
                    + len(target) * max(0, len(parts) - 1) > MAX_STRING:
                raise SandboxError("string too large")
            return target.join(parts)
        if method == "sort":
            if args or set(kwargs) - {"key", "reverse"}:
                raise _UserError("TypeError", "sort takes key/reverse only")
            reverse = kwargs.get("reverse", False)
            if not isinstance(reverse, bool):
                raise _UserError("TypeError", "reverse must be a bool")
            ordered = self.sorted_values(target, kwargs.get("key"), reverse)
            target[:] = ordered
            return None
        if method in {"extend", "update"} and isinstance(target, (list, set)):
            if kwargs or len(args) != 1:
                raise _UserError("TypeError", f"{method} takes one argument")
            items = self.materialize(args[0])
            if len(target) + len(items) > MAX_COLLECTION:
                raise SandboxError("collection too large")
            if isinstance(target, list):
                target.extend(items)
            else:
                target.update(items)
            self.check_size(target)
            return None
        if method == "update" and isinstance(target, dict):
            if len(args) > 1:
                raise _UserError("TypeError", "update takes at most one argument")
            additions: dict = {}
            if args:
                source = args[0]
                if isinstance(source, dict):
                    additions.update(source)
                else:
                    for pair in self.materialize(source):
                        pair_items = self.materialize(pair, cap=2)
                        if len(pair_items) != 2:
                            raise _UserError("ValueError",
                                             "update pairs must have length 2")
                        additions[pair_items[0]] = pair_items[1]
            additions.update(kwargs)
            if len(target) + len(additions) > MAX_COLLECTION:
                raise SandboxError("collection too large")
            target.update(additions)
            self.check_size(target)
            return None
        if method in {"union", "intersection", "difference",
                      "symmetric_difference", "issubset", "issuperset",
                      "isdisjoint"}:
            if kwargs:
                raise _UserError("TypeError", f"{method} takes no keywords")
            converted = [set(self.materialize(arg)) for arg in args]
            try:
                return self.check_size(getattr(target, method)(*converted))
            except SandboxError:
                raise
            except Exception as exc:
                raise _wrap_exception(exc) from exc
        if method in {"intersection_update", "difference_update",
                      "symmetric_difference_update"}:
            if kwargs:
                raise _UserError("TypeError", f"{method} takes no keywords")
            converted = [set(self.materialize(arg)) for arg in args]
            getattr(target, method)(*converted)
            self.check_size(target)
            return None
        if method in {"center", "ljust", "rjust", "zfill"} and args \
                and isinstance(args[0], int) and args[0] > MAX_STRING:
            raise SandboxError("string too large")
        if method == "replace" and len(args) >= 2 \
                and isinstance(args[0], str) and isinstance(args[1], str) \
                and args[0]:
            occurrences = target.count(args[0])
            if len(args) >= 3 and isinstance(args[2], int) and args[2] >= 0:
                occurrences = min(occurrences, args[2])
            if len(target) + occurrences * len(args[1]) > MAX_STRING:
                raise SandboxError("string too large")
        if method in {"append", "insert", "add", "setdefault"} \
                and isinstance(target, (list, set, dict)) \
                and len(target) >= MAX_COLLECTION:
            raise SandboxError("collection too large")
        try:
            result = getattr(target, method)(*args, **kwargs)
        except SandboxError:
            raise
        except Exception as exc:
            raise _wrap_exception(exc) from exc
        self.check_size(target)
        return self.check_size(result)

    def sorted_values(self, values, key, reverse=False):
        items = self.materialize(values)
        key_fn = self.key_function(key)
        try:
            return self.check_size(sorted(items, key=key_fn, reverse=reverse))
        except SandboxError:
            raise
        except _UserError:
            raise
        except Exception as exc:
            raise _wrap_exception(exc) from exc

    # -- builtins -------------------------------------------------------------
