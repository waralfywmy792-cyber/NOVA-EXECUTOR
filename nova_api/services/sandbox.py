"""Isolated sandbox for safe Python snippets.

This is an AST whitelist interpreter, not ``exec``. Only the node types,
builtins and methods listed here can run. Imports, classes, attribute access
(other than a whitelisted method call), files, network and OS access are
structurally impossible because the interpreter simply has no way to express
them. Execution is bounded by AST size/depth, a step budget, a wall-clock
deadline, collection/string caps and an output-size cap.

Two error families matter:

* :class:`SandboxError` -- a security or resource limit. User code can never
  catch these, so ``try/except`` cannot be used to escape a limit.
* ``_UserError`` (a ``SandboxError`` subclass) -- an ordinary Python runtime
  error such as ``ZeroDivisionError`` or ``KeyError``. ``try/except`` in the
  snippet may catch these, exactly as in real Python.
"""
from __future__ import annotations

import ast
import math
import re
import time

MAX_CODE_CHARS = 4000
MAX_OUTPUT_CHARS = 4000
MAX_STEPS = 20000
MAX_SECONDS = 2.0
MAX_COLLECTION = 1000
MAX_STRING = 10000
MAX_AST_NODES = 2500
MAX_AST_DEPTH = 100
MAX_CALL_DEPTH = 50
MAX_NESTING = 100
MAX_TOTAL_ITEMS = 10000
MAX_INT_BITS = 4096
MAX_RANGE = 100000


class SandboxError(ValueError):
    """Security/resource limit or disallowed construct (never catchable)."""


class _UserError(SandboxError):
    """An ordinary runtime error that snippet try/except may catch."""

    def __init__(self, exc_type: str, message: str = ""):
        super().__init__(f"{exc_type}: {message}" if message else exc_type)
        self.exc_type = exc_type
        self.message = message


_EXCEPTION_PARENTS = {
    "Exception": None,
    "ArithmeticError": "Exception",
    "ZeroDivisionError": "ArithmeticError",
    "OverflowError": "ArithmeticError",
    "LookupError": "Exception",
    "IndexError": "LookupError",
    "KeyError": "LookupError",
    "ValueError": "Exception",
    "TypeError": "Exception",
    "NameError": "Exception",
    "AssertionError": "Exception",
    "RuntimeError": "Exception",
    "StopIteration": "Exception",
    "AttributeError": "Exception",
    "RecursionError": "RuntimeError",
}
_EXCEPTION_NAMES = frozenset(_EXCEPTION_PARENTS)


def _exception_matches(actual: str, wanted: str) -> bool:
    current: str | None = actual
    while current is not None:
        if current == wanted:
            return True
        current = _EXCEPTION_PARENTS.get(current)
    return False


def _wrap_exception(exc: Exception) -> _UserError:
    name = type(exc).__name__
    if name not in _EXCEPTION_NAMES:
        name = "RuntimeError"
    return _UserError(name, str(exc)[:500])


class _Return(Exception):
    def __init__(self, value):
        self.value = value


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class _Function:
    __slots__ = ("closure", "defaults", "kw_defaults", "name", "node")

    def __init__(self, node, closure, defaults, kw_defaults):
        self.node = node
        self.closure = closure
        self.defaults = defaults
        self.kw_defaults = kw_defaults
        self.name = getattr(node, "name", "<lambda>")

    def __repr__(self):
        return f"<function {self.name}>"


class _Builtin:
    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return f"<built-in function {self.name}>"


class _ExceptionType:
    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return f"<class '{self.name}'>"


class _ExceptionValue:
    __slots__ = ("exc_type", "message")

    def __init__(self, exc_type, message=""):
        self.exc_type = exc_type
        self.message = message

    def __repr__(self):
        return f"{self.exc_type}({self.message!r})"

    def __str__(self):
        return self.message


