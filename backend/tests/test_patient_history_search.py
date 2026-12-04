from datetime import date
from statistics import mean
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.ai.rag.patient_history import HistoryQuery, interpret
from app.ai.rag.patient_history_demo import demo_history
from app.api.v1.endpoints import patient_history


def test_combined_filters_and_latest_order():
    term, filters, order, notices = interpret(HistoryQuery(
        query="My latest prescription that mentions metformin from City Hospital since 2022"
    ))
    assert (term, order, notices) == ("", "newest", [])
    assert filters.model_dump(exclude_defaults=True) == {
        "start": date(2022, 1, 1), "kind": "prescriptions",
        "facility": "City Hospital", "medicine": "metformin",
    }
    results, _ = demo_history(term, filters, order, 0, "hybrid")
    assert [row["id"] for row in results["items"]] == ["rx-nov", "rx-feb"]


def test_date_range_explicit_facets_and_overrides():
    term, filters, order, _ = interpret(HistoryQuery(
        query="Records diagnosed with Type 2 diabetes between 2024 and 2025"
    ))
    assert (term, filters.condition, filters.start, filters.end, order) == (
        "", "Type 2 diabetes", date(2024, 1, 1), date(2025, 12, 31), "newest",
    )
    assert interpret(HistoryQuery(query="thyroid tests", applied={}))[0] == "thyroid tests"
    _, filters, _, _ = interpret(HistoryQuery(query="tests last year"), date(2026, 3, 1))
    assert filters.start == date(2025, 1, 1) and filters.end == date(2025, 12, 31)


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(patient_history.router, prefix="/api/v1")
    with TestClient(app) as client:
        yield client


def test_history_patient_scope_and_pagination(client, monkeypatch):
    prefix = "/api/v1/patient/history"
    assert client.post(prefix + "/search", json={}).status_code == 401
    assert client.get(prefix + "/documents/cbc").status_code == 401
    assert client.get(prefix + "/documents/cbc", params={"demo": True}).json()["tests"][0]["test_name"] == "Haemoglobin"

    from app.core import kiosk_auth
    monkeypatch.setattr(kiosk_auth, "get_kiosk_session_from_token", lambda token: {
        "alice-token": {"patient": {"id": "alice"}}, "bob-token": {"patient": {"id": "bob"}},
        "unlinked-token": {"patient": {}},
    }.get(token))
    doc_id = "4bb15947-327f-4c77-96bb-85eff9f90d51"
    row = {
        "id": doc_id, "kind": "tests", "document_type": "lab_report",
        "storage_bucket": patient_history.settings.STORAGE_BUCKET_DOCUMENTS,
        "file_path_raw": "bob/other-patient.pdf", "file_path_processed": "alice/scan.webp",
    }
    delivered = []

    def read_history(patient, phrase, filters, sort, offset, mode):
        delivered.append((patient, offset))
        return {"items": [row] * 26 if offset == 0 else [row], "years": [2024]}, None

    class Documents:
        def __init__(self):
            self.filters = {}

        def select(self, _columns):
            return self

        def eq(self, column, value):
            self.filters[column] = value
            return self

        def limit(self, _limit):
            return self

        def execute(self):
            return SimpleNamespace(data=[row] if self.filters == {"patient_id": "alice", "id": doc_id} else [])

    monkeypatch.setattr(patient_history, "read_history", read_history)
    monkeypatch.setattr(patient_history, "get_supabase_client", lambda: SimpleNamespace(table=lambda _: Documents()))
    signed = []

    def sign(path, **_options):
        signed.append(path)
        return "https://example.invalid/signed-scan"

    monkeypatch.setattr(patient_history, "generate_signed_document_url", sign)
    client.cookies.set(kiosk_auth.KIOSK_SESSION_COOKIE, "unlinked-token")
    assert client.post(prefix + "/search", json={}).status_code == 403
    client.cookies.set(kiosk_auth.KIOSK_SESSION_COOKIE, "alice-token")
    first = client.post(prefix + "/search", json={"patient_id": "bob"}).json()
    assert len(first["items"]) == 25 and first["next_offset"] == 25
    last = client.post(prefix + "/search", json={"offset": 25}).json()
    assert last["next_offset"] is None and delivered == [("alice", 0), ("alice", 25)]
    own_document = client.get(prefix + "/documents/" + doc_id).json()
    assert own_document["file_type"] == "image" and own_document["original"] is False
    client.cookies.set(kiosk_auth.KIOSK_SESSION_COOKIE, "bob-token")
    assert client.get(prefix + "/documents/" + doc_id).status_code == 404
    assert signed == ["alice/scan.webp"]
    client.cookies.clear()
    assert client.post(prefix + "/search", json={}).status_code == 401


BENCHMARK = [
    ("TSH", {"thyroid-oct", "tsh-mar"}),
    ("HbA1c", {"glucose"}),
    ("ANA", {"ana"}),
    ("ESR", {"esr"}),
    ("metformin", {"rx-nov", "rx-feb"}),
    ("Glucophage", {"rx-feb"}),
    ("thyroid tests from 2024", {"thyroid-oct", "tsh-mar"}),
    ("blood sugar monitoring", {"glucose"}),
    ("x ray of the chest", {"xray"}),
    ("lipids and triglycerides", {"lipid"}),
]


def test_hybrid_against_vector_only():
    metrics = {}
    for mode in ("vector", "hybrid"):
        ranks, recalls = [], []
        for query, relevant in BENCHMARK:
            term, filters, order, _ = interpret(HistoryQuery(query=query))
            result, notice = demo_history(term, filters, order, 0, mode)
            assert notice is None
            ids = [item["id"] for item in result["items"][:3]]
            print(f"{mode:6} {query:26} {ids}")
            ranks.append(next((1 / rank for rank, key in enumerate(ids, 1) if key in relevant), 0))
            recalls.append(len(set(ids) & relevant) / len(relevant))
        metrics[mode] = (mean(ranks), mean(recalls))
        print(f"{mode}: MRR@3={mean(ranks):.3f}, Recall@3={mean(recalls):.3f}")
    assert metrics["hybrid"][0] >= metrics["vector"][0]
    assert metrics["hybrid"][1] >= metrics["vector"][1]
