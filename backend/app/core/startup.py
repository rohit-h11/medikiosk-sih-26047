"""Readiness checks for the services required by a kiosk session."""

import asyncio
import base64
import io
import logging
import os
import tempfile
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import quote

from PIL import Image, ImageDraw

from app.ai.asr.sarvam_asr_client import SarvamASRClient
from app.ai.asr.sarvam_tts_client import sarvam_tts_service
from app.ai.freellmapi_client import chat_payload, complete_chat, model_for
from app.ai.dialogue.response_schema import StrictModel
from app.ai.rag.retriever import EMBEDDING_MODEL_NAME, get_embedding_model
from app.config import settings
from app.core.document_storage import DEFAULT_BUCKET
from app.core.pipeline import PipelineError, provider_request, quiet_pipeline, redact
from app.db import SUPABASE_KEY, SUPABASE_URL, get_supabase_client

logger = logging.getLogger("uvicorn.error")
PROBE_TIMEOUT_SECONDS = 30
EMBEDDING_TIMEOUT_SECONDS = 90
STARTUP_CHECK_INTERVAL = timedelta(hours=1)
STARTUP_CHECK_LAST_RUN_KEY = "MEDIKIOSK_STARTUP_CHECK_LAST_RUN"
STARTUP_CHECK_LAST_STATUS_KEY = "MEDIKIOSK_STARTUP_CHECK_LAST_STATUS"
BACKEND_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class StartupCheckError(RuntimeError):
    """A startup failure with a user-facing explanation."""


class StartupLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn receives a formatted traceback for ASGI lifespan failures.
        message = record.getMessage()
        if message.startswith("Traceback") and (last_line := message.rstrip().splitlines()[-1]).startswith(
            f"{__name__}.StartupCheckError: "
        ):
            record.msg = last_line.split(": ", 1)[1]
            record.args = ()
        return True


@dataclass
class ProbeResult:
    service: str
    status: str
    elapsed_ms: float
    details: str


class ProbeResponse(StrictModel):
    status: str


async def check_freellmapi(task: str, *, image: bool = False) -> None:
    model = model_for(task)
    user_prompt = 'Return exactly the JSON object {"status":"ok"}.'
    image_bytes = None
    if image:
        document = Image.new("RGB", (192, 64), "white")
        ImageDraw.Draw(document).text((16, 24), "MEDIKIOSK TEST", fill="black")
        with io.BytesIO() as buffer:
            document.save(buffer, format="JPEG")
            image_bytes = buffer.getvalue()
        user_prompt += " Read the image and return the same status JSON."
    payload = chat_payload(
        task,
        "This is a MediKiosk startup readiness probe. Return JSON only.",
        user_prompt,
        max_tokens=128,
        image_bytes=image_bytes,
        response_schema=ProbeResponse.model_json_schema(),
        schema_name="readiness_probe",
    )
    try:
        content = (await complete_chat(task, payload)).strip()
        if content.startswith("```"):
            content = content.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        result = ProbeResponse.model_validate_json(content).model_dump()
    except (TypeError, ValueError):
        raise PipelineError(
            "startup", "invalid_response", "FreeLLMAPI returned an unexpected readiness probe result."
        ) from None
    if result["status"] != "ok":
        raise PipelineError("startup", "invalid_response", "FreeLLMAPI returned an unexpected probe result.")


async def check_sarvam_speech() -> None:
    sample = await sarvam_tts_service.text_to_speech_async(
        "This is a test of the voice service.", language="en"
    )
    await SarvamASRClient().transcribe_async(
        sample["audio_bytes"], language="en", translate_english=False
    )


async def run_probe(
    service: str, check: Awaitable[object], *,
    retry: Callable[[], Awaitable[object]] | None = None,
) -> ProbeResult:
    started = time.perf_counter()
    status, details = "OK", "Probe passed"
    retried = False
    try:
        try:
            await asyncio.wait_for(check, PROBE_TIMEOUT_SECONDS)
        except (PipelineError, TimeoutError) as exc:
            if retry is None or (
                isinstance(exc, PipelineError) and exc.code != "timeout" and exc.upstream_status != 503
            ):
                raise
            retried = True
            await asyncio.sleep(0.5)
            await asyncio.wait_for(retry(), PROBE_TIMEOUT_SECONDS)
    except PipelineError as exc:
        status = "FAILED"
        http = f"HTTP {exc.upstream_status} | " if exc.upstream_status else ""
        details = f"{http}{exc.message}"
        if service == "Sarvam speech" and exc.stage == "tts":
            details = f"Text-to-speech: {details} Speech-to-text was skipped."
        elif service == "Sarvam speech":
            details = f"Speech-to-text: {details}"
    except TimeoutError:
        status, details = "FAILED", f"Timed out after {PROBE_TIMEOUT_SECONDS} seconds."
    except Exception as exc:
        status, details = "FAILED", redact(str(exc))[:200] or type(exc).__name__
    if retried:
        details += " (2 attempts)"
    return ProbeResult(service, status, (time.perf_counter() - started) * 1000, details)


