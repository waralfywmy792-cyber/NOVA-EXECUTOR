"""SQLAlchemy persistence layer for SQLite development and PostgreSQL deployments."""
from collections.abc import Generator
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from nova_api.config import settings

class Base(DeclarativeBase):
    pass

def _database_url() -> str:
    url = settings.database_url or "sqlite:///./nova.db"
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+psycopg://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url

def _make_engine():
    url = _database_url()
    options = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        options["connect_args"] = {"check_same_thread": False}
    return create_engine(url, **options)

engine = _make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)

def initialize_database() -> None:
    from nova_api import models  # noqa: F401  (register every table)
    Base.metadata.create_all(bind=engine)
    # create_all never alters an existing table, so apply the small additive
    # upgrades older deployments need. Full schema history lives in database/.
    inspector = inspect(engine)
    if inspector.has_table("nova_users"):
        columns = {c["name"] for c in inspector.get_columns("nova_users")}
        upgrades = {
            "token_version": "INTEGER NOT NULL DEFAULT 0",
            "email_verified": "BOOLEAN NOT NULL DEFAULT FALSE",
            "email_verified_at": "TIMESTAMP WITH TIME ZONE",
        }
        for name, ddl in upgrades.items():
            if name not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE nova_users ADD COLUMN {name} {ddl}"))
    if inspector.has_table("nova_approvals"):
        columns = {c["name"] for c in inspector.get_columns("nova_approvals")}
        upgrades = {
            "user_id": "VARCHAR(36)",
            "kind": "VARCHAR(16) NOT NULL DEFAULT 'task'",
            "tool_name": "VARCHAR(80)",
            "tool_args": "JSON DEFAULT '{}'",
            "reason": "TEXT DEFAULT ''",
            "decision_reason": "TEXT DEFAULT ''",
            "expires_at": "TIMESTAMP WITH TIME ZONE",
            "executed_at": "TIMESTAMP WITH TIME ZONE",
        }
        for name, ddl in upgrades.items():
            if name not in columns:
                with engine.begin() as conn:
                    conn.execute(text(
                        f"ALTER TABLE nova_approvals ADD COLUMN {name} {ddl}"
                    ))
    if inspector.has_table("nova_tasks"):
        columns = {c["name"] for c in inspector.get_columns("nova_tasks")}
        upgrades = {
            "priority": "INTEGER NOT NULL DEFAULT 0",
            "attempts": "INTEGER NOT NULL DEFAULT 0",
            "progress": "INTEGER NOT NULL DEFAULT 0",
            "stage": "VARCHAR(40) NOT NULL DEFAULT ''",
            "available_at": "TIMESTAMP WITH TIME ZONE",
        }
        for name, ddl in upgrades.items():
            if name not in columns:
                with engine.begin() as conn:
                    conn.execute(text(
                        f"ALTER TABLE nova_tasks ADD COLUMN {name} {ddl}"
                    ))
    if inspector.has_table("nova_vault_secrets"):
        columns = {c["name"] for c in inspector.get_columns("nova_vault_secrets")}
        upgrades = {
            "is_active": "BOOLEAN NOT NULL DEFAULT TRUE",
            "rotated_at": "TIMESTAMP WITH TIME ZONE",
            "revoked_at": "TIMESTAMP WITH TIME ZONE",
        }
        for name, ddl in upgrades.items():
            if name not in columns:
                with engine.begin() as conn:
                    conn.execute(text(
                        f"ALTER TABLE nova_vault_secrets ADD COLUMN {name} {ddl}"
                    ))

def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def database_health() -> dict:
    """Connectivity and table inventory without exposing the database URL."""
    from sqlalchemy.exc import SQLAlchemyError

    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        inspector = inspect(engine)
        tables = sorted(inspector.get_table_names())
        return {
            "status": "connected",
            "dialect": engine.dialect.name,
            "tables": tables,
            "table_count": len(tables),
        }
    except SQLAlchemyError:
        return {"status": "unavailable", "dialect": engine.dialect.name,
                "tables": [], "table_count": 0}