class _Generator:
    """Lazy generator-expression value; the body runs only when consumed."""

    __slots__ = ("_iterator",)

    def __init__(self, iterator):
        self._iterator = iterator

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._iterator)

    def __repr__(self):
        return "<generator>"


_SAFE_BUILTIN_NAMES = frozenset({
    "len", "sum", "min", "max", "abs", "round", "sorted", "reversed",
    "str", "int", "float", "bool", "list", "dict", "tuple", "set",
    "frozenset", "range", "enumerate", "zip", "any", "all", "chr", "ord",
    "bin", "hex", "oct", "divmod", "pow", "isinstance", "callable",
    "repr", "hash",
})
# Kept for backwards compatibility with anything importing the old table.
_SAFE_BUILTINS = {name: _Builtin(name) for name in _SAFE_BUILTIN_NAMES}

_TYPE_BUILTINS = {
    "str": str, "int": int, "float": float, "bool": bool, "list": list,
    "dict": dict, "tuple": tuple, "set": set, "frozenset": frozenset,
    "range": range,
}

_STR_METHODS = {
    "upper", "lower", "casefold", "strip", "lstrip", "rstrip", "title",
    "capitalize", "swapcase", "split", "rsplit", "splitlines", "join",
    "replace", "startswith", "endswith", "find", "rfind", "index", "rindex",
    "count", "partition", "rpartition", "removeprefix", "removesuffix",
    "isdigit", "isalpha", "isalnum", "isspace", "islower", "isupper",
    "istitle", "isdecimal", "isnumeric", "zfill", "center", "ljust",
    "rjust",
}
_LIST_METHODS = {
    "append", "extend", "insert", "pop", "remove", "clear", "copy",
    "index", "count", "sort", "reverse",
}
_DICT_METHODS = {
    "keys", "values", "items", "get", "pop", "setdefault", "update",
    "clear", "copy",
}
_SET_METHODS = {
    "add", "discard", "remove", "pop", "clear", "copy", "union",
    "intersection", "difference", "symmetric_difference", "issubset",
    "issuperset", "isdisjoint", "update", "intersection_update",
    "difference_update", "symmetric_difference_update",
}
_FROZENSET_METHODS = _SET_METHODS - {
    "add", "discard", "remove", "pop", "clear", "update",
    "intersection_update", "difference_update", "symmetric_difference_update",
}
_TUPLE_METHODS = {"count", "index"}
_RANGE_METHODS = {"count", "index"}
_METHODS_BY_TYPE = (
    (str, _STR_METHODS), (list, _LIST_METHODS), (dict, _DICT_METHODS),
    (frozenset, _FROZENSET_METHODS), (set, _SET_METHODS),
    (tuple, _TUPLE_METHODS), (range, _RANGE_METHODS),
)
_SAFE_METHODS = frozenset().union(
    _STR_METHODS, _LIST_METHODS, _DICT_METHODS, _SET_METHODS,
    _TUPLE_METHODS, _RANGE_METHODS)

_BINOPS = {
    ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b, ast.Mod: lambda a, b: a % b,
    ast.Pow: lambda a, b: a ** b,
    ast.BitAnd: lambda a, b: a & b, ast.BitOr: lambda a, b: a | b,
    ast.BitXor: lambda a, b: a ^ b,
    ast.LShift: lambda a, b: a << b, ast.RShift: lambda a, b: a >> b,
}
_CMPOPS = {
    ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b, ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b,
    ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b,
    ast.Is: lambda a, b: a is b, ast.IsNot: lambda a, b: a is not b,
}
_UNARYOPS = {
    ast.USub: lambda a: -a, ast.UAdd: lambda a: +a,
    ast.Not: lambda a: not a, ast.Invert: lambda a: ~a,
}

_VIEW_TYPES = (type({}.keys()), type({}.values()), type({}.items()))
_ITERATOR_TYPES = (enumerate, zip, type(reversed([])), type(iter([])),
                   type(iter(())), type(iter("")), type(iter({})),
                   type(iter(set())))


