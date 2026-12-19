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
    ABDM_CLIENT_ID: Optional[str] = None
    ABDM_CLIENT_SECRET: Optional[str] = None
    ABDM_CALLBACK_BASE_URL: Optional[str] = "http://localhost:8000"

    # Facility / HIP
    DEFAULT_FACILITY_ID: str = "SBX-FACILITY-001"
    DEFAULT_FACILITY_NAME: str = "Demo Imaging Centre"
    ABDM_HIP_ID: str = "SBX-FACILITY-001"
    LINK_OTP_TEST_VALUE: Optional[str] = None
    OTP_HMAC_SECRET: str = "local-dev-otp-hmac-secret"

    # FHIR Identifier Systems (configurable for deployment)
    FHIR_PATIENT_ID_SYSTEM: str = "https://medtatvaa.in/fhir/patient-id"
    FHIR_ORDER_ID_SYSTEM: str = "https://medtatvaa.in/fhir/order-id"
    FHIR_REPORT_ID_SYSTEM: str = "https://medtatvaa.in/fhir/report-id"
    FHIR_FACILITY_ID_SYSTEM: str = "https://facility.abdm.gov.in"
    FHIR_PRACTITIONER_ID_SYSTEM: str = "https://hpr.abdm.gov.in"

    # Security
    INTERNAL_API_KEY: Optional[str] = None
    ABDM_VERIFY_WEBHOOK_JWT: bool = False
    ABDM_JWT_PUBLIC_KEY_PEM: Optional[str] = None
    ABDM_JWT_JWKS_URL: Optional[str] = None
    ABDM_JWT_JWKS_TTL_SECONDS: int = 300
    ABDM_JWT_SECRET: Optional[str] = None
    ABDM_JWT_ALLOWED_ALGORITHMS: Optional[str] = "RS256,RS512"
    ABDM_JWT_ISSUER: Optional[str] = None
    ABDM_JWT_AUDIENCE: Optional[str] = None
    ABDM_VERIFY_CONSENT_SIGNATURE: bool = False
    ABDM_CONSENT_SIGNING_PUBLIC_KEY_PEM: Optional[str] = None
    ABDM_ALLOW_INSECURE_PUSH_URL: bool = False
    ABDM_ALLOWED_PUSH_HOSTS: str = ""
    ABDM_WEBHOOK_TIMESTAMP_MAX_SKEW_SECONDS: int = 300
    CORS_ALLOWED_ORIGINS: str = ""
    MAX_REQUEST_BODY_BYTES: int = 15 * 1024 * 1024  # 15 MiB

    # Outbound Retry & Circuit Breaker
    HI_PUSH_PAGE_SIZE: int = 5
    ABDM_RETRY_MAX_ATTEMPTS: int = 3
    ABDM_RETRY_BASE_DELAY_SECONDS: float = 0.25
    ABDM_RETRY_MAX_DELAY_SECONDS: float = 10.0
    ABDM_CIRCUIT_BREAKER_FAILURE_THRESHOLD: int = 5
    ABDM_CIRCUIT_BREAKER_RECOVERY_SECONDS: float = 30.0

    # ABHA M1 v3
    ABHA_BASE_URL: str = "https://abhasbx.abdm.gov.in"
    ABHA_USE_LIVE_SANDBOX: bool = False
    ABHA_CERT_CACHE_TTL_SECONDS: int = 3600

    # Database Pool & Startup
    DB_POOL_RECYCLE_SECONDS: int = 1800
    AUTO_CREATE_TABLES: bool = False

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

    def is_local_or_test(self) -> bool:
        return self.ENV.strip().lower() in {"local", "test"}

    def validate_production_security(self) -> None:
        """Fail closed in non-local/non-test environments when critical security config is missing."""
        if self.is_local_or_test():
            return
        errors: list[str] = []
        if not (self.INTERNAL_API_KEY and self.INTERNAL_API_KEY.strip()):
            errors.append("INTERNAL_API_KEY must be set when ENV is not local/test.")
        if not self.ABDM_VERIFY_WEBHOOK_JWT:
            errors.append("ABDM_VERIFY_WEBHOOK_JWT must be True when ENV is not local/test.")
        elif not any([self.ABDM_JWT_PUBLIC_KEY_PEM, self.ABDM_JWT_JWKS_URL, self.ABDM_JWT_SECRET]):
            errors.append("JWT verification key material (PEM, JWKS URL, or secret) must be configured.")
        if not self.ABDM_VERIFY_CONSENT_SIGNATURE:
            errors.append("ABDM_VERIFY_CONSENT_SIGNATURE must be True when ENV is not local/test.")
        elif not (self.ABDM_CONSENT_SIGNING_PUBLIC_KEY_PEM and self.ABDM_CONSENT_SIGNING_PUBLIC_KEY_PEM.strip()):
            errors.append("ABDM_CONSENT_SIGNING_PUBLIC_KEY_PEM must be set when ABDM_VERIFY_CONSENT_SIGNATURE is True.")
        if self.OTP_HMAC_SECRET == "local-dev-otp-hmac-secret":
            errors.append("OTP_HMAC_SECRET must be overridden in non-local/non-test environments.")
        if errors:
            raise RuntimeError("Insecure production configuration: " + " ".join(errors))


settings = Settings()
