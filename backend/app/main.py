from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.config import settings
from app.core.middleware import (
    RequestLoggingMiddleware,
    SecurityHeadersMiddleware,
    setup_exception_handlers
)
from app.api.v1.router import api_router

from contextlib import asynccontextmanager
from app.core.http_client import close_async_http_client
from app.core.pipeline import log_event
from app.core.startup import StartupLogFilter, load_startup_embeddings, verify_external_dependencies
import logging

logging.getLogger("uvicorn.error").addFilter(StartupLogFilter())

@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        await verify_external_dependencies()
        await load_startup_embeddings()
        log_event("pipeline.configured", llm_provider="FreeLLMAPI",
                  interview_route=settings.FREELLMAPI_INTERVIEW_MODEL,
                  ocr_route=settings.FREELLMAPI_OCR_MODEL,
                  content_logging=settings.DIALOGUE_LOG_CONTENT, rag_timeout_seconds=settings.RAG_TIMEOUT_SECONDS,
                  llm_timeout_seconds=settings.DIALOGUE_TIMEOUT_SECONDS)
        app.state.startup_ready = True
        yield
    finally:
        app.state.startup_ready = False
        await close_async_http_client()

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="MediKiosk — AI Clinical History Software Platform API Backend (Ministry of Ayush / AIIA)",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan
)

# 1. Register Essential Middlewares
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RequestLoggingMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

# 2. Setup Exception Handling
setup_exception_handlers(app)

# 3. Mount API V1 Routers
app.include_router(api_router, prefix=settings.API_V1_STR)

@app.get("/", tags=["Health"])
async def root():
    return {
        "status": "online",
        "app": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "docs": "/docs"
    }

@app.get("/health", tags=["Health"])
async def health_check():
    return {
        "status": "healthy",
        "startup_ready": getattr(app.state, "startup_ready", False),
        "embedding_status": "ready" if getattr(app.state, "startup_ready", False) else "not_started",
        "timestamp": "ok"
    }