def _safe_repr(value, depth: int = 0, seen: frozenset = frozenset(),
               budget: list | None = None) -> str:
    """Repr with a hard output budget, so shared/DAG values cannot expand."""
    if budget is None:
        budget = [MAX_STRING]
    if budget[0] <= 0 or depth > 20:
        return "..."
    if isinstance(value, (list, tuple, set, frozenset, dict)):
        if id(value) in seen:
            return "[...]" if isinstance(value, list) else "{...}"
        seen = seen | {id(value)}
        items = []
        entries = list(value.items()) if isinstance(value, dict) \
            else [(None, item) for item in value]
        for key, item in entries[:100]:
            if budget[0] <= 0:
                items.append("...")
                break
            rendered = _safe_repr(item, depth + 1, seen, budget)
            if isinstance(value, dict):
                rendered = f"{_safe_repr(key, depth + 1, seen, budget)}: {rendered}"
            budget[0] -= len(rendered) + 2
            items.append(rendered)
        if len(entries) > 100:
            items.append("...")
        if isinstance(value, dict):
            return "{" + ", ".join(items) + "}"
        if isinstance(value, list):
            return "[" + ", ".join(items) + "]"
        if isinstance(value, tuple):
            suffix = "," if len(value) == 1 else ""
            return "(" + ", ".join(items) + suffix + ")"
        if not value:
            return "set()" if isinstance(value, set) else "frozenset()"
        body = "{" + ", ".join(items) + "}"
        return body if isinstance(value, set) else f"frozenset({body})"
    if isinstance(value, _ITERATOR_TYPES):
        return "<iterator>"
    try:
        rendered = repr(value)
    except (TypeError, ValueError, RecursionError):
        return f"<{type(value).__name__}>"
    if len(rendered) > budget[0]:
        return rendered[:max(0, budget[0])] + "..."
    budget[0] -= len(rendered)
    return rendered


def _safe_str(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, _ExceptionValue):
        return value.message
    if isinstance(value, bool) or value is None:
        return str(value)
    if isinstance(value, int):
        if value.bit_length() > MAX_INT_BITS:
            raise SandboxError("number too large")
        return str(value)
    if isinstance(value, float):
        return repr(value)
    return _safe_repr(value)



