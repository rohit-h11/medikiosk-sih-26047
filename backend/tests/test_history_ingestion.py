import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.ai.rag import inserter, retriever
from app.ai.rag.history_quality import useful_chunk, history_id


class MemoryDB:
    def __init__(self):
        self.rows = {}

    def table(self, name):
        assert name == "patient_structured_vectors"
        return self

    def upsert(self, rows, on_conflict):
        assert on_conflict == "id"
        for row in rows if isinstance(rows, list) else [rows]:
            self.rows[row["id"]] = row
        return self

    def execute(self):
        return SimpleNamespace(data=list(self.rows.values()))


@pytest.fixture
def db(monkeypatch):
    db = MemoryDB()
    monkeypatch.setattr(inserter, "get_supabase_client", lambda: db)
    monkeypatch.setattr(retriever, "get_supabase_client", lambda: db)
    monkeypatch.setattr(inserter, "generate_embeddings_batch_async", AsyncMock(side_effect=lambda texts: [[1.0] + [0.0]*383 for _ in texts]))
    monkeypatch.setattr(retriever, "generate_embedding_async", AsyncMock(return_value=[1.0] + [0.0]*383))
    return db


def medication(text="Metformin 500 mg", index=1):
    return {"chunk_type": "medications", "chunk_index": index, "content": text,
            "metadata": {"medications": [{"name": text}], "patient_id": "wrong-patient"}}


@pytest.mark.asyncio
async def test_empty_ocr_never_embedded(db):
    chunks = [
        {"chunk_type": "clinical_summary", "content": "Document Date: Unknown Date\nDiagnoses:\nNo specific diagnosis listed.\nChief Complaints: None recorded", "metadata": {"diagnoses": [], "chief_complaints": []}},
        {"chunk_type": "ayurvedic_assessment", "content": "Ayurvedic Clinical Assessment (Unknown Date):\nPrakriti: N/A\nAgni: N/A", "metadata": {"ayurvedic_assessment": {"agni": None, "prakriti": None}}},
    ]
    assert await inserter.ingest_extracted_document_async("p", "printed", None, chunks, "doc") == 0
    inserter.generate_embeddings_batch_async.assert_not_awaited()
    assert not db.rows


@pytest.mark.parametrize("text", ["No known drug allergies", "No fever", "Glucose: 0", "HbA1c: 8.2%"])
def test_meaningful_negative_and_results_survive(text):
    assert useful_chunk({"chunk_type": "clinical_fact", "content": text})


def test_legacy_placeholder_sections_skipped():
    assert not useful_chunk({"chunk_type": "ayurvedic_assessment", "content": "Ayurvedic Clinical Assessment (Unknown Date):\nPrakriti: N/A\nAgni: N/A"})


@pytest.mark.asyncio
async def test_retries_updates_and_patient_isolation(db):
    async def save(text="Metformin 500 mg", patient="p", document="doc"):
        return await inserter.ingest_extracted_document_async(patient, "prescription", "2026-11-02", [medication(text)], document)
    await asyncio.gather(save(), save())
    assert len(db.rows) == 1
    await save("Metformin 850 mg")
    assert len(db.rows) == 1
    row = next(iter(db.rows.values()))
    assert "850" in row["content"]
    assert row["patient_id"] == row["metadata"]["patient_id"] == "p"
    await save(patient="other")
    await save(document="new-encounter")
    assert len(db.rows) == 3


@pytest.mark.asyncio
async def test_summary_one_per_session(db):
    assert await retriever.store_dialogue_summary_in_rag_async("p", "s", "Patient reports back pain", {})
    assert await retriever.store_dialogue_summary_in_rag_async("p", "s", "Patient reports back pain for two days", {})
    assert len(db.rows) == 1
    assert "two days" in next(iter(db.rows.values()))["content"]
    assert await retriever.store_dialogue_summary_in_rag_async("p", "s2", "Patient reports back pain", {})
    assert len(db.rows) == 2
    assert not await retriever.store_dialogue_summary_in_rag_async("p", "s3", "Intake completed", {})


@pytest.mark.asyncio
async def test_invalid_embedding_not_saved(db, monkeypatch):
    monkeypatch.setattr(inserter, "generate_embeddings_batch_async", AsyncMock(return_value=[[0.0]*384]))
    with pytest.raises(ValueError, match="nonzero"):
        await inserter.ingest_extracted_document_async("p", "prescription", None, [medication()], "doc")
    assert not db.rows
    monkeypatch.setattr(retriever, "generate_embedding_async", AsyncMock(return_value=[float("nan")]*384))
    assert not await retriever.store_dialogue_summary_in_rag_async("p", "s", "Patient reports headache", {})
    assert not db.rows


@pytest.mark.asyncio
async def test_failed_ocr_not_saved(db):
    with pytest.raises(ValueError, match="unsuccessful"):
        await inserter.ingest_ocr_payload_async({"success": False, "extracted_data": {}, "rag_chunks": [medication()]}, "p", "doc")
    assert not db.rows


def test_identity_separates_document_and_summary():
    assert history_id("p", "document", "s", "summary") != history_id("p", "interview", "s", "summary")
