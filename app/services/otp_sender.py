# app/services/otp_sender.py
import logging

from app.core.config import settings

logger = logging.getLogger(__name__)


async def send_link_otp(mobile_hint: str, otp: str, link_ref: str) -> None:
    _ = otp
    if settings.ENV in ("local", "test"):
        logger.info("Simulated link OTP dispatch to %s for link_ref=%s", mobile_hint, link_ref)
        return
    raise NotImplementedError("Production SMS OTP delivery is not configured.")
