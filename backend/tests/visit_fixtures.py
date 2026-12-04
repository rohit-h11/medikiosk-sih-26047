"""Synthetic providers for the patient journey tests and local browser verification."""

import json
import os
from types import SimpleNamespace

from fastapi import FastAPI

from app.ai.dialogue import llm_client
from app.ai.dialogue.protocols.allopathy import AllopathyProtocol
from app.ai.rag import retriever
from app.api.v1.endpoints import interview, patient_auth, patient_history
from app.api.v1.router import api_router
from app.config import settings
from app.core import visit_review
from app.core.middleware import setup_exception_handlers

OPENING = "My stomach has been hurting since yesterday."
COMPARISON = "In October you described burning after meals. How does today's pain compare with that episode?"
ULTRASOUND = "Your last visit note mentions an ultrasound. Were you able to have it done?"
CHANGE = "Last time it burned after meals. This time it's lower down and constant."
FINDING_A = "Upper abdominal burning after meals."
FINDING_B = "Abdominal ultrasound recommended."
A = "11111111-1111-4111-8111-111111111111"
B = "22222222-2222-4222-8222-222222222222"
LEGACY = "33333333-3333-4333-8333-333333333333"
ANKLE = "44444444-4444-4444-8444-444444444444"
ILLEGIBLE = "55555555-5555-4555-8555-555555555555"
OTHER_ABDOMEN = "66666666-6666-4666-8666-666666666666"
TEST_REPLY = "Yes"
RESULT_ID = "77777777-7777-4777-8777-777777777777"
RESULT_TEXT = "Abdominal ultrasound report: gallbladder wall measures 2 mm."
COMPLEX_OPENING = "My stomach pain has come back, and I want to know if it is the same problem."
COMPLEX_EXCHANGES = (
    ("How does this pain compare with the upper abdominal burning you had in September?",
     "It started yesterday. It is lower down now, feels like a dull ache, and has been constant. "
     "I feel nauseated, but I haven't vomited."),
    ("What have you tried for this pain so far?",
     "A heating pad helped a little. The September famotidine helped then. "
     "I finished the 14-day course and haven't taken it since."),
    ("Were you able to get the abdominal ultrasound ordered at your October visit?",
     "Yes. I also had blood drawn the same day, but I don't know either result."),
    ("How strong is the pain right now, from 0 to 10?", "Six out of ten."),
    ("Is there anything else about this visit that you'd like us to record?", "No, that's all."),
)
SEPT_NOTE = "88888888-8888-4888-8888-888888888881"
SEPT_RX = "88888888-8888-4888-8888-888888888882"
OCT_MED_LIST = "88888888-8888-4888-8888-888888888883"
OCT_ORDER = "88888888-8888-4888-8888-888888888884"
OCT_LAB = "88888888-8888-4888-8888-888888888886"
COMPLEX_RECORDS = [
    (SEPT_NOTE, "2026-09-08", "progress note", "Intermittent upper abdominal burning after meals.", 2),
    (SEPT_RX, "2026-09-08", "prescription", "Famotidine 20 mg nightly for 14 days.", 1),
    (OCT_MED_LIST, "2026-10-03", "medication list", "Famotidine 20 mg nightly listed as active.", 1),
    (OCT_ORDER, "2026-10-03", "progress note", "Abdominal ultrasound ordered.", 2),
    (RESULT_ID, "2026-10-06", "imaging report", RESULT_TEXT, 1),
    (OCT_LAB, "2026-10-06", "lab report", "ALT: 34 U/L.", 3),
    (ANKLE, "2026-11-09", "prescription", "Prescription for ankle pain and swelling.", None),
]
ENGLISH_TO_HINDI = {
    OPENING: "कल से मेरे पेट में दर्द हो रहा है।",
    "Your visit summary": "आपकी मुलाक़ात का सारांश",
    "What you told us": "आपने हमें क्या बताया",
    "Relevant past records": "संबंधित पुराने रिकॉर्ड",
    "Still unclear": "अब भी अस्पष्ट",
    "View details": "विवरण देखें",
    "Symptom details (SOCRATES)": "लक्षणों का विवरण (SOCRATES)",
    "Not established": "जानकारी नहीं मिली",
    "How it felt": "कैसा महसूस हुआ",
    "Finish and return to profile": "समाप्त करें और प्रोफ़ाइल पर लौटें",
    "Medical records": "मेडिकल रिकॉर्ड",
    "Saved in your medical records": "आपके मेडिकल रिकॉर्ड में सहेजा गया",
    ULTRASOUND: "आपकी पिछली मुलाक़ात के नोट में अल्ट्रासाउंड का ज़िक्र है। क्या आप इसे करवा पाए?",
    FINDING_B: "पेट का अल्ट्रासाउंड कराने की सलाह दी गई थी।",
    "The ultrasound result is unavailable in the chart.": "अल्ट्रासाउंड की रिपोर्ट रिकॉर्ड में उपलब्ध नहीं है।",
    "I had the ultrasound done; I don't know the result.": "मैंने अल्ट्रासाउंड करवाया था। मुझे नतीजा नहीं पता।",
}
PATIENTS = [
    {"id": f"synthetic-{letter}", "auth_user_id": f"auth-{letter}", "name": f"Synthetic Patient {letter.upper()}",
     "phone_e164": f"+91999000000{number}", "age": 30, "gender": "M"}
    for number, letter in enumerate("abcd", start=1)
]


