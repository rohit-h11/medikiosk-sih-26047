from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from app.api.v1.endpoints import ocr


class ScanStore:
    def __init__(self, failure):
        self.failure = failure
        self.rows = {"patient_medical_documents": {}, "document_ocr_extractions": {}}
        self.files = {}
        self.indexed = set()
        self.storage = SimpleNamespace(from_=lambda _: self)

    def fail_once(self, stage):
        if self.failure == stage:
            self.failure = None
            raise RuntimeError(f"Synthetic {stage} error")

    def upload(self, path, data, options):
        if path.endswith("_thumb.webp"):
            self.fail_once("storage")
        assert options.get("upsert") == "true"
        self.files[path] = data

    def table(self, name):
        return ScanQuery(self, name)

    async def index(self, *, payload, patient_id_override, document_id):
        assert payload["success"] and patient_id_override == "synthetic-a"
        self.fail_once("index")
        self.indexed.add(document_id)
        return 1


class ScanQuery:
    def __init__(self, store, name):
        self.store = store
        self.name = name
        self.rows = store.rows[name]
        self.filters = {}
        self.operation = "select"
        self.one = False

    def select(self, _):
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def single(self):
        self.one = True
        return self

    def upsert(self, row, *, on_conflict, ignore_duplicates=False):
        assert on_conflict == "id"
        self.operation, self.row, self.ignore_duplicates = "upsert", row, ignore_duplicates
        return self

    def update(self, row):
        self.operation, self.row = "update", row
        return self

    def execute(self):
        if self.operation == "upsert":
            self.store.fail_once(self.name)
            if not self.ignore_duplicates or self.row["id"] not in self.rows:
                self.rows[self.row["id"]] = self.row
            return SimpleNamespace(data=[self.row])
        matches = [row for row in self.rows.values() if all(row.get(k) == v for k, v in self.filters.items())]
        if self.operation == "update":
            self.store.fail_once("completion")
            for row in matches:
                row.update(self.row)
        return SimpleNamespace(data=matches[0] if self.one else matches)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    "vision", "storage", "patient_medical_documents", "document_ocr_extractions", "index", "completion",
])
async def test_scan_failure_is_visible_and_retry_saves_one_document(monkeypatch, failure):
    store = ScanStore(failure)
    monkeypatch.setattr(ocr, "_patient_doc_cache", {})
    monkeypatch.setattr(ocr, "get_supabase_client", lambda: store)
    monkeypatch.setattr(ocr, "require_kiosk_session",
                        lambda _: {"patient": {"id": "synthetic-a"}, "session_id": "kiosk-a"})
    monkeypatch.setattr(ocr, "compute_dual_perceptual_hashes", lambda _: (None, None))
    monkeypatch.setattr(ocr, "generate_thumbnail_webp", lambda *args, **kwargs: b"thumbnail")
    monkeypatch.setattr(ocr, "ingest_ocr_payload_async", store.index)

    def extract(**kwargs):
        assert kwargs["patient_id"] == "synthetic-a"
        store.fail_once("vision")
        return {"success": True, "extracted_data": {"document_type": "lab_report", "facility": "Synthetic clinic"}}

    monkeypatch.setattr(ocr, "extract_document_data", extract)
    app = FastAPI()
    app.include_router(ocr.router)
    files = {"file": ("report.webp", b"synthetic image", "image/webp")}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        denied = await client.post("/ocr/process-document", data={"patient_id": "synthetic-b"}, files=files)
        assert denied.status_code == 403
        failed = await client.post("/ocr/process-document", files=files)
        assert failed.status_code == (500 if failure == "vision" else 503)
        assert "retry" in failed.json()["detail"].lower()
        assert "extracted_data" not in failed.json()
        assert not ocr._patient_doc_cache
        partial = store.rows["patient_medical_documents"]
        assert all(row["ocr_status"] == "pending" for row in partial.values())

        saved = await client.post("/ocr/process-document", files=files)
        assert saved.status_code == 200
        doc_id = saved.json()["doc_id"]
        assert saved.json()["status"] == "completed"
        assert list(partial) == [doc_id] and partial[doc_id]["ocr_status"] == "completed"
        assert list(store.rows["document_ocr_extractions"]) == [doc_id]
        assert len(store.files) == 2 and store.indexed == {doc_id}

        ocr._patient_doc_cache.clear()
        duplicate = (await client.post("/ocr/process-document", files=files)).json()
        assert duplicate["is_duplicate"] and duplicate["doc_id"] == doc_id
        assert len(partial) == 1
