# backend/app/api/v1/endpoints/interview.py
"""
MediKiosk — Unified Multi-Paradigm Clinical Interview & SSE Streaming Engine
Handles the complete patient journey across Allopathy (SOCRATES) and Ayurveda
(Prakriti -> Dashavidha -> Vikriti) with voice/touch multimodality, DB caching,
Tri-Source RAG retrieval, and Server-Sent Events (SSE) streaming.
"""

import asyncio
import copy
import json
import logging
from typing import Optional, List, Dict, Any
from uuid import UUID

from fastapi import APIRouter, UploadFile, File, Form, Request, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.ai.asr.sarvam_asr_client import SarvamASRClient
from app.ai.asr.sarvam_tts_client import sarvam_tts_service
from app.ai.ayurveda import get_prakriti_question, get_dashavidha_question, score_prakriti, score_dashavidha
from app.ai.dialogue import ConversationMessage, PatientContext, RedFlagAlert, get_next_dialogue_turn
from app.ai.dialogue.allopathy_interview import immediate_alert, opening_only
from app.ai.dialogue.protocols.registry import get_protocol
from app.ai.dialogue.session_store import DialogueSession, get_session, save_session
from app.ai.dialogue.streaming_orchestrator import format_sse_event, stream_static_turn_sse, stream_dynamic_turn_sse
from app.ai.rag.history_quality import has_value
from app.ai.rag.retriever import (
    retrieve_dual_context_async, build_conversational_rag_query, build_patient_history_query,
    store_dialogue_summary_in_rag_async,
)
from app.core.kiosk_auth import require_kiosk_session
from app.core.pipeline import PipelineError, log_event, request_id, session_id as pipeline_session_id
from app.core.visit_review import assemble_review, save_pending_review, visit_id
from app.db import get_supabase_client
from app.db.kiosk_db import commit_kiosk_turn

logger = logging.getLogger("medikiosk.interview.endpoint")

router = APIRouter(prefix="/interview", tags=["Unified Multi-Paradigm Interview & SSE Stream"])

sarvam_asr = SarvamASRClient()

class UtterancePair(BaseModel):
    native: str
    english: str

class TouchOptionResponse(BaseModel):
    id: str
    label: str
    label_native: Optional[str] = None
    value: str
    slot_tag: Optional[str] = None

class AudioResponse(BaseModel):
    audio_base64: Optional[str] = None
    audio_format: str = "wav"
    sample_rate: int = 16000
    language: str = "hi"

class InterviewTurnResponse(BaseModel):
    session_id: str
    turn_number: int
    phase: str = Field(default="DYNAMIC", description="'PRAKRITI' | 'DASHAVIDHA' | 'DYNAMIC_VIKRITI' | 'DYNAMIC_SOCRATES'")
    patient_utterance: UtterancePair
    next_question: Optional[UtterancePair] = None
    audio_response: Optional[AudioResponse] = None
    touch_options: List[TouchOptionResponse] = Field(default_factory=list)
    clinical_state: Dict[str, Any] = Field(default_factory=dict)
    socrates_state: Dict[str, Any] = Field(default_factory=dict)
    covered_slots: List[str] = Field(default_factory=list)
    missing_slots: List[str] = Field(default_factory=list)
    is_completed: bool = False
    review_id: Optional[str] = None
    summary_save_error: Optional[str] = None
    clinical_summary: Optional[str] = None
    closing_message: Optional[UtterancePair] = None
    red_flag_alert: Optional[RedFlagAlert] = None
    prakriti_result: Optional[Dict[str, Any]] = None
    rag_context_used: List[str] = Field(default_factory=list)


