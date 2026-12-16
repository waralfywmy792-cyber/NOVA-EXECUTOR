"""Isolated sandbox for safe Python snippets.

This is an AST whitelist interpreter, not ``exec``. Only the node types,
builtins and methods listed here can run. Imports, attribute access to
dunders, files, network and OS access are structurally impossible because
the interpreter simply has no way to express them. Execution is bounded by
a step budget, a wall-clock deadline and an output-size cap.
"""
from __future__ import annotations

import ast
import time

MAX_CODE_CHARS = 4000
MAX_OUTPUT_CHARS = 4000
MAX_STEPS = 20000
MAX_SECONDS = 2.0
MAX_COLLECTION = 1000
MAX_STRING = 10000


class SandboxError(ValueError):
    pass


_SAFE_BUILTINS = {
    "len": len, "sum": sum, "min": min, "max": max, "abs": abs,
    "round": round, "sorted": sorted, "str": str, "int": int,
    "float": float, "bool": bool, "list": list, "dict": dict,
    "tuple": tuple, "set": set, "range": range, "enumerate": enumerate,
    "zip": zip, "reversed": reversed,
}

_SAFE_METHODS = {
    "upper", "lower", "strip", "title", "capitalize", "split", "join",
    "replace", "startswith", "endswith", "find", "count", "append",
    "extend", "keys", "values", "items", "get", "sort", "reverse",
}

_BINOPS = {
    ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b, ast.Mod: lambda a, b: a % b,
    ast.Pow: lambda a, b: a ** b,
}
_CMPOPS = {
    ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b, ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b,
    ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b,
}