def format_probe_results(results: list[ProbeResult]) -> str:
    width = max(len(result.service) for result in results)
    heading = f"{'SERVICE':<{width}}  {'STATUS':<7}  {'TIME (ms)':>9}  DETAILS"
    lines = [heading, "-" * (len(heading) + 40)]
    lines.extend(f"{row.service:<{width}}  {row.status:<7}  {row.elapsed_ms:>9.2f}  {row.details}" for row in results)
    failed = sum(row.status == "FAILED" for row in results)
    lines.append(f"Summary: {len(results) - failed} OK, {failed} FAILED")
    return "\n".join(lines)


async def check_supabase(path: str, *, method: str = "GET", response_type: type = dict, **kwargs) -> None:
    if not SUPABASE_URL or "your-project" in SUPABASE_URL or "<" in SUPABASE_URL:
        raise ValueError("Set SUPABASE_URL to the project's API URL.")
    if not SUPABASE_KEY or SUPABASE_KEY.startswith("your-"):
        raise ValueError("Set SUPABASE_SERVICE_ROLE_KEY or SUPABASE_ANON_KEY.")
    get_supabase_client()
    await provider_request(
        "startup", "Supabase", f"{SUPABASE_URL.rstrip('/')}{path}",
        method=method, response_type=response_type,
        headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
        **kwargs,
    )


def _read_startup_check_state() -> tuple[datetime | None, str | None]:
    """Read the last full dependency-check result directly from backend/.env."""
    try:
        values = {}
        for line in BACKEND_ENV_FILE.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                key, value = stripped.split("=", 1)
                values[key.strip()] = value.strip().strip('"').strip("'")

        last_run = values.get(STARTUP_CHECK_LAST_RUN_KEY)
        if not last_run:
            return None, values.get(STARTUP_CHECK_LAST_STATUS_KEY)
        timestamp = datetime.fromisoformat(last_run.replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        return timestamp.astimezone(timezone.utc), values.get(STARTUP_CHECK_LAST_STATUS_KEY)
    except (OSError, ValueError):
        return None, None


def _write_startup_check_state(started_at: datetime, status: str) -> None:
    """Persist startup check time/status without disturbing other .env entries."""
    values = {
        STARTUP_CHECK_LAST_RUN_KEY: started_at.astimezone(timezone.utc).isoformat(timespec="seconds"),
        STARTUP_CHECK_LAST_STATUS_KEY: status,
    }
    try:
        original = BACKEND_ENV_FILE.read_text(encoding="utf-8") if BACKEND_ENV_FILE.exists() else ""
        lines = original.splitlines(keepends=True)
        updated: list[str] = []
        found: set[str] = set()
        for line in lines:
            body = line.rstrip("\r\n")
            ending = line[len(body):]
            key = body.split("=", 1)[0].strip() if "=" in body and not body.lstrip().startswith("#") else None
            if key in values:
                updated.append(f"{key}={values[key]}{ending}")
                found.add(key)
            else:
                updated.append(line)

        newline = "\r\n" if "\r\n" in original else "\n"
        if updated and not updated[-1].endswith(("\n", "\r")):
            updated.append(newline)
        for key, value in values.items():
            if key not in found:
                updated.append(f"{key}={value}{newline}")

        BACKEND_ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="", dir=BACKEND_ENV_FILE.parent,
                prefix=".env.startup-", suffix=".tmp", delete=False,
            ) as temp_file:
                temp_path = Path(temp_file.name)
                temp_file.writelines(updated)
            os.replace(temp_path, BACKEND_ENV_FILE)
        finally:
            if temp_path is not None and temp_path.exists():
                temp_path.unlink()
    except OSError as exc:
        # Readiness checks remain authoritative; inability to cache only costs time.
        logger.warning("Could not persist startup dependency-check state to backend/.env: %s", redact(str(exc)))


