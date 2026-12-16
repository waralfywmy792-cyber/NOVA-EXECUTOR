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
        if "token_version" not in columns:
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE nova_users "
                    "ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0"
                ))

def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
