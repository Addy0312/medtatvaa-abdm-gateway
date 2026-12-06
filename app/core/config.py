# app/core/config.py
from typing import Optional
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    PROJECT_NAME: str = "Medtatvaa ABDM Gateway"
    VERSION: str = "1.0.0"
    API_V1_STR: str = "/api/v1"
    ENV: str = "local"
    LOG_LEVEL: str = "INFO"

    # Database
    DATABASE_URL: str = "sqlite+aiosqlite:///./gateway.db"

    # ABDM Sandbox Credentials
    ABDM_BASE_URL: str = "https://dev.abdm.gov.in"
    ABDM_SESSION_PATH: str = "/api/hiecm/gateway/v3/sessions"
    ABDM_CM_ID: str = "sbx"  # Sandbox Consent Manager ID
    ABDM_CLIENT_ID: Optional[str] = "mock_client_id"
    ABDM_CLIENT_SECRET: Optional[str] = "mock_client_secret"
    ABDM_CALLBACK_BASE_URL: Optional[str] = "http://localhost:8000"

    # Facility / HIP
    DEFAULT_FACILITY_ID: str = "SBX-FACILITY-001"
    DEFAULT_FACILITY_NAME: str = "Demo Imaging Centre"
    ABDM_HIP_ID: str = "SBX-FACILITY-001"
    LINK_OTP_TEST_VALUE: Optional[str] = None

    # Security (Days 25 & 32)
    INTERNAL_API_KEY: Optional[str] = None
    ABDM_VERIFY_WEBHOOK_JWT: bool = False
    ABDM_JWT_PUBLIC_KEY_PEM: Optional[str] = None
    ABDM_JWT_SECRET: Optional[str] = None
    ABDM_JWT_ISSUER: Optional[str] = None
    ABDM_JWT_AUDIENCE: Optional[str] = None
    ABDM_VERIFY_CONSENT_SIGNATURE: bool = False
    ABDM_CONSENT_SIGNING_PUBLIC_KEY_PEM: Optional[str] = None
    CORS_ALLOWED_ORIGINS: str = ""
    MAX_REQUEST_BODY_BYTES: int = 15 * 1024 * 1024  # 15 MiB

    # Outbound Retry & Circuit Breaker (Days 26 & 30)
    ABDM_RETRY_MAX_ATTEMPTS: int = 3
    ABDM_RETRY_BASE_DELAY_SECONDS: float = 0.25
    ABDM_CIRCUIT_BREAKER_FAILURE_THRESHOLD: int = 5
    ABDM_CIRCUIT_BREAKER_RECOVERY_SECONDS: float = 30.0

    # ABHA M1 v3 (Day 31)
    ABHA_BASE_URL: str = "https://abhasbx.abdm.gov.in"
    ABHA_USE_LIVE_SANDBOX: bool = False

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("ABDM_BASE_URL")
    @classmethod
    def _normalise_base_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if cleaned.endswith("/gateway"):
            cleaned = cleaned[: -len("/gateway")].rstrip("/")
        return cleaned

    @field_validator("ABDM_SESSION_PATH")
    @classmethod
    def _normalise_session_path(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith("/"):
            cleaned = f"/{cleaned}"
        return cleaned


settings = Settings()
