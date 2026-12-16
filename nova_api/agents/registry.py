from dataclasses import dataclass


@dataclass(frozen=True)
class Agent:
    name: str
    purpose: str

class AgentRegistry:
    def __init__(self) -> None:
        self._agents: dict[str, Agent] = {}

    def register(self, agent: Agent) -> None:
        if agent.name in self._agents:
            raise ValueError(f"Agent already registered: {agent.name}")
        self._agents[agent.name] = agent

    def get(self, name: str) -> Agent | None:
        return self._agents.get(name)

    def list_agents(self) -> list[Agent]:
        return list(self._agents.values())

    def search(self, query: str) -> list[Agent]:
        """Agents whose name or purpose contains the query text."""
        needle = (query or "").strip().casefold()
        if not needle:
            return self.list_agents()
        return [agent for agent in self._agents.values()
                if needle in agent.name.casefold()
                or needle in agent.purpose.casefold()]

    def names(self) -> list[str]:
        return sorted(self._agents)

registry = AgentRegistry()
registry.register(Agent("NOVA_BRAIN", "Classifies requests and coordinates approved agents."))
registry.register(Agent("NOVA_RESEARCH", "Researches explicitly allowed information sources."))
registry.register(Agent("NOVA_TESTER", "Validates task outputs and reports test results."))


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
