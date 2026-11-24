"""Live history smoke test; optional explicit deletion of existing test vectors.

Runs the real local embedder and Supabase RPC, without LLM calls. Synthetic
records are removed in finally. Existing uploads and document hashes are untouched.
"""
import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ["HF_HUB_OFFLINE"] = "1"
from app.ai.rag import inserter, retriever
from app.db import get_supabase_client


async def main(clear):
    client = get_supabase_client()
    report = {"time": datetime.now(timezone.utc).isoformat(), "cleared_existing": 0, "checks": []}
    if clear:
        existing = []
        offset = 0
        while True:
            batch = client.table("patient_structured_vectors").select("*").order("id").range(offset, offset + 999).execute().data
            existing.extend(batch)
            if len(batch) < 1000:
                break
            offset += 1000
        backup = ROOT / "reports" / ("test-history-backup-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ".json")
        backup.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        for offset in range(0, len(existing), 100):
            client.table("patient_structured_vectors").delete().in_("id", [r["id"] for r in existing[offset:offset+100]]).execute()
        report["cleared_existing"] = len(existing)
        report["backup"] = str(backup)
        assert not client.table("patient_structured_vectors").select("id").limit(1).execute().data, "History was not empty after cleanup"

    from sentence_transformers import SentenceTransformer
    retriever._embedding_model = SentenceTransformer("BAAI/bge-small-en-v1.5", local_files_only=True)
    patient = "PAT-HISTORY-SMOKE-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    try:
        chunks = [
            {"chunk_index": 0, "chunk_type": "clinical_summary", "content": "No specific diagnosis listed.\nChief Complaints: None recorded", "metadata": {"diagnoses": [], "chief_complaints": []}},
            {"chunk_index": 1, "chunk_type": "lab_reports", "content": "Laboratory report: HbA1c 8.2 percent; fasting blood glucose 168 mg/dL.", "metadata": {"lab_investigations": [{"test_name": "HbA1c", "observed_value": "8.2", "unit": "%"}]}},
        ]
        first = await inserter.ingest_extracted_document_async(patient, "lab_report", "2026-11-01", chunks, "smoke-lab")
        second = await inserter.ingest_extracted_document_async(patient, "lab_report", "2026-11-01", chunks, "smoke-lab")
        assert first == second == 1
        await inserter.ingest_extracted_document_async(patient, "radiology", "2026-11-01", [{"chunk_index": 0, "chunk_type": "lab_reports", "content": "Left knee X-ray: mild medial joint space narrowing. No fracture identified.", "metadata": {"lab_investigations": [{"test_name": "Left knee X-ray", "observed_value": "mild joint space narrowing; no fracture"}]}}], "smoke-xray")
        for text in ["Patient reports headaches.", "Patient reports recurrent migraine headaches with nausea and light sensitivity for three weeks."]:
            assert await retriever.store_dialogue_summary_in_rag_async(patient, "smoke-session", text, {}, "2026-11-01")
        rows = client.table("patient_structured_vectors").select("id,category,content").eq("patient_id", patient).execute().data
        assert len(rows) == 3, f"Expected three unique useful records, got {len(rows)}"
        assert not any("No specific diagnosis listed" in r["content"] for r in rows)
        report["checks"].append("Empty overview excluded; repeated document and updated session summary produce exactly three useful rows")
        report["retrieval"] = []
        for query, expected in [("What was the patient's HbA1c and fasting blood glucose result?", "HbA1c"), ("What did the left knee X-ray show?", "Left knee X-ray"), ("History of migraine headaches with nausea and light sensitivity", "three weeks")]:
            vector = await retriever.generate_embedding_async(query)
            matches = client.rpc("match_patient_history", {"p_patient_id": patient, "p_query_embedding": vector, "p_top_k": 3, "p_similarity_threshold": 0.35, "p_category": None, "p_use_recency": True}).execute().data
            assert matches and expected in matches[0]["content"], f"Wrong top result for {query}"
            report["retrieval"].append({"query": query, "top_category": matches[0]["category"], "similarity": matches[0]["similarity"], "top_content": matches[0]["content"]})
        other = client.rpc("match_patient_history", {"p_patient_id": patient + "-other", "p_query_embedding": vector, "p_top_k": 5, "p_similarity_threshold": 0.35, "p_use_recency": True}).execute().data
        assert other == []
        report["checks"].append("Unrelated patient retrieves no synthetic records")
    finally:
        client.table("patient_structured_vectors").delete().eq("patient_id", patient).execute()
        assert not client.table("patient_structured_vectors").select("id").eq("patient_id", patient).execute().data
    report["synthetic_records_removed"] = True
    report["remaining_history_rows"] = client.table("patient_structured_vectors").select("id", count="exact").limit(1).execute().count
    dest = ROOT / "reports" / "patient-history-validation.json"
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--clear-existing-test-history", action="store_true", help="Back up and delete ALL existing patient history vectors; only use for explicitly authorized test-data cleanup")
    args = parser.parse_args()
    asyncio.run(main(args.clear_existing_test_history))
