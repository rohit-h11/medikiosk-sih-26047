import json
import logging

from app.config import settings
from app.core.pipeline import PipelineConsoleFormatter


def test_pretty_log_decodes_unicode_and_multiline_content(monkeypatch):
    monkeypatch.setattr(settings, "DIALOGUE_LOG_FORMAT", "pretty")
    payload = {"event": "sarvam.transcription", "request_id": "trace-1",
               "content": {"transcript": "मुझे दर्द है।", "records": ["line one\nline two"]}}
    record = logging.LogRecord("medikiosk.pipeline", logging.INFO, "", 0, json.dumps(payload), (), None)
    output = PipelineConsoleFormatter().format(record)
    assert "मुझे दर्द है।" in output
    assert "trace-1" in output
    assert "line one\n" in output
    assert "\\u" not in output


def test_json_format_preserves_structured_record(monkeypatch):
    monkeypatch.setattr(settings, "DIALOGUE_LOG_FORMAT", "json")
    payload = {"event": "rag.source", "count": 0}
    record = logging.LogRecord("medikiosk.pipeline", logging.INFO, "", 0, json.dumps(payload), (), None)
    assert json.loads(PipelineConsoleFormatter().format(record)) == payload