class _Interpreter:
    def __init__(self):
        self.env: dict = {}
        self.output: list[str] = []
        self.steps = 0
        self.deadline = time.monotonic() + MAX_SECONDS
        self.call_depth = 0
        self.exception_stack: list[_UserError] = []

    def tick(self):
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise SandboxError("step limit exceeded")
        if self.steps % 200 == 0 and time.monotonic() > self.deadline:
            raise SandboxError("time limit exceeded")

    def check_size(self, value):
        """Bound strings, numbers and (nested, possibly cyclic) collections."""
        stack = [(value, 0, False)]
        path: set[int] = set()
        total = 0
        while stack:
            item, depth, leaving = stack.pop()
            if leaving:
                path.discard(id(item))
                continue
            total += 1
            if total > MAX_TOTAL_ITEMS:
                raise SandboxError("value has too many items")
            if depth > MAX_NESTING:
                raise SandboxError("value is nested too deeply")
            if isinstance(item, str):
                if len(item) > MAX_STRING:
                    raise SandboxError("string too large")
            elif isinstance(item, bool) or item is None:
                pass
            elif isinstance(item, int):
                if item.bit_length() > MAX_INT_BITS:
                    raise SandboxError("number too large")
            elif isinstance(item, float):
                if not math.isfinite(item):
                    raise _UserError("OverflowError", "number is not finite")
            elif isinstance(item, (list, tuple, set, frozenset, dict)):
                if len(item) > MAX_COLLECTION:
                    raise SandboxError("collection too large")
                if id(item) in path:
                    raise SandboxError("cyclic collections are not allowed")
                # No memoisation: a shared sub-collection counts once per
                # occurrence, so DAG values cannot expand without bound in
                # repr/equality/sorting later.
                path.add(id(item))
                stack.append((item, depth, True))
                children = []
                if isinstance(item, dict):
                    for key, child in item.items():
                        children.extend((key, child))
                else:
                    children.extend(item)
                stack.extend((child, depth + 1, False) for child in children)
            elif isinstance(item, _VIEW_TYPES):
                if len(item) > MAX_COLLECTION:
                    raise SandboxError("collection too large")
            elif isinstance(item, range) and len(item) > MAX_RANGE:
                raise SandboxError("range too large")
        return value

    # -- statements -----------------------------------------------------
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

    def subscript_key(self, node, env):
        if isinstance(node, ast.Slice):
            lower = self.eval(node.lower, env) if node.lower else None
            upper = self.eval(node.upper, env) if node.upper else None
            step = self.eval(node.step, env) if node.step else None
            for part in (lower, upper, step):
                if part is not None and (isinstance(part, bool)
                                         or not isinstance(part, int)):
                    raise _UserError("TypeError",
                                     "slice indices must be integers")
            if step == 0:
                raise _UserError("ValueError", "slice step cannot be zero")
            return slice(lower, upper, step)
        return self.eval(node, env)

    # -- iteration --------------------------------------------------------
    def iterator(self, value):
        if isinstance(value, _Generator):
            return value
        if isinstance(value, range):
            if len(value) > MAX_COLLECTION:
                raise SandboxError("range too large to iterate")
            return iter(value)
        if isinstance(value, (str, list, tuple, dict, set, frozenset)):
            return iter(value)
        if isinstance(value, _VIEW_TYPES + _ITERATOR_TYPES):
            return iter(value)
        raise _UserError("TypeError",
                         f"'{type(value).__name__}' object is not iterable")

    def iterate_items(self, value):
        """Yield items, converting iterator errors to catchable user errors."""
        iterator = self.iterator(value)
        while True:
            try:
                item = next(iterator)
            except StopIteration:
                return
            except SandboxError:
                raise
            except Exception as exc:
                raise _wrap_exception(exc) from exc
            yield item

    def materialize(self, value, cap: int = MAX_COLLECTION) -> list:
        if isinstance(value, (list, tuple)):
            if len(value) > cap:
                raise SandboxError("collection too large")
            return list(value)
        items = []
        for item in self.iterate_items(value):
            self.tick()
            items.append(item)
            if len(items) > cap:
                raise SandboxError("collection too large")
        return items

    # -- operators --------------------------------------------------------
    def apply_binop(self, op, left, right):
        fn = _BINOPS.get(type(op))
        if fn is None:
            raise SandboxError("operator not allowed")
        if isinstance(op, ast.Pow):
            if isinstance(right, (int, float)) \
                    and not isinstance(right, bool) and abs(right) > 1024:
                raise SandboxError("exponent too large")
            if isinstance(left, (int, float)) and isinstance(right, (int, float)) \
                    and left and right > 0 \
                    and right * math.log10(abs(left)) > 1200:
                raise SandboxError("result too large")
        if isinstance(op, ast.Mult):
            for sequence, count in ((left, right), (right, left)):
                if isinstance(sequence, (str, list, tuple)) \
                        and isinstance(count, int) \
                        and not isinstance(count, bool):
                    limit = MAX_STRING if isinstance(sequence, str) \
                        else MAX_COLLECTION
                    if count > 0 and len(sequence) * count > limit:
                        raise SandboxError("repetition too large")
        if isinstance(op, ast.Add):
            for kind, limit in ((str, MAX_STRING), (list, MAX_COLLECTION),
                                (tuple, MAX_COLLECTION)):
                if isinstance(left, kind) and isinstance(right, kind) \
                        and len(left) + len(right) > limit:
                    raise SandboxError("result too large")
        if isinstance(op, (ast.LShift, ast.RShift)) \
                and isinstance(right, int) and not isinstance(right, bool) \
                and right > MAX_INT_BITS:
            raise SandboxError("shift too large")
        if isinstance(op, ast.Mod) and isinstance(left, str):
            # No mapping-key format access, no giant field widths.
            if "%(" in left:
                raise SandboxError("mapping format strings are not allowed")
            for width, precision in re.findall(
                    r"%[-+ #0]*(\d+)?(?:\.(\d+))?[diouxXeEfFgGcrsa%]", left):
                if (width and int(width) > MAX_STRING) or \
                        (precision and int(precision) > MAX_STRING):
                    raise SandboxError("format width too large")
            if isinstance(right, tuple):
                right = tuple(_safe_str(item) if isinstance(
                    item, (_Function, _Builtin, _Generator)) else item
                    for item in right)
        try:
            result = fn(left, right)
        except SandboxError:
            raise
        except Exception as exc:
            raise _wrap_exception(exc) from exc
        if isinstance(result, complex):
            raise _UserError("ValueError", "complex results are not supported")
        return self.check_size(result)


    # -- expressions ------------------------------------------------------
    def lookup(self, name, env):
        if name in env:
            return env[name]
        if name in _SAFE_BUILTIN_NAMES:
            return _Builtin(name)
        if name in _EXCEPTION_NAMES:
            return _ExceptionType(name)
        raise _UserError("NameError", f"name '{name}' is not defined")

    def eval(self, node, env):
        self.tick()
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float, str, bool)) \
                    or node.value is None:
                return self.check_size(node.value)
            raise SandboxError("constant type not allowed")
        if isinstance(node, ast.Name):
            return self.lookup(node.id, env)
        if isinstance(node, ast.BinOp):
            return self.apply_binop(node.op, self.eval(node.left, env),
                                    self.eval(node.right, env))
        if isinstance(node, ast.UnaryOp):
            fn = _UNARYOPS.get(type(node.op))
            if fn is None:
                raise SandboxError("unary operator not allowed")
            try:
                return self.check_size(fn(self.eval(node.operand, env)))
            except SandboxError:
                raise
            except Exception as exc:
                raise _wrap_exception(exc) from exc
        if isinstance(node, ast.BoolOp):
            result = self.eval(node.values[0], env)
            for value_node in node.values[1:]:
                if isinstance(node.op, ast.And) and not result:
                    return result
                if isinstance(node.op, ast.Or) and result:
                    return result
                result = self.eval(value_node, env)
            return result
        if isinstance(node, ast.Compare):
            left = self.eval(node.left, env)
            for op, comparator in zip(node.ops, node.comparators):
                right = self.eval(comparator, env)
                fn = _CMPOPS.get(type(op))
                if fn is None:
                    raise SandboxError("comparison not allowed")
                try:
                    matched = fn(left, right)
                except Exception as exc:
                    raise _wrap_exception(exc) from exc
                if not matched:
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            branch = node.body if self.eval(node.test, env) else node.orelse
            return self.eval(branch, env)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            items: list = []
            for elt in node.elts:
                if isinstance(elt, ast.Starred):
                    items.extend(self.materialize(self.eval(elt.value, env)))
                else:
                    items.append(self.eval(elt, env))
                if len(items) > MAX_COLLECTION:
                    raise SandboxError("collection too large")
            try:
                if isinstance(node, ast.List):
                    return self.check_size(items)
                if isinstance(node, ast.Tuple):
                    return self.check_size(tuple(items))
                return self.check_size(set(items))
            except SandboxError:
                raise
            except Exception as exc:
                raise _wrap_exception(exc) from exc
        if isinstance(node, ast.Dict):
            result: dict = {}
            for key_node, value_node in zip(node.keys, node.values):
                if key_node is None:  # {**mapping}
                    mapping = self.eval(value_node, env)
                    if not isinstance(mapping, dict):
                        raise _UserError(
                            "TypeError",
                            f"'{type(mapping).__name__}' object is not a mapping")
                    if len(result) + len(mapping) > MAX_COLLECTION:
                        raise SandboxError("collection too large")
                    result.update(mapping)
                else:
                    key = self.eval(key_node, env)
                    value = self.eval(value_node, env)
                    try:
                        result[key] = value
                    except Exception as exc:
                        raise _wrap_exception(exc) from exc
                if len(result) > MAX_COLLECTION:
                    raise SandboxError("collection too large")
            return self.check_size(result)
        if isinstance(node, ast.Subscript):
            container = self.eval(node.value, env)
            if not isinstance(container, (str, list, tuple, dict, range)):
                raise _UserError(
                    "TypeError",
                    f"'{type(container).__name__}' object is not subscriptable")
            key = self.subscript_key(node.slice, env)
            try:
                return self.check_size(container[key])
            except SandboxError:
                raise
            except Exception as exc:
                raise _wrap_exception(exc) from exc
        if isinstance(node, ast.ListComp):
            items = []
            for local in self.comprehension_envs(node.generators, env):
                items.append(self.eval(node.elt, local))
                if len(items) > MAX_COLLECTION:
                    raise SandboxError("collection too large")
            return self.check_size(items)
        if isinstance(node, ast.SetComp):
            items = set()
            for local in self.comprehension_envs(node.generators, env):
                try:
                    items.add(self.eval(node.elt, local))
                except SandboxError:
                    raise
                except Exception as exc:
                    raise _wrap_exception(exc) from exc
                if len(items) > MAX_COLLECTION:
                    raise SandboxError("collection too large")
            return self.check_size(items)
        if isinstance(node, ast.DictComp):
            result = {}
            for local in self.comprehension_envs(node.generators, env):
                key = self.eval(node.key, local)
                value = self.eval(node.value, local)
                try:
                    result[key] = value
                except Exception as exc:
                    raise _wrap_exception(exc) from exc
                if len(result) > MAX_COLLECTION:
                    raise SandboxError("collection too large")
            return self.check_size(result)
        if isinstance(node, ast.GeneratorExp):
            return self.make_generator(node, env)
        if isinstance(node, ast.Lambda):
            return self.make_function(node, env)
        if isinstance(node, ast.JoinedStr):
            return self.eval_joined_str(node, env)
        if isinstance(node, ast.FormattedValue):
            return self.eval_formatted_value(node, env)
        if isinstance(node, ast.NamedExpr):
            value = self.eval(node.value, env)
            self.assign(node.target, value, env)
            return value
        if isinstance(node, ast.Call):
            return self.call(node, env)
        if isinstance(node, ast.Attribute):
            raise SandboxError(
                "attribute access is only allowed as a safe method call")
        if isinstance(node, ast.Starred):
            raise SandboxError("starred value is not allowed here")
        raise SandboxError(f"expression not allowed: {type(node).__name__}")

    def comprehension_envs(self, generators, env, first_iterable=None):
        """Yield a fresh local env per item, honouring nested generators."""
        def walk(index, current_env, prepared):
            generator = generators[index]
            iterable = prepared if prepared is not None \
                else self.eval(generator.iter, current_env)
            for item in self.iterate_items(iterable):
                self.tick()
                local = dict(current_env)
                self.assign(generator.target, item, local)
                if all(self.eval(cond, local) for cond in generator.ifs):
                    if index + 1 == len(generators):
                        yield local
                    else:
                        yield from walk(index + 1, local, None)

        return walk(0, env, first_iterable)

    def make_generator(self, node, env):
        # Python evaluates the outermost iterable immediately, the rest lazily.
        first = self.eval(node.generators[0].iter, env)
        self.iterator(first)  # fail now if it is not iterable at all

        def produce():
            for local in self.comprehension_envs(node.generators, env,
                                                 first_iterable=first):
                self.tick()
                yield self.eval(node.elt, local)

        return _Generator(produce())

    def eval_joined_str(self, node, env) -> str:
        parts = []
        total = 0
        for value in node.values:
            if isinstance(value, ast.Constant):
                part = value.value
                if not isinstance(part, str):
                    raise SandboxError("invalid f-string part")
            else:
                part = self.eval_formatted_value(value, env)
            total += len(part)
            if total > MAX_STRING:
                raise SandboxError("string too large")
            parts.append(part)
        return "".join(parts)

    def eval_formatted_value(self, node, env) -> str:
        value = self.eval(node.value, env)
        if node.conversion == 114:      # !r
            text = _safe_repr(value)
            value = text
        elif node.conversion == 97:     # !a
            value = ascii(_safe_repr(value))
        elif node.conversion == 115:    # !s
            value = _safe_str(value)
        elif node.conversion != -1:
            raise SandboxError("f-string conversion not allowed")
        spec = ""
        if node.format_spec is not None:
            spec = self.eval_joined_str(node.format_spec, env)
            if len(spec) > 100:
                raise SandboxError("format spec too large")
            for width in re.findall(r"\d+", spec):
                if int(width) > MAX_STRING:
                    raise SandboxError("format width too large")
        if isinstance(value, (_Function, _Builtin, _Generator,
                              _ExceptionType, _ExceptionValue)):
            value = _safe_str(value)
        try:
            rendered = format(value, spec) if spec else _safe_str(value)
        except SandboxError:
            raise
        except Exception as exc:
            raise _wrap_exception(exc) from exc
        if len(rendered) > MAX_STRING:
            raise SandboxError("string too large")
        return rendered

    # -- functions ----------------------------------------------------------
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



