"""Correlated pipeline events and public, credential-safe dependency errors."""

import json
import logging
import os
import re
import time
from contextvars import ContextVar
from typing import Any

import httpx

from app.config import settings
from app.core.http_client import get_async_http_client

request_id: ContextVar[str] = ContextVar("request_id", default="")
session_id: ContextVar[str] = ContextVar("session_id", default="")
quiet_pipeline: ContextVar[bool] = ContextVar("quiet_pipeline", default=False)
logger = logging.getLogger("medikiosk.pipeline")


class PipelineConsoleFormatter(logging.Formatter):
    """Readable console rendering; the underlying log record remains JSON."""
    def format(self, record):
        if record.name != "medikiosk.pipeline" or settings.DIALOGUE_LOG_FORMAT == "json":
            return super().format(record)
        try:
            payload = json.loads(record.getMessage())
        except (ValueError, TypeError):
            return super().format(record)
        lines = [f"\n--- {payload.pop('event', 'pipeline')} | {record.levelname} ---"]
        for field in ("request_id", "session_id"):
            value = payload.pop(field, None)
            if value:
                lines.append(f"{field}: {value}")

        def render(value, indent=0):
            prefix = " " * indent
            if isinstance(value, dict):
                for key, item in value.items():
                    if isinstance(item, (dict, list)):
                        lines.append(f"{prefix}{key}:")
                        render(item, indent + 2)
                    else:
                        text = str(item) if item is not None else "not supplied"
                        lines.append(f"{prefix}{key}: " + text.replace("\n", "\n" + prefix + "  "))
            elif isinstance(value, list):
                if not value:
                    lines.append(prefix + "(empty)")
                for number, item in enumerate(value, 1):
                    lines.append(f"{prefix}[{number}]")
                    render(item, indent + 2)
            else:
                lines.append(prefix + str(value).replace("\n", "\n" + prefix))
        render(payload)
        return "\n".join(lines)


def redact(value: str) -> str:
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "SARVAM_API_KEY",
                 "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_ANON_KEY"):
        for secret in (os.getenv(name, ""), getattr(settings, name, "")):
            if secret and len(secret) > 6:
                value = value.replace(secret, "[REDACTED]")
    return re.sub(r"(?i)([?&](?:key|api_key|token)=)[^&\s\"]+", r"\1[REDACTED]", value)


def log_event(event: str, *, level: int = logging.INFO, content: Any = None, **fields: Any) -> None:
    if quiet_pipeline.get():
        return
    payload = {"event": event, "request_id": request_id.get(), "session_id": session_id.get(), **fields}
    if content is not None:
        payload["content_logged"] = settings.DIALOGUE_LOG_CONTENT
        if settings.DIALOGUE_LOG_CONTENT:
            payload["content"] = content
    logger.log(level, redact(json.dumps(payload, ensure_ascii=False, default=str)))


class PipelineError(Exception):
    def __init__(self, stage: str, code: str, message: str, *, status_code: int = 502,
                 retryable: bool = False, upstream_status: int | None = None):
        super().__init__(message)
        self.stage, self.code, self.message = stage, code, message
        self.status_code, self.retryable = status_code, retryable
        self.upstream_status = upstream_status

    def public(self) -> dict:
        return {"stage": self.stage, "code": self.code, "message": self.message,
                "retryable": self.retryable, "request_id": request_id.get()}


async def provider_post(stage: str, provider: str, url: str, **kwargs: Any) -> dict:
    return await provider_request(stage, provider, url, **kwargs)


async def provider_request(
    stage: str, provider: str, url: str, *, method: str = "POST",
    response_type: type = dict, **kwargs: Any,
) -> Any:
    """Exactly one outbound attempt. Never log URLs, headers, or raw error bodies."""
    started = time.perf_counter()
    log_event("provider.started", stage=stage, provider=provider)
    try:
        client = await get_async_http_client()
        response = await (client.post if method == "POST" else client.get)(url, **kwargs)
    except httpx.TimeoutException:
        log_event("provider.failed", level=logging.ERROR, stage=stage, provider=provider, code="timeout")
        raise PipelineError(stage, "timeout", f"{provider} timed out. Please try again.",
                            status_code=504, retryable=True) from None
    except (httpx.RequestError, httpx.InvalidURL) as exc:
        detail = redact(str(exc))[:180]
        log_event("provider.failed", level=logging.ERROR, stage=stage, provider=provider,
                  code="connection_failed", exception_type=type(exc).__name__)
        raise PipelineError(stage, "connection_failed", f"Could not connect to {provider}. {detail}".rstrip(),
                            status_code=503, retryable=True) from None
    elapsed = round((time.perf_counter() - started) * 1000, 1)
    if not response.is_success:
        status = response.status_code
        try:
            body = response.json()
            provider_error = body.get("error", body)
            if not isinstance(provider_error, dict):
                provider_error = {"message": str(provider_error)}
        except (ValueError, AttributeError):
            provider_error = {}
        provider_code = provider_error.get("code")
        error_details = provider_error.get("details")
        gemini_invalid_key = provider == "Gemini" and isinstance(error_details, list) and any(
            isinstance(item, dict) and item.get("reason") == "API_KEY_INVALID"
            for item in error_details
        )
        code = {400: "invalid_request", 401: "authentication_failed", 402: "payment_required",
                403: "access_denied", 404: "model_or_endpoint_not_found", 429: "rate_limited"}.get(status, "provider_error")
        if gemini_invalid_key:
            code = "authentication_failed"
        log_event("provider.failed", level=logging.ERROR, stage=stage, provider=provider,
                  status=status, code=code, elapsed_ms=elapsed,
                  provider_request_id=response.headers.get("x-request-id"),
                  provider_code=provider_code, provider_type=provider_error.get("type"),
                  content={"provider_message": str(provider_error.get("message", ""))[:1000]})
        message = {
            400: f"{provider} rejected the request. Check the configured model and request parameters.",
            401: f"{provider} rejected its API key. Ask the operator to update the service credentials.",
            402: f"{provider} requires payment. Ask the operator to check the service credit balance.",
            403: f"{provider} denied access. Ask the operator to check account permissions.",
            404: f"{provider} could not find the configured model or endpoint.",
            429: f"{provider} is rate limited. Please try again later.",
        }.get(status, f"{provider} could not complete this request.")
        if gemini_invalid_key:
            message = "Gemini rejected its API key. Check GEMINI_API_KEY."
        elif provider_code == "PGRST202":
            message = "Supabase could not find the required RPC signature. Apply the matching database migration."
        elif provider == "Sarvam" and status == 402:
            message = "Sarvam has no credits available. Add credits under Settings > Billing."
        elif provider == "Gemini" and status == 503:
            if "high demand" in str(provider_error.get("message", "")).lower():
                message = "Gemini reports high demand for this model. Try again shortly."
            else:
                message = "Gemini is temporarily unavailable. Try again shortly."
        raise PipelineError(stage, code, message, retryable=status == 429 or status >= 500, upstream_status=status)
    try:
        data = response.json()
        if not isinstance(data, response_type):
            raise ValueError()
    except (ValueError, TypeError):
        raise PipelineError(stage, "invalid_response", f"{provider} returned an invalid response.") from None
    log_event("provider.completed", stage=stage, provider=provider, status=response.status_code,
              elapsed_ms=elapsed, provider_request_id=response.headers.get("x-request-id"))
    return data
