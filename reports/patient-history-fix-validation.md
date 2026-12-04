# Patient history fix and validation

Date: 2 November 2026

## Implemented

- Empty OCR sections are rejected before embedding. Structured diagnoses/complaints, medication, lab and Ayurveda fields are checked; known placeholder text is rejected for legacy chunks without those fields.
- Explicit negative findings remain valid. A medication or lab section does not need a diagnosis to be saved.
- Unsuccessful OCR payloads and invalid/zero/nonfinite embeddings are not stored.
- Document section IDs are deterministic from patient, document, category and section index. Upsert uses the existing primary-key constraint, preventing duplicate rows on retries and updating the same section when its content changes.
- Interview summary IDs are deterministic from patient and session. Repeated saves update one summary; new sessions remain separate records.
- Caller-provided patient identity takes precedence over extracted chunk metadata.
- Upload SHA-256, dHash and pHash checks were not modified. No extra LLM calls were added.
- OCR background logs report the number of useful chunks saved rather than unconditional generic ingestion success.

This is an extracted-content check, not a general classifier proving that every upload is medical. Incorrectly extracted nonempty facts still require extraction-quality controls. A summary retry still computes an embedding but does not create a duplicate database row.

## Cleanup

23 existing patient-history vector rows were backed up and deleted with user authorization. Backup: `test-history-backup-20261102T094919Z.json` in this directory.

Only `patient_structured_vectors` was cleared. Patient profiles, original document records/uploads and their hash information, guideline/code vectors, and chat/session records were preserved. Existing chat records were not erased; this cleanup targets searchable patient history. Existing uploads may still be recognized as duplicates by the unchanged upload gate.

## Automated validation

37 tests passed across `backend/tests/test_history_ingestion.py` and `backend/tests/test_strict_pipeline.py`.

Covered empty-chunk exclusion before embedding, useful negative findings, repeated/concurrent saves through a mock database, section updates, separate patients/documents/sessions, blank summary exclusion, invalid embeddings, and unsuccessful OCR payloads. Existing strict interview pipeline tests also passed.

## Live Supabase validation

Used the actual cached BGE embedding model, production history ingestion functions, and deployed `match_patient_history` RPC. No OCR/response LLM requests were made. The synthetic fixtures started at the extracted-content boundary, so this is not an end-to-end image OCR test.

| Query | Expected first result | Actual first result | Cosine similarity |
|---|---|---|---:|
| Patient's HbA1c and fasting glucose | Lab report | HbA1c 8.2%; glucose 168 mg/dL | 0.793272 |
| Left knee X-ray findings | Radiology report | Joint-space narrowing; no fracture | 0.768853 |
| Migraine, nausea, light sensitivity | Updated interview summary | Headaches for three weeks | 0.792423 |

- Saving the same document twice retained one lab chunk.
- An empty overview in that document was not stored.
- Saving a session summary twice retained its updated text in one row.
- The three intended useful records occupied exactly three rows.
- A different patient ID returned no synthetic records.
- All synthetic records were removed afterward; the history vector table had **zero rows** at verification.

Detailed output is in `patient-history-validation.json`.

## What the result establishes

The filtering, stable save identities, patient scoping, and real vector retrieval worked for these controlled examples. Three successful queries do not establish broad clinical retrieval accuracy. PDF relevance and the existing 250-character interview history-snippet limit were not changed by this task. No semantic-similarity deduplication was introduced.

The application backend must load the updated files (automatic reload or restart) before subsequent uploads/interviews use these changes.
