from app.ai.dialogue.allopathy_interview import _ending, immediate_alert
from app.ai.dialogue.protocols.allopathy import AllopathyProtocol
from app.ai.rag.retriever import _rank_guideline_candidates, build_patient_history_query
from app.api.v1.endpoints.interview import _patient_history_evidence, _public_clinical_state


def test_keyword_match_moves_stomach_guidance_ahead_of_nearest_cardiac_vector():
    rows = [
        {
            "chunk_id": "cardiac",
            "domain": "allopathy",
            "category": "treatment_protocol",
            "title": "Stable Angina — Red Flags",
            "content": "Cardiac symptom workflow",
            "symptom_triggers": ["chest pain", "angina"],
            "metadata": {},
            "similarity": 0.68,
        },
        {
            "chunk_id": "appendicitis",
            "domain": "allopathy",
            "category": "treatment_protocol",
            "title": "Appendicitis — source passage 1",
            "content": "Abdominal pain assessment",
            "symptom_triggers": ["abdominal pain", "stomach pain", "पेट दर्द"],
            "metadata": {"clinical_scope": "gastrointestinal", "workflow_id": "appendicitis"},
            "similarity": 0.43,
        },
    ]

    results = _rank_guideline_candidates("Complaint: stomach pain", rows, 5, 0.35)

    assert results
    assert results[0]["chunk_id"] == "appendicitis"
    assert results[0]["_lexical_score"] > 0
    assert results[0]["_hybrid_score"] > results[1]["_hybrid_score"]


def test_respiratory_keyword_query_prefers_respiratory_source():
    rows = [
        {
            "chunk_id": "gi",
            "category": "treatment_protocol",
            "title": "Constipation",
            "symptom_triggers": ["constipation", "कब्ज"],
            "metadata": {"clinical_scope": "gastrointestinal"},
            "similarity": 0.60,
        },
        {
            "chunk_id": "ari",
            "category": "treatment_protocol",
            "title": "Acute respiratory infection in adults",
            "symptom_triggers": ["cough", "cold", "खांसी", "जुकाम"],
            "metadata": {"clinical_scope": "respiratory", "workflow_id": "ari"},
            "similarity": 0.39,
        },
    ]

    results = _rank_guideline_candidates("Complaint: cough and cold", rows, 5, 0.35)

    assert results[0]["chunk_id"] == "ari"


def test_age_specific_guidance_is_not_returned_for_another_or_unknown_age():
    rows = [
        {
            "chunk_id": "child-pneumonia",
            "category": "treatment_protocol",
            "title": "Severe pneumonia in children",
            "symptom_triggers": ["cough", "cold"],
            "metadata": {"clinical_scope": "respiratory", "age_group": "children"},
            "similarity": 0.8,
        },
        {
            "chunk_id": "adult-ari",
            "category": "treatment_protocol",
            "title": "Acute respiratory infection in adults",
            "symptom_triggers": ["cough", "cold"],
            "metadata": {"clinical_scope": "respiratory", "age_group": "adults"},
            "similarity": 0.8,
        },
    ]

    adult_results = _rank_guideline_candidates("cough", rows, 5, 0.35, patient_age=32)
    unknown_age_results = _rank_guideline_candidates("cough", rows, 5, 0.35)

    assert [row["chunk_id"] for row in adult_results] == ["adult-ari"]
    assert unknown_age_results == []


def test_allopathy_protocol_tracks_all_eight_socrates_axes():
    assert AllopathyProtocol.target_slots == [
        "site", "onset", "character", "radiation", "associations",
        "time_course", "exacerbating_relieving", "severity",
    ]


def test_closure_detector_only_matches_explicit_end_of_interview():
    assert _ending("No, that's all", None)
    assert not _ending("No fever, but the pain continues", None)
    assert not _ending("That's all, except the pain goes to my back at night.", None)


def test_existing_red_flag_screen_still_stops_for_severe_breathing_difficulty():
    alert = immediate_alert("I am gasping and cannot breathe.")

    assert alert is not None
    assert alert.is_red_flag
    assert alert.category == "Respiratory Emergency"


def test_patient_history_query_stays_focused_on_complaint():
    assert build_patient_history_query("stomach pain", "It started after lunch") == "stomach pain"
    assert build_patient_history_query("unknown", "I have a cough") == "I have a cough"


def test_patient_history_evidence_deduplicates_chunks_by_document_and_preserves_date():
    rows = [
        {"id": "chunk-1", "document_id": "doc-1", "category": "prescription", "content": "[Patient: p | Document: Prescription]\n\nFirst chunk", "metadata": {"source_document": "rx.pdf"}, "encounter_date": "2026-10-27"},
        {"id": "chunk-2", "document_id": "doc-1", "category": "prescription", "content": "Duplicate document chunk", "metadata": {}},
    ]
    evidence = _patient_history_evidence(rows)

    assert len(evidence) == 1
    assert evidence[0]["record_ref"] == "doc-1"
    assert evidence[0]["content"].splitlines() == ["First chunk", "Duplicate document chunk"]
    assert evidence[0]["encounter_date"] == "2026-10-27"
    assert evidence[0]["source_document"] == "rx.pdf"


def test_patient_response_state_hides_internal_chart_excerpt():
    public_state = _public_clinical_state({
        "site": "stomach",
        "pending_patient_history_record": {"record_ref": "doc-1", "content": "private OCR excerpt"},
        "patient_history_clarifications": [{
            "record_ref": "doc-1", "patient_response": "Yes", "record": {"content": "private OCR excerpt"},
        }],
    })

    assert "pending_patient_history_record" not in public_state
    assert public_state["patient_history_clarifications"] == [{"record_ref": "doc-1", "patient_response": "Yes"}]
    assert "private OCR excerpt" not in str(public_state)
