"""Code View tests: allowlist, escape refusal, redaction, read-only.

Training-lab data only.  The system must show code and touch nothing:
no write endpoint exists, sensitive files are refused, and secrets
inside a viewed file come back masked by Stealth.
"""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from nova_api.config import settings
from nova_api.db import initialize_database
from nova_api.main import app
from nova_api.services import codeview as svc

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


def test_list_and_view_safe_file_with_line_numbers():
    headers = _headers()
    listing = client.get("/v1/codeview/files",
                         params={"prefix": "nova_api/services"},
                         headers=headers)
    assert listing.status_code == 200
    paths = [item["path"] for item in listing.json()["files"]]
    assert "nova_api/services/codeview.py" in paths
    assert listing.json()["read_only"] is True

    view = client.get("/v1/codeview/file",
                      params={"path": "nova_api/services/codeview.py",
                              "max_lines": 5},
                      headers=headers)
    assert view.status_code == 200
    data = view.json()
    assert data["lines"][0]["number"] == 1
    assert "Code View" in data["lines"][0]["text"]
    assert data["total_lines"] > 5
    assert data["read_only"] is True


def test_escape_and_sensitive_paths_are_refused():
    headers = _headers()
    for bad in ("../etc/passwd", "/etc/passwd", ".env",
                ".env.example", "nova.db", ".git/config",
                "nova_api/services/../../nova.db",
                "web/../../etc/passwd"):
        response = client.get("/v1/codeview/file",
                              params={"path": bad}, headers=headers)
        assert response.status_code == 403, bad
    with pytest.raises(svc.CodeViewError):
        svc.view_file("nova_api/secret_keys.py")
    with pytest.raises(svc.CodeViewError):
        svc.list_files("../")


def test_search_hits_are_redacted():
    headers = _headers()
    result = client.get("/v1/codeview/search",
                        params={"q": "codeview"}, headers=headers)
    assert result.status_code == 200
    assert result.json()["total"] >= 1
    assert result.json()["read_only"] is True
    # A training-lab secret planted in a test string never comes back:
    # searching the training-lab password finds only masked text.
    hits = svc.search("NOVA-test-" + "password")
    for hit in hits["hits"]:
        assert "NOVA-test-" + "password-2026" not in hit["text"]


def test_no_write_endpoints_exist():
    headers = _headers()
    for method in ("post", "put", "patch", "delete"):
        response = getattr(client, method)(
            "/v1/codeview/file",
            params={"path": "README.md"}, headers=headers)
        assert response.status_code in (404, 405), method


def test_stats_and_auth_required():
    assert client.get("/v1/codeview/stats").status_code == 401
    headers = _headers()
    stats = client.get("/v1/codeview/stats", headers=headers)
    assert stats.status_code == 200
    assert stats.json()["viewable_files"] > 100
    assert stats.json()["read_only"] is True


def test_mobile_automation_deploy_files_exist_and_are_safe():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    expected = [
        "mobile/pubspec.yaml", "mobile/lib/main.dart",
        "mobile/lib/nova_client.dart", "mobile/test/nova_client_test.dart",
        "mobile/README.md", "scripts/run-local.sh", "scripts/check.sh",
        "scripts/backup-local.sh", "deploy/docker-compose.yml",
        "docs/MOBILE_AUTOMATION_DEPLOY.md",
    ]
    for relative in expected:
        path = root / relative
        assert path.is_file(), relative
        assert len(path.read_text().splitlines()) <= 800, relative
    client_dart = (root / "mobile/lib/nova_client.dart").read_text()
    for endpoint in ("/v1/auth/register", "/v1/vorx/systems",
                     "/v1/radar/status", "/v1/quickreply/reply"):
        assert endpoint in client_dart
    compose = (root / "deploy/docker-compose.yml").read_text()
    assert "${NOVA_AUTH_SECRET:?" in compose
    assert "sk-" not in compose
    for script in ("run-local.sh", "check.sh", "backup-local.sh"):
        text = (root / "scripts" / script).read_text()
        assert text.startswith("#!/usr/bin/env bash")
        assert "set -euo pipefail" in text
