"""Single-provider dialogue generation. Dependency failures propagate to the kiosk."""
import json
import logging
import os
import re
from typing import Optional

from app.config import settings
from app.ai.dialogue.models import RedFlagAlert
from app.core.pipeline import PipelineError, log_event, provider_post


async def call_dialogue_llm(system_prompt: str, user_prompt: str, schema_model) -> dict:
    return await generate_gemini_json(
        settings.GEMINI_DIALOGUE_MODEL, system_prompt, [{"text": user_prompt}], schema_model,
        max_tokens=settings.DIALOGUE_MAX_TOKENS,
        thinking_level=getattr(schema_model, "thinking_level", "MEDIUM"),
    )


async def generate_gemini_json(
    model: str, system_prompt: str, parts: list[dict], schema_model, *,
    max_tokens: int, thinking_level: str,
) -> dict:
    api_key = (os.getenv("GEMINI_API_KEY") or settings.GEMINI_API_KEY or os.getenv("GOOGLE_API_KEY") or "").strip()
    if not api_key or api_key.lower().startswith("your-"):
        raise PipelineError("llm", "missing_api_key", "Gemini API key is not configured. Ask the operator to configure it.", status_code=503)
    log_event("llm.request", provider="gemini", model=model)
    data = await provider_post(
        "llm", "Gemini", f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        headers={"x-goog-api-key": api_key},
        timeout=settings.DIALOGUE_TIMEOUT_SECONDS,
        json={
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "maxOutputTokens": min(
                    max_tokens, getattr(schema_model, "completion_token_limit", max_tokens),
                ),
                "thinkingConfig": {"thinkingLevel": thinking_level},
                "responseMimeType": "application/json",
                "responseJsonSchema": schema_model.model_json_schema(),
            },
        },
    )
    try:
        candidate = data["candidates"][0]
        if candidate.get("finishReason") != "STOP":
            raise ValueError("Incomplete or refused output")
        content = "".join(part.get("text", "") for part in candidate["content"]["parts"] if not part.get("thought"))
        result = schema_model.model_validate_json(content).model_dump()
    except (AttributeError, KeyError, IndexError, TypeError, ValueError) as exc:
        log_event("llm.invalid_response", level=logging.ERROR, provider="gemini", model=model,
                  exception_type=type(exc).__name__)
        raise PipelineError("llm", "invalid_response", "The AI returned an incomplete or invalid response. Please try again.", retryable=True) from None
    log_event("llm.response", provider="gemini", model=model, usage=data.get("usageMetadata"),
              content={k: v for k, v in result.items() if k != "reasoning"})
    return result


# Standalone explicit emergency-screening API. Not used as a dialogue fallback.
RED_FLAG_PATTERNS = [
    # Cardiovascular Emergencies (STEMI, Acute Coronary, Aortic Dissection, Malignant Arrhythmia)
    (
        r"\b(crushing|substernal|radiat(?:es|ing)\s+to\s+(?:left\s+arm|jaw|back|shoulder)|chest\s+(?:pressure|tightness|pain).*(?:sweat|diaphoresis|dizziness|faint|vomit|pallor|cold)|heart\s+attack|retrosternal|elephant\s+sitting|syncope.*loss\s+of\s+consciousness|systolic\s+bp\s+80|cad.*chest\s+tightness|pink\s+frothy\s+sputum)\b",
        "CRITICAL",
        "Cardiovascular Emergency",
        "Acute coronary syndrome, STEMI, or cardiogenic shock suspected. Immediate ECG & resuscitation."
    ),
    # Cerebrovascular & Neurological (Stroke FAST, Subarachnoid Hemorrhage, Status Epilepticus)
    (
        r"\b(facial\s+droop|slurred\s+speech|one\s+sided\s+weakness|paralysis|stroke|thunderclap\s+headache|worst\s+headache\s+of\s+my\s+life|tonic\s+clonic\s+seizure|asymmetric\s+pupil|unresponsive|ataxia.*inability\s+to\s+move|sudden\s+loss\s+of\s+vision.*facial\s+numbness)\b",
        "CRITICAL",
        "Cerebrovascular / Neurological Emergency",
        "Acute stroke (FAST criteria), acute intracranial hemorrhage, or active seizure. Immediate neuro triage."
    ),
    # Respiratory & Airway (Stridor, Foreign Body, Silent Chest, Severe Hypoxemia)
    (
        r"\b(cannot\s+breathe|gasping|severe\s+shortness\s+of\s+breath|stridor|cyanosis|lips\s+turning\s+blue|silent\s+chest|respiratory\s+distress|choking\s+on\s+foreign\s+body|respiratory\s+arrest|intercostal\s+retractions|tracheal\s+tug)\b",
        "CRITICAL",
        "Respiratory Emergency",
        "Critical airway compromise or impending respiratory failure. Immediate oxygen & airway support."
    ),
    # Hemorrhage, Shock, Anaphylaxis & Ayurvedic Arishta Lakshana (Severe Dehydration / Dhatukshaya)
    (
        r"\b(vomiting.*(?:blood|clots)|coughing.*blood|hemoptysis|hematemesis|black\s+tarry|profuse\s+watery\s+diarrhea.*(?:cold|faint|sunken)|delirium.*rigid\s+neck|arishta\s+lakshana|clammy\s+extremities.*thready\s+pulse|anaphylaxis|septic\s+shock|postpartum.*heavy.*hemorrhage|penetrating\s+abdominal\s+trauma)\b",
        "HIGH",
        "Severe Hemorrhage / Shock / Arishta Lakshana",
        "Severe active internal hemorrhage, anaphylaxis, severe shock, or Ayurvedic Arishta Lakshana. Immediate ICU / Emergency triage."
    )
]

def scan_text_for_red_flags(text: str) -> Optional[RedFlagAlert]:
    """Fast regex-based triage for high-risk red-flag clinical presentations."""
    text_lower = text.lower()
    for pattern, severity, category, message in RED_FLAG_PATTERNS:
        match = re.search(pattern, text_lower)
        if match:
            return RedFlagAlert(
                is_red_flag=True,
                severity=severity,
                category=category,
                triggers=[match.group(0)],
                emergency_message=message
            )
    return None
