"""Deterministic history validation and identities; no provider calls."""
import hashlib
import json
import math
import re
from uuid import NAMESPACE_URL, uuid5


_EMPTY = {"", "n/a", "na", "none", "null", "unknown", "unknown date",
          "none recorded", "not recorded", "not available", "no specific diagnosis listed",
          "intake completed"}


def has_value(value):
    if isinstance(value, dict):
        return any(has_value(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(has_value(v) for v in value)
    if value is None:
        return False
    return str(value).strip().strip(".").lower() not in _EMPTY


def useful_chunk(chunk):
    """Check clinical fields when available, otherwise legacy section text.

    Explicit negatives (e.g. 'no known allergies') remain meaningful. Dates,
    facilities and extraction confidence alone do not establish clinical content.
    """
    if not has_value(chunk.get("content")):
        return False
    meta = chunk.get("metadata") or {}
    fields = {
        "clinical_summary": ("diagnoses", "chief_complaints"),
        "medications": ("medications",),
        "lab_reports": ("lab_investigations",),
        "ayurvedic_assessment": ("ayurvedic_assessment", "diet_and_lifestyle_advice"),
    }.get(chunk.get("chunk_type"), ())
    if any(k in meta for k in fields):
        return any(has_value(meta.get(k)) for k in fields)
    # Compatibility with previously generated chunks lacking structured metadata.
    for line in chunk["content"].splitlines():
        line = line.strip().lstrip("#*- ").strip()
        if not line or line.startswith("[Patient:"):
            continue
        key, sep, value = line.partition(":")
        if key.lower() in {"document date", "facility", "medicine system"}:
            continue
        if re.match(r"^(ayurvedic clinical assessment|prescribed medications|lab investigation results)\b", line, re.I):
            continue
        if has_value(value if sep else line):
            return True
    return False


def history_id(patient_id, source_kind, source_id, section):
    key = json.dumps([patient_id, source_kind, source_id, section], ensure_ascii=False)
    return str(uuid5(NAMESPACE_URL, key))


def document_content_id(document_type, document_date, chunks):
    payload = [document_type, document_date, sorted(
        (c.get("chunk_type", "clinical_summary"), c.get("content", "").strip()) for c in chunks)]
    return "content:" + hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def validate_embedding(vector):
    if len(vector) != 384 or not all(math.isfinite(v) for v in vector) or not any(vector):
        raise ValueError("History embedding must be a finite, nonzero 384-dimensional vector")
