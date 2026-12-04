# Ayurveda code assignment changes

Date: 3 November 2026

## New flow

Interview evidence search → interview closure and provisional condition → verified NAMASTE lookup → final LLM summary → application-attached code label.

- Interview guideline queries explicitly select `treatment_protocol` and `diagnostic_criteria` before top-k ranking. `morbidity_code` cards cannot compete for those slots. These are the guideline categories in the current index; new guideline categories must be added to this allowlist when ingestion expands.
- Ayurveda planning responses must contain null code and null summary, including the closing planning response. Ordinary interview turns do not invoke code lookup.
- On closure, the proposed primary condition is matched against a catalog exported directly from the original XLS. Exact normalized names resolve directly. Otherwise, a separate code-only vector search supplies up to five candidates, checked against the source catalog before the configured model reviews them.
- Ambiguous, absent, or unsupported matches remain unresolved. A code returned outside the verified candidate set fails explicitly. A lookup outage is an error, not an empty match.
- Alphabetic-only classification roots are excluded from automatic assignment. This is a conservative eligibility rule, not a complete clinical ontology review.
- The catalog includes 2,909 source rows with original codes and short/long definitions; the one missing-code row is excluded. Source filename, row and SHA-256 are retained. `AYU-2126` cannot be assigned. Future code-card generation also skips missing official codes instead of inventing them.
- After code resolution, the same configured Groq model creates the final summary from patient facts and the mapping. The application appends the authoritative code label and preserves mapping provenance in state. A verified mapping is explicitly labelled **provisional pending clinician review**, not a confirmed diagnosis.
- Emergencies skip condition-code lookup; no code is forced for an emergency or missing impression.
- Existing code-card snippets accumulated by older sessions are excluded from model context. Previously assigned provisional state codes are cleared before a new interview turn.
- No reference or patient database records were changed by this task.

## Model calls and quota handling

Normal interview turns still make one response-model call. Closure adds one final-summary call. Nonexact code matching additionally uses one candidate-review call, all with the same configured model. These are separate tasks, not model fallbacks.

Candidate review and final summaries use smaller completion budgets and low reasoning effort. Each provider call is attempted once. Rate-limit errors and other provider failures propagate immediately; there is no automatic retry or cooldown. Rate limiting is deferred to later work.

## Automated validation

52 tests passed across `test_namaste_assignment.py`, `test_strict_pipeline.py`, and `test_history_ingestion.py`.

Coverage includes exact-name lookup, fabricated-code exclusion, source candidate validation, ambiguous/no-match behavior, lookup failures, code filtering before guideline ranking, null code/summary enforcement during planning, mapping-before-summary ordering, unchanged allopathy response behavior, no lookup on continuing turns, and immediate propagation of errors without retry. Devanagari vowel marks are preserved during normalization.

## Live validation

The smoke-test script uses actual Supabase retrieval and the configured Groq model with a synthetic closed interview. It does not save a patient, interview, or history vector. The final successful run is recorded in `ayurveda-coding-live-validation.json`.

Final live result: five guideline results were all `treatment_protocol`; none were code entries. The working impression “Amlapitta (Pitta predominant digestive upset)” matched the general source entry **SM39(EB-4)** at spreadsheet row **555**. The final summary was generated afterward and the application appended the provisional verified mapping.

An earlier live run selected a real but overly specific Kapha–Pitta subtype. This prompted an alias fix (amlapitta/amlapittam and parenthetical glosses), a conservative check rejecting newly introduced dosha qualifiers in semantic selections, and a regression test. Model-written code labels in summary prose are rejected; the code label is added by the application from the validated mapping. Final narrative receives condition names and mapping status rather than raw code identifiers. These checks improve mapping discipline but do not replace clinician review of diagnosis or summary accuracy.

Initial unpaced runs encountered Groq HTTP 429 token-per-minute limits during selection/finalization. Another initial fixture attempted to force closure after one statement and was rejected by the existing turn-limit guard; the final fixture includes the clinician wrap-up question and patient closure response. These failures were surfaced rather than converted to substitute answers. The temporary finalization cooldown was subsequently removed at the user’s request. The recorded live result predates that removal; the updated automated test verifies immediate failure with no retry.

## Operational notes

- Restart/reload the backend to use these changes.
- Ship `backend/data/processed_chunks/verified_namaste_catalog.json` with the backend. Rebuild it with `scripts/build_verified_namaste_catalog.py` when replacing the authoritative spreadsheet. Building requires pandas/xlrd; runtime lookup only reads JSON.
- Existing semantic code cards remain search candidates, but only entries found in the new catalog can be selected. Changes to the spreadsheet should be accompanied by refreshed candidate embeddings.
- PDF coverage and clinical correctness of proposed conditions remain separate work. Source existence checks prevent fabricated identifiers; they do not independently prove that a clinician would select that diagnosis or code.
