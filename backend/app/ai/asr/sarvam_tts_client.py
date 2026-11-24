"""Sarvam translation and speech; failures are explicit, never mock successes."""
import base64
from typing import Optional, Dict, Any, List
from app.config import settings
from app.core.pipeline import PipelineError, log_event, provider_post


class SarvamTTSClient:
    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key or settings.SARVAM_API_KEY
        self.tts_model = model or "bulbul:v3"
        self.tts_url = "https://api.sarvam.ai/text-to-speech"
        self.translate_url = "https://api.sarvam.ai/translate"

    @property
    def is_configured(self):
        return bool(self.api_key and self.api_key.strip() and not self.api_key.startswith("your-"))

    def _headers(self, stage):
        if not self.is_configured:
            raise PipelineError(stage, "missing_api_key", "Sarvam API key is not configured.", status_code=503)
        return {"api-subscription-key": self.api_key, "Content-Type": "application/json"}

    def _normalize_lang_code(self, lang: str) -> str:
        """Converts short ISO code ('hi') to Sarvam format ('hi-IN')."""
        if not lang or lang.lower() in ["unknown", "auto"]:
            return "hi-IN"
        lang_lower = lang.lower().strip()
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
            "or": "od-IN",
            "od": "od-IN",
            "as": "bn-IN", # Assamese fallback to Bengali phonetics if needed
        }
        if lang_lower in mapping:
            return mapping[lang_lower]
        return lang if "-" in lang else f"{lang}-IN"

    async def translate_text_async(self, text: str, source_lang: str = "en", target_lang: str = "hi") -> str:
        if not text or not text.strip():
            return ""
        source, target = self._normalize_lang_code(source_lang), self._normalize_lang_code(target_lang)
        if source == target:
            return text
        data = await provider_post("translation", "Sarvam", self.translate_url,
            headers=self._headers("translation"), json={
                "input": text, "source_language_code": source, "target_language_code": target,
                "speaker_gender": "Female", "mode": "formal", "model": "mayura:v1"})
        translated = data.get("translated_text")
        if not isinstance(translated, str) or not translated.strip():
            raise PipelineError("translation", "empty_translation", "Sarvam returned no translation.")
        log_event("sarvam.translation", source_language=source, target_language=target,
                  content={"input": text, "output": translated})
        return translated

    async def translate_batch_async(self, texts: List[str], source_lang: str = "en", target_lang: str = "hi") -> List[str]:
        if not texts:
            return []
        if self._normalize_lang_code(source_lang) == self._normalize_lang_code(target_lang):
            return texts
        translated = await self.translate_text_async("\n###\n".join(texts), source_lang, target_lang)
        parts = [part.strip() for part in translated.split("###")]
        if len(parts) != len(texts) or any(not part for part in parts):
            raise PipelineError("translation", "invalid_translation", "Sarvam returned an incomplete question/options translation.", retryable=True)
        return parts

    async def text_to_speech_async(self, text: str, language: str = "hi", speaker: str = "priya",
                                   sample_rate: int = 16000, pace: float = 1.0) -> Dict[str, Any]:
        if not text or not text.strip():
            raise PipelineError("tts", "empty_text", "There is no text to speak.")
        lang_code = self._normalize_lang_code(language)
        data = await provider_post("tts", "Sarvam", self.tts_url, headers=self._headers("tts"), json={
            "inputs": [text.strip()], "target_language_code": lang_code, "speaker": speaker,
            "pace": pace, "speech_sample_rate": sample_rate, "enable_preprocessing": True, "model": self.tts_model})
        try:
            encoded = data["audios"][0]
            decoded = base64.b64decode(encoded, validate=True)
            if not decoded:
                raise ValueError()
        except (KeyError, IndexError, TypeError, ValueError):
            raise PipelineError("tts", "empty_audio", "Sarvam returned no valid speech audio.") from None
        log_event("sarvam.speech", model=self.tts_model, language=lang_code, audio_bytes=len(decoded),
                  content={"text": text})
        return {"success": True, "audio_base64": encoded, "audio_bytes": decoded,
                "format": "wav", "sample_rate": sample_rate, "language_code": lang_code, "error": None}

    async def synthesize_speech_async(self, text: str, language: str = "hi", **kwargs) -> str:
        return (await self.text_to_speech_async(text, language=language, **kwargs))["audio_base64"]


sarvam_tts_service = SarvamTTSClient()