class Table:
    def __init__(self, fixtures, name):
        self.fixtures, self.name = fixtures, name
        self.filters, self.maximum, self.insert = {}, 100, None
        self.ignore = False

    def select(self, _):
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def limit(self, count):
        self.maximum = count
        return self

    def upsert(self, row, *, on_conflict, ignore_duplicates=False):
        assert on_conflict == "id"
        self.insert = row
        self.ignore = ignore_duplicates
        return self

    def execute(self):
        if self.insert is not None:
            self.fixtures.write_attempts += 1
            if self.fixtures.fail_saves:
                self.fixtures.fail_saves -= 1
                raise OSError("synthetic write failure")
            row_id = self.insert["id"]
            if not self.ignore or row_id not in self.fixtures.saved:
                self.fixtures.saved[row_id] = self.insert
            return SimpleNamespace(data=[self.fixtures.saved[row_id]])
        rows = {
            "patients": PATIENTS,
            "patient_history_documents": self.fixtures.timeline(),
            "patient_structured_vectors": list(self.fixtures.saved.values()),
        }[self.name]
        return SimpleNamespace(data=[
            row for row in rows if all(row.get(key) == value for key, value in self.filters.items())
        ][:self.maximum])


class Fixtures:
    def __init__(self, fail_saves=0):
        self.fail_saves, self.write_attempts, self.model_calls = fail_saves, 0, 0
        self.searches = []
        self.saved = {
            LEGACY: {"id": LEGACY, "patient_id": "synthetic-a", "category": "clinical_interview",
                     "encounter_date": "2026-09-01", "content": "[Patient: synthetic-a]\n\nOlder text-only visit.",
                     "metadata": {"type": "interview_summary"}},
        }
        self.sources = {
            "synthetic-a": [
                (A, "2026-10-08", "progress note", FINDING_A, 2),
                (OTHER_ABDOMEN, "2026-10-09", "progress note", "The next note says the earlier pain was lower and was not related to meals.", None),
            ],
            "synthetic-b": [(B, "2026-11-11", "progress note", FINDING_B, None)],
            "synthetic-c": [
                (ANKLE, "2026-11-09", "prescription", "Prescription for ankle pain and swelling.", None),
                (ILLEGIBLE, "2026-11-10", "progress note", "[illegible]", None),
            ],
        }

    def table(self, name):
        return Table(self, name)

    def sign_in(self, credentials):
        patient = next(patient for patient in PATIENTS if patient["phone_e164"][1:] in credentials["email"])
        assert credentials["password"] == "Synthetic!1"
        return SimpleNamespace(user=SimpleNamespace(id=patient["auth_user_id"]))

    def timeline(self):
        result = [
            {"id": doc, "patient_id": patient, "document_type": "prescription" if kind == "prescription" else "clinical_note",
             "kind": "prescriptions" if kind == "prescription" else "other", "ocr_status": "completed",
             "record_date": date, "storage_bucket": None, "details": {}, "ocr_text": text}
            for patient, sources in self.sources.items() for doc, date, kind, text, _ in sources
        ]
        result.extend({
            "id": row["id"], "patient_id": row["patient_id"], "document_type": "clinical_interview",
            "kind": "other", "ocr_status": "completed", "record_date": row["encounter_date"],
            "title": "Clinical consultation", "facility": "MediKiosk consultation", "storage_bucket": None,
            "details": {"clinical_summary": row["content"]},
        } for row in self.saved.values())
        return sorted(result, key=lambda row: row["record_date"], reverse=True)

    def rpc(self, name, params):
        patient = params["p_patient_id"]
        if name == "search_patient_documents":
            payload = {"items": [row for row in self.timeline() if row["patient_id"] == patient],
                       "years": [2026]}
        else:
            assert name == "match_patient_history_hybrid"
            assert len(params["p_query_embedding"]) == 384
            self.searches.append((patient, params["p_query_text"]))
            payload = [
                {"id": doc, "document_id": doc, "patient_id": patient, "encounter_date": date,
                 "category": kind, "metadata": {"page_number": page}, "content": text, "final_score": 0.99}
                for doc, date, kind, text, page in self.sources.get(patient, ())
                if doc != RESULT_ID or "ultrasound" in params["p_query_text"].split(" OR ")
            ]
            payload += [row for row in self.saved.values() if row["patient_id"] == patient]
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=payload))

    async def respond(self, task, payload):
        assert task == "interview"
        self.model_calls += 1
        data = json.loads(payload["messages"][-1]["content"].split("\n\nReturn the required")[0])
        latest = data["history"][-1]["text"] if data["history"] else ""
        records = data["chart_candidates"]
        refs = {record["document_id"]: record["record_ref"] for record in records}
        previous = data["last_question"]
        reply = {
            "should_stop": data["patient_wants_to_stop"], "next_question": "Where in your belly does it hurt?",
            "touch_options": [], "question_kind": "symptom", "question_slots": ["site"], "question_record": None,
            "state": {slot: [] if slot == "associations" else None for slot in AllopathyProtocol.target_slots},
            "covered_slots": [], "missing_slots": [], "primary_impression": None, "provisional_differentials": [],
            "clinical_summary": None, "closing_message": None, "is_red_flag": False, "red_flag_details": None,
            "reasoning": "Choose a focused follow-up.", "chart_findings": [], "patient_question_answer": None,
            "patient_concern": None, "chart_reply": None, "chart_response_record": None,
            "linked_test_result": None, "safety_guidance_request": None,
            "conversation_follow_up": None, "unresolved": [],
        }
        if data["complaint"] == COMPLEX_OPENING:
            return json.dumps(self.complex_reply(latest, records, reply))
        if not latest:
            reply.update(next_question="What would you like to talk about today?", question_kind="follow_up",
                         question_slots=[])
        elif latest == OPENING:
            reply["state"]["onset"] = "Yesterday"
            if A in refs:
                reply.update(question_kind="chart_symptom", question_slots=["site", "time_course"], question_record=refs[A],
                             next_question=COMPARISON,
                             chart_findings=[{"record_ref": refs[A], "quote": FINDING_A, "relevance": "prior_episode"}])
                reply["touch_options"] = [
                    {"id": "same", "label": "About the same", "value": "It feels about the same as last time.", "slot_tag": None},
                    {"id": "different", "label": "It feels different", "value": "It feels different this time.", "slot_tag": None},
                    {"id": "unsure", "label": "I am not sure", "value": "I am not sure how they compare.", "slot_tag": None},
                ]
            elif B in refs:
                reply.update(question_kind="record_clarification", question_slots=[], question_record=refs[B],
                             next_question=ULTRASOUND,
                             chart_findings=[{"record_ref": refs[B], "quote": FINDING_B, "relevance": "test"}])
                reply["touch_options"] = [
                    {"id": "scan_yes", "label": "I had the ultrasound done", "value": "Yes", "slot_tag": None},
                    {"id": "scan_no", "label": "I haven't had it yet", "value": "No, I have not had the ultrasound.", "slot_tag": None},
                    {"id": "scan_unsure", "label": "I am not sure", "value": "I am not sure whether I had it.", "slot_tag": None},
                ]
        elif latest == CHANGE:
            reply["state"].update(site="Lower abdomen", time_course="Constant")
            reply.update(next_question="How strong is the pain right now, from 0 to 10?",
                         question_slots=["severity"], chart_reply="corrected")
        elif latest == "Could this be the same problem?":
            reply.update(next_question="What type of pain do you feel now?", question_slots=["character"],
                         patient_question_answer="Your earlier pain was described as burning after meals. "
                         "The interview cannot establish whether the cause is the same.")
        elif latest in {TEST_REPLY, "I had the ultrasound done; I don't know the result."}:
            assert previous["record_ref"] == refs[B]
            reply.update(chart_reply="confirmed", chart_response_record=refs[B], question_kind="record_clarification",
                         question_slots=[], question_record=refs[B], next_question="Can you tell us when the scan was done?")
            reply["conversation_follow_up"] = {
                "question": "Where in your belly does it hurt?",
                "question_slots": ["site"],
                "patient_quote": "My stomach has been hurting",
            }
            if RESULT_ID in refs:
                report = next(record for record in records if record["document_id"] == RESULT_ID)
                reply["linked_test_result"] = {"record_ref": refs[RESULT_ID], "quote": report["content"]}
        elif latest == "I thought the note was wrong.":
            reply.update(chart_reply="disputed", question_kind="follow_up", question_slots=[],
                         next_question="What would you like us to know about that earlier visit?")
        elif data["patient_wants_to_stop"]:
            reply["next_question"] = reply["question_kind"] = None
            reply["unresolved"] = (["The ultrasound result is unavailable in the chart."]
                                   if B in refs and not any(item.get("test_result") for item in data["chart_replies"])
                                   else ["What makes this pain better or worse is still unclear."])
        else:
            reply.update(next_question="Which symptom is bothering you most now?", question_kind="follow_up", question_slots=[])
        return json.dumps(reply)

    def complex_reply(self, latest, records, reply):
        by_doc = {record["document_id"]: record for record in records}

        def finding(document, relevance):
            record = by_doc[document]
            return {"record_ref": record["record_ref"], "quote": record["content"], "relevance": relevance}

        inputs = [COMPLEX_OPENING, *(answer for _, answer in COMPLEX_EXCHANGES)]
        index = inputs.index(latest)
        reply.update(
            next_question=COMPLEX_EXCHANGES[index][0] if index < len(COMPLEX_EXCHANGES) else None,
            question_kind=None, question_slots=[],
        )
        if index == 0:
            assert RESULT_ID not in by_doc
            reply.update(question_kind="chart_symptom", question_slots=["site", "time_course", "character"],
                         question_record=by_doc[SEPT_NOTE]["record_ref"],
                         chart_findings=[finding(SEPT_NOTE, "prior_episode")],
                         patient_concern="I want to know if it is the same problem")
        elif index == 1:
            reply.update(question_kind="follow_up", chart_reply="corrected")
            reply["state"].update(site="Lower abdomen", onset="Yesterday", character="Dull ache",
                                  time_course="Constant since onset", associations=["Nausea", "Denied vomiting"])
        elif index == 2:
            reply.update(
                question_kind="record_clarification", question_record=by_doc[OCT_ORDER]["record_ref"],
                chart_reply="corrected", chart_response_record=by_doc[OCT_MED_LIST]["record_ref"],
                chart_findings=[finding(SEPT_RX, "treatment"), finding(OCT_MED_LIST, "discrepancy"),
                                finding(OCT_ORDER, "test")],
            )
            reply["state"]["exacerbating_relieving"] = "A heating pad helped a little"
        elif index == 3:
            report = finding(RESULT_ID, "test")
            reply.update(question_kind="symptom", question_slots=["severity"], chart_reply="confirmed",
                         chart_findings=[finding(OCT_LAB, "test")],
                         linked_test_result={key: report[key] for key in ("record_ref", "quote")})
        elif index == 4:
            reply.update(question_kind="wrap_up")
            reply["state"]["severity"] = "6/10"
        else:
            reply["unresolved"] = ["Whether the pain spreads and what makes it worse are still unclear."]
        return reply

    async def translate(self, value, source_lang, target_lang):
        if target_lang == "en":
            return next((english for english, hindi in ENGLISH_TO_HINDI.items() if value == hindi), value)
        return ENGLISH_TO_HINDI.get(value, value)

    async def batch(self, values=None, *, texts=None, source_lang, target_lang):
        return [await self.translate(value, source_lang, target_lang) for value in (values or texts)]

    async def speech(self, *args, **kwargs):
        return ""


