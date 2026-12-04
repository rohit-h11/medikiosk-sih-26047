import asyncio
import base64
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from app import main
from app.ai.rag import retriever
from app.core import pipeline, startup
from app.core.pipeline import PipelineError


@pytest.mark.asyncio
async def test_startup_waits_for_external_services_and_embeddings(monkeypatch):
    checks = AsyncMock()
    release = asyncio.Event()
    load_started = asyncio.Event()

    async def load():
        load_started.set()
        await release.wait()

    monkeypatch.setattr(main, "verify_external_dependencies", checks)
    monkeypatch.setattr(main, "load_startup_embeddings", load)
    monkeypatch.setattr(main, "close_async_http_client", AsyncMock())
    app = FastAPI()
    manager = main.lifespan(app)
    pending = asyncio.create_task(manager.__aenter__())
    try:
        await asyncio.wait_for(load_started.wait(), timeout=1)
        checks.assert_awaited_once()
        assert not pending.done()
    finally:
        release.set()
        await pending
    assert app.state.startup_ready
    await manager.__aexit__(None, None, None)


@pytest.mark.asyncio
async def test_failed_external_dependency_aborts_lifespan(monkeypatch):
    monkeypatch.setattr(main, "verify_external_dependencies", AsyncMock(side_effect=RuntimeError("Sarvam HTTP 402")))
    load = AsyncMock()
    close = AsyncMock()
    monkeypatch.setattr(main, "load_startup_embeddings", load)
    monkeypatch.setattr(main, "close_async_http_client", close)
    app = FastAPI()
    with pytest.raises(RuntimeError, match="Sarvam HTTP 402"):
        async with main.lifespan(app):
            pytest.fail("The server must not start")
    assert not app.state.startup_ready
    load.assert_not_awaited()
    close.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_reports_all_failed_api_checks(monkeypatch, caplog, tmp_path):
    caplog.set_level("INFO", logger="uvicorn.error")
    monkeypatch.setattr(startup, "BACKEND_ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(startup, "SUPABASE_URL", "https://supabase.example")
    monkeypatch.setattr(startup, "SUPABASE_KEY", "supabase-test-secret")
    monkeypatch.setattr(startup, "get_supabase_client", Mock())
    monkeypatch.setattr(startup.sarvam_tts_service, "translate_text_async", AsyncMock(side_effect=PipelineError(
        "translation", "payment_required", "Check the service credit balance.", upstream_status=402,
    )))
    monkeypatch.setattr(startup, "check_sarvam_speech", AsyncMock())
    monkeypatch.setattr(startup, "check_freellmapi", AsyncMock())
    paths = []

    def respond(request):
        assert request.headers["apikey"] == "supabase-test-secret"
        path = request.url.path
        paths.append(path)
        if path.endswith("match_patient_history_hybrid"):
            return httpx.Response(404, json={"code": "PGRST202", "message": "private response body"})
        if path.startswith("/rest/v1/"):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(pipeline, "get_async_http_client", AsyncMock(return_value=client))
        with pytest.raises(startup.StartupCheckError, match="Resolve the failed dependency checks"):
            await startup.verify_external_dependencies()
    message = caplog.text
    rows = message.splitlines()
    assert any("Sarvam translation" in row and "FAILED" in row and "HTTP 402" in row for row in rows)
    assert any("Supabase interview patient-history hybrid RPC" in row and "FAILED" in row and "HTTP 404" in row for row in rows)
    assert "migration" in message
    assert "Summary: 7 OK, 2 FAILED" in message
    assert "supabase-test-secret" not in message and "private response body" not in message
    assert len(paths) == 5


@pytest.mark.asyncio
async def test_missing_embedding_blocks_startup(monkeypatch):
    monkeypatch.setattr(startup, "get_embedding_model", Mock(return_value=None))
    with pytest.raises(RuntimeError, match="retrieval model could not load"):
        await startup.load_startup_embeddings()


@pytest.mark.parametrize("cached", [True, False])
def test_embedding_loader_uses_cache_before_network(monkeypatch, cached):
    model = object()
    loader = Mock(side_effect=[model] if cached else [OSError("missing cache"), model])
    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=loader))
    monkeypatch.setattr(retriever, "_embedding_model", None)
    assert retriever.get_embedding_model() is model
    assert loader.call_args_list[0].kwargs == {"local_files_only": True}
    assert loader.call_count == (1 if cached else 2)


@pytest.mark.asyncio
async def test_ocr_startup_sends_a_synthetic_image(monkeypatch):
    captured = {}

    async def complete(task, payload):
        captured["task"] = task
        captured["payload"] = payload
        return '{"status":"ok"}'

    monkeypatch.setattr(startup, "complete_chat", complete)
    await startup.check_freellmapi("ocr", image=True)

    payload = captured["payload"]
    content = payload["messages"][1]["content"]
    assert captured["task"] == "ocr"
    assert payload["model"] == startup.model_for("ocr")
    assert payload["response_format"]["type"] == "json_schema"
    image_url = content[1]["image_url"]["url"]
    assert image_url.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(image_url.split(",", 1)[1]).startswith(b"\xff\xd8")


@pytest.mark.asyncio
@pytest.mark.parametrize("first_failure", [
    TimeoutError(),
    PipelineError("llm", "timeout", "FreeLLMAPI timed out."),
    PipelineError("llm", "provider_error", "FreeLLMAPI is busy.", upstream_status=503),
])
async def test_dialogue_startup_recovers_on_one_retry(first_failure):
    probe = AsyncMock(side_effect=[first_failure, None])
    result = await startup.run_probe("FreeLLMAPI dialogue", probe(), retry=probe)
    assert result.status == "OK"
    assert result.details == "Probe passed (2 attempts)"
    assert probe.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("status,expected_attempts", [(503, 2), (401, 1)])
async def test_dialogue_startup_blocks_when_probe_still_fails(status, expected_attempts):
    probe = AsyncMock(side_effect=PipelineError("llm", "provider_error", "Gemini failed.", upstream_status=status))
    result = await startup.run_probe("FreeLLMAPI dialogue", probe(), retry=probe)
    assert result.status == "FAILED"
    assert f"HTTP {status}" in result.details
    assert probe.await_count == expected_attempts


@pytest.mark.asyncio
async def test_sarvam_startup_transcribes_its_own_synthetic_audio(monkeypatch):
    synthesize = AsyncMock(return_value={"audio_bytes": b"synthetic audio"})
    transcribe = AsyncMock()
    monkeypatch.setattr(startup.sarvam_tts_service, "text_to_speech_async", synthesize)
    monkeypatch.setattr(startup.SarvamASRClient, "transcribe_async", transcribe)
    await startup.check_sarvam_speech()
    synthesize.assert_awaited_once()
    transcribe.assert_awaited_once_with(b"synthetic audio", language="en", translate_english=False)


@pytest.mark.asyncio
async def test_interview_reports_warmup_without_waiting_on_model_lock(monkeypatch):
    lock = threading.Lock()
    lock.acquire()
    monkeypatch.setattr(retriever, "_embedding_model", None)
    monkeypatch.setattr(retriever, "_embedding_model_lock", lock)
    try:
        with pytest.raises(PipelineError) as error:
            await retriever.retrieve_dual_context_async("patient", "headache")
        assert error.value.code == "embedding_initializing"
        assert error.value.status_code == 503
    finally:
        lock.release()
