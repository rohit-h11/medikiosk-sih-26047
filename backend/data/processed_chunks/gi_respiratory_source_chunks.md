# Local GI and respiratory source chunks

Generated from the repository PDFs with PyMuPDF. No LLM or network calls were made.
Source wording is retained; only whitespace and typographic ligatures are normalized.
Each passage includes its exact PDF filename and printed page number.

Total chunks: **87**

| Scope | Workflow | Age label in source | Source pages | Chunks |
|---|---|---|---:|---:|
| gastrointestinal | Acute gastrointestinal bleed in adults | adults | 31, 32 (STW_Vol_3_2022.pdf) | 10 |
| gastrointestinal | Jaundice | unspecified | 33 (STW_Vol_3_2022.pdf) | 4 |
| gastrointestinal | Liver failure | unspecified | 34 (STW_Vol_3_2022.pdf) | 7 |
| gastrointestinal | Appendicitis | unspecified | 36 (STW_Vol_3_2022.pdf) | 7 |
| gastrointestinal | Common bile duct stone | unspecified | 37 (STW_Vol_3_2022.pdf) | 4 |
| gastrointestinal | Gall stone disease | unspecified | 39 (STW_Vol_3_2022.pdf) | 5 |
| gastrointestinal | Constipation | unspecified | 69 (STW_Vol_3_2022.pdf) | 5 |
| gastrointestinal | Acute diarrhea | children | 45 (STW_Manual_v1.pdf) | 11 |
| respiratory | Acute rhinosinusitis | unspecified | 17 (STW_Manual_v1.pdf) | 6 |
| respiratory | Chronic rhinosinusitis | unspecified | 18 (STW_Manual_v1.pdf) | 6 |
| respiratory | Pharyngitis and sore throat | unspecified | 23 (STW_Manual_v1.pdf) | 6 |
| respiratory | Severe pneumonia in children | children | 50 (STW_Manual_v1.pdf) | 8 |
| respiratory | Acute respiratory infection in adults | adults | 61 (STW_Manual_v1.pdf) | 8 |

## Scope gaps in these local sources

These pages do not provide a standalone general dyspepsia, gastritis, or reflux workflow, nor a standalone common-cold self-care workflow. The respiratory pages cover acute respiratory infection, rhinosinusitis, sore throat, and severe pneumonia in children. The GI set includes source-specific workflows such as acute diarrhea, constipation, jaundice, and surgical/GI conditions; it is not a general abdominal-pain protocol.

The separate `ingest_local_symptom_chunks.py` script embeds and upserts these IDs without clearing any table. Clinical approval is still required before using guideline content as live patient guidance.