def _patient_history_evidence(rows, patient_id=None):
    """Keep OCR chunks with canonical document and page references."""
    evidence = {}
    previous_visits = []
    for row in rows:
        if row.get("patient_id") and row["patient_id"] != patient_id:
            continue
        metadata = row.get("metadata") or {}
        if row.get("category") == "clinical_interview":
            previous_visits.append((row.get("id"), metadata.get("visit_review") or {}))
            continue
        content = str(row.get("content") or "").strip()
        if "]\n\n" in content:
            content = content.split("]\n\n", 1)[1].strip()
        if not has_value(content) or content.casefold().strip("[] .") in {"illegible", "unreadable", "unreadable scan"}:
            continue
        source = str(row.get("document_id") or row.get("id") or "")
        if not source:
            continue
        try:
            document = str(UUID(str(row.get("document_id") or "")))
        except ValueError:
            document = None
        page = metadata.get("source_page") or metadata.get("page_number") or metadata.get("page")
        page = int(page) if str(page).isdigit() and int(page) > 0 else None
        ref = f"{source}#{page}" if page else source
        if ref not in evidence:
            evidence[ref] = {
                "record_ref": ref, "document_id": document, "page": page,
                "document_type": metadata.get("document_type") or metadata.get("type") or row.get("category"),
                "source_document": metadata.get("source_document") or metadata.get("file_name") or metadata.get("filename"),
                "encounter_date": row.get("encounter_date") or metadata.get("document_date"),
                "content": content[:1600],
            }
        elif content not in evidence[ref]["content"]:
            evidence[ref]["content"] = (evidence[ref]["content"] + "\n" + content)[:1600]

    # Newer visits carry verified original quotes. Never promote prior
    # generated prose or an unattributed legacy summary to document evidence.
    for prior_id, visit in previous_visits:
        for record in visit.get("past_records", []):
            findings = [
                *record.get("findings", []),
                *(reply["test_result"] for reply in record.get("replies", []) if reply.get("test_result")),
            ]
            for fact in findings:
                ref = fact.get("record_ref")
                if ref and fact.get("document_id") and ref not in evidence and fact.get("text"):
                    evidence[ref] = {
                        "record_ref": ref, "document_id": fact["document_id"], "page": fact.get("page"),
                        "encounter_date": fact.get("date"), "content": fact["text"],
                        "document_type": "Previously cited original record",
                    }
        reason = visit.get("reason") or {}
        if prior_id and reason.get("text") and reason.get("turn"):
            evidence[f"visit:{prior_id}"] = {
                "record_ref": f"visit:{prior_id}", "document_id": None, "prior_visit_id": str(prior_id),
                "prior_visit_turn": reason["turn"], "encounter_date": visit.get("date"),
                "content": reason["text"], "document_type": "Patient statement from an earlier interview",
            }
    return list(evidence.values())[:10]


def _patient_history_prompt_snippet(record: Dict[str, Any]) -> str:
    labels = [f"record_ref={record['record_ref']}"]
    if record.get("encounter_date"):
        labels.append(f"date={record['encounter_date']}")
    labels.append(f"type={record.get('document_type') or record.get('category')}")
    if record.get("source_document"):
        labels.append(f"source={record['source_document']}")
    return f"[PATIENT RECORD | {' | '.join(labels)}] {record['content'][:700]}"


def _public_clinical_state(state: Dict[str, Any]) -> Dict[str, Any]:
    """Keep internal chart excerpts out of the patient-facing turn payload."""
    public_state = {key: value for key, value in (state or {}).items() if not key.startswith("_")}
    public_state.pop("pending_patient_history_record", None)
    clarifications = public_state.get("patient_history_clarifications")
    if isinstance(clarifications, list):
        public_state["patient_history_clarifications"] = [
            {key: item.get(key) for key in ("record_ref", "patient_response") if key in item}
            for item in clarifications if isinstance(item, dict)
        ]
    return public_state

# ------------------------------------------------------------------------------
# DB Helpers for Prakriti Permanence
# ------------------------------------------------------------------------------
async def _save_prakriti_to_db(patient_id: str, prakriti_type: str) -> None:
    """Permanently stores calculated Prakriti against patient record."""
    if not patient_id:
        return
    try:
        supabase = get_supabase_client()
        supabase.table("patients").update({"prakriti": prakriti_type}).eq("id", patient_id).execute()
        logger.info(f"Permanently saved Prakriti '{prakriti_type}' to patient {patient_id}.")
    except Exception as e:
        logger.warning(f"Could not save patient prakriti to db: {e}")

