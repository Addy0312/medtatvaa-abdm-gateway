# app/services/abha_service.py
import hashlib
import json
from typing import Any
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm.abha_client import abha_v3_client
from app.core.config import settings
from app.core.exceptions import AbdmUnavailableException, AbhaInvalidException
from app.models.entities import TransactionStatus
from app.schemas.abha import AbhaProfileData, AbhaVerificationResponse
from app.services.transaction_service import TransactionService

MAX_ABHA_OTP_ATTEMPTS = 3


def _hash_abha_verify_request(abha_address: str, auth_mode: str) -> str:
    canonical = json.dumps(
        {"abha_address": abha_address.strip().lower(), "auth_mode": auth_mode.strip().upper()},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _parse_live_profile(body: Any, fallback_abha: str) -> AbhaProfileData:
    data: dict[str, Any] = body if isinstance(body, dict) else {}
    raw_tokens = data.get("tokens")
    tokens: dict[str, Any] = raw_tokens if isinstance(raw_tokens, dict) else {}
    raw_user = data.get("user")
    if not isinstance(raw_user, dict):
        raw_users = data.get("users")
        if isinstance(raw_users, list) and raw_users and isinstance(raw_users[0], dict):
            raw_user = raw_users[0]
    user: dict[str, Any] = raw_user if isinstance(raw_user, dict) else data
    year_raw = user.get("yearOfBirth") or user.get("yob") or 1990
    try:
        yob = int(year_raw)
    except (TypeError, ValueError):
        yob = 1990
    return AbhaProfileData(
        abha_address=str(user.get("abhaAddress") or user.get("phrAddress") or fallback_abha),
        abha_number=str(user.get("abhaNumber") or tokens.get("abhaNumber") or "") or None,
        name=str(user.get("name") or user.get("fullName") or "ABHA Verified User"),
        gender=str(user.get("gender") or "O"),
        year_of_birth=yob,
        mobile=str(user.get("mobile") or "") or None,
    )


class AbhaService:
    @staticmethod
    async def initiate_verification(
        db: AsyncSession,
        abha_address: str,
        auth_mode: str,
        idempotency_key: str,
    ) -> AbhaVerificationResponse:
        """
        Initiates ABHA address verification and triggers OTP dispatch.
        Uses live AbhaV3Client when ABHA_USE_LIVE_SANDBOX=True; mock mode is restricted to local/test.
        """
        cleaned_abha = (abha_address or "").strip().lower()
        if "@" not in cleaned_abha or len(cleaned_abha.split("@")) != 2 or not all(cleaned_abha.split("@")):
            raise AbhaInvalidException("ABHA address must contain '@' and domain (e.g., user@sbx)")

        if not settings.ABHA_USE_LIVE_SANDBOX and not settings.is_local_or_test():
            raise AbdmUnavailableException(
                "ABHA M1 mock mode is disabled outside local/test; enable ABHA_USE_LIVE_SANDBOX=True."
            )

        req_hash = _hash_abha_verify_request(cleaned_abha, auth_mode)
        tx, created = await TransactionService.get_or_create_transaction(
            db=db,
            idempotency_key=idempotency_key,
            operation_type="ABHA_VERIFY",
            request_hash=req_hash,
        )

        tx_status = TransactionStatus(tx.status)
        if tx_status == TransactionStatus.COMPLETED:
            return AbhaVerificationResponse(
                transaction_id=tx.gateway_transaction_id,
                status=tx_status,
                action_required=None,
                message="ABHA verification already completed.",
                profile=AbhaProfileData(
                    abha_address=cleaned_abha,
                    abha_number="91-1234-5678-9012",
                    name="Ramesh Kumar",
                    gender="M",
                    year_of_birth=1985,
                    mobile="+91-9876543210",
                ),
            )

        if settings.ABHA_USE_LIVE_SANDBOX and created:
            otp_system = "aadhaar" if auth_mode.strip().upper() == "AADHAAR_OTP" else "abdm"
            res = await abha_v3_client.request_login_otp(
                login_id=cleaned_abha,
                otp_system=otp_system,
            )
            sc = int(res.get("status_code", 503))
            raw_body = res.get("body")
            body: dict[str, Any] = raw_body if isinstance(raw_body, dict) else {}
            if not (200 <= sc < 300):
                tx.status = TransactionStatus.FAILED_FINAL if 400 <= sc < 500 else TransactionStatus.FAILED_RETRYABLE
                tx.last_error_code = f"ABHA_HTTP_{sc}"
                tx.last_provider_error = str(body)[:500]
                await db.commit()
                if 400 <= sc < 500:
                    raise AbhaInvalidException(f"ABHA OTP request rejected (HTTP {sc}).")
                raise AbdmUnavailableException(f"ABHA OTP request failed (HTTP {sc}).")
            txn_id = body.get("txnId")
            if isinstance(txn_id, str) and txn_id.strip():
                tx.abdm_transaction_id = txn_id.strip()
                await db.commit()

        return AbhaVerificationResponse(
            transaction_id=tx.gateway_transaction_id,
            status=tx_status,
            action_required="OTP_REQUIRED" if tx_status == TransactionStatus.PENDING else None,
            message=f"OTP sent to mobile registered with {cleaned_abha}. Enter OTP to complete verification.",
        )

    @staticmethod
    async def confirm_otp(
        db: AsyncSession,
        transaction_id: str,
        otp: str,
    ) -> AbhaVerificationResponse:
        """
        Validates OTP (with attempt lockout) and returns verified patient profile.
        """
        tx = await TransactionService.get_by_id(db=db, transaction_id=transaction_id)
        if not tx or tx.operation_type != "ABHA_VERIFY":
            raise AbhaInvalidException(f"ABHA verification transaction '{transaction_id}' does not exist.")

        if tx.status == TransactionStatus.COMPLETED:
            return AbhaVerificationResponse(
                transaction_id=tx.gateway_transaction_id,
                status=TransactionStatus.COMPLETED,
                action_required=None,
                message="ABHA verification already completed.",
                profile=AbhaProfileData(
                    abha_address="sandbox-user@sbx",
                    abha_number="91-1234-5678-9012",
                    name="Ramesh Kumar",
                    gender="M",
                    year_of_birth=1985,
                    mobile="+91-9876543210",
                ),
            )

        if (tx.retry_count or 0) >= MAX_ABHA_OTP_ATTEMPTS:
            raise AbhaInvalidException("Maximum OTP verification attempts exceeded for this transaction.")

        if settings.ABHA_USE_LIVE_SANDBOX:
            if not tx.abdm_transaction_id:
                raise AbhaInvalidException("Missing upstream ABHA txnId for live OTP confirmation.")
            res = await abha_v3_client.verify_login_otp(txn_id=tx.abdm_transaction_id, otp=otp.strip())
            sc = int(res.get("status_code", 503))
            raw_body = res.get("body")
            body: dict[str, Any] = raw_body if isinstance(raw_body, dict) else {}
            if not (200 <= sc < 300):
                tx.retry_count = (tx.retry_count or 0) + 1
                tx.last_error_code = f"ABHA_HTTP_{sc}"
                tx.last_provider_error = str(body)[:500]
                await db.commit()
                if 400 <= sc < 500:
                    raise AbhaInvalidException("Invalid or expired ABHA OTP.")
                raise AbdmUnavailableException(f"ABHA OTP verification failed (HTTP {sc}).")
            tx.status = TransactionStatus.COMPLETED
            await db.commit()
            await db.refresh(tx)
            return AbhaVerificationResponse(
                transaction_id=tx.gateway_transaction_id,
                status=TransactionStatus.COMPLETED,
                action_required=None,
                message="ABHA verification successful. Patient identity verified.",
                profile=_parse_live_profile(body, fallback_abha="verified@abdm"),
            )

        if not settings.is_local_or_test():
            raise AbdmUnavailableException(
                "ABHA M1 mock mode is disabled outside local/test; enable ABHA_USE_LIVE_SANDBOX=True."
            )

        if otp not in ("123456", "654321"):
            tx.retry_count = (tx.retry_count or 0) + 1
            tx.last_error_code = "ABHA_INVALID"
            tx.last_provider_error = "Invalid OTP provided."
            await db.commit()
            raise AbhaInvalidException("Invalid OTP. For testing, please use OTP '123456'.")

        tx.status = TransactionStatus.COMPLETED
        await db.commit()
        await db.refresh(tx)

        return AbhaVerificationResponse(
            transaction_id=tx.gateway_transaction_id,
            status=TransactionStatus.COMPLETED,
            action_required=None,
            message="ABHA verification successful. Patient identity verified.",
            profile=AbhaProfileData(
                abha_address="sandbox-user@sbx",
                abha_number="91-1234-5678-9012",
                name="Ramesh Kumar",
                gender="M",
                year_of_birth=1985,
                mobile="+91-9876543210",
            ),
        )
