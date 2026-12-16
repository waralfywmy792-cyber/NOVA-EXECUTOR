"""Deployment configuration stays deployable and secret-free."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_api_image_uses_platform_port_and_non_root():
    dockerfile = read("Dockerfile")
    assert "${PORT:-8000}" in dockerfile
    assert "USER nova" in dockerfile
    assert "/ready" in dockerfile


def test_worker_image_is_separate_and_non_root():
    dockerfile = read("Dockerfile.worker")
    assert "nova_api.worker" in dockerfile
    assert "USER nova" in dockerfile


def test_compose_wires_api_worker_and_healthy_db():
    compose = read("deploy/docker-compose.yml")
    for service in ("api:", "worker:", "db:"):
        assert service in compose
    assert "condition: service_healthy" in compose
    assert "pg_isready" in compose
    # Worker must depend on the database, not on the api process.
    worker_block = compose.split("\n  worker:", 1)[1].split("\n  db:", 1)[0]
    assert "db:" in worker_block
    assert "- api" not in worker_block


def test_no_secret_values_in_deployment_files():
    for name in ("Dockerfile", "Dockerfile.worker", "Procfile",
                 "railway.json", "railway.worker.json", "render.yaml",
                 "deploy/docker-compose.yml", ".env.example"):
        text = read(name)
        assert "sk-" not in text, name
        assert "BEGIN" not in text or "PRIVATE KEY" not in text, name
    env_example = read(".env.example")
    for line in env_example.splitlines():
        if "SECRET" in line or "API_KEY" in line or "ENCRYPTION_KEY" in line:
            assert line.rstrip().endswith("="), line


def test_env_file_is_ignored_everywhere():
    assert ".env" in read(".gitignore").splitlines()
    assert ".env" in read(".dockerignore").splitlines()


def test_render_blueprint_declares_all_services():
    blueprint = read("render.yaml")
    assert "nova-executor-api" in blueprint
    assert "nova-executor-worker" in blueprint
    assert "nova-executor-db" in blueprint
    assert "healthCheckPath: /ready" in blueprint
    assert "sync: false" in blueprint  # secrets prompted, never committed


def test_arabic_deploy_guide_covers_phone_flow():
    guide = read("docs/DEPLOY_AR.md")
    for needle in ("Railway", "Render", "docker compose", "smoke.sh",
                   "NOVA_AUTH_SECRET", "الموبايل"):
        assert needle in guide
