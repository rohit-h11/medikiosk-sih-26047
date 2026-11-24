"""Build the runtime code authority directly from the original spreadsheet.

Requires pandas/xlrd only at build time; production reads JSON, not spreadsheets.
No synthetic codes or generated definitions are used.
"""
import hashlib
import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


def clean(value):
    value = " ".join(str(value).split())
    return "" if value in {"-", "--", "nan", "None"} else value


def build():
    source = ROOT / "backend/data/raw_guidelines/NATIONAL AYURVEDA MORBIDITY CODES.xls"
    frame = pd.read_excel(source).fillna("")
    rows = []
    for index, row in frame.iterrows():
        code = clean(row["NAMC_CODE"])
        if not code:
            continue
        rows.append({
            "code": code, "source_row": int(index) + 2,
            "names": [clean(row[k]) for k in ["NAMC_term", "NAMC_term_diacritical", "NAMC_term_DEVANAGARI", "Name English", "Name English Under Index"] if clean(row[k])],
            "short_definition": clean(row["Short_definition"]),
            "long_definition": clean(row["Long_definition"]),
            # Alphabetic-only classification roots are not auto-assigned.
            "assignable": any(c.isdigit() for c in code),
        })
    result = {"source": source.name, "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "rows": rows}
    destination = ROOT / "backend/data/processed_chunks/verified_namaste_catalog.json"
    destination.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {len(rows)} source-backed entries to {destination}")


if __name__ == "__main__":
    build()
