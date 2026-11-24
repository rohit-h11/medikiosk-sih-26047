"""Offline regression tests: real orchestration, mocked provider transports."""
import json
import logging
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from app.config import settings
from app.core import pipeline
from app.core.middleware import RequestLoggingMiddleware, setup_exception_handlers
from app.ai.dialogue import dialogue_manager, llm_client
from app.ai.dialogue.models import PatientContext, DialogueTurnResult, TouchOption
from app.ai.dialogue.protocols.registry import get_protocol
from app.ai.dialogue.response_schema import response_model
from app.ai.dialogue.session_store import DialogueSession
from app.ai.rag import retriever
from app.api.v1.endpoints import interview, dialogue


def model_payload(hospital_type="allopathy", completed=False):
    slots = get_protocol(hospital_type).target_slots
    state = {slot: [] if slot in {"associations", "ahara_vihara_triggers"} else None for slot in slots}
    if hospital_type == "ayurveda":
        state["provisional_namaste_code"] = None
    return {"should_stop": completed, "next_question": None if completed else "When did this start?",
            "touch_options": [] if completed else [{"id": "today", "label": "Today", "value": "Today", "slot_tag": "onset"}],
            "state": state, "covered_slots": [], "missing_slots": slots,
            "primary_impression": None, "provisional_differentials": [],
            "clinical_summary": "Patient reported a headache. Other history is unknown." if completed and hospital_type != "ayurveda" else None,
            "closing_message": "Your interview is complete." if completed else None,
            "is_red_flag": False, "red_flag_details": None, "reasoning": "Ask about duration."}


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-secret-key")
    monkeypatch.setattr(settings, "GEMINI_DIALOGUE_MODEL", "gemini-3.6-flash")
    monkeypatch.setattr(settings, "DIALOGUE_LOG_CONTENT", True)


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code", [(401, "authentication_failed"), (404, "model_or_endpoint_not_found"), (429, "rate_limited"), (503, "provider_error")])
async def test_provider_error_is_one_attempt_no_fallback(monkeypatch, configured, caplog, status, code):
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(status, json={"error": {"message": "test-secret-key"}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(pipeline, "get_async_http_client", AsyncMock(return_value=client))
        with caplog.at_level(logging.INFO), pytest.raises(pipeline.PipelineError) as error:
            await dialogue_manager.get_next_dialogue_turn(PatientContext(chief_complaint="Headache"), [])
    assert error.value.code == code
    assert len(calls) == 1
    assert calls[0].url.path == "/v1beta/models/gemini-3.6-flash:generateContent"
    assert calls[0].headers["x-goog-api-key"] == "test-secret-key"
    assert not calls[0].url.query
    assert "test-secret-key" not in caplog.text
    assert not hasattr(llm_client, "generate_heuristic_turn")


@pytest.mark.asyncio
@pytest.mark.parametrize("hospital_type", ["allopathy", "ayurveda"])
@pytest.mark.parametrize("completed", [False, True])
async def test_valid_model_output_is_used_including_summary(monkeypatch, configured, hospital_type, completed):
    payload = model_payload(hospital_type, completed)
    requests = []
    def respond(request):
        requests.append(json.loads(request.content))
        output = payload if len(requests) == 1 else {"clinical_summary": "Patient reported a headache. Other history is unknown.", "closing_message": "Your interview is complete."}
        content = json.dumps(output)
        return httpx.Response(200, json={"candidates": [{
            "finishReason": "STOP",
            "content": {"parts": [
                {"thought": True, "text": "Internal reasoning"},
                {"text": content[:20]},
                {"text": content[20:]},
            ]},
        }]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(pipeline, "get_async_http_client", AsyncMock(return_value=client))
        result = await dialogue_manager.get_next_dialogue_turn(PatientContext(hospital_type=hospital_type), [])
    assert result.next_question == payload["next_question"]
    if hospital_type == "ayurveda" and completed:
        assert "NAMASTE mapping: unresolved" in result.clinical_summary
    else:
        assert result.clinical_summary == payload["clinical_summary"]
    schema = response_model(get_protocol(hospital_type).target_slots, hospital_type).model_json_schema()
    config = requests[0]["generationConfig"]
    assert config["responseMimeType"] == "application/json"
    assert config["responseJsonSchema"] == schema
    assert config["thinkingConfig"] == {"thinkingLevel": "MEDIUM"}
    assert len(requests) == (2 if hospital_type == "ayurveda" and completed else 1)
    if len(requests) == 2:
        assert requests[1]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}


@pytest.mark.asyncio
@pytest.mark.parametrize("content,finish", [
    ("not JSON", "STOP"),
    ('{"should_stop":false}', "STOP"),
    ("{}", "MAX_TOKENS"),
    ("", "SAFETY"),
    ("", None),
])
async def test_invalid_llm_output_fails_instead_of_canned_response(monkeypatch, configured, content, finish):
    data = (
        {"candidates": [{"finishReason": finish, "content": {"parts": [{"text": content}]}}]}
        if finish else {"promptFeedback": {"blockReason": "SAFETY"}}
    )
    monkeypatch.setattr(llm_client, "provider_post", AsyncMock(return_value=data))
    with pytest.raises(pipeline.PipelineError, match="invalid response"):
        await dialogue_manager.get_next_dialogue_turn(PatientContext(), [])


def test_schema_rejects_incomplete_summary():
    model = response_model(get_protocol("allopathy").target_slots, "allopathy")
    payload = model_payload(completed=True)
    payload["clinical_summary"] = None
    with pytest.raises(ValueError):
        model.model_validate(payload)


@pytest.fixture
def stream_app(monkeypatch):
    session = DialogueSession(session_id="session-test", patient_context=PatientContext(patient_id="database-patient", hospital_type="allopathy"), phase="DYNAMIC_SOCRATES")
    monkeypatch.setattr(interview, "get_session", lambda _: session)
    monkeypatch.setattr(interview, "get_active_kiosk_session", lambda *args: {"session_id": session.session_id, "patient": {"id": "database-patient"}})
    monkeypatch.setattr(interview, "retrieve_dual_context_async", AsyncMock(return_value=([], [])))
    monkeypatch.setattr(interview, "get_next_dialogue_turn", AsyncMock(return_value=DialogueTurnResult(
        should_stop=False, next_question="When did it start?", touch_options=[TouchOption(id="today", label="Today", value="Today")], state={"site": "head"})))
    monkeypatch.setattr(interview.sarvam_tts_service, "synthesize_speech_async", AsyncMock(return_value="audio"))
    commit = Mock()
    monkeypatch.setattr(interview, "commit_kiosk_turn", commit)
    monkeypatch.setattr(interview, "save_session", Mock())
    app = FastAPI()
    app.add_middleware(RequestLoggingMiddleware)
    setup_exception_handlers(app)
    app.include_router(dialogue.router, prefix="/api/v1")
    app.include_router(interview.router, prefix="/api/v1")
    return app, session, commit


async def send_turn(app, **extra):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        return await client.post("/api/v1/dialogue/stream-turn", data={"session_id": "session-test", "patient_id": "incorrect-abha", "text_response": "Headache", "language": "en"}, **extra)


def events(response):
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["rag", "llm", "tts"])
async def test_stream_error_is_visible_and_failed_turn_not_saved(monkeypatch, stream_app, stage):
    app, session, commit = stream_app
    failing = AsyncMock(side_effect=pipeline.PipelineError(stage, "test_failure", "Service failed."))
    if stage == "rag":
        monkeypatch.setattr(interview, "retrieve_dual_context_async", failing)
    elif stage == "llm":
        monkeypatch.setattr(interview, "get_next_dialogue_turn", failing)
    else:
        monkeypatch.setattr(interview.sarvam_tts_service, "synthesize_speech_async", failing)
    response = await send_turn(app)
    data = events(response)
    assert data[-1]["event"] == "error"
    assert data[-1]["stage"] == stage
    assert data[-1]["request_id"] == response.headers["x-request-id"]
    assert all(e["event"] != "done" for e in data)
    commit.assert_not_called()
    assert session.history == [] and session.clinical_state == {}
    if stage == "rag":
        interview.get_next_dialogue_turn.assert_not_awaited()


@pytest.mark.asyncio
async def test_stream_success_saves_resolved_patient_context(stream_app):
    app, session, commit = stream_app
    response = await send_turn(app)
    assert events(response)[-1]["event"] == "done"
    commit.assert_called_once()
    assert interview.retrieve_dual_context_async.call_args.kwargs["patient_id"] == "database-patient"
    assert len(commit.call_args.args[1]) == 2


@pytest.mark.asyncio
async def test_audio_failure_never_becomes_fabricated_input(monkeypatch, stream_app):
    app, _, commit = stream_app
    monkeypatch.setattr(interview.sarvam_asr, "transcribe_async", AsyncMock(side_effect=pipeline.PipelineError("asr", "unclear_audio", "Please speak again.")))
    response = await send_turn(app, files={"audio_file": ("input.wav", b"audio", "audio/wav")})
    assert events(response)[-1]["code"] == "unclear_audio"
    assert "Audio received" not in response.text
    interview.get_next_dialogue_turn.assert_not_awaited()
    commit.assert_not_called()


@pytest.mark.asyncio
async def test_json_route_returns_non_success_status(monkeypatch, stream_app):
    app, _, _ = stream_app
    monkeypatch.setattr(interview, "get_next_dialogue_turn", AsyncMock(side_effect=pipeline.PipelineError("llm", "missing_api_key", "Configure the key.", status_code=503)))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        response = await client.post("/api/v1/interview/turn", data={"session_id": "session-test", "text_response": "Headache", "language": "en"})
    assert response.status_code == 503
    assert response.json()["error"]["stage"] == "llm"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
async def test_rag_empty_success_differs_from_dns_failure(monkeypatch, failure, configured, caplog):
    encode = Mock(return_value=SimpleNamespace(tolist=lambda: [0.1] * 384))
    monkeypatch.setattr(retriever, "get_embedding_model", lambda: SimpleNamespace(encode=encode))
    def rpc(name, params):
        def execute():
            if failure:
                raise OSError("[Errno 11001] getaddrinfo failed")
            return SimpleNamespace(data=[])
        return SimpleNamespace(execute=execute)
    monkeypatch.setattr(retriever, "get_supabase_client", lambda: SimpleNamespace(rpc=rpc))
    with caplog.at_level(logging.INFO):
        if failure:
            with pytest.raises(pipeline.PipelineError) as error:
                await retriever.retrieve_dual_context_async("patient", "headache")
            assert error.value.code == "dns_failed"
        else:
            assert await retriever.retrieve_dual_context_async("patient", "headache") == ([], [])
            assert '"source": "guidelines"' in caplog.text
            assert '"source": "patient_history"' in caplog.text
    encode.assert_called_once()


def test_content_logging_is_opt_in_and_redacts_keys(monkeypatch, caplog):
    monkeypatch.setenv("GEMINI_API_KEY", "test-secret-key")
    monkeypatch.setattr(settings, "DIALOGUE_LOG_CONTENT", False)
    with caplog.at_level(logging.INFO):
        pipeline.log_event("test", content={"transcript": "private symptom"})
    assert "private symptom" not in caplog.text
    caplog.clear()
    monkeypatch.setattr(settings, "DIALOGUE_LOG_CONTENT", True)
    with caplog.at_level(logging.INFO):
        pipeline.log_event("test", content={"transcript": "test-secret-key", "url": "https://test?key=another-secret"})
    assert "test-secret-key" not in caplog.text and "another-secret" not in caplog.text


@pytest.mark.asyncio
async def test_missing_key_fails_without_network(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    post = AsyncMock()
    monkeypatch.setattr(llm_client, "provider_post", post)
    with pytest.raises(pipeline.PipelineError) as error:
        await dialogue_manager.get_next_dialogue_turn(PatientContext(), [])
    assert error.value.code == "missing_api_key"
    post.assert_not_awaited()


@pytest.mark.asyncio
async def test_provider_timeout_has_explicit_stage(monkeypatch):
    client = SimpleNamespace(post=AsyncMock(side_effect=httpx.ReadTimeout("https://example?key=secret")))
    monkeypatch.setattr(pipeline, "get_async_http_client", AsyncMock(return_value=client))
    with pytest.raises(pipeline.PipelineError) as error:
        await pipeline.provider_post("llm", "Gemini", "https://example")
    assert error.value.code == "timeout" and error.value.status_code == 504
    assert "secret" not in error.value.message


@pytest.mark.asyncio
async def test_sarvam_rejects_partial_translation_and_missing_audio(monkeypatch):
    from app.ai.asr import sarvam_tts_client
    client = sarvam_tts_client.SarvamTTSClient(api_key="test-key")
    post = AsyncMock(return_value={"translated_text": "Only one result"})
    monkeypatch.setattr(sarvam_tts_client, "provider_post", post)
    with pytest.raises(pipeline.PipelineError) as error:
        await client.translate_batch_async(["Question?", "Option"], "en", "hi")
    assert error.value.code == "invalid_translation"
    post.assert_awaited_once()  # No hidden retry or untranslated substitution.
    post.return_value = {"audios": []}
    with pytest.raises(pipeline.PipelineError) as error:
        await client.synthesize_speech_async("Question?", "en")
    assert error.value.code == "empty_audio"


@pytest.mark.asyncio
async def test_rag_deadline_does_not_return_empty_results(monkeypatch):
    monkeypatch.setattr(settings, "RAG_TIMEOUT_SECONDS", 0.01)
    async def slow_thread(*args, **kwargs):
        await asyncio.sleep(1)
    monkeypatch.setattr(retriever.asyncio, "to_thread", slow_thread)
    with pytest.raises(pipeline.PipelineError) as error:
        await retriever.retrieve_dual_context_async("patient", "headache")
    assert error.value.code == "timeout"


def test_sqlite_turn_commit_is_atomic(monkeypatch, tmp_path):
    from app.db import kiosk_db
    monkeypatch.setattr(kiosk_db, "DB_PATH", str(tmp_path / "test.db"))
    kiosk_db.init_kiosk_db()
    with kiosk_db.get_db_connection() as conn:
        conn.execute("INSERT INTO kiosk_sessions (session_id, patient_id, status) VALUES ('test', 'patient', 'ACTIVE')")
    patient = {"role": "patient", "native": "Headache", "english": "Headache"}
    with pytest.raises(KeyError):
        kiosk_db.commit_kiosk_turn("test", [patient, {"role": "assistant"}], {}, None, False, [])
    assert kiosk_db.get_kiosk_session_messages("test") == []
    assistant = {"role": "assistant", "native": "When?", "english": "When?"}
    kiosk_db.commit_kiosk_turn("test", [patient, assistant], {"site": "head"}, "Headache", False, [])
    assert len(kiosk_db.get_kiosk_session_messages("test")) == 2
