"""Server-scoped patient timeline, search, and document viewing."""
import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from app.ai.rag.history_quality import validate_embedding
from app.ai.rag.patient_history import HistoryQuery, interpret
from app.ai.rag.patient_history_demo import demo_history, sample_documents
from app.ai.rag.retriever import generate_embedding
from app.config import settings
from app.core.visit_review import load_saved_review, review_payload, save_pending_review, visit_id
from app.core.document_storage import generate_signed_document_url
from app.db import get_supabase_client
from app.core.kiosk_auth import require_kiosk_session

router = APIRouter(prefix="/patient/history", tags=["Patient history"])
logger = logging.getLogger(__name__)
PAGE_SIZE = 25

def require_patient(request: Request) -> str:
    session = require_kiosk_session(request)
    patient_id = (session.get("patient") or {}).get("id")
    if not isinstance(patient_id, str) or not patient_id.strip():
        raise HTTPException(403, "This kiosk profile is not linked to a medical history record.") from None
    # Patient identifiers are TEXT in the Supabase schema (e.g. PAT-ROHIT-01),
    # while each document's own id is a UUID.
    return patient_id.strip()


def summary(row):
    details = row.get("details") or {}
    tests = details.get("lab_investigations") or []
    tests = [t for t in tests if isinstance(t, dict)]
    test_title = (tests[0].get("test_name") or "") if len(tests) == 1 else ""
    label = {
        "tests": "Test report", "prescriptions": "Prescription", "other": "Medical document",
    }[row["kind"]]
    return {
        "id": str(row["id"]), "document_type": row["document_type"], "kind": row["kind"],
        "title": row.get("title") or test_title or (
            "Discharge summary" if row["document_type"] == "discharge_summary" else label
        ),
        "record_date": row.get("record_date"), "facility": row.get("facility"),
        "ocr_status": row.get("ocr_status"), "snippet": row.get("snippet"),
    }


def read_history(patient_id, phrase, filters, order, offset, mode):
    vector = None
    condition_vector = None
    notices = []
    filter_payload = filters.model_dump(mode="json", exclude_defaults=True)
    condition = str(filter_payload.get("condition") or "").strip()
    if condition:
        filter_payload["condition"] = condition
    else:
        filter_payload.pop("condition", None)

    def embed(text):
        result = generate_embedding(text)
        validate_embedding(result)
        return result

    if phrase:
        try:
            vector = embed(phrase)
        except (ValueError, RuntimeError, OSError):
            if mode == "vector":
                raise HTTPException(503, "Related-word search is unavailable.") from None
            notices.append("Related-word search is unavailable. Showing keyword matches.")

    if condition:
        try:
            # Reuse the query vector when both inputs are identical.
            condition_vector = (
                vector if vector is not None and phrase.casefold() == condition.casefold()
                else embed(condition)
            )
        except (ValueError, RuntimeError, OSError):
            notices.append("Related-word condition matching is unavailable. Matching diagnosis and OCR keywords only.")

    rpc_params = {
        "p_patient_id": patient_id, "p_query": phrase,
        "p_filters": filter_payload,
        "p_order": order, "p_offset": offset, "p_embedding": vector,
        "p_keywords": mode == "hybrid",
    }
    # Keep searches without a Condition filter compatible with a database that
    # has not yet received the forward migration.
    if condition:
        rpc_params["p_condition_embedding"] = condition_vector
    result = get_supabase_client().rpc("search_patient_documents", rpc_params).execute()
    if not isinstance(result.data, dict):
        raise RuntimeError("Unexpected history response")
    return result.data, " ".join(notices) or None


