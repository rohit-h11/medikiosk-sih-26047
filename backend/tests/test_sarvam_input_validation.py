import io
import json
import logging
import struct
import wave
from unittest.mock import AsyncMock

import pytest

from app.ai.asr import sarvam_asr_client as module
from app.core.pipeline import PipelineError


def recording(amplitude):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(struct.pack("<hh", amplitude, -amplitude) * 16000)
    return stream.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize("amplitude", [1, 50, 228])
async def test_quiet_valid_transcript_passes_without_probability(monkeypatch, caplog, amplitude):
    post = AsyncMock(return_value={"transcript": "मुझे पेट में बहुत ज़्यादा दर्द होता है।", "language_code": "hi-IN"})
    monkeypatch.setattr(module, "provider_post", post)
    client = module.SarvamASRClient(api_key="test-key")
    client.translate_to_english_async = AsyncMock(return_value="I have severe stomach pain.")
    with caplog.at_level(logging.INFO):
        result = await client.transcribe_async(recording(amplitude))
    assert result["safety"].passed
    assert result["english_transcript"] == "I have severe stomach pain."
    client.translate_to_english_async.assert_awaited_once()
    logs = [json.loads(r.message) for r in caplog.records if r.name == "medikiosk.pipeline"]
    assert logs[-1]["confidence_threshold_applied"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("audio", [b"", b"short", recording(0), recording(500)[:-10], b"RIFF" + b"x" * 100], ids=["empty", "short", "silent", "truncated", "malformed"])
async def test_unusable_audio_rejected_before_network(monkeypatch, audio):
    post = AsyncMock()
    monkeypatch.setattr(module, "provider_post", post)
    with pytest.raises(PipelineError) as error:
        await module.SarvamASRClient(api_key="test-key").transcribe_async(audio)
    assert error.value.code in {"unusable_audio", "silence_detected"}
    post.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("transcript,code", [(None, "invalid_transcript"), (123, "invalid_transcript"), (" ", "empty_transcription"), ("...", "empty_transcription"), ("pain pain pain pain pain", "repetitive_hallucination")])
async def test_unusable_transcripts_report_specific_errors(monkeypatch, transcript, code):
    monkeypatch.setattr(module, "provider_post", AsyncMock(return_value={"transcript": transcript}))
    with pytest.raises(PipelineError) as error:
        await module.SarvamASRClient(api_key="test-key").transcribe_async(recording(500))
    assert error.value.code == code


@pytest.mark.asyncio
async def test_sarvam_api_error_propagates(monkeypatch):
    monkeypatch.setattr(module, "provider_post", AsyncMock(side_effect=PipelineError("asr", "provider_error", "Sarvam failed.")))
    with pytest.raises(PipelineError) as error:
        await module.SarvamASRClient(api_key="test-key").transcribe_async(recording(500))
    assert error.value.code == "provider_error"