class _Return(Exception):
    def __init__(self, value):
        self.value = value


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class _Interpreter:
    def __init__(self):
        self.env: dict = {}
        self.output: list[str] = []
        self.steps = 0
        self.deadline = time.monotonic() + MAX_SECONDS
        self.call_depth = 0

    def tick(self):
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise SandboxError("step limit exceeded")
        if self.steps % 500 == 0 and time.monotonic() > self.deadline:
            raise SandboxError("time limit exceeded")

    def check_size(self, value):
        if isinstance(value, str) and len(value) > MAX_STRING:
            raise SandboxError("string too large")
        if isinstance(value, (list, tuple, set, dict)) and len(value) > MAX_COLLECTION:
            raise SandboxError("collection too large")
        if isinstance(value, int) and abs(value) > 10**18:
            raise SandboxError("number too large")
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
        if isinstance(node, ast.AugAssign):
            current = self.eval(node.target, env)
            value = self.apply_binop(node.op, current, self.eval(node.value, env))
            self.assign(node.target, value, env)
            return value
        if isinstance(node, ast.If):
            branch = node.body if self.eval(node.test, env) else node.orelse
            return self.exec_body(branch, env)
        if isinstance(node, ast.For):
            result = None
            for item in self.iterate(self.eval(node.iter, env)):
                self.tick()
                self.assign(node.target, item, env)
                try:
                    result = self.exec_body(node.body, env)
                except _Continue:
                    continue
                except _Break:
                    break
            return result
        if isinstance(node, ast.While):
            result = None
            while self.eval(node.test, env):
                self.tick()
                try:
                    result = self.exec_body(node.body, env)
                except _Continue:
                    continue
                except _Break:
                    break
            return result
        if isinstance(node, ast.FunctionDef):
            if node.decorator_list:
                raise SandboxError("decorators are not allowed")
            env[node.name] = ("__function__", node, dict(env))
            return None
        if isinstance(node, ast.Return):
            raise _Return(self.eval(node.value, env) if node.value else None)
        if isinstance(node, ast.Break):
            raise _Break()
        if isinstance(node, ast.Continue):
            raise _Continue()
        if isinstance(node, ast.Pass):
            return None
        raise SandboxError(f"statement not allowed: {type(node).__name__}")

    def assign(self, target, value, env):
        if isinstance(target, ast.Name):
            if target.id.startswith("_"):
                raise SandboxError("names starting with _ are not allowed")
            env[target.id] = self.check_size(value)
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            values = list(value)
            if len(values) != len(target.elts):
                raise SandboxError("unpacking length mismatch")
            for elt, item in zip(target.elts, values):
                self.assign(elt, item, env)
            return
        if isinstance(target, ast.Subscript):
            container = self.eval(target.value, env)
            key = self.eval(target.slice, env)
            if isinstance(container, (list, dict)):
                container[key] = self.check_size(value)
                return
            raise SandboxError("item assignment only on list/dict")
        raise SandboxError("assignment target not allowed")

    def iterate(self, value):
        if isinstance(value, range):
            if len(value) > MAX_COLLECTION:
                raise SandboxError("range too large")
            return value
        if isinstance(value, (list, tuple, str, dict, set)):
            return value
        raise SandboxError("value is not iterable in the sandbox")

    def apply_binop(self, op, left, right):
        fn = _BINOPS.get(type(op))
        if fn is None:
            raise SandboxError("operator not allowed")
        if isinstance(op, ast.Pow) and isinstance(right, (int, float)) and abs(right) > 64:
            raise SandboxError("exponent too large")
        if isinstance(op, ast.Mult) and isinstance(left, (str, list)) \
                and isinstance(right, int) and right > 100:
            raise SandboxError("repetition too large")
        try:
            return self.check_size(fn(left, right))
        except SandboxError:
            raise
        except Exception as exc:
            raise SandboxError(f"operation failed: {exc}") from exc

    # -- expressions ----------------------------------------------------
    def eval(self, node, env):
        self.tick()
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float, str, bool)) or node.value is None:
                return self.check_size(node.value)
            raise SandboxError("constant type not allowed")
        if isinstance(node, ast.Name):
            if node.id in env:
                return env[node.id]
            if node.id in _SAFE_BUILTINS:
                return _SAFE_BUILTINS[node.id]
            raise SandboxError(f"unknown name: {node.id}")
        if isinstance(node, ast.BinOp):
            return self.apply_binop(node.op, self.eval(node.left, env),
                                    self.eval(node.right, env))
        if isinstance(node, ast.UnaryOp):
            value = self.eval(node.operand, env)
            if isinstance(node.op, ast.USub):
                return -value
            if isinstance(node.op, ast.UAdd):
                return +value
            if isinstance(node.op, ast.Not):
                return not value
            raise SandboxError("unary operator not allowed")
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
                if fn is None or not fn(left, right):
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            branch = node.body if self.eval(node.test, env) else node.orelse
            return self.eval(branch, env)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            items = [self.eval(elt, env) for elt in node.elts]
            if isinstance(node, ast.List):
                return self.check_size(items)
            if isinstance(node, ast.Tuple):
                return tuple(items)
            return set(items)
        if isinstance(node, ast.Dict):
            return self.check_size({
                self.eval(k, env): self.eval(v, env)
                for k, v in zip(node.keys, node.values)
            })
        if isinstance(node, ast.Subscript):
            container = self.eval(node.value, env)
            if isinstance(node.slice, ast.Slice):
                lower = self.eval(node.slice.lower, env) if node.slice.lower else None
                upper = self.eval(node.slice.upper, env) if node.slice.upper else None
                step = self.eval(node.slice.step, env) if node.slice.step else None
                return container[slice(lower, upper, step)]
            return container[self.eval(node.slice, env)]
        if isinstance(node, ast.ListComp):
            return self.check_size(self._comprehension(node, env, list))
        if isinstance(node, ast.SetComp):
            return self._comprehension(node, env, set)
        if isinstance(node, ast.DictComp):
            return self._dict_comprehension(node, env)
        if isinstance(node, ast.Call):
            return self.call(node, env)
        if isinstance(node, ast.Attribute):
            raise SandboxError("attribute access is only allowed as a safe method call")
        raise SandboxError(f"expression not allowed: {type(node).__name__}")

    def _comprehension(self, node, env, factory):
        results = []

        def walk(generators, local):
            if not generators:
                results.append(self.eval(node.elt, local))
                if len(results) > MAX_COLLECTION:
                    raise SandboxError("comprehension too large")
                return
            gen = generators[0]
            for item in self.iterate(self.eval(gen.iter, local)):
                self.tick()
                child = dict(local)
                self.assign(gen.target, item, child)
                if all(self.eval(cond, child) for cond in gen.ifs):
                    walk(generators[1:], child)

        walk(node.generators, dict(env))
        return factory(results)

    def _dict_comprehension(self, node, env):
        results = {}
        gen = node.generators[0]
        for item in self.iterate(self.eval(gen.iter, env)):
            self.tick()
            local = dict(env)
            self.assign(gen.target, item, local)
            if all(self.eval(cond, local) for cond in gen.ifs):
                results[self.eval(node.key, local)] = self.eval(node.value, local)
                if len(results) > MAX_COLLECTION:
                    raise SandboxError("comprehension too large")
        return results

    def call(self, node, env):
        if node.keywords:
            raise SandboxError("keyword arguments are not allowed")
        args = [self.eval(arg, env) for arg in node.args]
        # print() is captured, never written to the real stdout.
        if isinstance(node.func, ast.Name) and node.func.id == "print":
            line = " ".join(str(arg) for arg in args)
            self.output.append(line[:MAX_OUTPUT_CHARS])
            if sum(len(x) for x in self.output) > MAX_OUTPUT_CHARS:
                raise SandboxError("output limit exceeded")
            return None
        # Safe method calls: "abc".upper(), [1].append(2), ...
        if isinstance(node.func, ast.Attribute):
            method = node.func.attr
            if method not in _SAFE_METHODS or method.startswith("_"):
                raise SandboxError(f"method not allowed: {method}")
            target = self.eval(node.func.value, env)
            if not isinstance(target, (str, list, dict)):
                raise SandboxError("method call target not allowed")
            try:
                return self.check_size(getattr(target, method)(*args))
            except SandboxError:
                raise
            except Exception as exc:
                raise SandboxError(f"method failed: {exc}") from exc
        fn = self.eval(node.func, env)
        if isinstance(fn, tuple) and fn and fn[0] == "__function__":
            return self.call_function(fn, args)
        if fn in _SAFE_BUILTINS.values():
            try:
                return self.check_size(fn(*args))
            except SandboxError:
                raise
            except Exception as exc:
                raise SandboxError(f"builtin failed: {exc}") from exc
        raise SandboxError("call target not allowed")

    def call_function(self, fn, args):
        _, node, closure = fn
        params = [arg.arg for arg in node.args.args]
        if len(args) != len(params):
            raise SandboxError("wrong number of arguments")
        if self.call_depth >= 50:
            raise SandboxError("recursion limit exceeded")
        local = dict(closure)
        local.update(zip(params, args))
        self.call_depth += 1
        try:
            self.exec_body(node.body, local)
            return None
        except _Return as ret:
            return ret.value
        finally:
            self.call_depth -= 1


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
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            raise SandboxError("imports are not allowed in the sandbox")
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise SandboxError("private attribute access is not allowed")
    interp = _Interpreter()
    try:
        result = interp.exec_body(tree.body, interp.env)
    except _Return as ret:
        result = ret.value
    except SandboxError:
        raise
    except Exception as exc:
        raise SandboxError(f"execution failed: {exc}") from exc
    output = "\n".join(interp.output)[:MAX_OUTPUT_CHARS]
    return {
        "output": output,
        "result": repr(result)[:1000] if result is not None else None,
        "steps": interp.steps,
    }
