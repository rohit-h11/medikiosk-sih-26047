"""Readiness checks for the services required by a kiosk session."""

import asyncio
import base64
import io
import logging
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass
from urllib.parse import quote

from PIL import Image, ImageDraw

from app.ai.asr.sarvam_asr_client import SarvamASRClient
from app.ai.asr.sarvam_tts_client import sarvam_tts_service
from app.ai.dialogue.llm_client import generate_gemini_json
from app.ai.dialogue.response_schema import StrictModel
from app.ai.ocr.config import VisionLLMConfig
from app.ai.rag.retriever import EMBEDDING_MODEL_NAME, get_embedding_model
from app.config import settings
from app.core.document_storage import DEFAULT_BUCKET
from app.core.pipeline import PipelineError, provider_request, quiet_pipeline, redact
from app.db import SUPABASE_KEY, SUPABASE_URL, get_supabase_client

logger = logging.getLogger("uvicorn.error")
PROBE_TIMEOUT_SECONDS = 30
EMBEDDING_TIMEOUT_SECONDS = 90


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


async def check_gemini(model: str, *, image: bool = False) -> None:
    parts = [{"text": 'Return the JSON object {"status":"ok"}.'}]
    if image:
        document = Image.new("RGB", (192, 64), "white")
        ImageDraw.Draw(document).text((16, 24), "MEDIKIOSK TEST", fill="black")
        with io.BytesIO() as buffer:
            document.save(buffer, format="JPEG")
            encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        parts.append({"inlineData": {"mimeType": "image/jpeg", "data": encoded}})
    result = await generate_gemini_json(
        model, "This is a startup connectivity check.", parts, ProbeResponse,
        max_tokens=256, thinking_level="MINIMAL",
    )
    if result["status"] != "ok":
        raise PipelineError("startup", "invalid_response", "Gemini returned an unexpected probe result.")


async def check_sarvam_speech() -> None:
    sample = await sarvam_tts_service.text_to_speech_async(
        "This is a test of the voice service.", language="en"
    )
    await SarvamASRClient().transcribe_async(
        sample["audio_bytes"], language="en", translate_english=False
    )


async def run_probe(service, check) -> ProbeResult:
    started = time.perf_counter()
    status, details = "OK", "Probe passed"
    try:
        await asyncio.wait_for(check, PROBE_TIMEOUT_SECONDS)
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


async def verify_external_dependencies() -> None:
    vector = [1.0] + [0.0] * 383
    rpc_params = {"p_query_embedding": vector, "p_top_k": 0, "p_similarity_threshold": 1.0}
    bucket = quote(DEFAULT_BUCKET, safe="")
    checks = {
        f"Gemini dialogue ({settings.GEMINI_DIALOGUE_MODEL})": check_gemini(settings.GEMINI_DIALOGUE_MODEL),
        f"Gemini OCR ({VisionLLMConfig.model_name})": check_gemini(VisionLLMConfig.model_name, image=True),
        "Sarvam translation": sarvam_tts_service.translate_text_async(
            "Startup check.", source_lang="en", target_lang="hi"
        ),
        "Sarvam speech": check_sarvam_speech(),
        "Supabase Auth": check_supabase("/auth/v1/settings"),
        "Supabase patients table": check_supabase(
            "/rest/v1/patients", response_type=list, params={"select": "id", "limit": 0}
        ),
        f"Supabase document storage ({bucket})": check_supabase(f"/storage/v1/bucket/{bucket}"),
        "Supabase patient-history RPC": check_supabase(
            "/rest/v1/rpc/match_patient_history", method="POST", response_type=list,
            json={**rpc_params, "p_patient_id": "00000000-0000-0000-0000-000000000000",
                  "p_category": None, "p_use_recency": True},
        ),
        "Supabase clinical-guidelines RPC": check_supabase(
            "/rest/v1/rpc/match_clinical_guidelines", method="POST", response_type=list,
            json={**rpc_params, "p_domain": None, "p_category": "diagnostic_criteria", "p_urgency_level": None},
        ),
    }
    logger.info("Checking required external services before startup.")
    token = quiet_pipeline.set(True)
    try:
        results = await asyncio.gather(*(run_probe(name, check) for name, check in checks.items()))
    finally:
        quiet_pipeline.reset(token)
    logger.info("\n%s", format_probe_results(results))
    if any(result.status == "FAILED" for result in results):
        raise StartupCheckError("MediKiosk startup blocked. Resolve the failed dependency checks above.")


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