# ------------------------------------------------------------------------------
# Language Identification & Detection via Voice
# ------------------------------------------------------------------------------
@router.post("/detect-language")
async def detect_language_from_voice(
    audio_file: UploadFile = File(...)
):
    """
    Accepts patient voice audio, runs Sarvam Saaras ASR with automatic Language Identification (LID),
    and returns detected language code (e.g. 'ta', 'hi', 'te', 'mr', 'bn', 'gu', 'kn', 'ml', 'pa', 'or', 'as', 'en')
    along with the transcript.
    """
    content = await audio_file.read()
    asr_res = await sarvam_asr.transcribe_async(
        audio_bytes=content,
        filename=audio_file.filename or "speech.wav",
        language="unknown",
        translate_english=False
    )
    raw_lang = asr_res.get("language_code", "hi-IN")
    short_code = raw_lang.split("-")[0].lower()
    if short_code == "od":
        short_code = "or"
    if short_code == "unknown" or not short_code:
        short_code = "hi"

    return {
        "success": True,
        "detected_language": short_code,
        "language_code": raw_lang,
        "transcript": asr_res.get("transcript", ""),
        "english_transcript": asr_res.get("english_transcript", ""),
        "confidence": asr_res.get("language_probability")
    }



def _session_from_kiosk(kiosk, hospital_type, language, max_turns, hint):
    patient = kiosk["patient"]
    protocol = get_protocol(hospital_type).system_name
    cached = copy.deepcopy(get_session(kiosk["session_id"])) if protocol == "ayurveda" else None
    if cached and cached.patient_context.hospital_type == protocol:
        return cached
    return DialogueSession(
        session_id=kiosk["session_id"], max_turns=max_turns,
        patient_context=PatientContext(
            patient_id=patient["id"], name=patient.get("name"), age=patient.get("age"),
            gender=patient.get("gender"), language=language, hospital_type=protocol,
            chief_complaint=kiosk.get("chief_complaint") or (hint if protocol == "ayurveda" else None),
            prakriti_profile=patient.get("prakriti"),
        ),
        history=[
            ConversationMessage(role=message["role"], content=message.get("textEnglish") or message["text"],
                                slot_tag=message.get("slot_tag"))
            for message in kiosk.get("messages", [])
            if message.get("textEnglish") or message.get("text")
        ],
        clinical_state=kiosk.get("socrates_state") or {},
        phase=("DYNAMIC_SOCRATES" if protocol == "allopathy" else
               "DYNAMIC_VIKRITI" if patient.get("prakriti") else "PRAKRITI"),
    )


async def _patient_input(audio, text, option_id, language, kiosk, phase):
    if audio is not None:
        content = await audio.read()
        if not content:
            raise PipelineError("asr", "empty_audio", "No speech was recorded. Please record again.",
                                status_code=422, retryable=True)
        result = await sarvam_asr.transcribe_async(
            audio_bytes=content, filename=audio.filename or "patient_audio.wav",
            language=language, translate_english=True,
        )
        return result["transcript"], result["english_transcript"]
    if option_id and phase == "DYNAMIC_SOCRATES":
        last = next((item for item in reversed(kiosk.get("messages", [])) if item["role"] == "assistant"), {})
        openings = {
            "opt_fever": "I have a fever and cough.",
            "opt_headache": "I have a severe headache.",
            "opt_stomach": "My stomach hurts.",
            "opt_chest": "I have chest discomfort.",
        }
        if not last and option_id in openings:
            return (text or openings[option_id]), openings[option_id]
        for option in last.get("touch_options") or []:
            if option["id"] == option_id:
                return option["label"], option["value"]
        raise PipelineError("input", "invalid_option", "Please answer the current question.",
                            status_code=422, retryable=True)
    if text and text.strip():
        native = text.strip()
        english = await sarvam_tts_service.translate_text_async(
            native, source_lang=language, target_lang="en"
        ) if language != "en" else native
        return native, english
    if not kiosk.get("messages"):
        return "", ""
    raise PipelineError("input", "empty_input", "Please speak or type an answer.", status_code=422)


