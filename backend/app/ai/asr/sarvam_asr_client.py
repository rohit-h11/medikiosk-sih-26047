# backend/app/ai/asr/sarvam_asr_client.py
import httpx
from typing import Optional, Dict, Any
import logging
from mimetypes import guess_type
from app.config import settings
from app.ai.asr.safety import ASRSafetyEvaluator, ASRSafetyResult
from app.core.pipeline import PipelineError, log_event, provider_post

class SarvamASRClient:
    """
    Client for Sarvam AI Speech-to-Text (Saaras model) and Translation (Mayura model) APIs.
    Supports Hindi, Bengali, Gujarati, Kannada, Malayalam, Marathi, Odia, Punjabi, Tamil, Telugu, and Indian English.
    """
    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key or settings.SARVAM_API_KEY
        self.model = model or getattr(settings, "SARVAM_STT_MODEL", "saaras:v3")
        self.stt_url = "https://api.sarvam.ai/speech-to-text"
        self.translate_url = "https://api.sarvam.ai/translate"

    def _normalize_lang_code(self, lang: str) -> str:
        """Converts short ISO code ('hi') to Sarvam format ('hi-IN') or 'unknown' for auto."""
        mapping = {
            "hi": "hi-IN",
            "en": "en-IN",
            "mr": "mr-IN",
            "ta": "ta-IN",
            "te": "te-IN",
            "bn": "bn-IN",
            "gu": "gu-IN",
            "kn": "kn-IN",
            "ml": "ml-IN",
            "pa": "pa-IN",
            "od": "od-IN",
            "or": "od-IN",
            "as": "as-IN",
            "auto": "unknown",
            "unknown": "unknown"
        }
        return mapping.get(lang.lower(), lang if "-" in lang else f"{lang}-IN")

    def translate_to_english(self, text: str, source_language_code: str = "hi-IN") -> str:
        """Translates text to English using Sarvam's Mayura model."""
        if not text or not text.strip():
            return ""
        if source_language_code.lower().startswith("en"):
            return text

        headers = {
            "api-subscription-key": self.api_key,
            "Content-Type": "application/json",
            "User-Agent": "MediKiosk-Speech-Engine/1.0",
            "Accept": "application/json"
        }
        payload = {
            "input": text,
            "source_language_code": self._normalize_lang_code(source_language_code),
            "target_language_code": "en-IN",
            "speaker_gender": "Male",
            "mode": "formal",
            "model": "mayura:v1"
        }

        with httpx.Client(timeout=30.0, verify=True) as client:
            res = client.post(self.translate_url, headers=headers, json=payload)
            if res.status_code == 200:
                return res.json().get("translated_text", text)
            return text

    async def translate_to_english_async(self, text: str, source_language_code: str = "hi-IN") -> str:
        """Async version of translate_to_english."""
        if not text or not text.strip():
            return ""
        if source_language_code.lower().startswith("en"):
            return text

        headers = {
            "api-subscription-key": self.api_key,
            "Content-Type": "application/json",
            "User-Agent": "MediKiosk-Speech-Engine/1.0",
            "Accept": "application/json"
        }
        payload = {
            "input": text,
            "source_language_code": self._normalize_lang_code(source_language_code),
            "target_language_code": "en-IN",
            "speaker_gender": "Male",
            "mode": "formal",
            "model": "mayura:v1"
        }

        data = await provider_post("input_translation", "Sarvam", self.translate_url, headers=headers, json=payload)
        translated = data.get("translated_text")
        if not isinstance(translated, str) or not translated.strip():
            raise PipelineError("input_translation", "empty_translation", "Sarvam returned no English translation.")
        log_event("sarvam.input_translation", source_language=source_language_code,
                  content={"native": text, "english": translated})
        return translated

    async def transcribe_async(
        self,
        audio_bytes: bytes,
        filename: str = "audio.wav",
        language: str = "unknown",
        translate_english: bool = True,
        threshold: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        Async transcription + English translation + safety evaluation for FastAPI endpoints.
        """
        if not self.api_key:
            self.api_key = settings.SARVAM_API_KEY
            if not self.api_key:
                raise PipelineError("asr", "missing_api_key", "Sarvam API key is not configured.", status_code=503)

        acoustic = ASRSafetyEvaluator.analyze_acoustic_signal(audio_bytes)
        if acoustic.get("unusable") or acoustic.get("rms") == 0.0:
            reason = "unusable_audio" if acoustic.get("unusable") else "silence_detected"
            log_event("sarvam.input_rejected", level=logging.WARNING, code=reason, audio_bytes=len(audio_bytes), acoustic=acoustic)
            raise PipelineError("asr", reason, "The recording is empty, silent, or damaged. Please record again.", status_code=422, retryable=True)

        confidence_threshold = threshold if threshold is not None else getattr(settings, "ASR_CONFIDENCE_THRESHOLD", 0.65)
        lang_code = self._normalize_lang_code(language)
        headers = {
            "api-subscription-key": self.api_key,
            "User-Agent": "MediKiosk-Speech-Engine/1.0",
            "Accept": "application/json"
        }
        media_type = guess_type(filename)[0] or "application/octet-stream"
        files = {"file": (filename, audio_bytes, media_type)}
        data = {
            "model": self.model,
            "language_code": lang_code,
            "with_diarization": "false"
        }

        result = await provider_post("asr", "Sarvam", self.stt_url, headers=headers, files=files, data=data)
        raw_transcript = result.get("transcript")
        if not isinstance(raw_transcript, str):
            log_event("sarvam.invalid_response", level=logging.ERROR, code="invalid_transcript", transcript_type=type(raw_transcript).__name__)
            raise PipelineError("asr", "invalid_transcript", "Sarvam returned no valid transcript. Please try again.", retryable=True)
        raw_transcript = raw_transcript.strip()
        detected_lang = result.get("language_code", lang_code)
        language_prob = result.get("language_probability")
        request_id = result.get("request_id")

        # Run clinical safety evaluation against confidence threshold
        safety_result = ASRSafetyEvaluator.evaluate(
            audio_bytes=audio_bytes,
            transcript=raw_transcript,
            model_probability=language_prob,
            language_code=detected_lang,
            threshold=confidence_threshold,
            enforce_confidence_threshold=False
        )

        log_event("sarvam.transcription", model=self.model, language=detected_lang,
                  confidence=language_prob, provider_request_id=request_id,
                  safety_passed=safety_result.passed,
                  safety_failure_reason=safety_result.failure_reason,
                  diagnostic_score=safety_result.confidence_score,
                  confidence_threshold_applied=False,
                  safety_metrics=safety_result.metrics,
                  content={"transcript": raw_transcript})
        if not raw_transcript or not safety_result.passed:
            raise PipelineError("asr", safety_result.failure_reason or "empty_transcription", "Speech could not be understood reliably. Please speak again or type your answer.", status_code=422, retryable=True)
        english_transcript = raw_transcript
        if translate_english:
            src_lang = detected_lang if detected_lang != "unknown" else "hi-IN"
            english_transcript = await self.translate_to_english_async(raw_transcript, src_lang)

        return {
            "transcript": raw_transcript,
            "english_transcript": english_transcript,
            "language_code": detected_lang,
            "language_probability": language_prob,
            "request_id": request_id,
            "safety": safety_result
        }