_ALLOWED_NODES = (
    ast.Module, ast.Expr, ast.Assign, ast.AnnAssign, ast.AugAssign, ast.If,
    ast.For, ast.While, ast.FunctionDef, ast.Return, ast.Break, ast.Continue,
    ast.Pass, ast.Try, ast.Assert, ast.Raise, ast.Delete,
    ast.Constant, ast.Name, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare,
    ast.IfExp, ast.List, ast.Tuple, ast.Set, ast.Dict, ast.Subscript,
    ast.Slice, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
    ast.Lambda, ast.JoinedStr, ast.FormattedValue, ast.NamedExpr, ast.Call,
    ast.Attribute, ast.Starred,
    ast.Load, ast.Store, ast.Del,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
    ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift,
    ast.USub, ast.UAdd, ast.Not, ast.Invert, ast.And, ast.Or,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
    ast.Is, ast.IsNot,
    ast.comprehension, ast.keyword, ast.arguments, ast.arg, ast.excepthandler,
)


def _check_name(name: str, what: str = "name") -> None:
    if not isinstance(name, str) or name.startswith("_"):
        raise SandboxError(f"{what}s starting with _ are not allowed")


def _validate_arguments(arguments: ast.arguments) -> None:
    names = [arg.arg for arg in
             list(arguments.posonlyargs) + list(arguments.args)
             + list(arguments.kwonlyargs)]
    if arguments.vararg is not None:
        names.append(arguments.vararg.arg)
    if arguments.kwarg is not None:
        names.append(arguments.kwarg.arg)
    for name in names:
        _check_name(name, "parameter")
    if len(names) != len(set(names)):
        raise SandboxError("duplicate parameter name")