def _advance_ayurveda(session, answer, option, language):
    if session.phase == "PRAKRITI":
        if option or not opening_only(answer):
            session.prakriti_answers.append(option or answer)
        index = len(session.prakriti_answers)
        if index < 12:
            save_session(session)
            return get_prakriti_question(index, lang=language)
        result = score_prakriti(session.prakriti_answers)
        session.prakriti_result = result.model_dump()
        session.patient_context.prakriti_profile = result.prakriti_type
        session.phase = "DASHAVIDHA"
        save_session(session)
        asyncio.create_task(_save_prakriti_to_db(session.patient_context.patient_id, result.prakriti_type))
        return get_dashavidha_question(0, lang=language)
    if session.phase == "DASHAVIDHA":
        if option or not opening_only(answer):
            session.dashavidha_answers.append(option or answer)
        index = len(session.dashavidha_answers)
        if index < 3:
            save_session(session)
            return get_dashavidha_question(index, lang=language)
        result = score_dashavidha(session.dashavidha_answers, age=session.patient_context.age)
        session.dashavidha_state = result.model_dump()
        session.patient_context.dashavidha_state = session.dashavidha_state
        session.phase = "DYNAMIC_VIKRITI"
    return None


async def _rag_context(session, answer):
    allopathy = session.phase == "DYNAMIC_SOCRATES"
    complaint = session.patient_context.chief_complaint
    if allopathy and (immediate_alert(answer) or (not complaint and opening_only(answer))):
        return [], [], []
    last_question = next((item.content for item in reversed(session.history) if item.role == "assistant"), "")
    primary = complaint or (answer if not opening_only(answer) else "")
    chart_query = build_patient_history_query(primary, answer)
    # Short answers such as "yes" keep the focus on the reason for visiting.
    # Descriptive answers add clinical detail without adding the assistant's wording.
    prior_detail = next((message.content for message in reversed(session.history)
                         if message.role == "patient" and message.content != primary
                         and len(message.content.split()) >= 3), "")
    if allopathy:
        details = list(dict.fromkeys(
            item[:320] for item in (answer, prior_detail)
            if item and item != primary and len(item.split()) >= 3 and not opening_only(item)
        ))
        visit = session.clinical_state.get("_visit") or {}
        last_ref = (visit.get("last_question") or {}).get("record_ref")
        # A reply like "Yes" carries the topic from the preceding chart
        # question. Search that topic even when the reply adds no keywords.
        follow_up = next((
            fact["text"][:320] for fact in visit.get("chart_facts", [])
            if last_ref and fact["record_ref"] == last_ref and fact["relevance"] in {"test", "treatment"}
        ), "")
        chart_query = " ".join(filter(None, [follow_up, chart_query, *details])).strip()
    guidelines, rows = await retrieve_dual_context_async(
        patient_id=session.patient_context.patient_id,
        query_text=build_conversational_rag_query(primary, last_question, answer),
        domain=session.patient_context.hospital_type, top_k=8 if allopathy else 5,
        similarity_threshold=0.35, patient_age=session.patient_context.age,
        patient_history_query=chart_query,
        include_guidelines=not allopathy,
    )
    snippets = []
    for item in guidelines[:5]:
        metadata = item.get("metadata") or {}
        page = metadata.get("source_page") or metadata.get("page_number")
        code = metadata.get("morbidity_code") or metadata.get("namaste_code")
        header = f"[{item.get('domain', '').upper()} GUIDELINE: {item.get('title', '')}"
        if code:
            header += f" | Code: {code}"
        if page:
            header += f" | Source: {metadata.get('source_document', 'guideline')} p.{page}"
        if item.get("content"):
            snippets.append(f"{header}] {item['content'][:1800]}")
    records = _patient_history_evidence(rows, session.patient_context.patient_id)
    if not allopathy:
        snippets.extend(_patient_history_prompt_snippet(record) for record in records[:5])
    return snippets, records, [item.get("title", "") for item in guidelines[:5]]


