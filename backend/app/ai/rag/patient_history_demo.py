"""Synthetic OCR documents used by the kiosk demo and retrieval benchmark."""
import re
from functools import lru_cache
from math import fsum

from app.ai.rag.patient_history import HistoryFilters, rank_documents
from app.ai.rag.retriever import generate_embedding, get_embedding_model
from app.ai.rag.history_quality import validate_embedding

SAMPLES = [
    ("cbc", "2026-11-21", "lab_report", "Complete blood count", "City Hospital",
     {"lab_investigations": [{"test_name": "Haemoglobin", "observed_value": "13.2", "unit": "g/dL"}]},
     "Complete blood count (CBC). Haemoglobin 13.2 g/dL. Platelet count and white blood cell count."),
    ("rx-nov", "2026-11-11", "prescription", "Outpatient prescription", "City Hospital",
     {"medications": [{"name": "Metformin", "dosage": "500 mg"}], "diagnoses": [{"condition": "Type 2 diabetes"}]},
     "Outpatient diabetes follow-up. Metformin 500 mg recorded in this example prescription."),
    ("visit", "2026-11-03", "other", "Clinic visit summary", "Green Clinic",
     {}, "General check-up. Visit summary with pulse and blood pressure measurements."),
    ("glucose", "2026-10-17", "lab_report", "Glucose and HbA1c", "City Hospital",
     {"lab_investigations": [{"test_name": "HbA1c", "observed_value": "6.2", "unit": "%"}]},
     "Glycated haemoglobin (HbA1c) and fasting plasma glucose. Blood sugar monitoring."),
    ("lipid", "2025-03-03", "lab_report", "Lipid profile", "Lake Laboratory",
     {"lab_investigations": [{"test_name": "LDL cholesterol", "observed_value": "108", "unit": "mg/dL"}]},
     "Serum lipids and cholesterol. HDL, LDL and triglycerides."),
    ("thyroid-oct", "2024-10-18", "lab_report", "Thyroid function panel", "Lake Laboratory",
     {"lab_investigations": [{"test_name": "TSH"}, {"test_name": "Free T4"}]},
     "Thyroid-stimulating hormone (TSH) and free thyroxine (Free T4) test report."),
    ("tsh-mar", "2024-03-06", "lab_report", "TSH lab report", "City Hospital",
     {"lab_investigations": [{"test_name": "TSH"}]},
     "TSH, Free T4. Follow-up test for thyroid function."),
    ("rx-feb", "2024-02-15", "prescription", "Diabetes follow-up prescription", "City Hospital",
     {"medications": [{"name": "Glucophage", "generic_name": "Metformin"}],
      "diagnoses": [{"condition": "Type 2 diabetes"}]},
     "Follow-up for type 2 diabetes. Glucophage (metformin) recorded."),
    ("xray", "2023-12-05", "lab_report", "Chest radiograph", "Green Clinic",
     {"lab_investigations": [{"test_name": "Chest radiograph"}]},
     "Chest radiograph (CXR), frontal view."),
    ("rx-unknown", None, "prescription", "Prescription scan", "Green Clinic",
     {"medications": [{"name": "Cetirizine"}]}, "Cetirizine is listed. No readable date on this scan."),
    ("ana", "2025-05-07", "lab_report", "Immunology report", "Lake Laboratory",
     {"lab_investigations": [{"test_name": "ANA"}]}, "ANA immunofluorescence screening, HEp-2 substrate."),
    ("esr", "2023-06-18", "lab_report", "Haematology report", "Lake Laboratory",
     {"lab_investigations": [{"test_name": "ESR"}]}, "ESR, Westergren method."),
]


def sample_documents():
    return [
        {"id": key, "record_date": day, "document_type": doc_type, "title": title,
         "kind": {"lab_report": "tests", "prescription": "prescriptions"}.get(doc_type, "other"),
         "ocr_status": "completed", "facility": facility, "details": fields, "ocr_text": content}
        for key, day, doc_type, title, facility, fields, content in SAMPLES
    ]


