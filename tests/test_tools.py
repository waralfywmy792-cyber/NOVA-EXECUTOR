"""Tool Registry: permissions, safe execution, and audit-backed endpoints."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.main import app
from nova_api.services.tools import ToolError, list_tools, run_tool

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


def test_registry_declares_permission_and_risk():
    tools = list_tools()
    assert {t["name"] for t in tools} >= {"calc", "text_stats", "json_validate"}
    assert all(t["permission"] and t["risk"] in {"low", "medium", "high"} for t in tools)


def test_calc_answers_correctly():
    assert run_tool("calc", {"expression": "7*6+2"})["output"]["result"] == 44


def test_calc_refuses_code_execution():
    with pytest.raises(ToolError):
        run_tool("calc", {"expression": "__import__('os').system('id')"})


def test_unknown_tool_is_refused():
    with pytest.raises(ToolError):
        run_tool("shell", {"command": "id"})


def test_tools_endpoint_requires_login_and_runs():
    assert client.get("/v1/tools").status_code == 401
    headers = _headers()
    listed = client.get("/v1/tools", headers=headers)
    assert listed.status_code == 200
    ran = client.post(
        "/v1/tools/calc/run",
        json={"args": {"expression": "2+3*4"}},
        headers=headers,
    )
    assert ran.status_code == 200
    assert ran.json()["output"]["result"] == 14


def test_expanded_tools_answer_correctly():
    assert run_tool("slugify", {"text": "Hello NOVA World!"})["output"]["slug"] == "hello-nova-world"
    assert run_tool("temperature_convert", {"value": 100, "from": "c"})["output"]["fahrenheit"] == 212.0
    assert run_tool("days_between", {"start": "2026-12-16", "end": "2026-12-25"})["output"]["days"] == 9
    stats = run_tool("number_stats", {"numbers": [1, 2, 3, 4]})["output"]
    assert stats["mean"] == 2.5 and stats["median"] == 2.5
    encoded = run_tool("base64_encode", {"text": "سلام"})["output"]["base64"]
    assert run_tool("base64_decode", {"base64": encoded})["output"]["text"] == "سلام"
    assert run_tool("csv_to_json", {"csv": "a,b\n1,2"})["output"]["rows"] == [{"a": "1", "b": "2"}]
