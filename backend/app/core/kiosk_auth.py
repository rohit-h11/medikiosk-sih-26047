"""Cookie-backed authentication for an active kiosk patient session."""

from datetime import timedelta
from typing import Any, Dict, Optional

from fastapi import HTTPException, Request, Response

from app.config import settings
from app.core.security import create_patient_session_token, verify_jwt_token
from app.db.kiosk_db import get_active_kiosk_session

KIOSK_SESSION_COOKIE = "medikiosk_patient_session"
KIOSK_SESSION_SECONDS = 60 * 60 * 24


def issue_kiosk_session_cookie(request: Request, response: Response, session: Dict[str, Any]) -> None:
    patient = session.get("patient") or {}
    session_id = session.get("session_id")
    patient_id = patient.get("id")
    if not session_id or not patient_id:
        return

    token = create_patient_session_token(
        {"patient_id": str(patient_id), "sub": str(patient_id), "session_id": session_id, "role": "patient"},
        expires_delta=timedelta(seconds=KIOSK_SESSION_SECONDS),
    )
    response.set_cookie(
        KIOSK_SESSION_COOKIE,
        token,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https" or settings.ENVIRONMENT != "development",
        max_age=KIOSK_SESSION_SECONDS,
        path="/api/v1",
    )


def clear_kiosk_session_cookie(response: Response) -> None:
    response.delete_cookie(
        KIOSK_SESSION_COOKIE,
        httponly=True,
        samesite="strict",
        path="/api/v1",
    )


def get_kiosk_session_from_token(token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    claims = verify_jwt_token(token)
    if not claims or claims.get("type") != "patient_session":
        return None

    session_id = claims.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return None
    session = get_active_kiosk_session(session_id)
    # COMPLETED means the interview ended; the patient remains signed in until
    # explicit logout or a new patient signs in (which marks the session CLOSED).
    if not session or session.get("status") not in {"ACTIVE", "COMPLETED"}:
        return None
    patient = session.get("patient") or {}
    if str(patient.get("id")) != str(claims.get("patient_id")):
        return None
    return session


def require_kiosk_session(request: Request) -> Dict[str, Any]:
    session = get_kiosk_session_from_token(request.cookies.get(KIOSK_SESSION_COOKIE))
    if not session:
        raise HTTPException(401, "Your kiosk session has ended. Please sign in again.")
    return session
