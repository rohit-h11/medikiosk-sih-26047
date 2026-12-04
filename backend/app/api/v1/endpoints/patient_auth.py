"""Patient phone/password sign-in and account creation for the demo."""

import io
import logging
import re
import uuid
from typing import Any, Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile, status
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field
from supabase import create_client

from app.core.document_storage import ensure_storage_bucket_exists, generate_signed_document_url
from app.core.kiosk_auth import issue_kiosk_session_cookie
from app.db import SUPABASE_KEY, SUPABASE_URL, get_supabase_client
from app.db.kiosk_db import create_or_resume_kiosk_session

logger = logging.getLogger("medikiosk.patient_auth")

router = APIRouter(prefix="/auth/patient", tags=["Patient phone/password authentication"])
PROFILE_BUCKET = "patient-profile-photos"
PHONE_LOGIN_EMAIL_DOMAIN = "login.medikiosk.invalid"
MAX_PHOTO_BYTES = 5 * 1024 * 1024
MAX_PHOTO_EDGE = 768


class PatientPasswordLogin(BaseModel):
    phone: str = Field(..., min_length=8, max_length=30)
    password: str = Field(..., min_length=1, max_length=128)


def _normalize_indian_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 10 and digits[0] in "6789":
        return f"+91{digits}"
    if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
        return f"+{digits}"
    if len(digits) == 11 and digits.startswith("0") and digits[1] in "6789":
        return f"+91{digits[1:]}"
    raise HTTPException(status_code=422, detail="Enter a valid 10-digit Indian mobile number.")


def _phone_login_email(phone_e164: str) -> str:
    """Map the patient's phone username to a private, non-deliverable Auth email."""
    digits = re.sub(r"\D", "", phone_e164)
    return f"patient-{digits}@{PHONE_LOGIN_EMAIL_DOMAIN}"


def _is_invalid_credentials_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return any(
        phrase in message
        for phrase in (
            "invalid login credentials",
            "invalid_credentials",
            "email or password",
            "phone or password",
        )
    )


def _upgrade_legacy_phone_auth_user(client: Any, phone_e164: str, login_email: str) -> bool:
    """Give an existing phone-only Auth user the internal email used for username login."""
    rows = (
        client.table("patients")
        .select("auth_user_id,phone_e164")
        .eq("phone_e164", phone_e164)
        .limit(2)
        .execute()
        .data
        or []
    )
    if len(rows) != 1:
        return False

    auth_user_id = rows[0].get("auth_user_id")
    if not auth_user_id:
        return False

    response = client.auth.admin.get_user_by_id(str(auth_user_id))
    legacy_user = getattr(response, "user", None)
    if not legacy_user:
        return False

    auth_phone = getattr(legacy_user, "phone", None)
    if not auth_phone:
        return False
    try:
        if _normalize_indian_phone(str(auth_phone)) != phone_e164:
            return False
    except HTTPException:
        return False

    existing_email = getattr(legacy_user, "email", None)
    if existing_email:
        # Never replace an actual email login. A converted account already has our alias.
        return False

    client.auth.admin.update_user_by_id(
        str(auth_user_id),
        {"email": login_email, "email_confirm": True},
    )
    logger.info("Upgraded a legacy phone-only patient Auth account to phone-username login")
    return True


def _new_supabase_auth_client():
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise HTTPException(status_code=503, detail="Supabase is not configured.")
    # Per-request client: auth state from simultaneous patient logins cannot mix.
    # Use the same backend key as registration. The configured publishable key was
    # rejected by this project's Auth endpoint with HTTP 401 "Invalid API key".
    return create_client(SUPABASE_URL, SUPABASE_KEY)


def _compress_profile_photo(raw_bytes: bytes) -> bytes:
    if not raw_bytes or len(raw_bytes) > MAX_PHOTO_BYTES:
        raise HTTPException(status_code=413, detail="The photo must be smaller than 5 MB.")
    try:
        with Image.open(io.BytesIO(raw_bytes)) as source:
            if source.format not in {"JPEG", "PNG", "WEBP"}:
                raise HTTPException(status_code=415, detail="Use a JPEG, PNG, or WebP camera photo.")
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((MAX_PHOTO_EDGE, MAX_PHOTO_EDGE), Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=86, optimize=True)
            return buffer.getvalue()
    except UnidentifiedImageError:
        raise HTTPException(status_code=415, detail="The captured profile photo could not be read.") from None


