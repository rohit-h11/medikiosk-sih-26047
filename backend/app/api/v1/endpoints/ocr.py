"""
MediKiosk — Document Ingestion & Multimodal Vision LLM Digitization Endpoint.
Single unified endpoint for direct WebP upload, SHA-256 + Perceptual dHash deduplication,
quality triage, FreeLLMAPI vision OCR, in-memory thumbnailing, Supabase Storage archiving,
and pgvector RAG ingestion.
"""

import asyncio
import uuid
import logging
from typing import Optional, Dict, Any, List
from fastapi import APIRouter, UploadFile, File, Form, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.db import get_supabase_client
from app.core.document_storage import DEFAULT_BUCKET
from app.core.kiosk_auth import require_kiosk_session
from app.ai.ocr import (
    extract_document_data,
    generate_thumbnail_webp,
    ndarray_to_webp
)
import numpy as np
from app.ai.ocr.pre_ingestion_gate import (
    compute_sha256,
    compute_dual_perceptual_hashes,
    is_perceptual_duplicate,
    check_existing_duplicates
)
from app.ai.rag.inserter import ingest_ocr_payload_async
from app.ai.rag.history_quality import history_id

logger = logging.getLogger("medikiosk.api.ocr")
router = APIRouter(prefix="/ocr", tags=["Document Ingestion & Vision OCR"])


class ProcessDocResponse(BaseModel):
    status: str = Field(..., description="'completed' | 'quality_rejected' | 'failed'")
    retake_required: bool = Field(default=False, description="True if image is too blurry, dark, or glared")
    quality_score: Optional[float] = Field(default=None, description="0.0 to 100.0 legibility score")
    quality_reasons: List[str] = Field(default_factory=list, description="Reasons for quality assessment or retake")
    doc_id: Optional[str] = None
    patient_id: Optional[str] = None
    file_path: Optional[str] = Field(default=None, description="Supabase storage path to 2048px Master WebP")
    file_path_thumb: Optional[str] = Field(default=None, description="Supabase storage path to 300px Thumbnail WebP")
    is_duplicate: bool = Field(default=False, description="True if exact document or visual duplicate was previously processed")
    duplicate_type: Optional[str] = Field(default=None, description="'EXACT_SHA256' | 'VISUAL_DHASH' | 'VISUAL_PHASH' | None")
    extracted_data: Optional[Dict[str, Any]] = Field(default=None, description="Structured clinical medical JSON")
    message: Optional[str] = None


# Global in-memory fast triage cache to prevent re-processing identical uploads in same session
_patient_doc_cache: Dict[str, List[Dict[str, Any]]] = {}


@router.post(
    "/process-document",
    response_model=ProcessDocResponse,
    summary="Scan and save a document to the patient's records",
    status_code=status.HTTP_200_OK
)
@router.post("/process", response_model=ProcessDocResponse, status_code=status.HTTP_200_OK)
async def upload_document(
    request: Request,
    file: UploadFile = File(..., description="Raw or compressed document image (WebP/JPEG/PNG)"),
    patient_id: Optional[str] = Form(None, description="Internal patient ID from the authenticated patient profile"),
    session_id: Optional[str] = Form(None, description="Kiosk session ID"),
    document_type: Optional[str] = Form(None, description="Optional. If omitted, Vision AI auto-classifies as prescription, lab_report, or ayurvedic_prescription"),
    bypass_duplicate_check: bool = Form(False, description="Set to true to force OCR re-execution")
) -> ProcessDocResponse:
    signed_in = require_kiosk_session(request)
    owner = signed_in["patient"]["id"]
    if patient_id is not None and patient_id != owner:
        raise HTTPException(status_code=403, detail="This upload must belong to the signed-in patient.")
    return await process_document(
        file=file, patient_id=owner, session_id=session_id if session_id == signed_in["session_id"] else None,
        document_type=document_type, bypass_duplicate_check=bypass_duplicate_check,
    )


