from copy import deepcopy

from app.ai.freellmapi_client import chat_payload, strict_json_schema
from app.ai.dialogue.response_schema import response_model


def test_strict_json_schema_requires_all_nested_fields_without_defaults():
    original = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "default": "patient"},
            "details": {
                "type": "object",
                "properties": {"note": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None}},
                "required": [],
                "additionalProperties": True,
            },
        },
        "required": ["name"],
    }
    original_copy = deepcopy(original)

    schema = strict_json_schema(original)

    assert schema["required"] == ["name", "details"]
    assert schema["additionalProperties"] is False
    assert "default" not in schema["properties"]["name"]
    nested = schema["properties"]["details"]
    assert nested["required"] == ["note"]
    assert nested["additionalProperties"] is False
    assert "default" not in nested["properties"]["note"]
    assert original == original_copy


def test_interview_payload_uses_strict_json_schema_response_format(monkeypatch):
    monkeypatch.setattr("app.ai.freellmapi_client.settings.FREELLMAPI_INTERVIEW_MODEL", "auto:interview-json")
    model = response_model(["chief_complaint"], "allopathy")

    payload = chat_payload(
        "interview",
        "system",
        "user",
        max_tokens=128,
        response_schema=model.model_json_schema(),
        schema_name="clinical_interview_turn",
    )

    assert payload["model"] == "auto:interview-json"
    assert payload["response_format"]["type"] == "json_schema"
    assert payload["response_format"]["json_schema"]["strict"] is True
    assert payload["response_format"]["json_schema"]["name"] == "clinical_interview_turn"
