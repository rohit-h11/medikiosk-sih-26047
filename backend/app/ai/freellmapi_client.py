"""OpenAI-compatible chat client for the local FreeLLMAPI router."""

import base64
from copy import deepcopy
import logging
import time
from typing import Any

import httpx

from app.config import settings
from app.core.pipeline import PipelineError, log_event, provider_post


def model_for(task: str) -> str:
    if task == "interview":
        return settings.FREELLMAPI_INTERVIEW_MODEL
    if task == "ocr":
        return settings.FREELLMAPI_OCR_MODEL
    raise ValueError(f"Unknown FreeLLMAPI task: {task}")


def _configuration() -> tuple[str, dict[str, str]]:
    base_url = settings.FREELLMAPI_BASE_URL.rstrip("/")
    api_key = settings.FREELLMAPI_API_KEY.strip()
    if not base_url.startswith(("http://", "https://")):
        raise PipelineError(
            "llm", "invalid_configuration",
            "FREELLMAPI_BASE_URL must be an HTTP or HTTPS URL.", status_code=503,
        )
    if not api_key or api_key.lower().startswith("your-"):
        raise PipelineError(
            "llm", "missing_api_key",
            "FreeLLMAPI key is not configured. Set FREELLMAPI_API_KEY.", status_code=503,
        )
    return f"{base_url}/v1/chat/completions", {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


def image_data_url(image_bytes: bytes, mime_type: str = "image/jpeg") -> str:
    encoded = base64.b64encode(image_bytes).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def user_content(text: str, image_bytes: bytes | None = None, mime_type: str = "image/jpeg") -> str | list[dict[str, Any]]:
    if image_bytes is None:
        return text
    return [
        {"type": "text", "text": text},
        {"type": "image_url", "image_url": {"url": image_data_url(image_bytes, mime_type)}},
    ]


def strict_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Prepare a Pydantic JSON Schema for strict structured-output providers.

    Pydantic omits fields with defaults from ``required``. Strict structured
    output needs every object field present; nullable fields remain nullable.
    """
    result = deepcopy(schema)

    def normalize(node: Any) -> None:
        if isinstance(node, dict):
            node.pop("default", None)
            properties = node.get("properties")
            if node.get("type") == "object" and isinstance(properties, dict):
                node["required"] = list(properties)
                node["additionalProperties"] = False
            for value in node.values():
                normalize(value)
        elif isinstance(node, list):
            for value in node:
                normalize(value)

    normalize(result)
    return result


def chat_payload(
    task: str,
    system_prompt: str,
    user_prompt: str,
    *,
    max_tokens: int,
    image_bytes: bytes | None = None,
    mime_type: str = "image/jpeg",
    response_schema: dict[str, Any] | None = None,
    schema_name: str = "response",
) -> dict[str, Any]:
    payload = {
        "model": model_for(task),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content(user_prompt, image_bytes, mime_type)},
        ],
        "max_tokens": max_tokens,
    }
    if response_schema is not None:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "strict": True,
                "schema": strict_json_schema(response_schema),
            },
        }
    return payload


def response_text(data: dict[str, Any], task: str) -> str:
    try:
        message = data["choices"][0]["message"]
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            text = "".join(part.get("text", "") for part in content if isinstance(part, dict))
            if text.strip():
                return text.strip()
    except (KeyError, IndexError, TypeError, AttributeError):
        pass
    log_event("llm.invalid_response", level=logging.ERROR, provider="FreeLLMAPI", task=task)
    raise PipelineError(
        "llm", "invalid_response",
        "FreeLLMAPI returned no text response. Please try again.", retryable=True,
    )


async def complete_chat(task: str, payload: dict[str, Any]) -> str:
    url, headers = _configuration()
    data = await provider_post(
        "llm", "FreeLLMAPI", url,
        headers=headers,
        timeout=settings.FREELLMAPI_TIMEOUT_SECONDS,
        json=payload,
    )
    return response_text(data, task)


def complete_chat_sync(task: str, payload: dict[str, Any]) -> str:
    """Synchronous request for the existing synchronous OCR image pipeline."""
    url, headers = _configuration()
    started = time.perf_counter()
    log_event("provider.started", stage="ocr", provider="FreeLLMAPI")
    try:
        response = httpx.post(
            url, headers=headers, json=payload, timeout=settings.FREELLMAPI_TIMEOUT_SECONDS,
        )
    except httpx.TimeoutException:
        log_event("provider.failed", level=logging.ERROR, stage="ocr", provider="FreeLLMAPI", code="timeout")
        raise PipelineError(
            "ocr", "timeout", "FreeLLMAPI timed out while processing the document.",
            status_code=504, retryable=True,
        ) from None
    except httpx.RequestError as exc:
        log_event("provider.failed", level=logging.ERROR, stage="ocr", provider="FreeLLMAPI",
                  code="connection_failed", exception_type=type(exc).__name__)
        raise PipelineError(
            "ocr", "connection_failed", "Could not connect to FreeLLMAPI. Check that its local server is running.",
            status_code=503, retryable=True,
        ) from None

    elapsed = round((time.perf_counter() - started) * 1000, 1)
    if not response.is_success:
        log_event("provider.failed", level=logging.ERROR, stage="ocr", provider="FreeLLMAPI",
                  status=response.status_code, elapsed_ms=elapsed)
        status_code = response.status_code
        code = "rate_limited" if status_code == 429 else "provider_error"
        message = (
            "FreeLLMAPI has no available model for this request. Check the OCR vision chain and provider keys."
            if status_code == 422 else
            "FreeLLMAPI is rate limited. Please try again shortly."
            if status_code == 429 else
            "FreeLLMAPI could not process the document. Check its model chain and logs."
        )
        raise PipelineError("ocr", code, message, status_code=502, retryable=status_code >= 500 or status_code == 429,
                            upstream_status=status_code) from None
    try:
        data = response.json()
    except ValueError:
        raise PipelineError("ocr", "invalid_response", "FreeLLMAPI returned an invalid response.") from None
    log_event("provider.completed", stage="ocr", provider="FreeLLMAPI", status=response.status_code,
              elapsed_ms=elapsed, routed_via=response.headers.get("x-routed-via"),
              fallback_attempts=response.headers.get("x-fallback-attempts"))
    return response_text(data, task)