@router.post("/search")
def search_history(body: HistoryQuery, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    patient_id = None if body.demo else require_patient(request)
    phrase, filters, order, notes = interpret(body)
    if filters.start and filters.end and filters.start > filters.end:
        raise HTTPException(422, "Choose a start date before the end date.")
    try:
        if body.demo:
            result, notice = demo_history(phrase, filters, order, body.offset, body.mode)
        else:
            result, notice = read_history(patient_id, phrase, filters, order, body.offset, body.mode)
    except HTTPException:
        raise
    except Exception as error:
        logger.warning("History lookup failed (%s)", type(error).__name__)
        raise HTTPException(503, "Medical history is temporarily unavailable. Please try again.") from None
    rows = result["items"]
    return {
        "items": [summary(row) for row in rows[:PAGE_SIZE]],
        "years": result["years"], "next_offset": body.offset + PAGE_SIZE if len(rows) > PAGE_SIZE else None,
        "filters": filters, "term": phrase, "sort": order, "notices": notes + ([notice] if notice else []),
    }


@router.get("/documents/{document_id}")
def document(document_id: str, request: Request, response: Response, demo: bool = False):
    response.headers["Cache-Control"] = "no-store"
    file_url = None
    file_type = None
    original = False
    if demo:
        row = next((row for row in sample_documents() if row["id"] == document_id), None)
    else:
        patient_id = require_patient(request)
        try:
            doc_id = str(UUID(document_id))
        except ValueError:
            raise HTTPException(404, "Document not found.") from None
        try:
            client = get_supabase_client()
            rows = client.table("patient_history_documents").select("*").eq(
                "patient_id", patient_id
            ).eq("id", doc_id).limit(1).execute().data
            row = rows[0] if rows else None
            if row and row["storage_bucket"] == settings.STORAGE_BUCKET_DOCUMENTS:
                for key in ("file_path_raw", "file_path_processed"):
                    path = row.get(key)
                    if path and path.startswith(f"{patient_id}/") and ".." not in path.split("/"):
                        file_url = generate_signed_document_url(
                            path, expires_in_seconds=120, bucket_name=row["storage_bucket"], supabase_client=client,
                        )
                        if file_url:
                            original = key == "file_path_raw"
                            file_type = "pdf" if path.lower().endswith(".pdf") else "image"
                            break
        except Exception as error:
            logger.warning("History document lookup failed (%s)", type(error).__name__)
            raise HTTPException(503, "This document is temporarily unavailable.") from None
    if row is None:
        raise HTTPException(404, "Document not found.")
    details = row.get("details") or {}
    return {
        **summary(row), "medications": details.get("medications") or [],
        "tests": details.get("lab_investigations") or [], "diagnoses": details.get("diagnoses") or [],
        "file_url": file_url, "file_type": file_type, "original": original,
        "sample_text": row["ocr_text"] if demo else None,
        "clinical_summary": details.get("clinical_summary"),
    }


@router.get("/visits/{review_id}")
def get_visit_review(review_id: UUID, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    session = require_kiosk_session(request)
    patient_id = session["patient"]["id"]
    pending = (str(review_id) == visit_id(patient_id, session["session_id"])
               and session["socrates_state"].get("_pending_review"))
    try:
        row = load_saved_review(patient_id, str(review_id))
    except Exception:
        if not pending:
            raise HTTPException(503, "Your visit summary is temporarily unavailable.") from None
        row = None
    if row:
        return review_payload(row)
    if pending:
        raise HTTPException(409, "Your visit summary still needs to be saved.")
    raise HTTPException(404, "Visit summary not found.")


@router.post("/visits/{review_id}/save")
async def retry_visit_save(review_id: UUID, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    session = require_kiosk_session(request)
    patient_id = session["patient"]["id"]
    session_id = session["session_id"]
    if session["status"] != "COMPLETED" or str(review_id) != visit_id(patient_id, session_id):
        raise HTTPException(404, "Visit summary not found.")
    review = await save_pending_review(patient_id, session_id, session["socrates_state"].get("_pending_review"))
    if not review:
        raise HTTPException(404, "Visit summary not found.")
    return {"review_id": review}