def _patient_for_auth_user(client: Any, user_id: str, phone: str) -> dict:
    try:
        by_auth = client.table("patients").select("*").eq("auth_user_id", user_id).limit(1).execute()
        if by_auth.data:
            return by_auth.data[0]

        by_phone = client.table("patients").select("*").eq("phone_e164", phone).limit(2).execute()
        matches = by_phone.data or []
        if len(matches) > 1:
            raise HTTPException(status_code=409, detail="This phone number matches multiple patient profiles.")
        if matches:
            patient = matches[0]
            linked_user_id = patient.get("auth_user_id")
            if linked_user_id and str(linked_user_id) != user_id:
                raise HTTPException(status_code=409, detail="This patient profile is already linked to another account.")
            return patient
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Patient account lookup failed")
        raise HTTPException(
            status_code=503,
            detail=(
                "Supabase could not read the patient phone-account fields. Confirm the migration ran in the "
                "same Supabase project configured for this backend. If the columns are present, refresh the "
                "PostgREST schema cache and restart the backend; see its log for the underlying database error."
            ),
        ) from exc
    return {}


def _save_patient_profile(client: Any, patient: dict, user_id: str, phone: str) -> dict:
    values = {
        "id": patient.get("id") or f"PAT-{uuid.uuid4().hex[:12].upper()}",
        "auth_user_id": user_id,
        "phone": phone,
        "phone_e164": phone,
        "name": patient.get("name") or "Patient",
        "age": patient.get("age"),
        "gender": patient.get("gender"),
        "abha_number": patient.get("abha_number"),
        "abha_address": patient.get("abha_address"),
        "prakriti": patient.get("prakriti"),
        "photo_url": patient.get("photo_url"),
    }
    result = client.table("patients").upsert(values, on_conflict="id").execute()
    return result.data[0] if result.data else values


def _create_patient_session(patient: dict, request: Request, response: Response, client: Any) -> dict:
    session_patient = {
        "id": patient["id"],
        "name": patient.get("name") or "Patient",
        "age": patient.get("age"),
        "gender": patient.get("gender"),
        "abha_number": patient.get("abha_number"),
        "abha_address": patient.get("abha_address"),
        "phone": patient.get("phone_e164") or patient.get("phone"),
        # SQLite retains the private storage path; only a signed URL leaves the API.
        "photo_url": patient.get("photo_url"),
        "prakriti": patient.get("prakriti"),
    }
    session = create_or_resume_kiosk_session(patient_dict=session_patient)
    issue_kiosk_session_cookie(request, response, session)
    photo_url = session_patient.get("photo_url")
    if photo_url and not str(photo_url).startswith(("https://", "http://")):
        photo_url = generate_signed_document_url(
            photo_url,
            expires_in_seconds=60 * 60 * 24,
            bucket_name=PROFILE_BUCKET,
            supabase_client=client,
        )
    return {
        "authenticated": True,
        "session_id": session.get("session_id"),
        "patient": {
            **session_patient,
            "photo_url": photo_url,
            "records_count": 0,
            "documents_count": 0,
        },
    }


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register_patient(
    request: Request,
    response: Response,
    name: str = Form(..., min_length=2, max_length=120),
    phone: str = Form(..., min_length=8, max_length=30),
    password: str = Form(..., min_length=8, max_length=128),
    photo: UploadFile = File(...),
):
    """Create the demo phone/password account and attach the captured photo."""
    clean_name = " ".join(name.split())
    if len(clean_name) < 2:
        raise HTTPException(status_code=422, detail="Enter your name.")
    phone_e164 = _normalize_indian_phone(phone)
    photo_bytes = _compress_profile_photo(await photo.read(MAX_PHOTO_BYTES + 1))
    supabase = get_supabase_client()

    try:
        login_email = _phone_login_email(phone_e164)
        result = supabase.auth.admin.create_user({
            "email": login_email,
            "password": password,
            # The phone is the patient's username in our app. Supabase Auth receives a
            # deterministic private alias so this works with Email Auth and needs no SMS.
            "email_confirm": True,
            "user_metadata": {"full_name": clean_name, "role": "patient"},
        })
        auth_user = getattr(result, "user", None)
        if not auth_user or not getattr(auth_user, "id", None):
            raise RuntimeError("Supabase Auth did not return the new patient account.")
    except Exception as exc:
        message = str(exc).lower()
        if any(word in message for word in ("already", "registered", "exists")):
            raise HTTPException(status_code=409, detail="An account with this phone number already exists. Sign in instead.") from None
        logger.exception("Patient account creation failed")
        raise HTTPException(status_code=502, detail="Could not create the account in Supabase Auth.") from exc

    auth_user_id = str(auth_user.id)
    photo_path: Optional[str] = None
    try:
        patient = _patient_for_auth_user(supabase, auth_user_id, phone_e164)
        patient_id = patient.get("id") or f"PAT-{uuid.uuid4().hex[:12].upper()}"
        ensure_storage_bucket_exists(supabase, PROFILE_BUCKET)
        photo_path = f"profiles/{patient_id}.jpg"
        supabase.storage.from_(PROFILE_BUCKET).upload(
            photo_path,
            photo_bytes,
            file_options={"content-type": "image/jpeg", "upsert": "true"},
        )
        patient.update({
            "id": patient_id,
            "name": clean_name,
            "phone": phone_e164,
            "phone_e164": phone_e164,
            "auth_user_id": auth_user_id,
            "photo_url": photo_path,
        })
        patient = _save_patient_profile(supabase, patient, auth_user_id, phone_e164)
        return _create_patient_session(patient, request, response, supabase)
    except HTTPException:
        if photo_path:
            try:
                supabase.storage.from_(PROFILE_BUCKET).remove([photo_path])
            except Exception:
                logger.warning("Could not remove an incomplete patient profile photo")
        try:
            supabase.auth.admin.delete_user(auth_user_id)
        except Exception:
            logger.warning("Could not remove incomplete Supabase patient account %s", auth_user_id)
        raise
    except Exception as exc:
        if photo_path:
            try:
                supabase.storage.from_(PROFILE_BUCKET).remove([photo_path])
            except Exception:
                logger.warning("Could not remove an incomplete patient profile photo")
        try:
            supabase.auth.admin.delete_user(auth_user_id)
        except Exception:
            logger.warning("Could not remove incomplete Supabase patient account %s", auth_user_id)
        logger.exception("Patient profile creation failed")
        raise HTTPException(
            status_code=503,
            detail="Could not save the patient profile. Apply the patient phone-account migration and check the private profile-photo bucket.",
        ) from exc


