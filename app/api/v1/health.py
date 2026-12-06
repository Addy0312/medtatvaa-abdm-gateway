# app/api/v1/health.py
import logging
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text

from app.abdm.client import abdm_client
from app.core.config import settings
from app.core.database import get_db

logger = logging.getLogger(__name__)
router = APIRouter(tags=["System"])


@router.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)):
    try:
        await db.execute(text("SELECT 1"))
        db_status = "connected"
    except Exception:
        logger.exception("Database health check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"status": "unhealthy", "database": "unreachable"},
        )

    payload: dict[str, object] = {
        "status": "healthy",
        "service": settings.PROJECT_NAME,
        "database": db_status,
    }
    if settings.is_local_or_test():
        payload["version"] = settings.VERSION
        payload["environment"] = settings.ENV
    return payload


@router.get("/health/live", summary="Kubernetes/Container Liveness Probe")
async def liveness_probe():
    return {
        "status": "alive",
        "service": settings.PROJECT_NAME,
    }


@router.get("/health/ready", summary="Kubernetes/Container Readiness Probe")
async def readiness_probe(db: AsyncSession = Depends(get_db)):
    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        logger.exception("Database readiness probe failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"status": "not_ready", "database": "unreachable"},
        )

    cb = abdm_client.circuit_breaker.snapshot()
    response_body: dict[str, object] = {
        "status": "ready" if cb["state"] != "OPEN" else "degraded",
        "database": "connected",
    }
    if settings.is_local_or_test():
        response_body["abdm_circuit_breaker"] = cb
    if cb["state"] == "OPEN":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=response_body,
        )
    return response_body
