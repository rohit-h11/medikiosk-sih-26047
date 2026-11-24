from typing import Optional, List, Dict, Any
from fastapi import APIRouter, UploadFile, File, Form, HTTPException, status
from pydantic import BaseModel
from app.ai.asr import SarvamASRClient, local_whisper_service, sarvam_tts_service
from app.ai.asr.safety import ASRSafetyEvaluator
from app.config import settings
from app.core.pipeline import PipelineError

router = APIRouter(prefix="/audio", tags=["Audio & Speech Recognition"])
sarvam_asr = SarvamASRClient()


class TranscribeResponse(BaseModel):
    success: bool
    transcript: str
    translated_text: Optional[str] = None
    language: str
    target_language: Optional[str] = None
    is_mock: bool = False
    error: Optional[str] = None
    confidence_score: Optional[float] = None
    threshold: Optional[float] = None
    requires_retry: bool = False
    failure_reason: Optional[str] = None
    speak_again_prompt: Optional[str] = None



class LocalWhisperResponse(BaseModel):
    success: bool
    transcript: str
    detected_language: str
    language_probability: float
    duration: float
    segments: List[Dict[str, Any]] = []
    task: str
    error: Optional[str] = None


@router.post("/transcribe", response_model=TranscribeResponse)
async def transcribe_audio_endpoint(
    file: UploadFile = File(..., description="Audio file binary (.wav, .mp3, .webm, .flac)"),
    language: str = Form("hi", description="Source language ISO code ('hi', 'ta', 'te', 'mr', 'bn', 'en', etc.)"),
    target_language: Optional[str] = Form(None, description="Optional target language for simultaneous translation"),
    audio_format: Optional[str] = Form(None, description="Audio format ('wav', 'webm', 'mp3'). Auto-detected if omitted.")
):
    """Transcribes uploaded audio and optionally translates it using Sarvam."""
    if not file.filename:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded audio file must have a filename.")

    audio_bytes = await file.read()
    # Sanitize inputs (Swagger UI defaults optional fields to 'string')
    if language in ["string", "", "null", "none"]:
        language = "hi"
    if target_language in ["string", "", "null", "none"]:
        target_language = None
    if audio_format in ["string", "", "null", "none"]:
        audio_format = None

    filename = file.filename
    if audio_format and audio_format.lower() in {"wav", "webm", "mp3", "flac", "ogg"}:
        filename = f"recording.{audio_format.lower()}"

    final_language = language
    transcript = ""
    translated_text = None
    threshold = settings.ASR_CONFIDENCE_THRESHOLD
    try:
        result = await sarvam_asr.transcribe_async(
            audio_bytes=audio_bytes,
            filename=filename,
            language=language,
            translate_english=False,
        )
        transcript = result["transcript"]
        source_language = result.get("language_code") or language
        if source_language == "unknown":
            source_language = language
        final_language = source_language.split("-", 1)[0]
        safety = ASRSafetyEvaluator.evaluate(
            audio_bytes=audio_bytes,
            transcript=transcript,
            language_code=final_language,
            threshold=threshold,
        )
        if safety.passed and target_language:
            translated_text = await sarvam_tts_service.translate_text_async(
                transcript, source_lang=source_language, target_lang=target_language
            )
    except PipelineError as exc:
        return TranscribeResponse(
            success=False,
            transcript=transcript,
            language=final_language,
            target_language=target_language,
            error=exc.message,
            threshold=threshold,
            requires_retry=exc.retryable,
            failure_reason=exc.code,
            speak_again_prompt=ASRSafetyEvaluator.get_speak_again_prompt(language) if exc.status_code == 422 else None,
        )

    return TranscribeResponse(
        success=safety.passed,
        transcript=transcript,
        translated_text=translated_text,
        language=final_language,
        target_language=target_language,
        confidence_score=safety.confidence_score,
        threshold=safety.threshold,
        requires_retry=safety.requires_retry,
        failure_reason=safety.failure_reason,
        speak_again_prompt=safety.speak_again_prompt if safety.requires_retry else None,
    )


@router.post("/transcribe-local", response_model=LocalWhisperResponse)
async def transcribe_local_endpoint(
    file: UploadFile = File(..., description="Audio file binary (.wav, .mp3, .webm, .flac)"),
    language: Optional[str] = Form(None, description="Optional language ISO code ('hi', 'ta', 'te', 'en'). Leave EMPTY for AUTO-DETECTION!"),
    task: str = Form("transcribe", description="'transcribe' (native spoken language text) or 'translate' (translates directly to English)"),
    audio_format: Optional[str] = Form(None, description="Audio format ('wav', 'webm', 'mp3'). Auto-detected if omitted.")
):
    """
    Transcribes audio offline using local faster-whisper.
    AUTOMATICALLY DETECTS spoken language if language parameter is omitted!
    Supports 'translate' mode to output English clinical text directly.
    """
    if not file.filename:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded audio file must have a filename.")

    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded audio file is empty.")

    # Sanitize inputs (Swagger UI defaults optional fields to 'string')
    if language in ["string", "", "null", "none"]:
        language = None
    if audio_format in ["string", "", "null", "none"]:
        audio_format = None

    if not audio_format:
        ext = file.filename.split(".")[-1].lower()
        audio_format = ext if ext in ["wav", "webm", "mp3", "flac", "ogg"] else "wav"

    # Call local faster-whisper service
    result = local_whisper_service.transcribe_audio(
        audio_bytes=audio_bytes,
        language=language,
        task=task if task in ["transcribe", "translate"] else "transcribe",
        audio_format=audio_format
    )

    return LocalWhisperResponse(
        success=result["success"],
        transcript=result["transcript"],
        detected_language=result.get("detected_language", "unknown"),
        language_probability=result.get("language_probability", 0.0),
        duration=result.get("duration", 0.0),
        segments=result.get("segments", []),
        task=result.get("task", "transcribe"),
        error=result.get("error")
    )
