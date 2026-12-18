"""Configuration management for Codebase Caretaker Control Plane and Worker."""

import re
from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_OMEGA_SERVE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_PLACEHOLDER_PATTERNS = (
    "replace-with-",
    "caretaker-omega-dev-token",
    "changeme",
)


def _is_placeholder_secret(value: str) -> bool:
    lowered = value.strip().lower()
    return not lowered or any(marker in lowered for marker in _PLACEHOLDER_PATTERNS)


class Settings(BaseSettings):
    """Application settings loaded from environment variables and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["local", "dev", "staging", "prod", "test"] = "local"
    app_name: str = "Codebase Caretaker"
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    web_origin: str = "http://localhost:5173"
    log_level: str = "INFO"

    # PostgreSQL & Redis (override via DATABASE_URL / REDIS_URL in .env)
    database_url: str = "postgresql+psycopg://localhost:5432/caretaker"
    redis_url: str = "redis://localhost:6380/0"

    # Session signing
    session_signing_key: SecretStr = SecretStr("replace-with-local-dev-secret-min-32-chars")
    session_ttl_minutes: int = Field(default=480, ge=5, le=10080)

    # GitHub App
    github_app_id: int = Field(default=0, ge=0)
    github_app_private_key_path: str = "./secrets/github-app.private-key.pem"
    github_webhook_secret: SecretStr = SecretStr("replace-with-local-webhook-secret")
    github_api_base_url: str = "https://api.github.com"

    # LLM Gateway & Budgets
    llm_provider: str = "gemini"
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-3.5-flash-lite"
    llm_request_timeout_seconds: float = Field(default=30.0, ge=1.0, le=180.0)
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    llm_max_input_tokens: int = Field(default=8000, ge=256, le=65536)
    llm_max_output_tokens: int = Field(default=1500, ge=128, le=8192)
    llm_max_tokens_per_scan: int = Field(default=100_000, ge=0, le=1_000_000)
    llm_max_requests_per_scan: int = Field(default=20, ge=0, le=200)
    workspace_daily_token_limit: int = Field(default=500_000, ge=0, le=50_000_000)
    workspace_daily_cost_usd_limit: float = Field(default=5.0, ge=0.0, le=1000.0)

    # Static Analysis & Coverage Thresholds
    jacoco_min_line_coverage: float = Field(default=0.40, ge=0.0, le=1.0)
    jacoco_min_branch_coverage: float = Field(default=0.30, ge=0.0, le=1.0)

    # Sandbox Execution
    sandbox_provider: Literal["docker", "mock"] = "docker"
    sandbox_java_image: str = "caretaker-sandbox-java:latest"
    sandbox_timeout_seconds: int = Field(default=900, ge=30, le=3600)
    sandbox_hard_ttl_seconds: int = Field(default=1800, ge=60, le=7200)
    sandbox_checkout_network: str | None = None
    sandbox_checkout_proxy_url: str | None = None
    sandbox_allow_unproxied_checkout: bool = False

    # Artifact Storage & Retention
    object_storage_mode: Literal["local", "s3"] = "local"
    object_storage_local_dir: str = "./artifacts"
    default_retention_days: int = Field(default=30, ge=1, le=365)

    # Omega Runtime & Internal Bridge
    omega_enabled: bool = False
    omega_serve_url: str = "http://127.0.0.1:4180"
    omega_bearer_token: SecretStr = SecretStr("")
    caretaker_internal_token: SecretStr = SecretStr("")
    omega_lease_wait_seconds: float = Field(default=40.0, ge=1.0, le=120.0)

    # SonarQube Cloud Integration
    sonar_host_url: str = "https://sonarcloud.io"
    sonar_organization: str = ""
    sonar_token: SecretStr = SecretStr("")

    # Tirion Supervised Coding Sandbox
    tirion_enabled: bool = False
    tirion_sandbox_image: str = "caretaker-sandbox-tirion:latest"
    tirion_llm_proxy_url: str = "http://host.docker.internal:8000/api/v1/internal/llm/v1"
    tirion_sandbox_network: str | None = None

    # Night Shift Run Logging
    night_shift_log_path: str = "./runs/night-shift.log"

    # Emergency Kill Switch
    global_kill_switch: bool = False

    @field_validator("log_level")
    @classmethod
    def _normalize_log_level(cls, value: str) -> str:
        normalized = value.strip().upper()
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if normalized not in allowed:
            raise ValueError(f"log_level must be one of {sorted(allowed)}")
        return normalized

    @field_validator("session_signing_key")
    @classmethod
    def _validate_signing_key_length(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("session_signing_key must be at least 32 characters")
        return value

    @model_validator(mode="after")
    def _reject_default_secrets_in_production(self) -> "Settings":
        omega_token = self.omega_bearer_token.get_secret_value().strip()
        internal_token = self.caretaker_internal_token.get_secret_value().strip()

        if self.omega_enabled:
            if _is_placeholder_secret(omega_token) or not _OMEGA_SERVE_TOKEN_RE.match(omega_token):
                raise ValueError(
                    "omega_bearer_token must be 32 random bytes encoded as 43-character "
                    "base64url when omega_enabled is True."
                )
            if _is_placeholder_secret(internal_token) or len(internal_token) < 32:
                raise ValueError(
                    "caretaker_internal_token must be configured (>= 32 chars, non-placeholder) "
                    "when omega_enabled is True."
                )

        if self.app_env in {"staging", "prod"}:
            if "replace-with-local-dev-secret" in self.session_signing_key.get_secret_value():
                raise ValueError(
                    "session_signing_key must not use the default development placeholder "
                    "in staging/prod."
                )
            webhook_secret = self.github_webhook_secret.get_secret_value()
            if not webhook_secret or "replace-with-local-webhook-secret" in webhook_secret:
                raise ValueError(
                    "github_webhook_secret must be explicitly configured in staging/prod."
                )
            if _is_placeholder_secret(internal_token) or len(internal_token) < 32:
                raise ValueError(
                    "caretaker_internal_token must be explicitly configured (>= 32 chars, "
                    "non-placeholder) in staging/prod."
                )
            if _is_placeholder_secret(omega_token) or not _OMEGA_SERVE_TOKEN_RE.match(omega_token):
                raise ValueError(
                    "omega_bearer_token must be explicitly configured as 43-character "
                    "base64url in staging/prod."
                )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
