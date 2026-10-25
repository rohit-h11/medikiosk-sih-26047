import json

import pytest

from app.ai.dialogue.streaming_orchestrator import stream_dynamic_turn_sse
from app.ai.asr.sarvam_tts_client import sarvam_tts_service


@pytest.mark.asyncio
async def test_dynamic_stream_emits_answer_before_localization(monkeypatch):
    async def fake_translate_batch(texts, source_lang="en", target_lang="hi"):
        return [f"native:{text}" for text in texts]

    async def fake_tts(text, language="hi", **kwargs):
        return "audio"

    monkeypatch.setattr(sarvam_tts_service, "translate_batch_async", fake_translate_batch)
    monkeypatch.setattr(sarvam_tts_service, "synthesize_speech_async", fake_tts)

    events = []
    async for chunk in stream_dynamic_turn_sse(
        {
            "next_question": "How severe is it?",
            "touch_options": [
                {"id": "mild", "label": "Mild", "value": "mild", "slot_tag": "severity"},
                {"id": "severe", "label": "Severe", "value": "severe", "slot_tag": "severity"},
            ],
            "state": {},
            "should_stop": False,
        },
        language="hi",
    ):
        for line in chunk.splitlines():
            if line.startswith("data:"):
                events.append(json.loads(line[5:].strip())["event"])

    assert events.index("text_chunk") < events.index("localized_text")
    assert events.index("touch_options") < events.index("localized_text")
    assert events[-1] == "done"
