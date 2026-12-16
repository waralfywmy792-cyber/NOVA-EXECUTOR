"""Three-stage model-backed NOVA pipeline. It produces analysis only; no tools or external actions run."""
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

async def run_agent_pipeline(instruction: str, api_key: str | None = None) -> dict:
    task_plan = plan(instruction)
    brain = await generate_reply(
        [{"role":"user","content":"Understand this request and produce a concise execution-free plan:\n" + instruction}],
        api_key=api_key,
        system_prompt="You are NOVA BRAIN, the coordinator. Break the request into goals, constraints, and acceptance criteria. Never execute tools or external actions."
    )
    chosen = next((agent["key"] for agent in task_plan["agents"] if agent["key"] not in {"brain","shadow"}), "analyst")
    specialist = await generate_reply(
        [{"role":"user","content":"User request:\n" + instruction + "\n\nNOVA BRAIN plan:\n" + brain + "\n\nProduce the specialist analysis."}],
        api_key=api_key,
        system_prompt=SPECIALIST_PROMPTS.get(chosen, SPECIALIST_PROMPTS["analyst"])
    )
    review = await generate_reply(
        [{"role":"user","content":"Original request:\n" + instruction + "\n\nPlan:\n" + brain + "\n\nSpecialist result:\n" + specialist + "\n\nReview for omissions, unsafe assumptions, and unsupported claims."}],
        api_key=api_key,
        system_prompt="You are NOVA SHADOW, an independent reviewer. Flag risks and uncertainty. Never approve an external action or claim one was executed."
    )
    return {
        "pipeline":"nova-three-stage-v1",
        "agents":[
            {"key":"brain","output":brain},
            {"key":chosen,"output":specialist},
            {"key":"shadow","output":review},
        ],
        "external_actions_executed":False,
        "note":"This run generated analysis only. No browser, filesystem, payment, messaging, or system action was executed."
    }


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
