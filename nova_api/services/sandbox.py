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

Limits, error types and safe value rendering live in
nova_api.services.policy; statement execution, calls/methods and builtins
are mixins mixed into the interpreter below. This module owns expression
evaluation, AST validation and the public entry point.
"""
from __future__ import annotations

import ast
import math
import re
import time

from nova_api.agents.registry import SandboxBuiltinMixin
from nova_api.agents.runtime import SandboxCallMixin
from nova_api.services.orchestrator import SandboxStatementMixin
from nova_api.services.policy import (
    _BINOPS,
    _CMPOPS,
    _EXCEPTION_NAMES,
    _ITERATOR_TYPES,
    _SAFE_BUILTIN_NAMES,
    _SAFE_METHODS,
    _UNARYOPS,
    _VIEW_TYPES,
    MAX_AST_DEPTH,
    MAX_AST_NODES,
    MAX_CALL_DEPTH,
    MAX_CODE_CHARS,
    MAX_COLLECTION,
    MAX_INT_BITS,
    MAX_NESTING,
    MAX_OUTPUT_CHARS,
    MAX_RANGE,
    MAX_SECONDS,
    MAX_STEPS,
    MAX_STRING,
    MAX_TOTAL_ITEMS,
    SandboxError,
    _Builtin,
    _ExceptionType,
    _ExceptionValue,
    _Function,
    _Generator,
    _safe_repr,
    _safe_str,
    _UserError,
    _wrap_exception,
)

__all__ = ["SandboxError", "run_sandbox", "analyze_sandbox_code",
           "run_sandbox_batch", "sandbox_capabilities", "sandbox_limits",
           "validate_sandbox_code"]

MAX_BATCH_ITEMS, MAX_BATCH_TOTAL_CHARS = 10, 20_000


class _Interpreter(SandboxStatementMixin, SandboxCallMixin,
                   SandboxBuiltinMixin):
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


def sandbox_limits() -> dict:
    """The enforced sandbox limits, for UI display and API reporting."""
    return {
        "max_code_chars": MAX_CODE_CHARS,
        "max_output_chars": MAX_OUTPUT_CHARS,
        "max_steps": MAX_STEPS,
        "max_seconds": MAX_SECONDS,
        "max_collection_items": MAX_COLLECTION,
        "max_string_chars": MAX_STRING,
        "max_ast_nodes": MAX_AST_NODES,
        "max_ast_depth": MAX_AST_DEPTH,
        "max_call_depth": MAX_CALL_DEPTH,
        "max_nesting": MAX_NESTING, "max_total_items": MAX_TOTAL_ITEMS,
        "max_int_bits": MAX_INT_BITS, "max_batch_items": MAX_BATCH_ITEMS,
        "max_batch_total_chars": MAX_BATCH_TOTAL_CHARS,
        "imports_allowed": False, "files_allowed": False,
        "network_allowed": False,
    }


def validate_sandbox_code(code: str) -> dict:
    """Check a snippet against the whitelist without running it."""
    if not isinstance(code, str) or not code.strip():
        raise SandboxError("code is required")
    if len(code) > MAX_CODE_CHARS:
        raise SandboxError(f"code exceeds {MAX_CODE_CHARS} characters")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise SandboxError(f"syntax error: {exc.msg}") from exc
    _validate_tree(tree)
    analysis = analyze_sandbox_code(code)
    return {"valid": True, "characters": len(code),
            "statements": len(tree.body), "ast_nodes": analysis["ast_nodes"],
            "functions": [fn["name"] for fn in analysis["functions"]],
            "warnings": analysis["warnings"], "limits": sandbox_limits()}

def analyze_sandbox_code(code: str) -> dict:
    """Static report on a snippet: structure, calls, warnings. Never runs it."""
    if not isinstance(code, str) or not code.strip():
        raise SandboxError("code is required")
    if len(code) > MAX_CODE_CHARS:
        raise SandboxError(f"code exceeds {MAX_CODE_CHARS} characters")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return {"valid": False, "executed": False, "line": exc.lineno,
                "error": f"line {exc.lineno or 1}: {exc.msg}", "limits": sandbox_limits()}
    nodes = list(ast.walk(tree))
    depth, stack = 0, [(tree, 0)]
    while stack:
        node, level = stack.pop()
        depth = max(depth, level)
        stack.extend((child, level + 1) for child in ast.iter_child_nodes(node))
    functions, warnings = [], []
    for node in nodes:
        if isinstance(node, ast.FunctionDef):
            recursive = any(isinstance(inner, ast.Call)
                            and isinstance(inner.func, ast.Name)
                            and inner.func.id == node.name
                            for inner in ast.walk(node))
            functions.append({"name": node.name, "line": node.lineno, "recursive": recursive,
                              "parameters": [a.arg for a in node.args.args]})
            if recursive:
                warnings.append(f"function {node.name} calls itself (depth "
                                f"limit {MAX_CALL_DEPTH})")
        elif isinstance(node, ast.While) and isinstance(node.test, ast.Constant) \
                and node.test.value is True and not any(
                    isinstance(inner, ast.Break) for inner in ast.walk(node)):
            warnings.append(f"line {node.lineno}: 'while True' without "
                            "break will hit the step limit")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "range" and node.args \
                and isinstance(node.args[-1], ast.Constant) \
                and isinstance(node.args[-1].value, int) \
                and node.args[-1].value > MAX_COLLECTION:
            warnings.append(f"line {node.lineno}: range larger than the "
                            f"{MAX_COLLECTION}-item limit")
    calls = [node for node in nodes if isinstance(node, ast.Call)]
    loops = {"for": sum(isinstance(n, ast.For) for n in nodes),
             "while": sum(isinstance(n, ast.While) for n in nodes)}
    prints = sum(1 for c in calls if isinstance(c.func, ast.Name) and c.func.id == "print")
    if prints > 50:
        warnings.append(f"{prints} print calls may exceed the output limit")
    if depth > 40:
        warnings.append(f"nesting depth {depth} is close to the limit")
    try:
        _validate_tree(tree)
        valid, error = True, None
    except SandboxError as exc:
        valid, error = False, str(exc)
    complexity = len(nodes) + 10 * sum(loops.values()) + 5 * len(functions)
    return {"valid": valid, "error": error, "executed": False,
            "characters": len(code), "lines": code.count("\n") + 1,
            "statements": len(tree.body), "ast_nodes": len(nodes),
            "max_depth": depth, "functions": functions, "loops": loops,
            "comprehensions": sum(isinstance(n, (ast.ListComp, ast.SetComp,
                                ast.DictComp, ast.GeneratorExp)) for n in nodes),
            "calls": {"total": len(calls), "prints": prints,
                      "builtins": sorted({c.func.id for c in calls
                                          if isinstance(c.func, ast.Name)
                                          and c.func.id in _SAFE_BUILTIN_NAMES}),
                      "methods": sorted({c.func.attr for c in calls
                                         if isinstance(c.func, ast.Attribute)})},
            "defined_names": sorted({n.id for n in nodes if isinstance(n, ast.Name)
                                     and isinstance(n.ctx, ast.Store)}),
            "warnings": warnings, "limits": sandbox_limits(),
            "complexity": {"score": complexity, "label": "low" if complexity < 80
                           else "medium" if complexity < 300 else "high"}}

def run_sandbox_batch(codes, stop_on_error: bool = False) -> dict:
    """Run snippets in isolation: each gets a fresh interpreter and env."""
    if not isinstance(codes, list) or not 1 <= len(codes) <= MAX_BATCH_ITEMS:
        raise SandboxError(f"codes must be a list of 1-{MAX_BATCH_ITEMS} snippets")
    if not all(isinstance(code, str) for code in codes):
        raise SandboxError("every snippet must be a string")
    if sum(len(code) for code in codes) > MAX_BATCH_TOTAL_CHARS:
        raise SandboxError(f"batch exceeds {MAX_BATCH_TOTAL_CHARS} characters")
    results = []
    for index, code in enumerate(codes):
        try:
            outcome = run_sandbox(code)
            results.append({"index": index, "ok": True, "output": outcome["output"],
                            "result": outcome["result"], "steps": outcome["steps"],
                            "output_chars": len(outcome["output"])})
        except SandboxError as exc:
            results.append({"index": index, "ok": False, "error": str(exc)})
            if stop_on_error:
                break
    succeeded = sum(1 for item in results if item["ok"])
    return {"results": results, "isolated": True,
            "summary": {"requested": len(codes), "executed": len(results),
                        "succeeded": succeeded, "failed": len(results) - succeeded,
                        "stopped_early": len(results) < len(codes),
                        "total_steps": sum(i.get("steps", 0) for i in results),
                        "total_output_chars": sum(i.get("output_chars", 0) for i in results)}}

def sandbox_capabilities() -> dict:
    """Exactly what snippets may use, generated from the enforced tables."""
    return {"builtins": sorted(_SAFE_BUILTIN_NAMES),
            "methods": sorted(_SAFE_METHODS), "exceptions": sorted(_EXCEPTION_NAMES),
            "constructs": sorted({node.__name__ for node in _ALLOWED_NODES}),
            "batch": {"max_items": MAX_BATCH_ITEMS, "isolated": True,
                      "max_total_chars": MAX_BATCH_TOTAL_CHARS},
            "limits": sandbox_limits()}