@lru_cache(maxsize=1)
def sample_embeddings():
    model = get_embedding_model()
    if model is None:
        raise ValueError("Embedding model unavailable")
    vectors = model.encode([item["ocr_text"] for item in sample_documents()], normalize_embeddings=True).tolist()
    for vector in vectors:
        validate_embedding(vector)
    return dict(zip((entry[0] for entry in SAMPLES), vectors))


def tokens(text):
    return re.findall(r"[^\W_]+", text.casefold())


def demo_history(phrase, filters: HistoryFilters, order, offset, mode):
    documents = sample_documents()
    years = sorted({int(d["record_date"][:4]) for d in documents if d["record_date"]}, reverse=True)
    condition = filters.condition.strip()
    condition_vector = None
    vectors = None
    notices = []
    if condition:
        try:
            condition_vector = generate_embedding(condition)
            validate_embedding(condition_vector)
            vectors = sample_embeddings()
        except (ValueError, RuntimeError, OSError):
            condition_vector = None
            notices.append("Related-word condition matching is unavailable. Matching diagnosis and OCR keywords only.")
    scoped = []
    for d in documents:
        day = d["record_date"]
        if filters.kind and d["kind"] != filters.kind:
            continue
        if filters.start and (not day or day < filters.start.isoformat()):
            continue
        if filters.end and (not day or day > filters.end.isoformat()):
            continue
        fields = d["details"]
        if condition:
            diagnoses = " ".join(a.get("condition", "") for a in fields.get("diagnoses", []))
            keyword_text = d["ocr_text"] + " " + str(fields)
            condition_terms = set(tokens(condition))
            keyword_match = condition.casefold() in diagnoses.casefold() or condition_terms <= set(tokens(keyword_text))
            semantic_match = False
            if condition_vector is not None and vectors is not None:
                similarity = fsum(x * y for x, y in zip(vectors[d["id"]], condition_vector))
                semantic_match = similarity >= 0.35
            if not keyword_match and not semantic_match:
                continue
        checks = [
            (filters.facility, d["facility"]),
            (filters.test, " ".join(a["test_name"] for a in fields.get("lab_investigations", []))),
            (filters.medicine, d["ocr_text"] + " " + " ".join(
                " ".join(a.get(key, "") for key in ("name", "brand_name", "generic_name"))
                for a in fields.get("medications", []))),
        ]
        if all(needle.casefold() in haystack.casefold() for needle, haystack in checks):
            scoped.append(d)

    scores = {}
    if phrase:
        terms = tokens(phrase)
        lexical = []
        if mode == "hybrid" and terms:
            for d in scoped:
                source = tokens(d["ocr_text"] + " " + d["title"] + " " + str(d["details"]))
                if set(terms) <= set(source):
                    names = [a["test_name"] for a in d["details"].get("lab_investigations", [])]
                    names += [a[key] for a in d["details"].get("medications", [])
                              for key in ("name", "brand_name", "generic_name") if a.get(key)]
                    lexical.append({"id": d["id"], "exact": any(tokens(name) == terms for name in names),
                                    "score": sum(source.count(term) for term in set(terms))})
        semantic = []
        try:
            query_vector = generate_embedding(phrase)
            validate_embedding(query_vector)
            vectors = sample_embeddings()
            for d in scoped:
                score = fsum(x * y for x, y in zip(vectors[d["id"]], query_vector))
                if score >= 0.35:
                    semantic.append({"id": d["id"], "score": score})
        except (ValueError, RuntimeError, OSError):
            if mode == "vector":
                raise
            notices.append("Related-word search is unavailable. Showing keyword matches.")
        lexical.sort(key=lambda d: (-d["exact"], -d["score"], d["id"]))
        semantic.sort(key=lambda d: (-d["score"], d["id"]))
        scores = rank_documents(lexical, semantic)
        scoped = [dict(d, snippet=d["ocr_text"]) for d in scoped if d["id"] in scores]

    scoped.sort(key=lambda d: d["id"], reverse=True)
    scoped.sort(key=lambda d: d["record_date"] or ("9999" if order == "oldest" else ""),
                reverse=order != "oldest")
    if order == "relevance":
        scoped.sort(key=lambda d: scores.get(d["id"], 0), reverse=True)
    return {"items": scoped[offset:offset + 26], "years": years}, " ".join(notices) or None
