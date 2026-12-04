"""Persist and read one patient-facing consultation summary through the timeline store."""

import asyncio
import re
from datetime import datetime, timezone, timedelta

from app.ai.asr.sarvam_tts_client import sarvam_tts_service
from app.ai.dialogue.allopathy_interview import clean, message_text, opening_only
from app.ai.rag.history_quality import history_id
from app.ai.rag.retriever import store_dialogue_summary_in_rag_async
from app.core.pipeline import PipelineError
from app.db import get_supabase_client
from app.db.kiosk_db import clear_pending_review

SYMPTOM_LABELS = {
    "site": "Where you felt it",
    "onset": "When it began",
    "character": "How it felt",
    "radiation": "Whether it spread",
    "associations": "Other symptoms",
    "time_course": "How it changed over time",
    "exacerbating_relieving": "What made it better or worse",
    "severity": "How strong it felt",
}

REVIEW_LABELS = {
    "title": "Your visit summary", "today": "What you told us",
    "history": "Relevant past records", "unclear": "Still unclear", "details": "View details",
    "finish": "Finish and return to profile", "records": "Medical records",
    "empty_history": "No past record was identified as relevant to this visit.",
    "empty_unclear": "No additional gaps were noted during the interview.",
    "undated": "Date unavailable", "source": "View original record", "page": "Page",
    "asked": "We asked", "you_said": "You said", "saved": "Saved in your medical records",
    "concern": "What you wanted addressed", "urgent": "Urgent instructions",
    "missing_fields": "Details that were not established",
    "symptom_details": "Symptom details (SOCRATES)", "not_established": "Not established",
    "see_symptom_details": "See the symptom details below.",
    "prior_visit": "View earlier visit", "prior_statement": "You told us at that visit",
    "test_result": "Result in your records",
}

RECORD_TOPICS = {
    "prior_episode": "Earlier symptoms",
    "change_from_baseline": "Changes from your usual symptoms",
    "treatment": "Earlier treatment and your experience",
    "test": "Test and follow-up",
    "discrepancy": "A difference to clarify",
}


def visit_id(patient_id, session_id):
    return history_id(patient_id, "interview", session_id, "summary")


def assemble_review(state, history, missing_slots, language):
    visit = state["_visit"]
    reason = visit.get("reason")
    chart = {}
    sources = {}
    for fact in visit["chart_facts"]:
        source = fact["document_id"] or fact["record_ref"]
        sources[fact["record_ref"]] = source
        record = chart.setdefault(source, {"date": fact["date"], "findings": [], "replies": []})
        duplicate = next((prior for prior in record["findings"] if prior["text"] == fact["text"]), None)
        if duplicate is None:
            record["findings"].append(fact)
        elif fact["page"] and not duplicate["page"]:
            duplicate.update(fact)
    for reply in visit["chart_replies"]:
        source = sources.get(reply["record_ref"])
        if source in chart:
            chart[source]["replies"].append(reply)

    # The transcript keeps exact English utterances and their position. When a
    # response needs context, the review can show the question next to it.
    chart_turns = {reply["turn"] for reply in visit["chart_replies"]}
    entries = []
    prior_question = None
    for turn, message in enumerate(history, start=1):
        text = message_text(message)
        if message["role"] == "assistant":
            prior_question = text
        elif text and not opening_only(text):
            entries.append({
                "text": text, "turn": turn, "question": prior_question,
                "show": turn not in chart_turns and text.casefold().strip(".! ") not in {
                    "no, that's all", "that's all", "that is all", "no, that is all", "please stop", "no",
                },
            })
    return {
        "version": 1, "language": language,
        "date": datetime.now(timezone(timedelta(hours=5, minutes=30))).date().isoformat(),
        "reason": reason, "concerns": visit["concerns"], "statements": entries,
        "past_records": list(chart.values()),
        "symptoms": [
            {"key": key, "label": label, "value": "; ".join(state[key]) if isinstance(state[key], list) else state[key],
             "turn": visit["symptom_turns"].get(key)}
            for key, label in SYMPTOM_LABELS.items() if state.get(key)
        ],
        "missing": [SYMPTOM_LABELS[key] for key in missing_slots],
        "unresolved": visit["unresolved"], "completion": visit["completion"], "urgent": visit["urgent"],
    }