def _decode_chunk(chunk):
    return json.loads(chunk.split("data:", 1)[1].strip())


def _persist_turn(kiosk, session, input_message, turn, assistant, options, snippets, language):
    messages = [input_message] if input_message else []
    if assistant:
        messages.append({
            "role": "assistant", "native": assistant,
            "english": turn.next_question or turn.closing_message or turn.red_flag_alert.emergency_message,
            "slot_tag": turn.question_tag or (turn.touch_options[0].slot_tag if turn.touch_options else "closing"),
            "touch_options": options,
        })
    try:
        commit_kiosk_turn(
            session.session_id, messages, turn.state, session.patient_context.chief_complaint,
            turn.should_stop, snippets, expected_count=kiosk.get("turn_count"), language=language,
        )
    except Exception as exc:
        log_event("persistence.failed", level=logging.ERROR, exception_type=type(exc).__name__)
        raise PipelineError("persistence", "save_failed", "This interview turn could not be saved. Please try again.",
                            status_code=503, retryable=True) from None
    if session.phase == "DYNAMIC_VIKRITI":
        for message in messages:
            session.history.append(ConversationMessage(
                role=message["role"], content=message["english"], slot_tag=message.get("slot_tag"),
            ))
        session.clinical_state = turn.state
        session.last_result = turn
        save_session(session)


async def _save_urgent_review(patient_id, session_id, clinical):
    try:
        await save_pending_review(patient_id, session_id, clinical)
    except PipelineError:
        log_event("history.urgent_summary_save_failed", level=logging.WARNING)