async def verify_external_dependencies() -> None:
    started_at = datetime.now(timezone.utc)
    last_run, last_status = _read_startup_check_state()
    cache_age = datetime.now(timezone.utc) - last_run if last_run else None
    # Record every backend start immediately. A process interrupted mid-probe is
    # marked "checking", which deliberately forces a fresh probe on the next run.
    _write_startup_check_state(started_at, "checking")

    # Failed/incomplete checks are never cached: they must continue blocking startup
    # until a subsequent probe confirms that the dependency is healthy.
    if (
        last_status == "passed"
        and cache_age is not None
        and timedelta(0) <= cache_age <= STARTUP_CHECK_INTERVAL
    ):
        _write_startup_check_state(started_at, "passed")
        age_seconds = max(0, int(cache_age.total_seconds()))
        logger.info(
            "External dependency checks skipped: last full check passed %d min %d sec ago "
            "(recheck interval: 1 hour).",
            age_seconds // 60,
            age_seconds % 60,
        )
        return

    vector = [1.0] + [0.0] * 383
    rpc_params = {"p_query_embedding": vector, "p_top_k": 0, "p_similarity_threshold": 1.0}
    bucket = quote(DEFAULT_BUCKET, safe="")
    dialogue_model = settings.FREELLMAPI_INTERVIEW_MODEL
    check_dialogue = partial(check_freellmapi, "interview")
    checks = {
        f"FreeLLMAPI OCR ({settings.FREELLMAPI_OCR_MODEL})": check_freellmapi("ocr", image=True),
        "Sarvam translation": sarvam_tts_service.translate_text_async(
            "Startup check.", source_lang="en", target_lang="hi"
        ),
        "Sarvam speech": check_sarvam_speech(),
        "Supabase Auth": check_supabase("/auth/v1/settings"),
        "Supabase patients table": check_supabase(
            "/rest/v1/patients", response_type=list, params={"select": "id", "limit": 0}
        ),
        f"Supabase document storage ({bucket})": check_supabase(f"/storage/v1/bucket/{bucket}"),
        "Supabase interview patient-history hybrid RPC": check_supabase(
            "/rest/v1/rpc/match_patient_history_hybrid", method="POST", response_type=list,
            json={**rpc_params, "p_patient_id": "00000000-0000-0000-0000-000000000000",
                  "p_query_text": "readiness probe", "p_category": None, "p_use_recency": True},
        ),
        "Supabase clinical-guidelines RPC": check_supabase(
            "/rest/v1/rpc/match_clinical_guidelines", method="POST", response_type=list,
            json={**rpc_params, "p_domain": None, "p_category": "diagnostic_criteria", "p_urgency_level": None},
        ),
    }
    logger.info("Checking required external services before startup.")
    token = quiet_pipeline.set(True)
    try:
        results = await asyncio.gather(
            run_probe(f"FreeLLMAPI dialogue ({dialogue_model})", check_dialogue(), retry=check_dialogue),
            *(run_probe(name, check) for name, check in checks.items()),
        )
    finally:
        quiet_pipeline.reset(token)
    logger.info("\n%s", format_probe_results(results))
    if any(result.status == "FAILED" for result in results):
        _write_startup_check_state(started_at, "failed")
        raise StartupCheckError("MediKiosk startup blocked. Resolve the failed dependency checks above.")
    _write_startup_check_state(started_at, "passed")


async def load_startup_embeddings() -> None:
    # A stalled first download must not keep a failed server process open.
    result = Future()

    def load():
        if result.set_running_or_notify_cancel():
            try:
                result.set_result(get_embedding_model())
            except Exception as exc:
                result.set_exception(exc)

    logger.info("Loading the local retrieval model (%s).", EMBEDDING_MODEL_NAME)
    threading.Thread(target=load, name="embedding-startup", daemon=True).start()
    try:
        model = await asyncio.wait_for(asyncio.wrap_future(result), EMBEDDING_TIMEOUT_SECONDS)
    except TimeoutError:
        raise StartupCheckError(
            f"Startup blocked: the retrieval model did not load in {EMBEDDING_TIMEOUT_SECONDS} seconds. "
            "Check its local cache or Hugging Face connectivity."
        ) from None
    if model is None:
        raise StartupCheckError("Startup blocked: the retrieval model could not load. Check the sentence-transformers installation and local model cache or Hugging Face connectivity.")
