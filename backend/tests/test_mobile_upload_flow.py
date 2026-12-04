"""QR upload status and retry behavior without external services."""

import asyncio
import io
import json
import sys
import types
from types import SimpleNamespace

from fastapi import HTTPException, UploadFile

from app.api.v1.endpoints import mobile_upload


class PatientQuery:
    def table(self, _name):
        return self

    def select(self, _fields):
        return self

    def eq(self, _field, _value):
        return self

    def limit(self, _count):
        return self

    def execute(self):
        return SimpleNamespace(data=[{"id": "test-patient"}])


def test_qr_upload_rejects_bad_input_and_allows_retry(monkeypatch):
    async def run():
        mobile_upload._sessions.clear()
        monkeypatch.setattr(mobile_upload, "get_supabase_client", lambda: PatientQuery())
        created = await mobile_upload.create_session("test-patient")
        session_id = created["session_id"]
        assert (await mobile_upload.get_session(session_id))["status"] == "pending"

        try:
            await mobile_upload.upload_file_for_session(
                session_id,
                UploadFile(file=io.BytesIO(b"%PDF"), filename="report.pdf"),
            )
            assert False, "PDF should be rejected"
        except HTTPException as exc:
            assert exc.status_code == 415

        async def reject(**_kwargs):
            return SimpleNamespace(status="quality_rejected", message="Photo is too blurry.")

        async def complete(**kwargs):
            assert kwargs["patient_id"] == "test-patient"
            return SimpleNamespace(
                status="completed", message="Saved",
                model_dump=lambda: {"doc_id": "test-document"},
            )

        fake_ocr = types.ModuleType("app.api.v1.endpoints.ocr")
        fake_ocr.process_document = reject
        monkeypatch.setitem(sys.modules, "app.api.v1.endpoints.ocr", fake_ocr)
        rejected = await mobile_upload.upload_file_for_session(
            session_id,
            UploadFile(file=io.BytesIO(b"image"), filename="report.jpg"),
        )
        assert rejected.status_code == 422
        assert json.loads(rejected.body)["detail"] == "Photo is too blurry."
        assert (await mobile_upload.get_session(session_id))["status"] == "pending"

        async def unavailable(**_kwargs):
            raise HTTPException(503, "The scan could not be saved. Please retry.")

        fake_ocr.process_document = unavailable
        try:
            await mobile_upload.upload_file_for_session(
                session_id, UploadFile(file=io.BytesIO(b"image"), filename="report.jpg"),
            )
            assert False, "A failed save should be visible"
        except HTTPException as exc:
            assert exc.status_code == 503
        failed = await mobile_upload.get_session(session_id)
        assert failed["status"] == "pending"
        assert failed["error"] == "The scan could not be saved. Please retry."

        fake_ocr.process_document = complete
        accepted = await mobile_upload.upload_file_for_session(
            session_id,
            UploadFile(file=io.BytesIO(b"image"), filename="report.jpg"),
        )
        assert accepted["status"] == "complete"
        assert (await mobile_upload.get_session(session_id))["error"] is None
        assert (await mobile_upload.get_session(session_id))["result"]["doc_id"] == "test-document"

        mobile_upload._sessions[session_id]["created_at"] -= 901
        try:
            await mobile_upload.get_session(session_id)
            assert False, "Expired session should not poll successfully"
        except HTTPException as exc:
            assert exc.status_code == 404

    asyncio.run(run())


def test_qr_session_requires_available_patient(monkeypatch):
    async def run():
        mobile_upload._sessions.clear()
        try:
            await mobile_upload.create_session("")
            assert False, "Blank patient should fail"
        except HTTPException as exc:
            assert exc.status_code == 422

        def unavailable():
            raise ValueError("Database unavailable")

        monkeypatch.setattr(mobile_upload, "get_supabase_client", unavailable)
        try:
            await mobile_upload.create_session("test-patient")
            assert False, "Unavailable patient database should fail"
        except HTTPException as exc:
            assert exc.status_code == 503

    asyncio.run(run())
