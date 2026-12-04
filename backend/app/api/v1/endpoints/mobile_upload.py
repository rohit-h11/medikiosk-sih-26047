"""
Mobile Upload Session API
--------------------------
Provides 3 endpoints for the QR-based mobile upload flow:
  POST /mobile-upload/session        → create a session, get session_id back
  GET  /mobile-upload/session/{id}   → poll for result (kiosk polls this)
  POST /mobile-upload/session/{id}/file → receive file from patient's phone, run OCR
"""

import uuid
import time
import logging
from typing import Optional
from fastapi import APIRouter, UploadFile, File, HTTPException, Form, Request
from fastapi.responses import JSONResponse
from app.db import get_supabase_client
from app.core.kiosk_auth import require_kiosk_session

import socket

# ---------------------------------------------------------------------------
# In-memory session store (demo-grade; swap for Redis/Supabase in production)
# Session TTL: 15 minutes
# ---------------------------------------------------------------------------
_SESSION_TTL_SECONDS = 15 * 60
_sessions: dict[str, dict] = {}

router = APIRouter(prefix="/mobile-upload", tags=["mobile-upload"])
logger = logging.getLogger("medikiosk.api.mobile_upload")

@router.get("/ip")
async def get_local_ip():
    """Returns the local network IP address dynamically."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('10.255.255.255', 1))
        IP = s.getsockname()[0]
        s.close()
        return {"ip": IP}
    except Exception:
        return {"ip": "localhost"}

def _cleanup_expired():
    """Remove sessions older than TTL."""
    now = time.time()
    expired = [sid for sid, s in _sessions.items() if now - s["created_at"] > _SESSION_TTL_SECONDS]
    for sid in expired:
        del _sessions[sid]


# ---------------------------------------------------------------------------
# 1. Create Session
# ---------------------------------------------------------------------------
@router.post("/session")
async def create_upload_link(request: Request, patient_id: Optional[str] = Form(None)):
    owner = require_kiosk_session(request)["patient"]["id"]
    if patient_id is not None and patient_id != owner:
        raise HTTPException(status_code=403, detail="This upload must belong to the signed-in patient.")
    return await create_session(owner)


async def create_session(patient_id: Optional[str]):
    """
    Kiosk calls this to get a fresh session_id.
    Returns {session_id, expires_in_seconds}.
    """
    _cleanup_expired()
    if not patient_id or not patient_id.strip():
        raise HTTPException(status_code=422, detail="A patient must be selected before creating a mobile upload link.")
    try:
        patient = get_supabase_client().table("patients").select("id").eq("id", patient_id).limit(1).execute()
    except Exception:
        raise HTTPException(status_code=503, detail="Patient records are temporarily unavailable.") from None
    if not patient.data:
        raise HTTPException(status_code=404, detail="This patient is not registered for document uploads.")
    session_id = str(uuid.uuid4())
    _sessions[session_id] = {
        "created_at": time.time(),
        "status": "pending",   # pending | processing | complete
        "patient_id": patient_id,
        "result": None,
        "error": None,
    }
    return {"session_id": session_id, "expires_in_seconds": _SESSION_TTL_SECONDS}


# ---------------------------------------------------------------------------
# 2. Poll Session (kiosk polls this every 2s)
# ---------------------------------------------------------------------------
@router.get("/session/{session_id}")
async def get_session(session_id: str):
    """
    Returns the current session status + result when available.
    A failed upload returns to pending so the patient can retry.
    """
    _cleanup_expired()
    session = _sessions.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found or expired")

    return {
        "session_id": session_id,
        "status": session["status"],
        "result": session["result"],
        "error": session["error"],
    }


# ---------------------------------------------------------------------------
# 3. Upload File from Patient's Phone
# ---------------------------------------------------------------------------
@router.post("/session/{session_id}/file")
async def upload_file_for_session(
    session_id: str,
    file: UploadFile = File(...),
):
    """
    Mobile page calls this with the selected/photographed document.
    Runs the same OCR pipeline as the kiosk camera capture, then stores result.
    """
    _cleanup_expired()
    session = _sessions.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found or expired")
    if session["status"] != "pending":
        raise HTTPException(status_code=409, detail=f"Session is already {session['status']}")

    if file.content_type == "application/pdf" or (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(status_code=415, detail="PDF upload is not supported yet. Please select a clear photo of the report.")

    # Mark as processing immediately so mobile shows spinner
    session["status"] = "processing"
    session["error"] = None

    try:
        # Unified OCR Pipeline (Deduplication, WebP Conversion, Storage, pgvector)
        from app.api.v1.endpoints.ocr import process_document
        
        pid = session["patient_id"]

        # Ensure file cursor is at the beginning before passing it along
        await file.seek(0)

        # Run exactly what the kiosk runs
        # Note: session_id=None because mobile upload sessions are NOT dialogue sessions
        # and the DB has a FK constraint on dialogue_sessions(id)
        process_response = await process_document(
            file=file,
            patient_id=pid,
            session_id=None,
            document_type=None,
            bypass_duplicate_check=False
        )

        if process_response.status != "completed":
            session["status"] = "pending"
            session["error"] = process_response.message
            return JSONResponse(
                status_code=422,
                content={"status": process_response.status, "detail": process_response.message},
            )

        session["status"] = "complete"
        session["result"] = process_response.model_dump()
        return {"status": session["status"], "message": process_response.message}

    except HTTPException as exc:
        session["status"] = "pending"
        session["error"] = exc.detail
        raise
    except Exception:
        logger.exception("Mobile document processing failed for session %s", session_id)
        session["status"] = "pending"
        session["error"] = "Document processing failed. Please retry the upload."
        raise HTTPException(status_code=502, detail=session["error"]) from None
