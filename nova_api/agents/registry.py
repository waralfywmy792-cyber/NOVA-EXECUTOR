"""Runtime registry of NOVA agents, synced with the canonical catalogue.

``definitions.AGENTS`` is the source of truth for capabilities, risk and
retry budgets; this registry is the mutable runtime view (agents can be
registered, replaced, disabled or snapshotted) that dispatch code queries.
The module-level ``registry`` starts synced with the whole catalogue while
keeping the original ``NOVA_BRAIN``/``NOVA_RESEARCH``/``NOVA_TESTER``
names and purposes.
"""
from dataclasses import dataclass, field

from nova_api.agents.definitions import (
    AGENTS,
    RISK_LEVELS,
    agent_policy,
    normalize_capabilities,
    risk_rank,
)


@dataclass(frozen=True)
class Agent:
    name: str
    purpose: str
    key: str = ""
    capabilities: tuple[str, ...] = field(default_factory=tuple)
    risk_level: str = "low"
    requires_approval: bool = False
    parallel_safe: bool = True
    max_retries: int = 2
    timeout_seconds: int = 300
    enabled: bool = True
    tags: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.name.strip() or not self.purpose.strip():
            raise ValueError("agent name and purpose are required")
        key = (self.key or self.name.removeprefix("NOVA_")).strip().lower()
        object.__setattr__(self, "key", key)
        object.__setattr__(
            self, "capabilities", normalize_capabilities(self.capabilities))
        object.__setattr__(
            self, "tags", normalize_capabilities(self.tags))
        if self.risk_level not in RISK_LEVELS:
            raise ValueError(f"unknown risk_level: {self.risk_level!r}")
        if self.max_retries < 0 or self.timeout_seconds <= 0:
            raise ValueError("max_retries >= 0 and timeout_seconds > 0 required")
        if self.risk_level == "high" and not self.requires_approval:
            object.__setattr__(self, "requires_approval", True)

    @property
    def max_attempts(self) -> int:
        return 1 + self.max_retries

    def has_capability(self, capability: str) -> bool:
        return str(capability).strip().lower() in self.capabilities

    def retry_policy(self) -> dict:
        """Attempt/timeout budget, same shape as the catalogue agents."""
        return {
            "max_retries": self.max_retries,
            "max_attempts": self.max_attempts,
            "timeout_seconds": self.timeout_seconds,
            "worst_case_seconds": self.max_attempts * self.timeout_seconds,
        }

    def with_tags(self, tags) -> "Agent":
        """Copy with ``tags`` merged in (the original stays frozen)."""
        data = self.to_dict()
        data["tags"] = list(normalize_capabilities(
            list(self.tags) + list(tags or ())))
        return Agent.from_dict(data)

    def without_tags(self, tags) -> "Agent":
        drop = set(normalize_capabilities(tags))
        data = self.to_dict()
        data["tags"] = [tag for tag in self.tags if tag not in drop]
        return Agent.from_dict(data)

    def to_dict(self) -> dict:
        return {
            "name": self.name, "key": self.key, "purpose": self.purpose,
            "capabilities": list(self.capabilities),
            "risk_level": self.risk_level,
            "requires_approval": self.requires_approval,
            "parallel_safe": self.parallel_safe,
            "max_retries": self.max_retries,
            "max_attempts": self.max_attempts,
            "timeout_seconds": self.timeout_seconds,
            "enabled": self.enabled, "tags": list(self.tags),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Agent":
        return cls(
            name=data["name"], purpose=data["purpose"],
            key=data.get("key", ""),
            capabilities=tuple(data.get("capabilities") or ()),
            risk_level=data.get("risk_level", "low"),
            requires_approval=bool(data.get("requires_approval")),
            parallel_safe=bool(data.get("parallel_safe", True)),
            max_retries=int(data.get("max_retries", 2)),
            timeout_seconds=int(data.get("timeout_seconds", 300)),
            enabled=bool(data.get("enabled", True)),
            tags=tuple(data.get("tags") or ()),
        )


class AgentRegistry:
    def __init__(self) -> None:
        self._agents: dict[str, Agent] = {}

    # -- container protocol -------------------------------------------------
    def __len__(self) -> int:
        return len(self._agents)

    def __contains__(self, name: str) -> bool:
        return name in self._agents or self.get_by_key(name) is not None

    def __iter__(self):
        return iter(self.list_agents())

    # -- registration -------------------------------------------------------
    def register(self, agent: Agent) -> None:
        if agent.name in self._agents:
            raise ValueError(f"Agent already registered: {agent.name}")
        if any(other.key == agent.key for other in self._agents.values()):
            raise ValueError(f"Agent key already registered: {agent.key}")
        self._agents[agent.name] = agent

    def register_many(self, agents) -> int:
        """Register a batch atomically: one bad entry registers none."""
        agents = list(agents)
        names = [agent.name for agent in agents]
        keys = [agent.key for agent in agents]
        if len(names) != len(set(names)) or len(keys) != len(set(keys)):
            raise ValueError("duplicate agent in batch")
        for agent in agents:
            if agent.name in self._agents or agent.key in {
                    other.key for other in self._agents.values()}:
                raise ValueError(f"Agent already registered: {agent.name}")
        for agent in agents:
            self._agents[agent.name] = agent
        return len(agents)

    def replace(self, agent: Agent) -> Agent | None:
        """Explicitly swap an agent (same name/key); returns the old one."""
        old = self._agents.get(agent.name) or self.get_by_key(agent.key)
        if old is not None and old.name != agent.name:
            del self._agents[old.name]
        self._agents[agent.name] = agent
        return old

    def unregister(self, name: str) -> Agent | None:
        agent = self._agents.pop(name, None)
        if agent is None:
            by_key = self.get_by_key(name)
            if by_key is not None:
                agent = self._agents.pop(by_key.name)
        return agent

    def set_enabled(self, name: str, enabled: bool) -> Agent:
        """Enable/disable without losing the registration (frozen copy)."""
        agent = self.get(name) or self.get_by_key(name)
        if agent is None:
            raise KeyError(f"unknown agent: {name!r}")
        data = agent.to_dict()
        data["enabled"] = bool(enabled)
        updated = Agent.from_dict(data)
        self._agents[updated.name] = updated
        return updated

    # -- lookup -------------------------------------------------------------
    def get(self, name: str) -> Agent | None:
        return self._agents.get(name)

    def get_by_key(self, key: str) -> Agent | None:
        wanted = str(key or "").strip().lower()
        return next((agent for agent in self._agents.values()
                     if agent.key == wanted), None)

    def get_required(self, name: str) -> Agent:
        agent = self.get(name) or self.get_by_key(name)
        if agent is None:
            raise KeyError(f"unknown agent: {name!r}")
        return agent

    def list_agents(self) -> list[Agent]:
        return list(self._agents.values())

    def names(self) -> list[str]:
        return sorted(self._agents)

    def keys(self) -> list[str]:
        return sorted(agent.key for agent in self._agents.values())

    def search(self, query: str) -> list[Agent]:
        """Agents whose name, purpose, key or capability contains the text."""
        needle = (query or "").strip().casefold()
        if not needle:
            return self.list_agents()
        return [agent for agent in self._agents.values()
                if needle in agent.name.casefold()
                or needle in agent.purpose.casefold()
                or needle in agent.key
                or any(needle in cap for cap in agent.capabilities)]

    def find(self, *, capability=None, capabilities=(), risk_level=None,
             max_risk_level=None, parallel_safe=None,
             requires_approval=None, enabled=None) -> list[Agent]:
        wanted = normalize_capabilities(
            list(capabilities) + ([capability] if capability else []))
        result = []
        for agent in self._agents.values():
            if wanted and not all(agent.has_capability(c) for c in wanted):
                continue
            if risk_level is not None and agent.risk_level != risk_level:
                continue
            if max_risk_level is not None and \
                    risk_rank(agent.risk_level) > risk_rank(max_risk_level):
                continue
            if parallel_safe is not None and \
                    agent.parallel_safe is not parallel_safe:
                continue
            if requires_approval is not None and \
                    agent.requires_approval is not requires_approval:
                continue
            if enabled is not None and agent.enabled is not enabled:
                continue
            result.append(agent)
        return result

    def rank(self, required=(), *, enabled_only=True,
             approval_free=False) -> list[dict]:
        """Registered agents scored against required capabilities."""
        required = normalize_capabilities(required)
        ranked = []
        for agent in self._agents.values():
            if enabled_only and not agent.enabled:
                continue
            if approval_free and agent.requires_approval:
                continue
            covered = [c for c in required if agent.has_capability(c)]
            score = (100.0 * len(covered) / len(required)) if required else 0.0
            score -= 5.0 * risk_rank(agent.risk_level)
            if agent.requires_approval:
                score -= 15.0
            ranked.append({
                "name": agent.name, "key": agent.key,
                "score": round(score, 2), "covered": covered,
                "missing": [c for c in required if c not in covered],
                "risk_level": agent.risk_level,
                "requires_approval": agent.requires_approval,
            })
        ranked.sort(key=lambda item: (-item["score"], item["key"]))
        return ranked

    # -- catalogue sync / snapshot ------------------------------------------
    def sync_from_definitions(self, *, overwrite=False) -> dict:
        """Register every catalogue agent not present yet.

        Existing registrations keep their name/purpose; with
        ``overwrite=True`` their metadata is refreshed from the catalogue
        (used for the three original agents so they gain capabilities).
        """
        added, refreshed = [], []
        for definition in AGENTS:
            existing = self.get_by_key(definition.key)
            agent = Agent(
                name=existing.name if existing else f"NOVA_{definition.key.upper()}",
                purpose=existing.purpose if existing else definition.purpose,
                key=definition.key,
                capabilities=definition.capabilities,
                risk_level=definition.risk_level,
                requires_approval=definition.requires_approval,
                parallel_safe=definition.parallel_safe,
                max_retries=definition.max_retries,
                timeout_seconds=definition.timeout_seconds,
                enabled=existing.enabled if existing else True,
                tags=existing.tags if existing else (),
            )
            if existing is None:
                self._agents[agent.name] = agent
                added.append(agent.key)
            elif overwrite:
                self._agents[agent.name] = agent
                refreshed.append(agent.key)
        return {"added": added, "refreshed": refreshed,
                "total": len(self._agents)}

    def missing_from_definitions(self) -> list[str]:
        return [d.key for d in AGENTS if self.get_by_key(d.key) is None]

    def snapshot(self) -> dict:
        return {"agents": [agent.to_dict() for agent in self.list_agents()]}

    @classmethod
    def from_snapshot(cls, snapshot: dict) -> "AgentRegistry":
        restored = cls()
        restored.register_many(
            Agent.from_dict(data) for data in snapshot.get("agents") or [])
        return restored

    def summary(self) -> dict:
        agents = self.list_agents()
        return {
            "total": len(agents),
            "enabled": sum(1 for agent in agents if agent.enabled),
            "disabled": [a.key for a in agents if not a.enabled],
            "by_risk": {level: sum(1 for a in agents
                                   if a.risk_level == level)
                        for level in RISK_LEVELS},
            "approval_required": [a.key for a in agents
                                  if a.requires_approval],
            "parallel_safe": [a.key for a in agents if a.parallel_safe],
            "capabilities": sorted(
                {cap for agent in agents for cap in agent.capabilities}),
            "missing_from_definitions": self.missing_from_definitions(),
            "catalogue_policies": {
                d.key: agent_policy(d)["risk_level"] for d in AGENTS},
        }

    # -- health, capacity and team selection --------------------------------
    def by_tag(self, tag: str) -> list[Agent]:
        wanted = str(tag or "").strip().lower()
        return [a for a in self._agents.values() if wanted in a.tags]
    def tag_index(self) -> dict[str, list[str]]:
        index: dict[str, list[str]] = {}
        for agent in self._agents.values():
            for tag in agent.tags:
                index.setdefault(tag, []).append(agent.key)
        return dict(sorted(index.items()))
    def set_tags(self, name: str, tags, *, remove=False) -> Agent:
        agent = self.get_required(name)
        updated = agent.without_tags(tags) if remove else agent.with_tags(tags)
        self._agents[updated.name] = updated
        return updated
    def set_enabled_many(self, names, enabled: bool) -> dict:
        """Enable/disable a batch; unknown names reported, not fatal."""
        changed, unknown = [], []
        for name in names or ():
            try:
                changed.append(self.set_enabled(name, enabled).key)
            except KeyError:
                unknown.append(str(name))
        return {"changed": changed, "unknown": unknown, "enabled": bool(enabled)}
    def capability_matrix(self) -> dict[str, list[str]]:
        """Capability -> enabled agent keys providing it right now."""
        matrix: dict[str, list[str]] = {}
        for agent in self._agents.values():
            if agent.enabled:
                for capability in agent.capabilities:
                    matrix.setdefault(capability, []).append(agent.key)
        return dict(sorted(matrix.items()))
    def unavailable_capabilities(self) -> list[str]:
        """Catalogue capabilities no enabled agent currently provides."""
        return sorted({cap for d in AGENTS for cap in d.capabilities}
                      - set(self.capability_matrix()))
    def drift_from_definitions(self) -> list[dict]:
        """Registered metadata that no longer matches the catalogue."""
        drift = []
        for definition in AGENTS:
            agent = self.get_by_key(definition.key)
            if agent is None:
                drift.append({"agent": definition.key, "field": "presence",
                              "registered": None, "catalogue": "present"})
                continue
            checks = {
                "capabilities": (list(agent.capabilities),
                                 list(definition.capabilities)),
                "risk_level": (agent.risk_level, definition.risk_level),
                "requires_approval": (agent.requires_approval,
                                      definition.requires_approval),
                "parallel_safe": (agent.parallel_safe, definition.parallel_safe),
                "max_retries": (agent.max_retries, definition.max_retries),
                "timeout_seconds": (agent.timeout_seconds,
                                    definition.timeout_seconds)}
            for field_name, (registered, catalogue) in checks.items():
                if registered != catalogue:
                    drift.append({"agent": definition.key, "field": field_name,
                                  "registered": registered,
                                  "catalogue": catalogue})
        return drift
    def health(self) -> dict:
        agents, problems = self.list_agents(), []
        for agent in agents:
            if agent.risk_level == "high" and agent.parallel_safe:
                problems.append(f"{agent.key}: high-risk but parallel-safe")
            if agent.enabled and not agent.capabilities:
                problems.append(f"{agent.key}: enabled with no capabilities")
        missing = self.missing_from_definitions()
        if missing:
            problems.append(f"missing catalogue agents: {missing}")
        return {"healthy": not problems, "problems": problems,
                "total": len(agents),
                "enabled": sum(1 for a in agents if a.enabled),
                "disabled": [a.key for a in agents if not a.enabled],
                "unavailable_capabilities": self.unavailable_capabilities(),
                "drift": self.drift_from_definitions()}
    def capacity(self) -> dict:
        """Parallel width and time budgets of the enabled pool."""
        enabled = [a for a in self._agents.values() if a.enabled]
        parallel = [a for a in enabled if a.parallel_safe]
        return {"enabled_agents": [a.key for a in enabled],
                "parallel_width": len(parallel),
                "parallel_agents": [a.key for a in parallel],
                "sequential_only": [a.key for a in enabled
                                    if not a.parallel_safe],
                "approval_gated": [a.key for a in enabled
                                   if a.requires_approval],
                "total_timeout_seconds": sum(a.timeout_seconds for a in enabled),
                "worst_case_seconds": sum(
                    a.retry_policy()["worst_case_seconds"] for a in enabled),
                "max_single_timeout_seconds": max(
                    (a.timeout_seconds for a in enabled), default=0)}
    def select_team(self, required, *, max_agents=4, approval_free=False) -> dict:
        """Greedy enabled-only team covering ``required`` capabilities."""
        if max_agents < 1:
            raise ValueError("max_agents must be >= 1")
        uncovered, team = list(normalize_capabilities(required)), []
        while uncovered and len(team) < max_agents:
            ranked = [item for item in self.rank(
                uncovered, approval_free=approval_free)
                if item["covered"] and item["key"] not in team]
            if not ranked:
                break
            chosen = max(ranked, key=lambda i: (len(i["covered"]), i["score"]))
            team.append(chosen["key"])
            uncovered = [c for c in uncovered if c not in chosen["covered"]]
        return {"team": team, "uncovered": uncovered,
                "complete": not uncovered,
                "requires_approval": any(
                    self.get_by_key(key).requires_approval for key in team)}
    def diff_snapshot(self, snapshot: dict) -> dict:
        """What would change if ``snapshot`` replaced this registry."""
        theirs = {i.get("key"): i for i in snapshot.get("agents") or []}
        mine = {a.key: a.to_dict() for a in self.list_agents()}
        changed = [{"agent": key, "fields": [f for f in mine[key]
                                             if mine[key][f] != theirs[key].get(f)]}
                   for key in sorted(set(mine) & set(theirs))]
        changed = [item for item in changed if item["fields"]]
        return {"added": sorted(set(theirs) - set(mine)),
                "removed": sorted(set(mine) - set(theirs)), "changed": changed,
                "identical": not (set(theirs) ^ set(mine)) and not changed}
    def clone(self) -> "AgentRegistry":
        return AgentRegistry.from_snapshot(self.snapshot())
registry = AgentRegistry()
registry.register(Agent("NOVA_BRAIN", "Classifies requests and coordinates approved agents."))
registry.register(Agent("NOVA_RESEARCH", "Researches explicitly allowed information sources."))
registry.register(Agent("NOVA_TESTER", "Validates task outputs and reports test results."))
registry.sync_from_definitions(overwrite=True)
# --------------------------------------------------------------------------
# Sandbox builtin registry.
# --------------------------------------------------------------------------
import ast
import math
from nova_api.services.policy import (
    _TYPE_BUILTINS,
    _VIEW_TYPES,
    MAX_INT_BITS,
    MAX_RANGE,
    MAX_STRING,
    SandboxError,
    _Builtin,
    _exception_matches,
    _ExceptionType,
    _ExceptionValue,
    _Function,
    _safe_repr,
    _safe_str,
    _UserError,
    _wrap_exception,
)
class SandboxBuiltinMixin:
    """Sandbox builtin registry. Mixed into the sandbox interpreter."""
    def call_builtin(self, name, args, kwargs):
        self.tick()
        handler = getattr(self, f"builtin_{name}", None)
        if handler is None:  # pragma: no cover - names are whitelisted
            raise SandboxError(f"builtin not allowed: {name}")
        return self.check_size(handler(args, kwargs))
    @staticmethod
    def require_args(name, args, kwargs, minimum, maximum=None):
        maximum = minimum if maximum is None else maximum
        if kwargs:
            raise _UserError("TypeError", f"{name} takes no keyword arguments")
        if not minimum <= len(args) <= maximum:
            raise _UserError("TypeError",
                             f"{name} expected {minimum}-{maximum} arguments")

    def builtin_len(self, args, kwargs):
        self.require_args("len", args, kwargs, 1)
        value = args[0]
        if isinstance(value, (str, list, tuple, dict, set, frozenset,
                              range, _VIEW_TYPES)):
            return len(value)
        raise _UserError("TypeError",
                         f"object of type '{type(value).__name__}' has no len()")

    def builtin_sum(self, args, kwargs):
        if set(kwargs) - {"start"} or not 1 <= len(args) <= 2:
            raise _UserError("TypeError", "sum(iterable, start=0)")
        start = kwargs.get("start", args[1] if len(args) == 2 else 0)
        if isinstance(start, str):
            raise _UserError("TypeError", "sum() can't sum strings")
        total = start
        for item in self.iterate_items(args[0]):
            self.tick()
            total = self.apply_binop(ast.Add(), total, item)
        return total

    def _min_max(self, name, args, kwargs):
        if set(kwargs) - {"key", "default"} or not args:
            raise _UserError("TypeError", f"{name} arguments are invalid")
        if len(args) == 1:
            items = self.materialize(args[0])
        else:
            if "default" in kwargs:
                raise _UserError("TypeError",
                                 "default is only for a single iterable")
            items = list(args)
        if not items:
            if "default" in kwargs:
                return kwargs["default"]
            raise _UserError("ValueError", f"{name}() arg is an empty sequence")
        key_fn = self.key_function(kwargs.get("key"))
        try:
            return (min if name == "min" else max)(items, key=key_fn)
        except SandboxError:
            raise
        except Exception as exc:
            raise _wrap_exception(exc) from exc

    def builtin_min(self, args, kwargs):
        return self._min_max("min", args, kwargs)

    def builtin_max(self, args, kwargs):
        return self._min_max("max", args, kwargs)

    def builtin_abs(self, args, kwargs):
        self.require_args("abs", args, kwargs, 1)
        try:
            return abs(args[0])
        except Exception as exc:
            raise _wrap_exception(exc) from exc

    def builtin_round(self, args, kwargs):
        self.require_args("round", args, kwargs, 1, 2)
        if len(args) == 2 and (isinstance(args[1], bool)
                               or not isinstance(args[1], int)
                               or abs(args[1]) > 100):
            raise _UserError("TypeError", "ndigits must be a small integer")
        try:
            return round(*args)
        except Exception as exc:
            raise _wrap_exception(exc) from exc

    def builtin_sorted(self, args, kwargs):
        if set(kwargs) - {"key", "reverse"} or len(args) != 1:
            raise _UserError("TypeError", "sorted(iterable, key=None, reverse=False)")
        reverse = kwargs.get("reverse", False)
        if not isinstance(reverse, bool):
            raise _UserError("TypeError", "reverse must be a bool")
        return self.sorted_values(args[0], kwargs.get("key"), reverse)

    def builtin_reversed(self, args, kwargs):
        self.require_args("reversed", args, kwargs, 1)
        return iter(list(reversed(self.materialize(args[0]))))

    def builtin_str(self, args, kwargs):
        self.require_args("str", args, kwargs, 0, 1)
        return _safe_str(args[0]) if args else ""

    def builtin_repr(self, args, kwargs):
        self.require_args("repr", args, kwargs, 1)
        return _safe_repr(args[0])[:MAX_STRING]

    def builtin_int(self, args, kwargs):
        self.require_args("int", args, kwargs, 0, 2)
        if not args:
            return 0
        value = args[0]
        if len(args) == 2:
            base = args[1]
            if not isinstance(value, str) or isinstance(base, bool) \
                    or not isinstance(base, int) or not 0 <= base <= 36:
                raise _UserError("TypeError", "int(string, base) is invalid")
            if len(value) > 1_000:
                raise SandboxError("number too large")
            try:
                return int(value, base)
            except Exception as exc:
                raise _wrap_exception(exc) from exc
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            if not math.isfinite(value):
                raise _UserError("OverflowError", "cannot convert infinity")
            return int(value)
        if isinstance(value, str):
            if len(value) > 1_000:
                raise SandboxError("number too large")
            try:
                return int(value.strip(), 10)
            except Exception as exc:
                raise _wrap_exception(exc) from exc
        raise _UserError("TypeError", "int() argument is invalid")

    def builtin_float(self, args, kwargs):
        self.require_args("float", args, kwargs, 0, 1)
        if not args:
            return 0.0
        value = args[0]
        if isinstance(value, (bool, int, float)):
            result = float(value)
        elif isinstance(value, str) and len(value) <= 100:
            try:
                result = float(value.strip())
            except Exception as exc:
                raise _wrap_exception(exc) from exc
        else:
            raise _UserError("TypeError", "float() argument is invalid")
        if not math.isfinite(result):
            raise _UserError("OverflowError", "number is not finite")
        return result

    def builtin_bool(self, args, kwargs):
        self.require_args("bool", args, kwargs, 0, 1)
        return bool(args[0]) if args else False

    def builtin_list(self, args, kwargs):
        self.require_args("list", args, kwargs, 0, 1)
        return self.materialize(args[0]) if args else []

    def builtin_tuple(self, args, kwargs):
        self.require_args("tuple", args, kwargs, 0, 1)
        return tuple(self.materialize(args[0])) if args else ()

    def builtin_set(self, args, kwargs):
        self.require_args("set", args, kwargs, 0, 1)
        try:
            return set(self.materialize(args[0])) if args else set()
        except Exception as exc:
            raise _wrap_exception(exc) from exc

    def builtin_frozenset(self, args, kwargs):
        self.require_args("frozenset", args, kwargs, 0, 1)
        try:
            return frozenset(self.materialize(args[0])) if args else frozenset()
        except Exception as exc:
            raise _wrap_exception(exc) from exc

    def builtin_dict(self, args, kwargs):
        if len(args) > 1:
            raise _UserError("TypeError", "dict takes at most one argument")
        result: dict = {}
        if args:
            source = args[0]
            if isinstance(source, dict):
                result.update(source)
            else:
                for pair in self.materialize(source):
                    items = self.materialize(pair, cap=2)
                    if len(items) != 2:
                        raise _UserError("ValueError",
                                         "dict pairs must have length 2")
                    try:
                        result[items[0]] = items[1]
                    except Exception as exc:
                        raise _wrap_exception(exc) from exc
        result.update(kwargs)
        return result

    def builtin_range(self, args, kwargs):
        self.require_args("range", args, kwargs, 1, 3)
        if any(isinstance(arg, bool) or not isinstance(arg, int)
               or abs(arg) > 10 ** 15 for arg in args):
            raise _UserError("TypeError", "range arguments must be integers")
        value = range(*args)
        if len(value) > MAX_RANGE:
            raise SandboxError("range too large")
        return value

    def builtin_enumerate(self, args, kwargs):
        if set(kwargs) - {"start"} or not 1 <= len(args) <= 2:
            raise _UserError("TypeError", "enumerate(iterable, start=0)")
        start = kwargs.get("start", args[1] if len(args) == 2 else 0)
        if isinstance(start, bool) or not isinstance(start, int):
            raise _UserError("TypeError", "start must be an integer")
        return enumerate(self.iterator(args[0]), start)

    def builtin_zip(self, args, kwargs):
        if set(kwargs) - {"strict"}:
            raise _UserError("TypeError", "zip(*iterables, strict=False)")
        strict = kwargs.get("strict", False)
        if not isinstance(strict, bool):
            raise _UserError("TypeError", "strict must be a bool")
        return zip(*(self.iterator(arg) for arg in args), strict=strict)

    def builtin_any(self, args, kwargs):
        self.require_args("any", args, kwargs, 1)
        for item in self.iterate_items(args[0]):
            self.tick()
            if item:
                return True
        return False

    def builtin_all(self, args, kwargs):
        self.require_args("all", args, kwargs, 1)
        for item in self.iterate_items(args[0]):
            self.tick()
            if not item:
                return False
        return True

    def builtin_chr(self, args, kwargs):
        self.require_args("chr", args, kwargs, 1)
        if isinstance(args[0], bool) or not isinstance(args[0], int):
            raise _UserError("TypeError", "chr() needs an integer")
        try:
            return chr(args[0])
        except Exception as exc:
            raise _wrap_exception(exc) from exc

    def builtin_ord(self, args, kwargs):
        self.require_args("ord", args, kwargs, 1)
        if not isinstance(args[0], str) or len(args[0]) != 1:
            raise _UserError("TypeError", "ord() needs a single character")
        return ord(args[0])

    def _base_string(self, name, args, kwargs, fn):
        self.require_args(name, args, kwargs, 1)
        if isinstance(args[0], bool) or not isinstance(args[0], int):
            raise _UserError("TypeError", f"{name}() needs an integer")
        return fn(args[0])

    def builtin_bin(self, args, kwargs):
        return self._base_string("bin", args, kwargs, bin)

    def builtin_hex(self, args, kwargs):
        return self._base_string("hex", args, kwargs, hex)

    def builtin_oct(self, args, kwargs):
        return self._base_string("oct", args, kwargs, oct)

    def builtin_divmod(self, args, kwargs):
        self.require_args("divmod", args, kwargs, 2)
        try:
            return divmod(args[0], args[1])
        except Exception as exc:
            raise _wrap_exception(exc) from exc

    def builtin_pow(self, args, kwargs):
        self.require_args("pow", args, kwargs, 2, 3)
        if len(args) == 3:
            if any(isinstance(arg, bool) or not isinstance(arg, int)
                   for arg in args):
                raise _UserError("TypeError",
                                 "pow with modulus needs integers")
            if abs(args[1]) > MAX_INT_BITS:
                raise SandboxError("exponent too large")
            try:
                return pow(args[0], args[1], args[2])
            except Exception as exc:
                raise _wrap_exception(exc) from exc
        return self.apply_binop(ast.Pow(), args[0], args[1])

    def builtin_isinstance(self, args, kwargs):
        self.require_args("isinstance", args, kwargs, 2)
        value, wanted = args
        options = wanted if isinstance(wanted, tuple) else (wanted,)
        for option in options:
            if isinstance(option, _Builtin) and option.name in _TYPE_BUILTINS:
                if isinstance(value, _TYPE_BUILTINS[option.name]):
                    return True
            elif isinstance(option, _ExceptionType):
                if isinstance(value, _ExceptionValue) and _exception_matches(
                        value.exc_type, option.name):
                    return True
            else:
                raise _UserError("TypeError",
                                 "isinstance() arg 2 must be a type")
        return False

    def builtin_callable(self, args, kwargs):
        self.require_args("callable", args, kwargs, 1)
        return isinstance(args[0], (_Function, _Builtin, _ExceptionType))

    def builtin_hash(self, args, kwargs):
        self.require_args("hash", args, kwargs, 1)
        try:
            return hash(args[0])
        except Exception as exc:
            raise _wrap_exception(exc) from exc
