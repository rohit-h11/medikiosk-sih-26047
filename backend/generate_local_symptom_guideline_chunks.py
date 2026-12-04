"""Create source-faithful GI and respiratory guideline chunks from local PDFs.

This script extracts PDF text with PyMuPDF only. It makes no network calls and
does not call an LLM. It writes a separate artifact so the existing generated
clinical knowledge file and patient vectors are left untouched.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import pymupdf


BACKEND_DIR = Path(__file__).resolve().parent
RAW_DIR = BACKEND_DIR / "data" / "raw_guidelines"
OUTPUT_PATH = (
    BACKEND_DIR
    / "data"
    / "processed_chunks"
    / "gi_respiratory_source_chunks.json"
)
MANIFEST_PATH = (
    BACKEND_DIR
    / "data"
    / "processed_chunks"
    / "gi_respiratory_source_chunks.md"
)
MAX_SOURCE_WORDS = 160


@dataclass(frozen=True)
class PageSpec:
    source_file: str
    page: int  # Printed PDF page number, one-based.
    workflow_id: str
    title: str
    scope: str
    age_group: str
    triggers: tuple[str, ...]


# Selected workflow pages only. Titles and age labels follow the source pages;
# age_group is "unspecified" when the source does not state an age group.
PAGES: tuple[PageSpec, ...] = (
    PageSpec(
        "STW_Vol_3_2022.pdf", 31, "acute_gi_bleed_adults",
        "Acute gastrointestinal bleed in adults — Part A", "gastrointestinal",
        "adults", ("gastrointestinal bleeding", "vomiting blood", "blood in vomit",
                   "black stools", "blood in stool", "खून की उल्टी", "मल में खून"),
    ),
    PageSpec(
        "STW_Vol_3_2022.pdf", 32, "acute_gi_bleed_adults",
        "Acute gastrointestinal bleed in adults — Part B", "gastrointestinal",
        "adults", ("gastrointestinal bleeding", "vomiting blood", "black stools",
                   "melena", "खून की उल्टी", "काला मल"),
    ),
    PageSpec(
        "STW_Vol_3_2022.pdf", 33, "jaundice",
        "Jaundice", "gastrointestinal", "unspecified",
        ("jaundice", "yellow eyes", "yellow skin", "dark urine", "पीलिया", "पीली आंखें"),
    ),
    PageSpec(
        "STW_Vol_3_2022.pdf", 34, "liver_failure",
        "Liver failure", "gastrointestinal", "unspecified",
        ("liver failure", "liver disease", "jaundice", "liver failure symptoms", "लिवर"),
    ),
    PageSpec(
        "STW_Vol_3_2022.pdf", 36, "appendicitis",
        "Appendicitis", "gastrointestinal", "unspecified",
        ("appendicitis", "abdominal pain", "stomach pain", "right lower abdominal pain",
         "पेट दर्द", "पेट में दर्द"),
    ),
    PageSpec(
        "STW_Vol_3_2022.pdf", 37, "common_bile_duct_stone",
        "Common bile duct stone", "gastrointestinal", "unspecified",
        ("bile duct stone", "gallstone", "jaundice", "abdominal pain", "पित्त की पथरी"),
    ),
    PageSpec(
        "STW_Vol_3_2022.pdf", 39, "gall_stone_disease",
        "Gall stone disease", "gastrointestinal", "unspecified",
        ("gallstone", "gall bladder pain", "upper abdominal pain", "पित्त की पथरी",
         "पेट दर्द"),
    ),
    PageSpec(
        "STW_Vol_3_2022.pdf", 69, "constipation",
        "Constipation", "gastrointestinal", "unspecified",
        ("constipation", "hard stool", "difficulty passing stool", "कब्ज", "मल त्याग"),
    ),
    PageSpec(
        "STW_Manual_v1.pdf", 45, "acute_diarrhea",
        "Acute diarrhea", "gastrointestinal", "children",
        ("diarrhea", "loose stools", "watery stools", "blood in stool", "dehydration",
         "दस्त", "पतले दस्त", "मल में खून"),
    ),
    PageSpec(
        "STW_Manual_v1.pdf", 17, "acute_rhinosinusitis",
        "Acute rhinosinusitis", "respiratory", "unspecified",
        ("cold", "runny nose", "nasal congestion", "sinus pain", "sinusitis",
         "नाक बहना", "नाक बंद", "साइनस"),
    ),
    PageSpec(
        "STW_Manual_v1.pdf", 18, "chronic_rhinosinusitis",
        "Chronic rhinosinusitis", "respiratory", "unspecified",
        ("chronic sinusitis", "nasal congestion", "nasal discharge", "facial pain",
         "साइनस", "नाक बंद"),
    ),
    PageSpec(
        "STW_Manual_v1.pdf", 23, "pharyngitis_sore_throat",
        "Pharyngitis and sore throat", "respiratory", "unspecified",
        ("sore throat", "throat pain", "pharyngitis", "गले में दर्द", "गले में खराश"),
    ),
    PageSpec(
        "STW_Manual_v1.pdf", 50, "severe_pneumonia_children",
        "Severe pneumonia in children", "respiratory", "children",
        ("cough", "cold", "difficulty breathing", "fast breathing", "pneumonia",
         "खांसी", "जुकाम", "सांस लेने में कठिनाई", "तेज सांस"),
    ),
    PageSpec(
        "STW_Manual_v1.pdf", 61, "acute_respiratory_infection_adults",
        "Acute respiratory infection in adults", "respiratory", "adults",
        ("cough", "cold", "runny nose", "sore throat", "breathlessness",
         "upper respiratory infection", "खांसी", "जुकाम", "गले में खराश"),
    ),
)


def clean_block(text: str) -> str:
    """Normalize PDF ligatures and whitespace without rewriting the wording."""
    text = unicodedata.normalize("NFKC", text)
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def split_oversized_block(text: str) -> list[str]:
    """Keep PDF text blocks intact when possible; split long blocks by lines."""
    if len(text.split()) <= MAX_SOURCE_WORDS:
        return [text]

    pieces: list[str] = []
    current: list[str] = []
    current_words = 0
    for line in text.splitlines():
        words = line.split()
        if len(words) > MAX_SOURCE_WORDS:
            # Very long lines are uncommon in these diagram PDFs. Split at word
            # boundaries so no content is lost or truncated.
            line_pieces = [
                " ".join(words[i : i + MAX_SOURCE_WORDS])
                for i in range(0, len(words), MAX_SOURCE_WORDS)
            ]
        else:
            line_pieces = [line]

        for piece in line_pieces:
            piece_words = len(piece.split())
            if current and current_words + piece_words > MAX_SOURCE_WORDS:
                pieces.append("\n".join(current))
                current, current_words = [], 0
            current.append(piece)
            current_words += piece_words
    if current:
        pieces.append("\n".join(current))
    return pieces


def page_passages(page: pymupdf.Page) -> list[str]:
    """Group source text blocks into bounded passages in PDF coordinate order."""
    units: list[str] = []
    for block in page.get_text("blocks", sort=True):
        text = clean_block(block[4])
        if text:
            units.extend(split_oversized_block(text))

    passages: list[str] = []
    current: list[str] = []
    current_words = 0
    for unit in units:
        unit_words = len(unit.split())
        if current and current_words + unit_words > MAX_SOURCE_WORDS:
            passages.append("\n\n".join(current))
            current, current_words = [], 0
        current.append(unit)
        current_words += unit_words
    if current:
        passages.append("\n\n".join(current))
    return passages


def extract_page(spec: PageSpec) -> list[dict]:
    pdf_path = RAW_DIR / spec.source_file
    if not pdf_path.is_file():
        raise FileNotFoundError(f"Source PDF not found: {pdf_path}")

    document = pymupdf.open(pdf_path)
    if spec.page < 1 or spec.page > len(document):
        raise ValueError(f"{spec.source_file} has no page {spec.page}")

    passages = page_passages(document[spec.page - 1])
    records: list[dict] = []
    source_key = (
        "icmr_stw_v3_2022"
        if spec.source_file == "STW_Vol_3_2022.pdf"
        else "icmr_stw_manual_v1"
    )
    for index, source_text in enumerate(passages, start=1):
        chunk_id = f"{source_key}_{spec.workflow_id}_p{spec.page}_c{index:02d}"
        content = (
            f"Source workflow: {spec.title}\n"
            f"Source document: {spec.source_file}, page {spec.page}\n"
            f"Source passage: {index} of {len(passages)} on this page\n\n"
            f"{source_text}"
        )
        records.append(
            {
                "chunk_id": chunk_id,
                "domain": "allopathy",
                "category": "treatment_protocol",
                "title": f"{spec.title} — source passage {index}",
                "content": content,
                "symptom_triggers": list(spec.triggers),
                "urgency_level": "ROUTINE",
                "metadata": {
                    "source_document": spec.source_file,
                    "source_page": spec.page,
                    "page_number": spec.page,
                    "guideline_body": "Department of Health Research, Ministry of Health and Family Welfare, Government of India",
                    "system": "allopathic",
                    "clinical_scope": spec.scope,
                    "age_group": spec.age_group,
                    "workflow_id": spec.workflow_id,
                    "search_terms_curated": True,
                    "source_text_extracted": True,
                    "source_text_method": "PyMuPDF text blocks; whitespace and ligature normalization only",
                    "passage_number_on_page": index,
                    "passages_on_page": len(passages),
                    "urgency_level_is_schema_default": True,
                },
            }
        )
    document.close()
    return records


def main() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    chunks: list[dict] = []
    workflow_counts: dict[str, int] = {}
    for spec in PAGES:
        records = extract_page(spec)
        workflow_counts[spec.workflow_id] = workflow_counts.get(spec.workflow_id, 0) + len(records)
        chunks.extend(records)

    chunk_ids = [chunk["chunk_id"] for chunk in chunks]
    if len(chunk_ids) != len(set(chunk_ids)):
        raise ValueError("Generated duplicate chunk IDs")
    if not chunks:
        raise ValueError("No source chunks were generated")

    OUTPUT_PATH.write_text(
        json.dumps(chunks, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    workflows = {}
    for spec in PAGES:
        info = workflows.setdefault(
            spec.workflow_id,
            {
                "title": spec.title.split(" — Part ")[0],
                "scope": spec.scope,
                "age_group": spec.age_group,
                "source_document": spec.source_file,
                "pages": [],
            },
        )
        info["pages"].append(spec.page)
    for workflow_id, info in workflows.items():
        info["pages"] = sorted(set(info["pages"]))
        info["chunk_count"] = workflow_counts[workflow_id]

    manifest = [
        "# Local GI and respiratory source chunks",
        "",
        "Generated from the repository PDFs with PyMuPDF. No LLM or network calls were made.",
        "Source wording is retained; only whitespace and typographic ligatures are normalized.",
        "Each passage includes its exact PDF filename and printed page number.",
        "",
        f"Total chunks: **{len(chunks)}**",
        "",
        "| Scope | Workflow | Age label in source | Source pages | Chunks |",
        "|---|---|---|---:|---:|",
    ]
    for workflow_id, info in workflows.items():
        manifest.append(
            f"| {info['scope']} | {info['title']} | {info['age_group']} | "
            f"{', '.join(map(str, info['pages']))} ({info['source_document']}) | "
            f"{info['chunk_count']} |"
        )
    manifest.extend(
        [
            "",
            "## Scope gaps in these local sources",
            "",
            "These pages do not provide a standalone general dyspepsia, gastritis, or reflux workflow, nor a standalone common-cold self-care workflow. The respiratory pages cover acute respiratory infection, rhinosinusitis, sore throat, and severe pneumonia in children. The GI set includes source-specific workflows such as acute diarrhea, constipation, jaundice, and surgical/GI conditions; it is not a general abdominal-pain protocol.",
            "",
            "The separate `ingest_local_symptom_chunks.py` script embeds and upserts these IDs without clearing any table. Clinical approval is still required before using guideline content as live patient guidance.",
            "",
        ]
    )
    MANIFEST_PATH.write_text("\n".join(manifest), encoding="utf-8")
    print(f"Wrote {len(chunks)} chunks to {OUTPUT_PATH}")
    print(f"Wrote source and scope manifest to {MANIFEST_PATH}")


if __name__ == "__main__":
    main()
