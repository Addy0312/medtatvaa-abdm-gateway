# app/main.py
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from app.core.config import settings
from app.core.exceptions import MedtatvaaBaseException
from app.core.logging_config import configure_logging
from app.core.middleware import SecurityHeadersMiddleware
from app.core.security import verify_abdm_webhook_auth, verify_internal_api_key

# Import routers
from app.api.v1.health import router as health_router
from app.api.v1.patients import router as patients_router
from app.api.v1.care_contexts import router as care_contexts_router
from app.api.v1.records import router as records_router
from app.api.v1.transactions import router as transactions_router
from app.api.v1.abha import router as abha_router
from app.api.v1.hip_link import router as hip_link_router
from app.api.v1.dlq import router as dlq_router
from app.api.v3.discovery import router as v3_discovery_router
from app.api.v3.linking import router as v3_linking_router
from app.api.v3.hip_linking import router as v3_hip_linking_router
from app.api.v3.consent import router as v3_consent_router
from app.api.v3.data_flow import router as v3_data_flow_router

configure_logging(settings.LOG_LEVEL)


@asynccontextmanager
async def lifespan(_fastapi_app: FastAPI):
    configure_logging(settings.LOG_LEVEL)
    settings.validate_production_security()
    from app.core.database import engine, Base
    from app.models import entities as _entities  # noqa: F401
    if settings.ENV.strip().lower() == "test" or settings.AUTO_CREATE_TABLES:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    try:
        yield
    finally:
        from app.abdm.client import abdm_client
        from app.abdm.session import session_manager
        from app.abdm.abha_client import abha_v3_client
        await abdm_client.aclose()
        await session_manager.aclose()
        await abha_v3_client.aclose()
        await engine.dispose()


_expose_docs = settings.is_local_or_test()
app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Standalone ABDM Gateway for Medtatvaa MistiqRad and iMagic Neo",
    docs_url="/docs" if _expose_docs else None,
    redoc_url="/redoc" if _expose_docs else None,
    openapi_url="/openapi.json" if _expose_docs else None,
    lifespan=lifespan,
)

app.add_middleware(SecurityHeadersMiddleware)
_cors_origins = [o.strip() for o in settings.CORS_ALLOWED_ORIGINS.split(",") if o.strip()]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key", "x-idempotency-key"],
    )


@app.exception_handler(MedtatvaaBaseException)
async def medtatvaa_exception_handler(request: Request, exc: MedtatvaaBaseException):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "transaction_id": exc.transaction_id,
            "status": "FAILED_FINAL",
            "error_code": exc.error_code,
            "message": exc.message,
            "details": exc.details,
        }
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    error_code = (
        "FHIR_VALIDATION_FAILED"
        if request.url.path.startswith(f"{settings.API_V1_STR}/records")
        else "VALIDATION_FAILED"
    )
    sanitized_errors = [
        {k: v for k, v in err.items() if k != "input"}
        for err in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content={
            "transaction_id": None,
            "status": "FAILED_FINAL",
            "error_code": error_code,
            "message": "Invalid request payload format",
            "details": jsonable_encoder(sanitized_errors),
        },
    )


# Register versioned internal API routers
_internal_deps = [Depends(verify_internal_api_key)]
app.include_router(health_router, prefix=settings.API_V1_STR)
app.include_router(abha_router, prefix=settings.API_V1_STR, dependencies=_internal_deps)
app.include_router(patients_router, prefix=settings.API_V1_STR, dependencies=_internal_deps)
app.include_router(care_contexts_router, prefix=settings.API_V1_STR, dependencies=_internal_deps)
app.include_router(hip_link_router, prefix=settings.API_V1_STR, dependencies=_internal_deps)
app.include_router(records_router, prefix=settings.API_V1_STR, dependencies=_internal_deps)
app.include_router(transactions_router, prefix=settings.API_V1_STR, dependencies=_internal_deps)
app.include_router(dlq_router, prefix=settings.API_V1_STR, dependencies=_internal_deps)

# ABDM v3 Callbacks (served at the bridge URL registered with ABDM)
_webhook_deps = [Depends(verify_abdm_webhook_auth)]
app.include_router(v3_discovery_router, dependencies=_webhook_deps)
app.include_router(v3_linking_router, dependencies=_webhook_deps)
app.include_router(v3_hip_linking_router, dependencies=_webhook_deps)
app.include_router(v3_consent_router, dependencies=_webhook_deps)
app.include_router(v3_data_flow_router, dependencies=_webhook_deps)


@app.get("/")
async def root():
    return {
        "message": "Medtatvaa ABDM Gateway is running.",
        "docs": "/docs"
    }
