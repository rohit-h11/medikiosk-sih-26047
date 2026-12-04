import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.ai.rag import namaste, retriever
from app.ai.dialogue import dialogue_manager
from app.ai.dialogue.models import PatientContext
from app.ai.dialogue.protocols.registry import get_protocol
from app.ai.dialogue.response_schema import response_model
from app.core.pipeline import PipelineError
from app import db


def closing_payload():
    return dict(should_stop=True, next_question=None, touch_options=[],
                state={**{k: [] if k == "ahara_vihara_triggers" else None for k in get_protocol("ayurveda").target_slots}, "provisional_namaste_code": None},
                covered_slots=[], missing_slots=[], primary_impression="amlapittam",
                provisional_differentials=[], clinical_summary=None, closing_message="Thank you.",
                is_red_flag=False, red_flag_details=None, reasoning="Interview complete")


def test_name_normalization_preserves_devanagari():
    assert namaste.normalize("कला") != namaste.normalize("काली")
    assert namaste.normalize("āmlapittam") == "amlapittam"


@pytest.mark.asyncio
async def test_source_exact_and_missing_condition():
    llm = AsyncMock()
    mapping = await namaste.resolve_namaste("amlapittam", {}, llm)
    assert mapping["code"] == "SM39(EB-4)"
    assert mapping["source_row"]
    assert "AYU-2126" not in namaste.verified_rows()
    assert "AYU" not in namaste.verified_rows()
    assert (await namaste.resolve_namaste(None, {}, llm))["code"] is None
    llm.assert_not_awaited()


@pytest.mark.asyncio
async def test_general_name_does_not_assign_more_specific_subtype():
    result = await namaste.resolve_namaste("Amlapitta (Pitta aggravated digestion)", {}, AsyncMock())
    assert result["code"] == "SM39(EB-4)"
    assert namaste.unsupported_dosha_subtype(namaste.verified_rows()["EB-4.6"], "Amlapitta (Pitta aggravated digestion)")


@pytest.mark.asyncio
@pytest.mark.parametrize("selected", [None, "SM39(EB-4)", "AYU-2126"])
async def test_candidate_selection_is_verified(monkeypatch, selected):
    monkeypatch.setattr(retriever, "generate_embedding_async", AsyncMock(return_value=[0.1]*384))
    calls = []
    def rpc(name, params):
        calls.append(params)
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=[
            {"metadata": {"morbidity_code": "SM39(EB-4)"}},
            {"metadata": {"morbidity_code": "AYU-2126"}}]))
    monkeypatch.setattr(db, "get_supabase_client", lambda: SimpleNamespace(rpc=rpc))
    llm = AsyncMock(return_value={"code": selected, "reason": "Candidate assessment"})
    if selected == "AYU-2126":
        with pytest.raises(PipelineError) as error:
            await namaste.resolve_namaste("Possible amlapitta", {}, llm)
        assert error.value.code == "unverified_code"
    else:
        result = await namaste.resolve_namaste("Possible amlapitta", {}, llm)
        assert result["code"] == selected
    assert calls[0]["p_category"] == "morbidity_code"
    candidates = json.loads(llm.call_args.args[1])["verified_candidates"]
    assert [r["code"] for r in candidates] == ["SM39(EB-4)"]


@pytest.mark.asyncio
async def test_ambiguous_exact_name_stays_unresolved(monkeypatch):
    monkeypatch.setattr(namaste, "verified_rows", lambda: {"X1": {"names": ["same name"]}, "X2": {"names": ["same name"]}})
    result = await namaste.resolve_namaste("same name", {}, AsyncMock())
    assert result["code"] is None


@pytest.mark.asyncio
async def test_summary_generated_after_verified_mapping(monkeypatch):
    calls = []
    async def llm(system, user, schema):
        calls.append((system, user))
        if len(calls) == 1:
            assert "| Code:" not in system
            return closing_payload()
        evidence = json.loads(user)
        assert evidence["verified_code_assignment"]["status"] == "verified_mapping"
        assert "code" not in evidence["verified_code_assignment"]
        return {"clinical_summary": "Working impression: amlapitta; requires clinician assessment.", "closing_message": "Please see the clinician."}
    monkeypatch.setattr(dialogue_manager, "call_dialogue_llm", llm)
    result = await dialogue_manager.get_next_dialogue_turn(PatientContext(hospital_type="ayurveda"), [],
        current_state={"provisional_namaste_code": "FAKE"}, rag_context_snippets=["[AYURVEDA GUIDELINE: fake | Code: FAKE] bad", "Valid guideline"])
    assert len(calls) == 2
    assert result.state["provisional_namaste_code"] == "SM39(EB-4)"
    assert "SM39(EB-4)" in result.clinical_summary
    assert "provisional" in result.clinical_summary


