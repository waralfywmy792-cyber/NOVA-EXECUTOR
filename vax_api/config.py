from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    app_name: str = "VAX"
    environment: str = "development"
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    database_url: str | None = None
    ai_provider: str = "none"
    ai_api_key: str | None = None
    ai_base_url: str = "https://api.openai.com/v1"
    ai_model: str = "gpt-4o-mini"
    auth_secret: str | None = None
    auth_token_minutes: int = 60
    login_max_failures: int = Field(default=5, ge=1, le=100)
    login_window_minutes: int = Field(default=15, ge=1, le=1440)
    login_lockout_minutes: int = Field(default=15, ge=1, le=1440)
    vault_encryption_key: str | None = None
    vax_secret_key: str | None = None
    worker_poll_seconds: float = Field(default=3.0, gt=0, le=60)
    worker_stale_minutes: int = Field(default=20, ge=2, le=1440)
    worker_max_attempts: int = Field(default=3, ge=1, le=8)
    worker_retry_base_seconds: float = Field(default=2.0, ge=0.1, le=120)
    log_level: str = "INFO"
    approval_ttl_minutes: int = Field(default=60, ge=1, le=10080)
    integration_allowed_hosts: str = ""
    integration_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    integration_max_response_bytes: int = Field(default=262144, ge=1024, le=5242880)
    max_request_bytes: int = Field(default=1048576, ge=16384, le=10485760)
    browser_max_text_chars: int = Field(default=8000, ge=500, le=50000)
    browser_max_links: int = Field(default=50, ge=1, le=200)
    worker_retry_max_seconds: float = Field(default=300.0, ge=1, le=3600)
    # Account email (password reset / verification). Delivery only works when
    # a real provider is configured; otherwise endpoints say so honestly.
    email_provider: str = "none"
    email_api_key: str | None = None
    email_from: str | None = None
    app_base_url: str = "http://localhost:8000"
    password_reset_minutes: int = Field(default=30, ge=5, le=1440)
    email_verify_hours: int = Field(default=24, ge=1, le=168)
    # Trial system: 10 minutes by default, then it locks.
    trial_seconds: int = Field(default=600, ge=1, le=3600)
    trial_max_actions: int = Field(default=50, ge=1, le=100000)
    trial_max_sessions: int = Field(default=3, ge=1, le=100)
    # Closed beta controls. Production must remain invite-only until explicitly opened.
    invite_only: bool = True
    owner_email: str | None = None
    ai_daily_request_limit: int = Field(default=40, ge=1, le=10000)
    ai_max_input_chars: int = Field(default=20000, ge=1000, le=200000)
    redis_url: str | None = None
    model_config = SettingsConfigDict(env_prefix="VAX_", env_file=".env", extra="ignore")

settings = Settings()


def production_warnings() -> list[str]:
    """Configuration gaps that matter before a real deployment.

    Returns warnings only; never includes secret values.
    """
    warnings: list[str] = []
    if settings.environment.casefold() == "production":
        if not settings.database_url:
            warnings.append("database_url is not set; SQLite fallback is in use")
        if not settings.auth_secret:
            warnings.append("auth_secret is not set")
        if not settings.invite_only:
            warnings.append("invite_only is disabled; public registration is open")
        if not settings.owner_email:
            warnings.append("owner_email is not set; owner-only invite management is unavailable")
        if not settings.vault_encryption_key:
            warnings.append("vault_encryption_key is not set; vault is disabled")
        if settings.ai_provider.casefold() == "none":
            warnings.append("ai_provider is none; chat has no model provider")
        if settings.email_provider.casefold() == "none":
            warnings.append(
                "email_provider is none; reset/verification mail cannot send")
        if not settings.integration_allowed_hosts.strip():
            warnings.append(
                "integration_allowed_hosts is empty; browser fetch is blocked")
        if settings.app_base_url.startswith("http://localhost"):
            warnings.append("app_base_url still points at localhost")
    return warnings
