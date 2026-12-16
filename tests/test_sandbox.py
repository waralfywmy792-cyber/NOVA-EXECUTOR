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