@router.post("/login")
async def login_patient(
    payload: PatientPasswordLogin,
    request: Request,
    response: Response,
):
    phone_e164 = _normalize_indian_phone(payload.phone)
    login_email = _phone_login_email(phone_e164)
    auth_client = _new_supabase_auth_client()
    try:
        auth_result = auth_client.auth.sign_in_with_password({
            "email": login_email,
            "password": payload.password,
        })
        auth_user = getattr(auth_result, "user", None)
        if not auth_user or not getattr(auth_user, "id", None):
            raise ValueError("Supabase Auth returned no patient user.")
    except HTTPException:
        raise
    except Exception as auth_exc:
        if "invalid api key" in str(auth_exc).lower():
            logger.exception("Supabase rejected the configured patient Auth API key")
            raise HTTPException(
                status_code=503,
                detail="Supabase rejected the backend API key. Check that SUPABASE_SERVICE_ROLE_KEY matches SUPABASE_URL.",
            ) from auth_exc
        if not _is_invalid_credentials_error(auth_exc):
            logger.exception("Patient email-alias password sign-in failed")
            raise HTTPException(status_code=503, detail="Patient sign-in service is unavailable.") from auth_exc

        # Accounts created before this change have a phone-only Auth identity. Convert
        # that identity once, keeping its Auth user ID, password, and linked records.
        try:
            supabase = get_supabase_client()
            upgraded = _upgrade_legacy_phone_auth_user(supabase, phone_e164, login_email)
        except Exception as migration_exc:
            logger.exception("Legacy patient phone-auth conversion failed")
            raise HTTPException(status_code=503, detail="Could not prepare this patient account for password sign-in.") from migration_exc

        if not upgraded:
            raise HTTPException(status_code=401, detail="Phone number or password is incorrect.") from None

        try:
            auth_result = auth_client.auth.sign_in_with_password({
                "email": login_email,
                "password": payload.password,
            })
            auth_user = getattr(auth_result, "user", None)
            if not auth_user or not getattr(auth_user, "id", None):
                raise ValueError("Supabase Auth returned no patient user.")
        except Exception:
            raise HTTPException(status_code=401, detail="Phone number or password is incorrect.") from None

    try:
        supabase = get_supabase_client()
        patient = _patient_for_auth_user(supabase, str(auth_user.id), phone_e164)
        if not patient:
            raise HTTPException(status_code=404, detail="No patient profile is linked to this account. Create an account first.")
        if not patient.get("auth_user_id"):
            patient = _save_patient_profile(supabase, patient, str(auth_user.id), phone_e164)
        return _create_patient_session(patient, request, response, supabase)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Patient profile lookup failed after successful authentication")
        raise HTTPException(status_code=503, detail="Signed in, but the patient profile could not be loaded.") from exc
