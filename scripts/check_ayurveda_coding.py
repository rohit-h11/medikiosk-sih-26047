"""Read-only live retrieval + configured-model completion smoke test."""
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ["HF_HUB_OFFLINE"] = "1"

from app.ai.rag import retriever, namaste
from app.ai.dialogue.dialogue_manager import get_next_dialogue_turn
from app.ai.dialogue.models import PatientContext


async def main():
    from sentence_transformers import SentenceTransformer
    retriever._embedding_model = SentenceTransformer("BAAI/bge-small-en-v1.5", local_files_only=True)
    guidelines, history = await retriever.retrieve_dual_context_async(
        "PAT-CODING-SMOKE-NO-RECORDS", "sour belching and burning after meals", "ayurveda")
    assert guidelines and all(row["category"] != "morbidity_code" for row in guidelines)
    assert not history
    result = await get_next_dialogue_turn(
        PatientContext(patient_id="PAT-CODING-SMOKE-NO-RECORDS", hospital_type="ayurveda", chief_complaint="Sour belching and upper abdominal burning after meals"),
        [{"role": "patient", "content": "My clinician previously called this amlapitta. For two weeks I have sour belching and burning after spicy meals."},
         {"role": "assistant", "content": "Before I finalize your summary for the attending Vaidya, is there any other symptom or concern you want to mention?"},
         {"role": "patient", "content": "No, that is all. Please finish the summary."}],
        current_state={"vikriti_dosha": "Reported burning and sour belching", "agni_state": "Irregular appetite", "ama_state": "Patient reports no tongue coating", "nidra_pattern": "Patient reports normal sleep", "koshtha": "Normal daily bowel movement", "ahara_vihara_triggers": ["spicy meals"]},
        rag_context_snippets=[r["content"][:300] for r in guidelines])
    assert result.should_stop and result.clinical_summary
    mapping = result.state["namaste_assignment"]
    assert mapping["code"] is None or mapping["code"] in namaste.verified_rows()
    assert mapping["code"] == "SM39(EB-4)", "General Amlapitta must not be upgraded to an unsupported subtype"
    assert mapping["diagnostic_status"] == "provisional_pending_clinician_review"
    assert "NAMASTE" in result.clinical_summary
    report = {"guideline_categories": [r["category"] for r in guidelines], "guideline_titles": [r["title"] for r in guidelines],
              "primary_impression": result.primary_impression, "assignment": mapping,
              "final_summary": result.clinical_summary, "passed": True,
              "scope": "Synthetic completion through Gemini and Supabase RPC using read-only reference data"}
    (ROOT / "reports/ayurveda-coding-live-validation.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