def create_app(fixtures, patch):
    patch(settings, "ENVIRONMENT", "development")
    patch(settings, "DIALOGUE_LOG_CONTENT", False)
    for module in (retriever, patient_history, patient_auth, visit_review):
        patch(module, "get_supabase_client", lambda: fixtures)
    patch(patient_auth, "_new_supabase_auth_client",
          lambda: SimpleNamespace(auth=SimpleNamespace(sign_in_with_password=fixtures.sign_in)))
    patch(retriever, "get_embedding_model",
          lambda: SimpleNamespace(encode=lambda texts, **_: [[0.1] * 384 for _ in texts]))
    async def embed(_):
        return [0.1] * 384
    async def guidelines(**_):
        return []
    patch(retriever, "generate_embedding_async", embed)
    patch(retriever, "retrieve_clinical_guidelines_async", guidelines)
    patch(llm_client, "complete_chat", fixtures.respond)
    patch(interview.sarvam_tts_service, "translate_text_async", fixtures.translate)
    patch(interview.sarvam_tts_service, "translate_batch_async", fixtures.batch)
    patch(interview.sarvam_tts_service, "synthesize_speech_async", fixtures.speech)
    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    setup_exception_handlers(app)
    return app


if __name__ == "__main__":
    import uvicorn
    if not os.environ.get("MEDIKIOSK_KIOSK_DB_PATH"):
        raise RuntimeError("Set MEDIKIOSK_KIOSK_DB_PATH to a disposable SQLite path.")
    fixtures = Fixtures(fail_saves=1)
    fixtures.sources["synthetic-d"] = COMPLEX_RECORDS
    uvicorn.run(create_app(fixtures, setattr), host="127.0.0.1",
                port=int(os.environ.get("MEDIKIOSK_TEST_API_PORT", "8000")))