async def _interview_events(kiosk, audio, text, option, hospital_type, language, max_turns, hint,
                            *, wait_for_urgent_save=True):
    session = _session_from_kiosk(kiosk, hospital_type, language, max_turns, hint)
    session_id, patient_id = session.session_id, session.patient_context.patient_id
    state = kiosk.get("socrates_state") or {}
    if kiosk["status"] == "COMPLETED":
        if state.get("_visit"):
            review = visit_id(patient_id, session_id)
            urgent = state["_visit"].get("urgent")
            if urgent:
                yield {"event": "red_flag", "message": urgent["instructions"], "is_red_flag": True}
            if urgent and not wait_for_urgent_save:
                asyncio.create_task(_save_urgent_review(patient_id, session_id, state.get("_pending_review")))
                yield {"event": "done", "is_completed": True}
                return
            yield {"event": "saving_summary", "review_id": review}
            review = await save_pending_review(patient_id, session_id, state.get("_pending_review"))
            yield {"event": "done", "is_completed": True, "review_id": review}
        else:
            yield {"event": "done", "is_completed": True}
        return

    native, english = await _patient_input(audio, text, option, language, kiosk, session.phase)
    turn_number = 1 + sum(message.role == "patient" for message in session.history)
    yield {"event": "transcription", "session_id": session_id, "phase": session.phase,
           "turn_number": turn_number, "native": native, "english": english}

    static = _advance_ayurveda(session, english, option, language)
    if static:
        question_number = (1 + len(session.prakriti_answers) if session.phase == "PRAKRITI"
                           else 13 + len(session.dashavidha_answers))
        async for chunk in stream_static_turn_sse(static, language=language):
            event = _decode_chunk(chunk)
            if event["event"] == "done":
                event.update(phase=session.phase, turn_number=question_number)
            yield event
        return

    history = [message.model_dump() for message in session.history]
    patient_message = None
    if english:
        history.append({"role": "patient", "content": english, "slot_tag": option})
        patient_message = {"role": "patient", "native": native, "english": english, "slot_tag": option}
    if not session.patient_context.chief_complaint and not opening_only(english):
        session.patient_context.chief_complaint = english

    snippets, records, guideline_titles = await _rag_context(session, english)
    turn = await get_next_dialogue_turn(
        session.patient_context, history, max_turns=max_turns, current_state=session.clinical_state,
        rag_context_snippets=snippets, patient_history_records=records,
    )
    state_event = {"event": "state_update", "phase": session.phase,
                   "clinical_state": _public_clinical_state(turn.state),
                   "covered_slots": turn.covered_slots, "missing_slots": turn.missing_slots}
    if session.phase == "DYNAMIC_SOCRATES" and turn.should_stop:
        alert = turn.red_flag_alert
        if alert:
            yield {"event": "red_flag", "message": alert.emergency_message, **alert.model_dump()}
        clinical = assemble_review(turn.state, history, turn.missing_slots, language)
        turn.state["_pending_review"] = clinical
        _persist_turn(kiosk, session, patient_message, turn,
                      turn.closing_message or alert.emergency_message, [], snippets, language)
        review = visit_id(patient_id, session_id)
        yield state_event
        if alert and not wait_for_urgent_save:
            asyncio.create_task(_save_urgent_review(patient_id, session_id, clinical))
            yield {"event": "done", "is_completed": True}
            return
        yield {"event": "saving_summary", "review_id": review}
        if alert:
            # Emergency instructions are already visible. Voice/translation failure must
            # not suppress the alert or prevent saving an urgent visit.
            try:
                message = alert.emergency_message
                if language != "en":
                    message = await sarvam_tts_service.translate_text_async(message, source_lang="en", target_lang=language)
                    yield {"event": "red_flag", "message": message, **alert.model_dump()}
                audio_data = await sarvam_tts_service.synthesize_speech_async(message, language=language)
                if audio_data:
                    yield {"event": "audio_chunk", "audio_base64": audio_data}
            except PipelineError:
                pass
        review = await save_pending_review(patient_id, session_id, clinical)
        if turn.closing_message:
            closing = turn.closing_message
            if language != "en":
                try:
                    closing = await sarvam_tts_service.translate_text_async(closing, source_lang="en", target_lang=language)
                except PipelineError:
                    pass
            yield {"event": "summary", "closing_message": closing, "english_text": turn.closing_message}
        yield {"event": "done", "is_completed": True, "review_id": review}
        return

    result = turn.model_dump()
    result["state"] = _public_clinical_state(turn.state)
    if session.phase == "DYNAMIC_SOCRATES":
        # Keep internal RAG and record tags off the wire.
        result["touch_options"] = [
            {**item, "slot_tag": None} for item in result["touch_options"]
        ]
    assistant, options, done = "", [], None
    async for chunk in stream_dynamic_turn_sse(result, language=language):
        event = _decode_chunk(chunk)
        kind = event["event"]
        if kind == "done":
            done = event
            continue
        if kind in {"text_chunk", "localized_text"}:
            assistant = event["text"]
        elif kind == "summary":
            assistant = event["closing_message"]
        elif kind == "touch_options":
            options = event["touch_options"]
        yield event

    _persist_turn(kiosk, session, patient_message, turn, assistant, options, snippets, language)
    if turn.should_stop:
        saved = await store_dialogue_summary_in_rag_async(
            patient_id, session_id, turn.clinical_summary or "Intake completed", turn.state,
        )
        if not saved:
            log_event("history.interview_summary_save_failed", level=logging.WARNING)
    if done:
        yield {**done, "phase": session.phase, "rag_context_used": guideline_titles}


def _require_interview(request, session_id, patient_id):
    kiosk = require_kiosk_session(request)
    if (session_id and session_id != kiosk["session_id"]) or (patient_id and patient_id != kiosk["patient"]["id"]):
        raise HTTPException(404, "This consultation is unavailable.")
    return kiosk