def _validate_tree(tree: ast.Module) -> None:
    """Whitelist nodes and bound AST size/depth before any execution."""
    count = 0
    # node, depth, parent, in_function, loop_depth
    stack = [(tree, 0, None, False, 0)]
    while stack:
        node, depth, parent, in_function, loop_depth = stack.pop()
        count += 1
        if count > MAX_AST_NODES:
            raise SandboxError("code is too complex")
        if depth > MAX_AST_DEPTH:
            raise SandboxError("code is nested too deeply")
        if not isinstance(node, _ALLOWED_NODES):
            raise SandboxError(
                f"construct not allowed: {type(node).__name__}")
        if isinstance(node, ast.Constant):
            if not (isinstance(node.value, (int, float, str, bool))
                    or node.value is None):
                raise SandboxError("constant type not allowed")
            if isinstance(node.value, str) and len(node.value) > MAX_STRING:
                raise SandboxError("string too large")
        elif isinstance(node, ast.Name):
            _check_name(node.id)
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr not in _SAFE_METHODS:
                raise SandboxError(f"method not allowed: {node.attr}")
            if not isinstance(parent, ast.Call) or parent.func is not node:
                raise SandboxError(
                    "attribute access is only allowed as a safe method call")
        elif isinstance(node, ast.FunctionDef):
            _check_name(node.name, "function name")
            if node.decorator_list:
                raise SandboxError("decorators are not allowed")
            _validate_arguments(node.args)
        elif isinstance(node, ast.Lambda):
            _validate_arguments(node.args)
        elif isinstance(node, ast.Return):
            if not in_function:
                raise SandboxError("'return' outside function")
        elif isinstance(node, (ast.Break, ast.Continue)):
            if loop_depth == 0:
                raise SandboxError(
                    f"'{type(node).__name__.lower()}' outside loop")
        elif isinstance(node, ast.comprehension):
            if node.is_async:
                raise SandboxError("async comprehensions are not allowed")
        elif isinstance(node, ast.keyword):
            if node.arg is not None:
                _check_name(node.arg, "keyword")
        elif isinstance(node, ast.excepthandler):
            if node.name:
                _check_name(node.name, "exception name")
            if node.type is not None:
                names = [node.type.id] if isinstance(node.type, ast.Name) \
                    else [elt.id for elt in node.type.elts] \
                    if isinstance(node.type, ast.Tuple) else None
                if names is None or any(name not in _EXCEPTION_NAMES
                                        for name in names):
                    raise SandboxError(
                        "except type must be a known exception name")
        elif isinstance(node, ast.Try):
            for index, handler in enumerate(node.handlers):
                if handler.type is None and index != len(node.handlers) - 1:
                    raise SandboxError("bare except must be last")
        elif isinstance(node, ast.FormattedValue):
            if node.conversion not in (-1, 97, 114, 115):
                raise SandboxError("f-string conversion not allowed")
        elif isinstance(node, ast.Starred) and not isinstance(
                parent, (ast.List, ast.Tuple, ast.Set, ast.Call)):
            raise SandboxError("starred value is not allowed here")

        for child in ast.iter_child_nodes(node):
            child_in_function = in_function
            child_loop_depth = loop_depth
            if isinstance(node, (ast.FunctionDef, ast.Lambda)):
                child_in_function = True
                child_loop_depth = 0
            elif isinstance(node, (ast.For, ast.While)) \
                    and child in node.body:
                child_loop_depth = loop_depth + 1
            stack.append((child, depth + 1, node,
                          child_in_function, child_loop_depth))


def run_sandbox(code: str) -> dict:
    """Run a safe snippet; returns captured output and the last value."""
    if not isinstance(code, str) or not code.strip():
        raise SandboxError("code is required")
    if len(code) > MAX_CODE_CHARS:
        raise SandboxError(f"code exceeds {MAX_CODE_CHARS} characters")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise SandboxError(f"syntax error: {exc.msg}") from exc
    except (RecursionError, MemoryError) as exc:
        raise SandboxError("code is nested too deeply") from exc
    _validate_tree(tree)
    interp = _Interpreter()
    try:
        result = interp.exec_body(tree.body, interp.env)
    except SandboxError:
        raise
    except RecursionError as exc:
        raise SandboxError("recursion limit exceeded") from exc
    except Exception as exc:  # defensive: never leak a raw interpreter error
        raise SandboxError(f"execution failed: {exc}") from exc
    output = "\n".join(interp.output)[:MAX_OUTPUT_CHARS]
    return {
        "output": output,
        "result": _safe_repr(result)[:1000] if result is not None else None,
        "steps": interp.steps,
    }
