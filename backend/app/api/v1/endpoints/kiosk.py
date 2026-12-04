# backend/app/api/v1/endpoints/kiosk.py
"""
MediKiosk — Kiosk Terminal & Active Session Controller
Enables database-backed patient state hydration without browser localStorage.
"""

from fastapi import APIRouter, Request, Response
from typing import Dict, Any
import logging

from app.db.kiosk_db import (
    create_or_resume_kiosk_session,
    close_kiosk_session
)
from app.core.kiosk_auth import (
    KIOSK_SESSION_COOKIE,
    clear_kiosk_session_cookie,
    get_kiosk_session_from_token,
    issue_kiosk_session_cookie,
    require_kiosk_session,
)
from app.core.visit_review import visit_id
from app.core.document_storage import generate_signed_document_url

logger = logging.getLogger("medikiosk.kiosk.endpoint")
PROFILE_BUCKET = "patient-profile-photos"


def _refresh_profile_photo(session_data: Dict[str, Any]) -> None:
    patient = session_data.get("patient") or {}
    photo_path = patient.get("photo_url")
    if not photo_path or str(photo_path).startswith(("http://", "https://")):
        return
    patient["photo_url"] = generate_signed_document_url(
        str(photo_path),
        expires_in_seconds=60 * 60 * 24,
        bucket_name=PROFILE_BUCKET,
    )

router = APIRouter(prefix="/kiosk", tags=["Kiosk Terminal Session"])

@router.get("/session", summary="Rehydrate active kiosk session & dialogue history on page load")
async def get_current_kiosk_session(request: Request, response: Response):
    """
    Returns the active patient profile, language, and complete dialogue history from SQLite/DB.
    Called by React frontend on initial mount and page refresh (F5) to eliminate localStorage.
    """
    response.headers["Cache-Control"] = "no-store"
    cookie = request.cookies.get(KIOSK_SESSION_COOKIE)
    session_data = get_kiosk_session_from_token(cookie)
    if cookie and not session_data:
        clear_kiosk_session_cookie(response)

    if not session_data:
        return {
            "authenticated": False,
            "session_id": None,
            "patient": None,
            "language": "hi",
            "messages": [],
            "socrates_state": {}
        }

    if session_data.get("status") not in {"ACTIVE", "COMPLETED"}:
        clear_kiosk_session_cookie(response)
        return {
            "authenticated": False,
            "session_id": None,
            "patient": None,
            "language": "hi",
            "messages": [],
            "socrates_state": {}
        }

    _refresh_profile_photo(session_data)
    state = session_data["socrates_state"]
    patient_id = session_data["patient"]["id"]
    visit = state.get("_visit") or {}
    return {
        "authenticated": True,
        "session_id": session_data["session_id"],
        "patient": session_data["patient"],
        "language": session_data["language"],
        "status": session_data["status"],
        "messages": session_data["messages"],
        "review_id": visit_id(patient_id, session_data["session_id"]) if visit.get("completion") else None,
        "urgent_message": (visit.get("urgent") or {}).get("instructions"),
        "pending_review": bool(state.get("_pending_review")),
    }


@router.post("/session/consultation")
async def start_kiosk_consultation(request: Request, response: Response):
    """Resume the current interview or allocate a new visit after completion."""
    session = require_kiosk_session(request)
    if session["status"] == "COMPLETED" and not (session["socrates_state"] or {}).get("_pending_review"):
        session = create_or_resume_kiosk_session(patient_dict=session["patient"], language=session["language"])
        issue_kiosk_session_cookie(request, response, session)
    response.headers["Cache-Control"] = "no-store"
    return {"session_id": session["session_id"]}


@router.post("/session/logout", summary="Close active session and reset kiosk for next patient")
async def logout_kiosk_session(request: Request, response: Response):
    """
    Marks the current active session completed so the terminal returns to the welcome/QR screen.
    """
    session = get_kiosk_session_from_token(request.cookies.get(KIOSK_SESSION_COOKIE))
    if session:
        close_kiosk_session(session["session_id"])
    clear_kiosk_session_cookie(response)
    return {
        "success": True,
        "message": "Kiosk terminal session closed."
    }