async def process_document(
    file: UploadFile,
    patient_id: str,
    session_id: Optional[str] = None,
    document_type: Optional[str] = None,
    bypass_duplicate_check: bool = False,
) -> ProcessDocResponse:
    """
    Unified Single-Endpoint Architecture (Option A: Cropped Master Archival):
    1. Deduplication Gate (< 2 ms):
       - Tier A: Cryptographic SHA-256 for exact byte matches.
       - Tier B: 64-bit Perceptual Difference Hash (dHash) for layout/text boundaries.
       - Tier C: 64-bit DCT Perceptual Hash (pHash) for illumination, glare, and angle invariance.
       - Returns existing stored record & extracted JSON immediately if duplicate.
    2. Quality Triage Gate (< 10 ms):
       - Rejects motion blur, out-of-focus, washed-out, or heavily glared images.
    3. Multimodal Vision LLM Extraction (FreeLLMAPI reliable route):
       - Dual Allopathy + AYUSH entity extraction & Namaste coding in ~1.2s.
    4. Image Normalization & Storage (< 10 ms) [Option A]:
       - Perspective dewarps, deskews, crops to document boundary, and archives cropped master WebP + 300px thumbnail.
    5. Save the source, extraction, and search data before reporting completion.
    """
    try:
        file_bytes = await file.read()
        if not file_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Empty image payload received."
            )

        # ── 1. DEDUPLICATION GATE: SHA-256 & DUAL PERCEPTUAL DHASH/PHASH (< 2 ms) ─────────
        file_hash = compute_sha256(file_bytes)
        try:
            dhash_val, phash_val = compute_dual_perceptual_hashes(file_bytes)
        except Exception:
            dhash_val, phash_val = None, None

        # Fast Path 1: Check in-memory patient cache (SHA-256, Visual dHash & pHash)
        patient_cached_docs = [] if bypass_duplicate_check else _patient_doc_cache.get(patient_id, [])
        for cached in patient_cached_docs:
            is_exact = (cached.get("sha256") == file_hash)
            is_dhash = (dhash_val and cached.get("dhash") and is_perceptual_duplicate(cached.get("dhash"), dhash_val, max_distance=5))
            is_phash = (phash_val and cached.get("phash") and is_perceptual_duplicate(cached.get("phash"), phash_val, max_distance=6))

            if is_exact or is_dhash or is_phash:
                if is_exact:
                    dup_type = "EXACT_SHA256"
                elif is_dhash:
                    dup_type = "VISUAL_DHASH"
                else:
                    dup_type = "VISUAL_PHASH"

                logger.info(f"Duplicate document recognized in-memory ({dup_type}) for patient {patient_id}.")
                return ProcessDocResponse(
                    status="completed",
                    doc_id=cached.get("doc_id"),
                    patient_id=patient_id,
                    file_path=cached.get("file_path"),
                    file_path_thumb=cached.get("file_path_thumb"),
                    is_duplicate=True,
                    duplicate_type=dup_type,
                    quality_score=100.0,
                    extracted_data=cached.get("extracted_data"),
                    message=f"Duplicate document recognized ({dup_type}). Retrieved existing clinical findings."
                )

        # Fast Path 2: Check PostgreSQL database (SQL Index + Vectorized Dual dHash/pHash)
        supabase = None
        try:
            supabase = get_supabase_client()
        except Exception as e:
            logger.warning(f"Could not connect to Supabase: {e}")

        if supabase and not bypass_duplicate_check:
            try:
                is_db_dup, db_dup_reason, existing_doc_id = check_existing_duplicates(
                    patient_id=patient_id,
                    sha256_hash=file_hash,
                    dhash_fingerprint=dhash_val,
                    phash_fingerprint=phash_val,
                    document_type=document_type,
                    supabase_client=supabase,
                    completed_only=True,
                )

                if is_db_dup and existing_doc_id:
                    logger.info(f"Duplicate document detected in database ({db_dup_reason}) for patient {patient_id} (doc_id: {existing_doc_id}).")
                    existing_doc = supabase.table("patient_medical_documents") \
                        .select("file_path_processed, file_path_thumbnail") \
                        .eq("patient_id", patient_id) \
                        .eq("id", existing_doc_id) \
                        .single() \
                        .execute()

                    existing_extraction = supabase.table("document_ocr_extractions") \
                        .select("structured_data") \
                        .eq("patient_id", patient_id) \
                        .eq("document_id", existing_doc_id) \
                        .execute()

                    cached_json = existing_extraction.data[0]["structured_data"] if existing_extraction.data else {}
                    master_p = existing_doc.data.get("file_path_processed") if existing_doc.data else None
                    thumb_p = existing_doc.data.get("file_path_thumbnail") if existing_doc.data else None

                    if not cached_json or not master_p or not thumb_p:
                        raise ValueError("The duplicate record is missing its extraction or file paths")

                    # Cache in memory
                    _patient_doc_cache.setdefault(patient_id, []).append({
                        "doc_id": existing_doc_id,
                        "sha256": file_hash,
                        "dhash": dhash_val,
                        "phash": phash_val,
                        "file_path": master_p,
                        "file_path_thumb": thumb_p,
                        "extracted_data": cached_json
                    })

                    return ProcessDocResponse(
                        status="completed",
                        doc_id=existing_doc_id,
                        patient_id=patient_id,
                        file_path=master_p,
                        file_path_thumb=thumb_p,
                        is_duplicate=True,
                        duplicate_type=db_dup_reason,
                        quality_score=100.0,
                        extracted_data=cached_json,
                        message=f"Duplicate prescription detected ({db_dup_reason}). Retrieved existing medical findings."
                    )
            except Exception as db_err:
                logger.warning(f"Deduplication DB query skipped: {db_err}")

        # ── 2. EXTRACTION WITH BUILT-IN QUALITY & BLUR TRIAGE ──────────────────
        extraction_result = extract_document_data(
            image_input=file_bytes,
            patient_id=patient_id
        )

        if extraction_result.get("retake_required"):
            return ProcessDocResponse(
                status="quality_rejected",
                retake_required=True,
                quality_score=extraction_result.get("quality_score", 0.0),
                quality_reasons=extraction_result.get("reasons", []),
                message=extraction_result.get("message", "Document is too blurry or unreadable. Please hold steady and retake.")
            )

        extracted_json = extraction_result.get("extracted_data")
        if not extraction_result.get("success") or not extracted_json:
            raise HTTPException(status_code=502, detail="The document could not be read. Please retry the scan.")

        # ── AUTO-DETECT DOCUMENT TYPE IF NOT PROVIDED ─────────────────────────
        resolved_doc_type = document_type
        if not resolved_doc_type:
            raw_type = str(extracted_json.get("document_type", "")).lower()
            med_sys = str(extracted_json.get("medicine_system", "")).lower()
            if "lab" in raw_type or extracted_json.get("lab_investigations"):
                resolved_doc_type = "lab_report"
            elif med_sys == "ayurvedic" or extracted_json.get("ayurvedic_entities"):
                resolved_doc_type = "ayurvedic_prescription"
            elif "discharge" in raw_type:
                resolved_doc_type = "discharge_summary"
            elif extracted_json.get("medications") or extracted_json.get("diagnoses"):
                resolved_doc_type = "prescription"
            else:
                resolved_doc_type = "prescription"
        
        extracted_json["document_type"] = resolved_doc_type

        # ── 3. OPTION A: CROPPED & RECTIFIED MASTER WEBP + 300px THUMBNAIL ─────
        cropped_rgb = extraction_result.get("processed_rgb")
        if cropped_rgb is not None and isinstance(cropped_rgb, np.ndarray):
            master_bytes = ndarray_to_webp(cropped_rgb, quality=88)
            thumb_bytes = generate_thumbnail_webp(cropped_rgb, max_dim=300, quality=75)
        else:
            master_bytes = file_bytes
            thumb_bytes = generate_thumbnail_webp(file_bytes, max_dim=300, quality=75)

        # An exact retry resumes the same document and search entries after partial saves.
        doc_id = (
            str(uuid.uuid4()) if bypass_duplicate_check
            else history_id(patient_id, "ocr-upload", file_hash, document_type or "")
        )
        master_path = f"{patient_id}/ocr/{doc_id}.webp"
        thumb_path = f"{patient_id}/ocr/{doc_id}_thumb.webp"
        quality_score = extraction_result.get("quality_score", 100.0)

        def save_source_and_extraction():
            storage = supabase.storage.from_(DEFAULT_BUCKET)
            options = {"content-type": "image/webp", "upsert": "true"}
            storage.upload(master_path, master_bytes, options)
            storage.upload(thumb_path, thumb_bytes, options)
            supabase.table("patient_medical_documents").upsert({
                "id": doc_id,
                "patient_id": patient_id,
                "session_id": session_id,
                "document_type": resolved_doc_type,
                "storage_bucket": DEFAULT_BUCKET,
                "file_path_processed": master_path,
                "file_path_thumbnail": thumb_path,
                "mime_type": "image/webp",
                "file_size_bytes": len(master_bytes),
                "file_hash_sha256": file_hash,
                "perceptual_hash_dhash": dhash_val,
                "perceptual_hash_phash": phash_val,
                "quality_score": quality_score,
                "ocr_status": "pending",
            }, on_conflict="id", ignore_duplicates=True).execute()
            supabase.table("document_ocr_extractions").upsert({
                "id": doc_id,
                "document_id": doc_id,
                "patient_id": patient_id,
                "raw_extracted_text": extracted_json.get("raw_extracted_text") or "",
                "structured_data": extracted_json,
            }, on_conflict="id").execute()

        if not supabase:
            raise HTTPException(status_code=503, detail="The scan could not be saved. Please retry.")
        try:
            await asyncio.to_thread(save_source_and_extraction)
            await ingest_ocr_payload_async(
                payload=extraction_result, patient_id_override=patient_id, document_id=doc_id,
            )
            update = await asyncio.to_thread(lambda: supabase.table("patient_medical_documents").update({
                "ocr_status": "completed", "document_type": resolved_doc_type, "quality_score": quality_score,
            }).eq("patient_id", patient_id).eq("id", doc_id).execute())
            if not update.data:
                raise RuntimeError("The saved document could not be marked complete")
        except Exception:
            logger.exception("Could not save document scan")
            raise HTTPException(status_code=503, detail="The scan could not be saved. Please retry.") from None

        _patient_doc_cache.setdefault(patient_id, []).append({
            "doc_id": doc_id,
            "sha256": file_hash,
            "dhash": dhash_val,
            "phash": phash_val,
            "file_path": master_path,
            "file_path_thumb": thumb_path,
            "extracted_data": extracted_json,
        })

        return ProcessDocResponse(
            status="completed",
            doc_id=doc_id,
            patient_id=patient_id,
            file_path=master_path,
            file_path_thumb=thumb_path,
            is_duplicate=False,
            duplicate_type=None,
            quality_score=quality_score,
            extracted_data=extracted_json,
            message="The document was scanned and saved."
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"OCR Processing failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The document scan could not be completed. Please retry."
        ) from None