def test_interview_schema_cannot_generate_code_or_summary():
    schema = response_model(get_protocol("ayurveda").target_slots, "ayurveda")
    payload = closing_payload()
    schema.model_validate(payload)
    payload["state"]["provisional_namaste_code"] = "SM39(EB-4)"
    with pytest.raises(ValueError):
        schema.model_validate(payload)
    payload["state"]["provisional_namaste_code"] = None
    payload["clinical_summary"] = "Premature summary"
    with pytest.raises(ValueError):
        schema.model_validate(payload)


@pytest.mark.asyncio
async def test_interview_retrieval_filters_out_codes(monkeypatch):
    monkeypatch.setattr(retriever, "get_embedding_model", lambda: SimpleNamespace(encode=lambda *a, **k: [0.1]*384))
    monkeypatch.setattr(retriever, "_guidelines_rpc_available", None)
    calls = []

    def rpc(name, params):
        calls.append((name, params))
        rows = [] if name == "match_patient_history_hybrid" else [
            {"id": category, "category": category, "domain": "ayurveda", "title": category, "similarity": 0.8}
            for category in ("treatment_protocol", "diagnostic_criteria", "morbidity_code")
        ]
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=rows))

    monkeypatch.setattr(retriever, "get_supabase_client", lambda: SimpleNamespace(rpc=rpc))
    guidelines, _ = await retriever.retrieve_dual_context_async("p", "symptoms", "ayurveda")
    assert {row["category"] for row in guidelines} == {"treatment_protocol", "diagnostic_criteria"}
    assert ("match_patient_history_hybrid", "p") in [(name, params.get("p_patient_id")) for name, params in calls]


@pytest.mark.asyncio
async def test_lookup_failure_is_not_no_match(monkeypatch):
    monkeypatch.setattr(retriever, "generate_embedding_async", AsyncMock(side_effect=OSError("unavailable")))
    with pytest.raises(PipelineError) as error:
        await namaste.resolve_namaste("Unmatched wording", {}, AsyncMock())
    assert error.value.stage == "coding"
    assert error.value.code == "lookup_failed"


@pytest.mark.asyncio
async def test_continuing_turn_does_not_lookup_codes(monkeypatch):
    payload = closing_payload()
    payload.update(should_stop=False, next_question="When did this start?",
                   touch_options=[{"id": "today", "label": "Today", "value": "Today", "slot_tag": None}])
    lookup = AsyncMock()
    monkeypatch.setattr(dialogue_manager, "resolve_namaste", lookup)
    monkeypatch.setattr(dialogue_manager, "call_dialogue_llm", AsyncMock(return_value=payload))
    result = await dialogue_manager.get_next_dialogue_turn(PatientContext(hospital_type="ayurveda"), [])
    assert not result.should_stop
    assert result.state["provisional_namaste_code"] is None
    lookup.assert_not_awaited()


@pytest.mark.asyncio
async def test_final_summary_failure_propagates(monkeypatch):
    monkeypatch.setattr(dialogue_manager, "call_dialogue_llm", AsyncMock(side_effect=[
        closing_payload(), PipelineError("llm", "rate_limited", "Rate limited", retryable=True)]))
    with pytest.raises(PipelineError) as error:
        await dialogue_manager.get_next_dialogue_turn(PatientContext(hospital_type="ayurveda"), [])
    assert error.value.code == "rate_limited"
    assert dialogue_manager.call_dialogue_llm.await_count == 2  # Planning + one failed summary; no retry.


@pytest.mark.asyncio
async def test_empty_candidate_search_leaves_code_unassigned(monkeypatch):
    monkeypatch.setattr(retriever, "generate_embedding_async", AsyncMock(return_value=[0.1]*384))
    monkeypatch.setattr(db, "get_supabase_client", lambda: SimpleNamespace(rpc=lambda *a: SimpleNamespace(execute=lambda: SimpleNamespace(data=[]))))
    llm = AsyncMock()
    result = await namaste.resolve_namaste("Unsupported condition wording", {}, llm)
    assert result["code"] is None
    llm.assert_not_awaited()


@pytest.mark.asyncio
async def test_summary_cannot_add_its_own_code(monkeypatch):
    monkeypatch.setattr(dialogue_manager, "call_dialogue_llm", AsyncMock(side_effect=[
        closing_payload(), {"clinical_summary": "NAMASTE code: FAKE-123", "closing_message": "Done"}]))
    with pytest.raises(PipelineError) as error:
        await dialogue_manager.get_next_dialogue_turn(PatientContext(hospital_type="ayurveda"), [])
    assert error.value.code == "unverified_summary_code"
