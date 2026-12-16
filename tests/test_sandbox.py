"""Sandbox: safe snippets run, dangerous code is structurally refused."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.main import app
from nova_api.services.sandbox import SandboxError, run_sandbox

settings.auth_secret = "test-only-secret-that-is-long-enough-123456"
initialize_database()
client = TestClient(app)


def _headers():
    response = client.post("/v1/auth/register", json={
        "email": f"{uuid4().hex}@example.com",
        "password": "NOVA-test-password-2026!",
    })
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def test_arithmetic_and_print():
    result = run_sandbox("x = 7 * 6\nprint(x)\nx + 2")
    assert result["output"] == "42"
    assert result["result"] == "44"


def test_loops_functions_and_comprehensions():
    code = (
        "def square(n):\n    return n * n\n"
        "total = sum(square(i) for i in range(5)) if False else sum([square(i) for i in range(5)])\n"
        "print(total)"
    )
    assert run_sandbox(code)["output"] == "30"


def test_imports_are_refused():
    with pytest.raises(SandboxError):
        run_sandbox("import os\nos.getcwd()")


def test_dunder_access_is_refused():
    with pytest.raises(SandboxError):
        run_sandbox("x = ''.__class__")


def test_infinite_loop_hits_step_limit():
    with pytest.raises(SandboxError):
        run_sandbox("while True:\n    pass")


def test_huge_power_is_refused():
    with pytest.raises(SandboxError):
        run_sandbox("10 ** 100000")


def test_sandbox_endpoint_requires_login_and_runs():
    assert client.post("/v1/sandbox/run", json={"code": "1+1"}).status_code == 401
    headers = _headers()
    ok = client.post("/v1/sandbox/run", json={"code": "print(7*6)"}, headers=headers)
    assert ok.status_code == 200
    assert ok.json()["output"] == "42"
    bad = client.post("/v1/sandbox/run", json={"code": "import os"}, headers=headers)
    assert bad.status_code == 400



def result_of(code):
    return run_sandbox(code)["result"]


def output_of(code):
    return run_sandbox(code)["output"]


def test_generator_expressions_are_lazy_and_consumable():
    code = (
        "seen = []\n"
        "def mark(x):\n"
        "    seen.append(x)\n"
        "    return x\n"
        "gen = (mark(x) for x in [1, 2, 3])\n"
        "before = list(seen)\n"
        "first = next_value = list(gen)\n"
        "(before, first, seen, list(gen))"
    )
    # ``next`` is intentionally not a builtin; consumption is via list/any/all.
    assert result_of(code) == "([], [1, 2, 3], [1, 2, 3], [])"
    assert result_of("sum(x * x for x in range(5) if x % 2 == 0)") == "20"
    assert result_of("''.join(str(x) for x in range(4))") == "'0123'"
    assert result_of("min(x for x in [3, 1, 2])") == "1"
    assert result_of("list(x + y for x in [1, 2] for y in [10, 20])") \
        == "[11, 21, 12, 22]"
    # any/all short-circuit: the failing tail is never evaluated.
    assert result_of("any(x > 1 or 1 // 0 for x in [2, 3])") == "True"
    assert result_of("all(x < 5 and 1 // 0 for x in [9])") == "False"
    assert result_of("(any([0, '']), all([1, 'a']), any([]), all([]))") \
        == "(False, True, False, True)"


def test_lambda_defaults_kwargs_and_star_args():
    assert result_of("f = lambda x, y=2: x + y\nf(3)") == "5"
    assert result_of("f = lambda x, y=2: x + y\nf(3, y=10)") == "13"
    assert result_of(
        "f = lambda a, *args, scale=1, **kw: (a, args, scale, kw)\n"
        "f(1, 2, 3, scale=4, extra=5)") == "(1, (2, 3), 4, {'extra': 5})"
    assert result_of("sorted(['bb', 'a', 'ccc'], key=lambda w: len(w))") \
        == "['a', 'bb', 'ccc']"
    assert result_of("(lambda: 42)()") == "42"
    # Default captured per iteration, as in Python.
    assert result_of(
        "funcs = [lambda i=i: i for i in range(3)]\n"
        "[f() for f in funcs]") == "[0, 1, 2]"


def test_function_argument_binding():
    code = (
        "def f(a, b=2, *args, c=3, **kw):\n"
        "    return (a, b, args, c, kw)\n"
    )
    assert result_of(code + "f(1)") == "(1, 2, (), 3, {})"
    assert result_of(code + "f(1, 4, 5, 6, c=9, d=10)") \
        == "(1, 4, (5, 6), 9, {'d': 10})"
    assert result_of(code + "f(*[1, 4], **{'c': 7})") == "(1, 4, (), 7, {})"
    posonly = "def g(a, /, b):\n    return (a, b)\n"
    assert result_of(posonly + "g(1, b=2)") == "(1, 2)"
    with pytest.raises(SandboxError):
        run_sandbox(posonly + "g(a=1, b=2)")
    with pytest.raises(SandboxError):
        run_sandbox(code + "f()")
    with pytest.raises(SandboxError):
        run_sandbox("def h(a):\n    return a\nh(1, unknown=2)")
    with pytest.raises(SandboxError):
        run_sandbox(code + "f(1, b=2, **{'b': 3})")
    # Mutable defaults are evaluated once and shared, as in Python.
    mutable = (
        "def collect(item, box=[]):\n"
        "    box.append(item)\n"
        "    return list(box)\n"
        "collect(1)\ncollect(2)"
    )
    assert result_of(mutable) == "[1, 2]"


def test_recursion_closures_and_scope():
    assert result_of(
        "def fact(n):\n"
        "    return 1 if n <= 1 else n * fact(n - 1)\n"
        "fact(6)") == "720"
    assert result_of(
        "def outer():\n"
        "    x = 1\n"
        "    def inner():\n"
        "        return x\n"
        "    x = 2\n"
        "    return inner()\n"
        "outer()") == "2"
    assert result_of(
        "x = 10\n"
        "def read():\n"
        "    return x\n"
        "x = 20\n"
        "read()") == "20"
    # Comprehension variables do not leak into the surrounding scope.
    assert result_of(
        "x = 99\n"
        "values = [x for x in range(3)]\n"
        "(values, x)") == "([0, 1, 2], 99)"


def test_try_except_finally_else_and_assert():
    assert result_of(
        "try:\n"
        "    x = 1 // 0\n"
        "except ZeroDivisionError as err:\n"
        "    x = str(err)\n"
        "finally:\n"
        "    y = 2\n"
        "(x, y)") == "('integer division or modulo by zero', 2)"
    # Exception hierarchy and tuple handlers.
    assert result_of(
        "try:\n"
        "    {}['missing']\n"
        "except LookupError:\n"
        "    'lookup'") == "'lookup'"
    assert result_of(
        "try:\n"
        "    [1][5]\n"
        "except (KeyError, IndexError):\n"
        "    'caught'") == "'caught'"
    assert result_of(
        "try:\n"
        "    x = 1\n"
        "except Exception:\n"
        "    x = 2\n"
        "else:\n"
        "    x = 3\n"
        "x") == "3"
    assert result_of(
        "try:\n"
        "    assert 1 == 2, 'nope'\n"
        "except AssertionError as err:\n"
        "    str(err)") == "'nope'"
    assert result_of("assert True\n'ok'") == "'ok'"
    # Bare except, raise and re-raise.
    assert result_of(
        "try:\n"
        "    raise ValueError('bad')\n"
        "except:\n"
        "    'bare'") == "'bare'"
    assert result_of(
        "try:\n"
        "    try:\n"
        "        raise RuntimeError('again')\n"
        "    except RuntimeError:\n"
        "        raise\n"
        "except RuntimeError as err:\n"
        "    str(err)") == "'again'"
    # The exception name is deleted after the handler, as in Python.
    assert result_of(
        "try:\n"
        "    raise ValueError('x')\n"
        "except ValueError as err:\n"
        "    seen = str(err)\n"
        "try:\n"
        "    err\n"
        "except NameError:\n"
        "    (seen, 'deleted')") == "('x', 'deleted')"
    # finally runs on return and on break.
    assert result_of(
        "log = []\n"
        "def f():\n"
        "    try:\n"
        "        return 1\n"
        "    finally:\n"
        "        log.append('done')\n"
        "(f(), log)") == "(1, ['done'])"
    assert result_of(
        "log = []\n"
        "for i in range(5):\n"
        "    try:\n"
        "        break\n"
        "    finally:\n"
        "        log.append(i)\n"
        "log") == "[0]"


def test_security_limits_cannot_be_caught():
    # Step limit inside try/except still escapes: limits are not user errors.
    with pytest.raises(SandboxError):
        run_sandbox(
            "try:\n"
            "    while True:\n"
            "        pass\n"
            "except Exception:\n"
            "    'escaped'")
    with pytest.raises(SandboxError):
        run_sandbox(
            "try:\n"
            "    x = 'a' * 100000\n"
            "except Exception:\n"
            "    'escaped'")
    # Ordinary runtime errors are catchable.
    assert result_of(
        "try:\n"
        "    missing_name\n"
        "except NameError:\n"
        "    'caught'") == "'caught'"
    assert result_of(
        "try:\n"
        "    list(zip([1], [1, 2], strict=True))\n"
        "except ValueError:\n"
        "    'caught'") == "'caught'"


def test_fstrings():
    assert result_of("x = 5\nf'{x:03d}'") == "'005'"
    assert result_of("name = 'nova'\nf'hi {name!r} {name.upper()}'") \
        == "\"hi 'nova' NOVA\""
    assert result_of("x = 3.14159\nf'{x:.2f}'") == "'3.14'"
    assert result_of("width = 6\nf'{42:{width}d}'") == "'    42'"
    assert result_of("f'{1 + 2} and {sorted([2, 1])}'") == "'3 and [1, 2]'"
    with pytest.raises(SandboxError):
        run_sandbox("x = 'a'\nf'{x.__class__}'")
    with pytest.raises(SandboxError):
        run_sandbox("f'{1:100000d}'")
    with pytest.raises(SandboxError):
        run_sandbox("f'{1:.100000f}'")


def test_unpacking_and_starred():
    assert result_of("a = {'x': 1}\nb = {**a, 'y': 2}\nb") \
        == "{'x': 1, 'y': 2}"
    assert result_of("[*[1, 2], 3, *'ab']") == "[1, 2, 3, 'a', 'b']"
    assert result_of("(*[1, 2], 3)") == "(1, 2, 3)"
    assert result_of("sorted({*[3, 1], 2})") == "[1, 2, 3]"
    assert result_of(
        "first, *rest, last = [1, 2, 3, 4]\n(first, rest, last)") \
        == "(1, [2, 3], 4)"
    assert result_of("*head, tail = 'abc'\n(head, tail)") == "(['a', 'b'], 'c')"
    assert result_of(
        "def add(a, b, c=0):\n"
        "    return a + b + c\n"
        "add(*[1, 2], **{'c': 3})") == "6"
    with pytest.raises(SandboxError):
        run_sandbox("a, b = [1, 2, 3]")
    with pytest.raises(SandboxError):
        run_sandbox("x = {**[1, 2]}")


def test_bitwise_identity_and_augmented_assignment():
    assert result_of("(6 & 3, 6 | 3, 6 ^ 3, 1 << 4, 256 >> 4, ~5)") \
        == "(2, 7, 5, 16, 16, -6)"
    assert result_of("x = None\n(x is None, x is not None, 1 is not 2)") \
        == "(True, False, True)"
    assert result_of("x = 6\nx &= 3\nx |= 8\nx ^= 1\nx <<= 2\nx") == "44"
    assert result_of("s = {1, 2}\ns |= {3}\nsorted(s)") == "[1, 2, 3]"
    assert result_of("d = {'a': 1}\nd |= {'b': 2}\nd") == "{'a': 1, 'b': 2}"
    # In-place list += keeps aliases in sync, as in Python.
    assert result_of("a = [1]\nb = a\na += [2]\nb") == "[1, 2]"
    assert result_of("a = [1]\nb = a\na *= 3\nb") == "[1, 1, 1]"
    # Augmented subscript evaluates container/key once.
    code = (
        "calls = []\n"
        "data = [10]\n"
        "def index():\n"
        "    calls.append(1)\n"
        "    return 0\n"
        "data[index()] += 5\n"
        "(data, len(calls))"
    )
    assert result_of(code) == "([15], 1)"


def test_safe_builtins():
    assert result_of(
        "(chr(65), ord('A'), bin(5), hex(255), oct(8), divmod(17, 5))") \
        == "('A', 65, '0b101', '0xff', '0o10', (3, 2))"
    assert result_of("pow(2, 10, 100)") == "24"
    assert result_of("(isinstance(1, int), isinstance('a', (int, str)), "
                     "callable(len), callable(1))") \
        == "(True, True, True, False)"
    assert result_of("(int('ff', 16), int(3.9), float('2.5'), str(12), "
                     "bool(0))") == "(255, 3, 2.5, '12', False)"
    assert result_of("dict(a=1, b=2)") == "{'a': 1, 'b': 2}"
    assert result_of("dict([('a', 1)])") == "{'a': 1}"
    assert result_of("sorted(frozenset([2, 1]))") == "[1, 2]"
    assert result_of("(len(range(100)), list(range(1, 10, 3)))") \
        == "(100, [1, 4, 7])"
    assert result_of("list(enumerate('ab', start=1))") == "[(1, 'a'), (2, 'b')]"
    assert result_of("list(zip([1, 2], 'ab'))") == "[(1, 'a'), (2, 'b')]"
    assert result_of("list(reversed([1, 2, 3]))") == "[3, 2, 1]"
    assert result_of("sum([1, 2, 3], start=10)") == "16"
    assert result_of("min([], default='empty')") == "'empty'"
    assert result_of("max(['a', 'bbb', 'cc'], key=len)") == "'bbb'"
    assert result_of("sorted([3, 1, 2], reverse=True)") == "[3, 2, 1]"
    assert result_of("(round(3.567, 2), abs(-4), repr('a'))") \
        == "(3.57, 4, \"'a'\")"
    assert result_of("hash((1, 2)) == hash((1, 2))") == "True"
    assert output_of("print('a', 'b', sep='-', end='!')") == "a-b!"
    with pytest.raises(SandboxError):
        run_sandbox("print('x', file='nope')")


def test_safe_methods():
    assert result_of("'  Hello Nova '.strip().lower()") == "'hello nova'"
    assert result_of("'a,b,c'.split(sep=',', maxsplit=1)") == "['a', 'b,c']"
    assert result_of("'nova-executor'.removeprefix('nova-')") == "'executor'"
    assert result_of("'a=b'.partition('=')") == "('a', '=', 'b')"
    assert result_of("('abc123'.isalnum(), '123'.isdigit(), ' '.isspace())") \
        == "(True, True, True)"
    assert result_of("'7'.zfill(3)") == "'007'"
    items = (
        "items = [3, 1, 2]\n"
        "items.append(4)\n"
        "items.extend([5])\n"
        "items.insert(0, 0)\n"
        "popped = items.pop()\n"
        "items.sort(reverse=True)\n"
        "(items, popped)"
    )
    assert result_of(items) == "([4, 3, 2, 1, 0], 5)"
    words = (
        "words = ['bb', 'a']\n"
        "words.sort(key=lambda w: len(w))\n"
        "words"
    )
    assert result_of(words) == "['a', 'bb']"
    mapping = (
        "d = {'a': 1}\n"
        "d.update({'b': 2}, c=3)\n"
        "d.setdefault('a', 99)\n"
        "(d, d.get('missing', 'none'), sorted(d.keys()))"
    )
    assert result_of(mapping) == \
        "({'a': 1, 'b': 2, 'c': 3}, 'none', ['a', 'b', 'c'])"
    assert result_of("list({'a': 1}.items())") == "[('a', 1)]"
    sets = (
        "s = {1, 2}\n"
        "s.add(3)\n"
        "s.discard(9)\n"
        "(sorted(s), sorted(s | {4}), sorted(s & {2, 3}), s.issubset({1, 2, 3}))"
    )
    assert result_of(sets) == "([1, 2, 3], [1, 2, 3, 4], [2, 3], True)"
    assert result_of("((1, 2, 2).count(2), (1, 2).index(2))") == "(2, 1)"
    assert result_of("range(10).count(5)") == "1"
    # Format-string attribute access stays impossible.
    with pytest.raises(SandboxError):
        run_sandbox("'{0.__class__}'.format('x')")
    with pytest.raises(SandboxError):
        run_sandbox("'x'.encode()")
    with pytest.raises(SandboxError):
        run_sandbox("[1].__len__()")


def test_control_flow_and_misc_statements():
    assert result_of(
        "total = 0\n"
        "for i in range(4):\n"
        "    if i == 2:\n"
        "        continue\n"
        "    total += i\n"
        "else:\n"
        "    total += 100\n"
        "total") == "104"
    assert result_of(
        "n = 0\n"
        "while n < 3:\n"
        "    n += 1\n"
        "else:\n"
        "    n += 10\n"
        "n") == "13"
    assert result_of(
        "for i in range(5):\n"
        "    if i == 2:\n"
        "        break\n"
        "else:\n"
        "    i = 99\n"
        "i") == "2"
    assert result_of("if (n := 5) > 3:\n    n * 2") == "10"
    assert result_of("x = [1, 2, 3]\ndel x[0]\nx") == "[2, 3]"
    assert result_of("d = {'a': 1, 'b': 2}\ndel d['a']\nd") == "{'b': 2}"
    assert result_of("x = [1, 2, 3, 4]\nx[1:3] = [9]\nx") == "[1, 9, 4]"
    assert result_of("a = b = [1]\na.append(2)\nb") == "[1, 2]"
    assert result_of("{x: x * x for x in range(3)}") == "{0: 0, 1: 1, 2: 4}"
    assert result_of("sorted({x % 3 for x in range(10)})") == "[0, 1, 2]"
    assert result_of(
        "{x: y for x in [1, 2] for y in [10, 20] if y > 10}") \
        == "{1: 20, 2: 20}"
    assert output_of(
        "for i, ch in enumerate('ab'):\n"
        "    print(i, ch)") == "0 a\n1 b"


@pytest.mark.parametrize("code", [
    "import os",
    "from os import path",
    "class Thing:\n    pass",
    "with open('x') as f:\n    pass",
    "x = 1\nglobal x",
    "def gen():\n    yield 1",
    "async def f():\n    pass",
    "def f():\n    pass\n@f\ndef g():\n    pass",
    "x = ''.__class__",
    "x = [1]\nx.__len__()",
    "open('secret')",
    "eval('1 + 1')",
    "exec('x = 1')",
    "getattr('x', 'upper')",
    "__import__('os')",
    "_hidden = 1",
    "def f(_x):\n    return _x",
    "return 1",
    "break",
    "continue",
    "def f(a, a):\n    return a",
    "try:\n    pass\nexcept:\n    pass\nexcept ValueError:\n    pass",
    "x = b'bytes'",
    "x = 1j",
    "match 1:\n    case 1:\n        pass",
    "lambda: 1\ndel lambda",
])
def test_dangerous_or_unsupported_constructs_are_refused(code):
    with pytest.raises(SandboxError):
        run_sandbox(code)


@pytest.mark.parametrize("code", [
    "while True:\n    pass",
    "10 ** 100000",
    "'a' * 100000",
    "[0] * 100000",
    "1 << 100000",
    "'a'.center(100000)",
    "'aaa'.replace('a', 'b' * 5000)",
    "'%.100000f' % 1.5",
    "'%(__class__)s' % {'__class__': 1}",
    "x = [1]\nx.append(x)",
    "list(range(100000))",
    "[x for x in range(100000)]",
    "print('x' * 5000)",
    "def f(n):\n    return f(n + 1)\nf(0)",
    "x = 'a'\n" + "x = [x]\n" * 150,
    "[" * 150 + "]" * 150,
    "[" + ",".join(["1"] * 1500) + "]",
])
def test_resource_limits_are_enforced(code):
    with pytest.raises(SandboxError):
        run_sandbox(code)


def test_dag_values_cannot_expand_without_bound():
    # Repeated [x, x] sharing must hit the expanded-size cap, not blow up
    # later in repr/equality.
    code = "x = ['a' * 100]\n" + "x = [x, x]\n" * 20 + "x"
    with pytest.raises(SandboxError):
        run_sandbox(code)
    # Modest sharing is fine and repr stays bounded.
    assert result_of("x = [1, 2]\ny = [x, x]\ny") == "[[1, 2], [1, 2]]"


def test_catchable_runtime_errors():
    cases = {
        "1 // 0": "ZeroDivisionError",
        "[1][9]": "IndexError",
        "{}['k']": "KeyError",
        "int('nope')": "ValueError",
        "'a' + 1": "TypeError",
        "missing": "NameError",
        "assert False": "AssertionError",
    }
    for snippet, error_name in cases.items():
        code = (
            "try:\n"
            + "".join(f"    {line}\n" for line in snippet.splitlines())
            + f"except {error_name}:\n"
            "    'caught'"
        )
        assert result_of(code) == "'caught'", snippet


def test_result_and_output_shapes():
    assert run_sandbox("def f():\n    pass")["result"] is None
    assert run_sandbox("x = 1")["result"] == "1"
    assert result_of("lambda x: x") == "<function <lambda>>"
    assert result_of("len") == "<built-in function len>"
    assert result_of("(x for x in [1])") == "<generator>"
    assert result_of("'a' * 2000") is not None
    assert len(result_of("'a' * 2000")) == 1000  # result repr is truncated
    with pytest.raises(SandboxError):
        run_sandbox("")
    with pytest.raises(SandboxError):
        run_sandbox("x = " + "1" * 5000)
    with pytest.raises(SandboxError):
        run_sandbox("def broken(:")


def test_sandbox_limits_and_validation_without_running():
    from nova_api.services.sandbox import sandbox_limits, validate_sandbox_code

    limits = sandbox_limits()
    assert limits["imports_allowed"] is False
    assert limits["network_allowed"] is False
    assert limits["max_code_chars"] == 4000

    report = validate_sandbox_code("x = 1\nprint(x)")
    assert report["valid"] is True
    assert report["statements"] == 2

    with pytest.raises(SandboxError):
        validate_sandbox_code("import os")
