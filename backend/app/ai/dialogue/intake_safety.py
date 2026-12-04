"""Short, source-backed history prompts for an open safety question."""

from typing import Literal

IntakeSafetyTopic = Literal[
    "breathing", "chest_discomfort", "bleeding", "sudden_weakness_or_speech",
    "loss_of_consciousness", "severe_or_sudden_abdominal_pain",
]

# This catalogue supports intake. The existing emergency decision and patient
# message do not depend on finding a match in this catalogue.
SAFETY_GUIDANCE = {
    "breathing": (
        "Clarify whether the breathing difficulty is happening now and how much it affects speaking or breathing.",
        "https://www.nhs.uk/symptoms/shortness-of-breath/",
    ),
    "chest_discomfort": (
        "Clarify whether the discomfort is present now and when it began. If still unknown, ask about one "
        "relevant accompanying symptom, such as breathing difficulty or light-headedness.",
        "https://www.nhs.uk/symptoms/chest-pain/",
    ),
    "bleeding": (
        "Clarify where the patient saw blood and whether the bleeding is continuing. Keep patient observations "
        "separate from any possible cause.",
        "https://medlineplus.gov/ency/article/001927.htm",
    ),
    "sudden_weakness_or_speech": (
        "Record when the change began. Clarify the reported change in speech or whether weakness affects one "
        "side. Record a recent change even if the patient says it has stopped.",
        "https://www.nhs.uk/conditions/stroke/symptoms/",
    ),
    "loss_of_consciousness": (
        "Clarify whether the patient passed out and whether they have recovered. If the report is from a "
        "witness, record who observed it.",
        "https://medlineplus.gov/ency/article/001927.htm",
    ),
    "severe_or_sudden_abdominal_pain": (
        "Clarify whether the patient described sudden onset or severe pain and whether it is happening now. "
        "Keep past episodes separate from what the patient reports today.",
        "https://medlineplus.gov/ency/article/001927.htm",
    ),
}