def _display_fields(clinical):
    """The patient view uses the same texts and findings as the stored history."""
    statements = []
    for row in clinical["statements"]:
        if row["show"] and (not clinical["reason"] or row["turn"] != clinical["reason"]["turn"]):
            question = row["question"] if len(row["text"].split()) <= 4 else None
            statements.append({"text": row["text"], "question": question})
    return {
        "labels": REVIEW_LABELS,
        "reason": (clinical["reason"] or {}).get("text"),
        "concerns": [
            row["text"] for row in clinical["concerns"]
            if row["text"] != (clinical["reason"] or {}).get("text")
        ],
        "statements": statements,
        "story": [
            item["value"] for item in clinical["symptoms"] if item["key"] in {"site", "time_course", "character"}
            and item["value"].casefold() not in {"patient unsure", "not applicable"}
        ],
        "past_records": [{
            "date": item["date"],
            "topic": RECORD_TOPICS.get(item["findings"][0]["relevance"]),
            "findings": [{key: fact.get(key) for key in ("text", "document_id", "page", "prior_visit_id")}
                         for fact in item["findings"]],
            "replies": [{
                "question": reply["question"], "answer": reply["answer"],
                "test_result": {key: result.get(key) for key in ("text", "date", "document_id", "page")}
                if (result := reply.get("test_result")) else None,
            } for reply in item["replies"]],
        } for item in clinical["past_records"]],
        "symptoms": [{key: item[key] for key in ("label", "value")} for item in clinical["symptoms"]],
        "missing": clinical["missing"], "unresolved": clinical["unresolved"],
        "urgent": clinical["urgent"]["instructions"] if clinical["urgent"] else None,
    }


async def localize_review(clinical):
    view = _display_fields(clinical)
    language = clinical["language"]
    if language == "en":
        return view
    strings = {}

    def localizable(node, key=None):
        if isinstance(node, dict):
            return {name: localizable(value, name) for name, value in node.items()}
        if isinstance(node, list):
            return [localizable(value, key) for value in node]
        if isinstance(node, str) and node and key not in {"date", "document_id", "page", "prior_visit_id"}:
            strings.setdefault(node, None)
            return (node,)
        return node

    template = localizable(view)
    batch = []
    batches = []
    length = 0
    for item in strings:
        if batch and length + len(item) > 650:
            batches.append(batch)
            batch, length = [], 0
        batch.append(item)
        length += len(item) + 5
    if batch:
        batches.append(batch)

    for batch in batches:
        texts = await sarvam_tts_service.translate_batch_async(batch, source_lang="en", target_lang=language)
        for original, translated in zip(batch, texts, strict=True):
            strings[original] = translated

    def restore(node):
        if isinstance(node, dict):
            return {key: restore(value) for key, value in node.items()}
        if isinstance(node, list):
            return [restore(value) for value in node]
        if isinstance(node, tuple):
            return strings[node[0]]
        return node

    return restore(template)


def load_saved_review(patient_id, review_id):
    rows = get_supabase_client().table("patient_structured_vectors").select(
        "id,content,metadata,encounter_date,created_at"
    ).eq("patient_id", patient_id).eq("id", review_id).eq(
        "category", "clinical_interview"
    ).limit(1).execute().data
    if not rows:
        return None
    row = rows[0]
    if (row.get("metadata") or {}).get("type") != "interview_summary":
        return None
    return row


def review_payload(row):
    metadata = row.get("metadata") or {}
    clinical = metadata.get("visit_review")
    date = row.get("encounter_date") or str(row.get("created_at") or "")[:10]
    view = metadata.get("patient_review")
    if clinical and view:
        # Reuse the saved translations, including for reviews saved before the
        # symptom details showed every SOCRATES dimension as a row.
        answered = {
            item["key"]: localized
            for item, localized in zip(clinical["symptoms"], view["symptoms"])
        }
        unanswered = dict(zip(clinical["missing"], view["missing"]))
        details = [
            answered[key] if key in answered else {"label": unanswered.get(label, label), "value": None}
            for key, label in SYMPTOM_LABELS.items()
        ]
        return {"date": clinical["date"], "language": clinical["language"], "view": {**view, "symptom_details": details}}
    return {"date": date, "language": "en", "legacy": re.sub(r"^\[[^\]]*\]\s*", "", row["content"])}


def _timeline_text(clinical):
    lines = [row["text"] for row in clinical["statements"] if row["show"]]
    for record in clinical["past_records"]:
        date = record["date"] or "Date unavailable"
        lines.extend(f"Past record ({date}): {finding['text']}" for finding in record["findings"])
        lines.extend(f"Asked: {reply['question']} Answer: {reply['answer']}" for reply in record["replies"])
        for reply in record["replies"]:
            if result := reply.get("test_result"):
                lines.append(f"Test report ({result['date'] or 'Date unavailable'}): {result['text']}")
    return "\n".join(lines) or "Patient interview ended."


async def save_pending_review(patient_id, session_id, clinical):
    review_id = visit_id(patient_id, session_id)
    try:
        if not await asyncio.to_thread(load_saved_review, patient_id, review_id):
            if not clinical:
                return None
            view = await localize_review(clinical)
            saved = await store_dialogue_summary_in_rag_async(
                patient_id, session_id, _timeline_text(clinical),
                {item["key"]: item["value"] for item in clinical["symptoms"]},
                clinical["date"], review_metadata={"visit_review": clinical, "patient_review": view},
            )
            if not saved:
                raise RuntimeError("Timeline write failed")
    except Exception:
        raise PipelineError("persistence", "summary_save_failed",
                            "Your visit summary could not be saved. Please try saving it again.",
                            status_code=503, retryable=True) from None
    try:
        clear_pending_review(patient_id, session_id)
    except Exception:
        # The idempotent timeline write remains authoritative after a lost local update.
        pass
    return review_id
