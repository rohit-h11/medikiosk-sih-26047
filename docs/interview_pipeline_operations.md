# Interview pipeline: one model, explicit failures

The dynamic interview uses Gemini `gemini-3.6-flash` for questions, structured
clinical state, and summaries. Standard turns use one dialogue request with strict
JSON schema validation. A completed Ayurveda interview can use additional calls to
the same model for coding and the final summary.
An invalid, incomplete, refused, or unsuccessful model response fails the turn.

The explicitly designed Prakriti/Dashavidha questionnaires remain static assessments.
The standalone `/dialogue/red-flag-check` endpoint remains available; dynamic dialogue
red flags come from the LLM. Demo ABDM login is unchanged and is not real authentication.

The kiosk submits one recording after push-to-talk ends. The interview transcribes
that recording with Sarvam and uses Sarvam for translation and speech synthesis.
Gemini `gemini-3.6-flash` handles cloud document extraction. Supabase stores and retrieves patient data.

## Configure

1. Set `GEMINI_API_KEY` in `backend/.env`. Interview dialogue and cloud OCR use the same key.
   For the free demo, use a free-tier project and synthetic or de-identified inputs.
2. The defaults are `GEMINI_DIALOGUE_MODEL=gemini-3.6-flash`, `DIALOGUE_MAX_TOKENS=4096`,
   `DIALOGUE_TIMEOUT_SECONDS=30`, and `RAG_TIMEOUT_SECONDS=5`.
3. Keep valid Sarvam credentials and correct the Supabase project URL/credentials.
   Both `match_clinical_guidelines` and `match_patient_history` RPCs must be available.
4. Restart the backend after configuration changes.

Check the project's active quota in [Google AI Studio](https://aistudio.google.com/rate-limit).
Use representative synthetic interviews to assess clinical quality and response times.

FastAPI startup checks Gemini dialogue and OCR with synthetic generation requests.
The dialogue probe retries once on a timeout or HTTP 503 using the same model.
It checks Sarvam translation, speech synthesis, and speech-to-text. Supabase probes
cover Auth settings, the patients table, the document bucket, and both retrieval
RPCs without writing records. The app starts serving after those checks and local
embedding initialization succeed. The backend terminal lists failed checks and
their reasons. Model-loading failures can also indicate a missing Hugging Face cache
or an unavailable first download.

## Trace a turn

Each `medikiosk.pipeline` log entry is JSON with `event`, `request_id`, and `session_id`.
The response header `X-Request-ID` and the kiosk's error reference identify that request.

| Event | Evidence |
| --- | --- |
| `sarvam.transcription` | Native transcript, detected language, probability, safety result, Sarvam request ID |
| `sarvam.input_translation` / `turn.input` | English text actually used by the interview |
| `rag.started` | Contextual search query, patient scope, domain, threshold, top-k |
| `rag.source` | Source, match count, IDs, similarity scores, returned rows |
| `rag.context` | Current-turn snippets after formatting/truncation |
| `llm.context` | Accumulated retrieved snippets and confirmed state actually supplied to the model |
| `llm.request` / `llm.response` | Model, token usage, validated response (without model reasoning) |
| `sarvam.translation` / `sarvam.speech` | Translated text, spoken text, language, audio byte count |
| `provider.failed` / `turn.failed` | Stage, error code, upstream status/type/code, elapsed time where available |
| `turn.saved` / `turn.completed` | Successful persistence and full SSE turn duration |

Set `DIALOGUE_LOG_CONTENT=true` for the requested full development trace. With `false`
(the code default), content is omitted while status/count/timing metadata stays visible.
Full content logs contain health information; use consented/test records and turn this
off for shared production logs. Keys are redacted and raw audio/authorization headers
are never logged. Third-party HTTP URL logs are suppressed to avoid query-key leakage.

## Failure behavior

- Missing/expired keys, denied access, unavailable models, rate limits, connection errors,
  and timeouts are explicit errors. There is no automatic second provider call.
- Speech or translation failure does not substitute `Audio received` or untranslated text.
- Record search failure does not become an empty search result. A genuine successful
  zero-match response is valid; the model is told no records were retrieved.
- The strict interview RAG path bypasses the legacy permanent circuit breaker and tries
  again on a new request. It embeds once and queries the two collections concurrently.
- SSE has already sent HTTP 200 when work starts: failures end with an `error` event,
  not `done`. The UI displays the error, removes the unfinished turn, and does not replay
  the request against another endpoint. Plain JSON routes return 4xx/5xx.
- Dynamic conversation messages and state are committed together only after required
  output stages succeed. Interrupted/failed streams do not commit partial turns.
- Summary indexing into Supabase after completion is a separate background operation.
  Its failure is logged; the completed conversation remains saved locally.

The middleware's response-start timing is not full voice latency. Use `turn.completed`
for full streaming-turn timing. A process restart does not fix expired credentials or a
bad Supabase hostname.

## Offline checks

From `backend`:

```powershell
venv/Scripts/python.exe -m pytest tests/test_strict_pipeline.py tests/test_dialogue_protocols.py tests/test_progressive_localization.py tests/test_conversational_rag_query.py -q
```

These tests mock network transports and do not call paid APIs. From `frontend`, run
`npm run build` for the TypeScript and production build checks.