@router.post("/stream")
async def stream_interview_turn(
    request: Request,
    audio_file: Optional[UploadFile] = File(None),
    text_response: Optional[str] = Form(None),
    selected_option_id: Optional[str] = Form(None),
    session_id: Optional[str] = Form(None),
    patient_id: Optional[str] = Form(None),
    hospital_type: str = Form("allopathy"),
    language: str = Form("hi"),
    max_turns: int = Form(14, ge=1, le=30),
    chief_complaint_hint: Optional[str] = Form(None),
):
    kiosk = _require_interview(request, session_id, patient_id)

    async def stream():
        token = pipeline_session_id.set(kiosk["session_id"])
        try:
            async for event in _interview_events(
                kiosk, audio_file, text_response, selected_option_id, hospital_type,
                language, max_turns, chief_complaint_hint,
            ):
                yield await format_sse_event(event.pop("event"), event)
        except PipelineError as exc:
            yield await format_sse_event("error", exc.public())
        except Exception as exc:
            log_event("turn.failed", level=logging.ERROR, exception_type=type(exc).__name__)
            yield await format_sse_event("error", {
                "message": "This interview turn could not be completed. Please try again.",
                "retryable": True, "request_id": request_id.get(),
            })
        finally:
            pipeline_session_id.reset(token)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.post("/turn", response_model=InterviewTurnResponse)
async def process_interview_turn(
    request: Request,
    audio_file: Optional[UploadFile] = File(None),
    text_response: Optional[str] = Form(None),
    selected_option_id: Optional[str] = Form(None),
    session_id: Optional[str] = Form(None),
    patient_id: Optional[str] = Form(None),
    hospital_type: str = Form("allopathy"),
    language: str = Form("hi"),
    max_turns: int = Form(14, ge=1, le=30),
    chief_complaint_hint: Optional[str] = Form(None),
):
    kiosk = _require_interview(request, session_id, patient_id)
    data = InterviewTurnResponse(
        session_id=kiosk["session_id"], turn_number=1, patient_utterance=UtterancePair(native="", english=""),
    )
    token = pipeline_session_id.set(kiosk["session_id"])
    try:
        async for event in _interview_events(
            kiosk, audio_file, text_response, selected_option_id, hospital_type,
            language, max_turns, chief_complaint_hint, wait_for_urgent_save=False,
        ):
            kind = event["event"]
            if kind == "transcription":
                data.phase, data.turn_number = event["phase"], event["turn_number"]
                data.patient_utterance = UtterancePair(native=event["native"], english=event["english"])
            elif kind in {"text_chunk", "localized_text"}:
                data.next_question = UtterancePair(native=event["text"], english=event.get("english_text", event["text"]))
            elif kind == "touch_options":
                data.touch_options = [
                    TouchOptionResponse(
                        id=opt["id"], label=opt.get("english_label", opt["label"]),
                        label_native=opt["label"], value=opt["value"], slot_tag=opt.get("slot_tag"),
                    )
                    for opt in event["touch_options"]
                ]
            elif kind == "state_update":
                data.clinical_state = event["clinical_state"]
                data.covered_slots, data.missing_slots = event["covered_slots"], event["missing_slots"]
                if data.phase == "DYNAMIC_SOCRATES":
                    data.socrates_state = event["clinical_state"]
            elif kind == "red_flag":
                data.red_flag_alert = RedFlagAlert(
                    is_red_flag=True, severity=event.get("severity", "CRITICAL"),
                    category=event.get("category"), emergency_message=event["message"],
                )
            elif kind == "audio_chunk":
                data.audio_response = AudioResponse(audio_base64=event["audio_base64"], language=language)
            elif kind == "summary":
                closing = event["closing_message"]
                data.closing_message = UtterancePair(native=closing, english=event.get("english_text", closing))
                data.clinical_summary = event.get("clinical_summary")
                if event.get("closing_audio_base64"):
                    data.audio_response = AudioResponse(audio_base64=event["closing_audio_base64"], language=language)
            elif kind == "done":
                data.phase = event.get("phase", data.phase)
                data.turn_number = event.get("turn_number", data.turn_number)
                data.is_completed = event["is_completed"]
                data.review_id = event.get("review_id")
                data.rag_context_used = event.get("rag_context_used", [])
    except PipelineError as exc:
        if not data.red_flag_alert:
            raise
        data.is_completed = True
        data.summary_save_error = exc.public()["message"]
    finally:
        pipeline_session_id.reset(token)
    data.prakriti_result = cached.prakriti_result if (cached := get_session(kiosk["session_id"])) else None
    return data
