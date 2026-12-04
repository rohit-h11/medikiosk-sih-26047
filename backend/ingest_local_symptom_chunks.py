"""Safely embed and upsert the local GI/respiratory source chunks.

Only chunk IDs in gi_respiratory_source_chunks.json are touched. No table is
cleared, and patient_structured_vectors is never accessed.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from sentence_transformers import SentenceTransformer
from supabase import create_client


BACKEND_DIR = Path(__file__).resolve().parent
CHUNKS_PATH = BACKEND_DIR / "data" / "processed_chunks" / "gi_respiratory_source_chunks.json"
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
BATCH_SIZE = 25


def vector_dimension(value: Any) -> int:
    if isinstance(value, list):
        return len(value)
    if isinstance(value, str):
        numbers = re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", value)
        return len(numbers)
    return 0


def load_chunks() -> list[dict[str, Any]]:
    chunks = json.loads(CHUNKS_PATH.read_text(encoding="utf-8"))
    if not isinstance(chunks, list) or not chunks:
        raise ValueError("The local source chunk file is empty or invalid")
    ids = [chunk.get("chunk_id") for chunk in chunks]
    if any(not value for value in ids) or len(ids) != len(set(ids)):
        raise ValueError("Chunk IDs must be present and unique")
    return chunks


def main() -> None:
    load_dotenv(BACKEND_DIR / ".env")
    supabase_url = os.getenv("SUPABASE_URL", "").strip()
    service_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not supabase_url or not service_key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required")

    chunks = load_chunks()
    model = SentenceTransformer(EMBEDDING_MODEL, local_files_only=True)
    texts = [
        f"{chunk['title']}\n{chunk['content']}\nKeywords: {', '.join(chunk.get('symptom_triggers', []))}"
        for chunk in chunks
    ]
    vectors = model.encode(
        texts,
        batch_size=32,
        normalize_embeddings=True,
        show_progress_bar=True,
    )

    records = []
    for chunk, vector in zip(chunks, vectors):
        metadata = dict(chunk.get("metadata") or {})
        metadata.update({
            "embedding_model": EMBEDDING_MODEL,
            "embedding_recipe": "title + source passage + symptom triggers",
        })
        records.append({
            "chunk_id": chunk["chunk_id"],
            "domain": chunk["domain"],
            "category": chunk["category"],
            "title": chunk["title"],
            "content": chunk["content"],
            "symptom_triggers": chunk.get("symptom_triggers", []),
            "urgency_level": chunk.get("urgency_level", "ROUTINE"),
            "metadata": metadata,
            "embedding": vector.tolist(),
        })

    client = create_client(supabase_url, service_key)
    before = client.table("clinical_reference_vectors").select(
        "chunk_id", count="exact"
    ).limit(1).execute().count
    existing = 0
    for offset in range(0, len(records), BATCH_SIZE):
        batch = records[offset : offset + BATCH_SIZE]
        match = client.table("clinical_reference_vectors").select(
            "chunk_id", count="exact"
        ).in_("chunk_id", [record["chunk_id"] for record in batch]).limit(1).execute()
        existing += match.count or 0
        client.table("clinical_reference_vectors").upsert(
            batch, on_conflict="chunk_id"
        ).execute()

    verified = 0
    for offset in range(0, len(records), BATCH_SIZE):
        ids = [record["chunk_id"] for record in records[offset : offset + BATCH_SIZE]]
        result = client.table("clinical_reference_vectors").select(
            "chunk_id,embedding"
        ).in_("chunk_id", ids).execute()
        verified += len(result.data or [])
        if any(vector_dimension(row.get("embedding")) != 384 for row in result.data or []):
            raise RuntimeError("A stored guideline row has an invalid embedding dimension")

    after = client.table("clinical_reference_vectors").select(
        "chunk_id", count="exact"
    ).limit(1).execute().count
    if verified != len(records):
        raise RuntimeError(f"Only {verified} of {len(records)} uploaded chunks were readable")

    print(f"Guideline rows before: {before}")
    print(f"Source chunks prepared: {len(records)}")
    print(f"Existing chunk IDs updated: {existing}")
    print(f"New chunk IDs inserted: {len(records) - existing}")
    print(f"Guideline rows after: {after}")
    print(f"Verified rows and 384-dimensional embeddings: {verified}")
    print("Patient vectors were not queried, cleared, or modified.")


if __name__ == "__main__":
    main()
