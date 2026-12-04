import asyncio
import json
import os
from pathlib import Path

import httpx
import pytest

from app.db import kiosk_db
from visit_fixtures import (
    A, ANKLE, B, CHANGE, COMPARISON, COMPLEX_EXCHANGES, COMPLEX_OPENING, COMPLEX_RECORDS, ENGLISH_TO_HINDI,
    FINDING_A, LEGACY, OCT_LAB, OCT_MED_LIST, OCT_ORDER, OPENING, RESULT_ID, RESULT_TEXT, SEPT_NOTE, SEPT_RX,
    ULTRASOUND, Fixtures, create_app,
)

STREAM = "/api/v1/dialogue/stream-turn"
JSON = "/api/v1/interview/turn"
HISTORY = "/api/v1/patient/history"
LOGIN = "/api/v1/auth/patient/login"


@pytest.fixture
def journey(tmp_path, monkeypatch):
    monkeypatch.setattr(kiosk_db, "DB_PATH", str(tmp_path / "journey.sqlite"))
    kiosk_db.init_kiosk_db()
    fixtures = Fixtures()
    app = create_app(fixtures, monkeypatch.setattr)
    return fixtures, app


async def sign_in(client, patient):
    result = await client.post(LOGIN, json={"phone": f"999000000{patient}", "password": "Synthetic!1"})
    assert result.status_code == 200, result.text
    return result.json()["session_id"]


async def sse(client, text, **data):
    result = await client.post(STREAM, data={"language": "en", "text_response": text, **data})
    assert result.status_code == 200, result.text
    return [json.loads(line[5:]) for line in result.text.splitlines() if line.startswith("data:")]


def event(events, name):
    return next(item for item in events if item["event"] == name)


@pytest.mark.asyncio
async def test_chart_question_multislot_and_idempotent_save(journey):
    fixtures, app = journey
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await sign_in(client, 1)
        opening = await sse(client, OPENING)
        assert event(opening, "text_chunk")["text"] == COMPARISON
        assert "site" in event(opening, "state_update")["missing_slots"]
        assert event(opening, "touch_options")["touch_options"][0]["label"] == "About the same"

        next_turn = (await client.post(JSON, data={"language": "en", "text_response": CHANGE})).json()
        assert next_turn["clinical_state"]["site"] == "Lower abdomen"
        assert next_turn["clinical_state"]["time_course"] == "Constant"
        assert next_turn["next_question"]["english"] == "How strong is the pain right now, from 0 to 10?"
        assert {"lower", "constant"} <= set(fixtures.searches[-1][1].split(" OR "))

        direct = await sse(client, "Could this be the same problem?")
        assert "cannot establish whether the cause is the same" in event(direct, "text_chunk")["text"]

        fixtures.fail_saves = 1
        final = await sse(client, "No, that's all")
        assert final[-1]["code"] == "summary_save_failed"
        assert not any(item["event"] == "done" for item in final)
        url = HISTORY + "/visits/" + event(final, "saving_summary")["review_id"]
        calls = fixtures.model_calls
        assert (await client.get(url)).status_code == 409
        assert (await client.post(url + "/save")).status_code == 200
        first = (await client.get(url)).json()
        assert first["view"]["symptom_details"] == [
            {"label": "Where you felt it", "value": "Lower abdomen"},
            {"label": "When it began", "value": "Yesterday"},
            {"label": "How it felt", "value": None},
            {"label": "Whether it spread", "value": None},
            {"label": "Other symptoms", "value": None},
            {"label": "How it changed over time", "value": "Constant"},
            {"label": "What made it better or worse", "value": None},
            {"label": "How strong it felt", "value": None},
        ]
        assert first == (await client.get(url)).json()
        assert (await client.post(url + "/save")).status_code == 200
        assert fixtures.model_calls == calls
        assert fixtures.write_attempts == 2

        row = fixtures.saved[url.rsplit("/", 1)[1]]["metadata"]["visit_review"]
        assert row["symptoms"][0]["turn"] == 3
        assert row["past_records"][0]["findings"][0]["text"] == FINDING_A
        assert row["past_records"][0]["findings"][0]["page"] == 2
        assert row["past_records"][0]["replies"][0]["status"] == "corrected"
        assert row["past_records"][0]["replies"][0]["question"] == COMPARISON
        assert (await client.post(HISTORY + "/search", json={})).json()["items"][0]["document_type"] == "clinical_interview"
        assert (await client.get(HISTORY + "/visits/" + LEGACY)).json()["legacy"] == "Older text-only visit."

        await client.post("/api/v1/kiosk/session/consultation")
        repeat = await sse(client, OPENING)
        assert event(repeat, "text_chunk")["text"] == COMPARISON
        repeated = await sse(client, "I thought the note was wrong.")
        assert event(repeated, "text_chunk")["text"]
        end = await sse(client, "No, that's all")
        repeat_id = event(end, "done")["review_id"]
        assert repeat_id != url.rsplit("/", 1)[1]
        record = fixtures.saved[repeat_id]["metadata"]["visit_review"]["past_records"][0]
        assert len(record["findings"]) == 1
        assert record["findings"][0]["document_id"] == A
        assert record["replies"][0]["status"] == "disputed"


@pytest.mark.asyncio
async def test_ultrasound_resume_touch_localization_and_patient_isolation(journey):
    fixtures, app = journey
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as unauth:
        assert (await unauth.post(STREAM, data={"text_response": OPENING})).status_code == 401
        assert (await unauth.get("/api/v1/kiosk/session")).json()["authenticated"] is False
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        sid = await sign_in(client, 2)
        assert (await client.post(JSON, data={"patient_id": "synthetic-a"})).status_code == 404
        opening = await sse(client, OPENING)
        assert event(opening, "text_chunk")["text"] == ULTRASOUND
        assert event(opening, "touch_options")["touch_options"][0]["label"] == "I had the ultrasound done"

        # A fresh application instance rebuilds the allopathy visit from SQLite.
        async with httpx.AsyncClient(transport=httpx.ASGITransport(create_app(fixtures, setattr)),
                                     base_url="http://test", cookies=client.cookies) as resumed:
            data = await sse(resumed, "an unrelated forged value", selected_option_id="scan_yes")
            assert event(data, "transcription")["english"] == "Yes"
            assert event(data, "text_chunk")["text"] == "Where in your belly does it hurt?"
            final = await sse(resumed, "No, that's all", language="hi")
            review_id = event(final, "done")["review_id"]
            url = HISTORY + "/visits/" + review_id
            summary = (await resumed.get(url)).json()
            assert summary["language"] == "hi"
            assert summary["view"]["labels"]["title"] == ENGLISH_TO_HINDI["Your visit summary"]
            assert summary["view"]["labels"]["not_established"] == ENGLISH_TO_HINDI["Not established"]
            assert {"label": ENGLISH_TO_HINDI["How it felt"], "value": None} in summary["view"]["symptom_details"]
            assert summary["view"]["reason"] == ENGLISH_TO_HINDI[OPENING]
            assert summary["view"]["past_records"][0]["replies"][0]["question"] == ENGLISH_TO_HINDI[ULTRASOUND]
            assert summary["view"]["past_records"][0]["replies"][0]["test_result"] is None
            assert (await resumed.get(HISTORY + "/documents/" + B)).status_code == 200
            assert (await resumed.get(HISTORY + "/documents/" + A)).status_code == 404

        await sign_in(client, 1)
        assert (await client.get(url)).status_code == 404
        assert (await client.post(url + "/save")).status_code == 404
        assert (await client.post(JSON, data={"session_id": sid})).status_code == 404
        assert (await client.get(HISTORY + "/documents/" + B)).status_code == 404


@pytest.mark.asyncio
async def test_short_replies_revisit_chart_and_link_the_original_report(journey):
    fixtures, app = journey
    fixtures.sources["synthetic-b"].append((RESULT_ID, "2026-11-18", "lab_report", RESULT_TEXT, 1))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await sign_in(client, 2)
        opening = await sse(client, OPENING)
        assert event(opening, "text_chunk")["text"] == ULTRASOUND
        assert "ultrasound" not in fixtures.searches[-1][1].split(" OR ")

        reply = await sse(client, "Yes")
        assert event(reply, "done")["is_completed"] is False
        assert "ultrasound" in fixtures.searches[-1][1].split(" OR ")

        final = await sse(client, "No, that's all")
        review_id = event(final, "done")["review_id"]
        review = (await client.get(f"{HISTORY}/visits/{review_id}")).json()["view"]
        chart = review["past_records"][0]
        assert chart["topic"] == "Test and follow-up"
        assert chart["replies"][0]["answer"] == "Yes"
        assert chart["replies"][0]["test_result"] == {
            "text": RESULT_TEXT, "document_id": RESULT_ID, "date": "2026-11-18", "page": 1,
        }
        assert not any("unavailable" in gap for gap in review["unresolved"])


@pytest.mark.asyncio
async def test_complex_follow_up_preserves_treatment_discrepancy_and_links_reports(journey):
    fixtures, app = journey
    fixtures.sources["synthetic-d"] = COMPLEX_RECORDS
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await sign_in(client, 4)
        data = await sse(client, COMPLEX_OPENING)
        for number, (question, answer) in enumerate(COMPLEX_EXCHANGES):
            assert event(data, "text_chunk")["text"] == question
            if number < 3:
                assert "ultrasound" not in fixtures.searches[-1][1].split(" OR ")
            data = await sse(client, answer)
            if number == 2:
                assert "ultrasound" in fixtures.searches[-1][1].split(" OR ")

        review_id = event(data, "done")["review_id"]
        stored = fixtures.saved[review_id]["metadata"]["visit_review"]
        response = await client.get(f"{HISTORY}/visits/{review_id}")
        assert response.status_code == 200
        view = response.json()["view"]
        assert view["concerns"] == ["I want to know if it is the same problem"]

        assert {item["key"]: item["value"] for item in stored["symptoms"]} == {
            "site": "Lower abdomen", "onset": "Yesterday", "character": "Dull ache",
            "associations": "Nausea; Denied vomiting", "time_course": "Constant since onset",
            "exacerbating_relieving": "A heating pad helped a little", "severity": "6/10",
        }
        assert stored["missing"] == ["Whether it spread"]
        assert stored["unresolved"] == ["Whether the pain spreads and what makes it worse are still unclear."]

        chart = {record["findings"][0]["document_id"]: record for record in stored["past_records"]}
        assert set(chart) == {SEPT_NOTE, SEPT_RX, OCT_MED_LIST, OCT_ORDER, OCT_LAB}
        assert ANKLE not in json.dumps(stored)
        discrepancy = chart[OCT_MED_LIST]["replies"][0]
        assert discrepancy["status"] == "corrected"
        assert discrepancy["answer"] == COMPLEX_EXCHANGES[1][1] and discrepancy["turn"] == 5
        assert chart[SEPT_RX]["findings"][0]["text"] == "Famotidine 20 mg nightly for 14 days."
        assert chart[OCT_LAB]["findings"][0]["text"] == "ALT: 34 U/L."
        report = chart[OCT_ORDER]["replies"][0]["test_result"]
        assert (report["document_id"], report["date"], report["page"], report["text"]) == (
            RESULT_ID, "2026-10-06", 1, RESULT_TEXT,
        )

        calls = fixtures.model_calls
        assert (await client.get(f"{HISTORY}/visits/{review_id}")).json() == response.json()
        assert fixtures.model_calls == calls and fixtures.write_attempts == 1

        if export := os.environ.get("MEDIKIOSK_EXPORT_COMPLEX_VISIT"):
            Path(export).write_text(json.dumps(stored, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,verified_quote,expected_count", [
    ("safety", True, 1),
    ("safety", False, 0),
    ("follow_up", True, 0),
], ids=["quoted-patient-evidence", "unverified-evidence", "routine-question"])
async def test_safety_reference_only_enters_the_next_turn(journey, monkeypatch, kind, verified_quote, expected_count):
    from app.ai.dialogue import llm_client
    from app.ai.rag import retriever

    fixtures, app = journey
    report = "When I coughed just now, I saw a red mark and couldn't tell if it was blood."
    answer = "I haven't seen anything like it since."
    prompts = []

    async def deny_broad_guidelines(**_):
        pytest.fail("The allopathy interview called the broad guideline search")

    async def respond(task, payload):
        prompts.append(payload["messages"][0]["content"])
        result = json.loads(await fixtures.respond(task, payload))
        if len(prompts) == 1:
            result.update(
                next_question="Have you seen any blood when coughing again?",
                question_kind=kind,
                question_slots=[],
                safety_guidance_request={
                    "topic": "bleeding",
                    "patient_quote": report if verified_quote else "I saw blood in my cough.",
                    "reason": "The patient is unsure what they saw and whether it is continuing.",
                },
            )
        return json.dumps(result)

    monkeypatch.setattr(retriever, "retrieve_clinical_guidelines_async", deny_broad_guidelines)
    monkeypatch.setattr(llm_client, "complete_chat", respond)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await sign_in(client, 4)
        first = await sse(client, report)
        assert event(first, "text_chunk")["text"] == "Have you seen any blood when coughing again?"
        assert not event(first, "done")["is_completed"]
        second = await sse(client, answer)
        assert not event(second, "done")["is_completed"]
        third = await sse(client, "No, that's all")
        assert event(third, "done")["is_completed"]

    assert fixtures.model_calls == 3
    assert len(fixtures.searches) == 3
    source = "https://medlineplus.gov/ency/article/001927.htm"
    assert source not in prompts[0]
    assert prompts[1].count(source) == expected_count
    assert source not in prompts[2]


@pytest.mark.asyncio
@pytest.mark.parametrize("patient", [3, 4])
async def test_irrelevant_illegible_and_empty_charts(journey, patient):
    _, app = journey
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await sign_in(client, patient)
        reply = await sse(client, OPENING)
        assert event(reply, "text_chunk")["text"] == "Where in your belly does it hurt?"
        final = await sse(client, "No, that's all")
        saved = await client.get(HISTORY + "/visits/" + event(final, "done")["review_id"])
        assert saved.json()["view"]["past_records"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("grounded", [True, False])
async def test_empty_chart_can_use_conversation_follow_up_when_main_question_repeats_a_fact(journey, monkeypatch, grounded):
    from app.ai.dialogue import llm_client

    fixtures, app = journey
    complaint = "I've had a dry cough for three days and it keeps waking me up."
    alternative = "When the cough wakes you, what else do you notice?"

    async def respond(task, payload):
        result = json.loads(await fixtures.respond(task, payload))
        result["state"].update(onset="Three days ago", character="Dry cough")
        result.update(next_question="When did the cough start?", question_kind="symptom", question_slots=["onset"],
                      touch_options=[{"id": "today", "label": "Today", "value": "Today", "slot_tag": "onset"}],
                      conversation_follow_up={
                          "question": alternative,
                          "question_slots": ["associations"],
                          "patient_quote": "it keeps waking me up" if grounded else "it gets worse when I eat",
                      })
        return json.dumps(result)

    monkeypatch.setattr(llm_client, "complete_chat", respond)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await sign_in(client, 4)
        data = await sse(client, complaint)
        if grounded:
            assert event(data, "text_chunk")["text"] == alternative
            assert event(data, "touch_options")["touch_options"] == []
            assert event(data, "state_update")["clinical_state"]["onset"] == "Three days ago"
        else:
            assert [item["event"] for item in data] == ["transcription", "error"]
            failure = event(data, "error")
            assert failure["code"] == "no_valid_question" and failure["retryable"]
            assert (await client.get("/api/v1/kiosk/session")).json()["messages"] == []
            monkeypatch.setattr(llm_client, "complete_chat", fixtures.respond)
            retried = await sse(client, complaint)
            assert event(retried, "text_chunk")["text"] == "Which symptom is bothering you most now?"
            messages = (await client.get("/api/v1/kiosk/session")).json()["messages"]
            assert [item["text"] for item in messages if item["role"] == "patient"] == [complaint]
        assert fixtures.model_calls == (1 if grounded else 2)


@pytest.mark.asyncio
async def test_interview_start_uses_the_model_question(journey):
    fixtures, app = journey
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await sign_in(client, 4)
        opening = await client.post(JSON, data={"language": "en"})
        assert opening.status_code == 200
        assert opening.json()["next_question"]["english"] == "What would you like to talk about today?"
        assert fixtures.model_calls == 1


@pytest.mark.asyncio
async def test_partly_answered_dimension_accepts_a_more_specific_follow_up(journey, monkeypatch):
    from app.ai.dialogue import llm_client

    fixtures, app = journey
    question = "Does lying down or anything else make the cough worse?"

    async def respond(task, payload):
        result = json.loads(await fixtures.respond(task, payload))
        if fixtures.model_calls == 1:
            result["state"]["exacerbating_relieving"] = "Water helped a little"
            result.update(next_question="When is the cough most bothersome?", question_kind="symptom",
                          question_slots=["time_course"])
        else:
            result["state"]["time_course"] = "At night"
            result.update(next_question=question, question_kind="follow_up", question_slots=[],
                          patient_question_answer="It's mostly at night.")
        return json.dumps(result)

    monkeypatch.setattr(llm_client, "complete_chat", respond)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await sign_in(client, 4)
        initial = await sse(client, "I have a dry cough. Drinking water helped a little.")
        assert event(initial, "state_update")["clinical_state"]["exacerbating_relieving"] == "Water helped a little"
        second = await sse(client, "It's mostly at night.")
        assert event(second, "text_chunk")["text"] == question
        assert fixtures.model_calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(("answer", "extracted"), [
    ("It doesn't spread during the day, but it moves to my back at night.", "Spreads to back at night only"),
    ("It doesn't spread during the day, but it moves to my back at night.", None),
    ("It goes to my back, but I don't know why.", None),
    ("It never spreads.", "Does not spread"),
])
async def test_spread_uses_full_model_extraction_or_remains_open(journey, monkeypatch, answer, extracted):
    from app.ai.dialogue import llm_client

    fixtures, app = journey

    async def respond(task, payload):
        result = json.loads(await fixtures.respond(task, payload))
        if fixtures.model_calls == 1:
            result.update(next_question="Does it spread anywhere?", question_kind="symptom",
                          question_slots=["radiation"])
        elif fixtures.model_calls == 2:
            result["state"]["radiation"] = extracted
        return json.dumps(result)

    monkeypatch.setattr(llm_client, "complete_chat", respond)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await sign_in(client, 4)
        assert event(await sse(client, OPENING), "text_chunk")["text"] == "Does it spread anywhere?"
        second = await sse(client, answer)
        assert event(second, "state_update")["clinical_state"].get("radiation") == extracted
        completed = event(await sse(client, "No, that's all"), "done")
        saved = await client.get(f"{HISTORY}/visits/{completed['review_id']}")
        assert saved.json()["view"]["symptom_details"][3]["value"] == extracted


@pytest.mark.asyncio
@pytest.mark.parametrize(("answer", "evidence"), [
    ("My father had a stroke five years ago.", None),
    ("I have not had a stroke.", None),
    ("I am vomiting blood right now.", "vomiting blood right now"),
])
async def test_standalone_emergency_screen_uses_context(journey, monkeypatch, answer, evidence):
    from app.ai.dialogue import llm_client

    fixtures, app = journey

    async def respond(task, payload):
        fixtures.model_calls += 1
        assert task == "interview"
        message = payload["messages"][-1]["content"].split("\n\nReturn the required")[0]
        assert json.loads(message) == {"patient_statement": answer}
        return json.dumps({"is_red_flag": bool(evidence), "evidence": evidence})

    monkeypatch.setattr(llm_client, "complete_chat", respond)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        endpoint = "/api/v1/dialogue/red-flag-check"
        assert (await client.post(endpoint, json={"text": answer})).status_code == 401
        await sign_in(client, 4)
        response = await client.post(endpoint, json={"text": answer})
        assert response.status_code == 200
        assert response.json()["is_red_flag"] is bool(evidence)
        assert fixtures.model_calls == 1


@pytest.mark.asyncio
async def test_urgent_precedes_retrieval_and_persistence(journey):
    fixtures, app = journey
    fixtures.fail_saves = 1
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await sign_in(client, 1)
        response = await sse(client, "I am gasping and cannot breathe.")
        assert [item["event"] for item in response][:2] == ["transcription", "red_flag"]
        assert response[-1]["code"] == "summary_save_failed"
        assert fixtures.searches == [] and fixtures.model_calls == 0
        assert (await client.get("/api/v1/kiosk/session")).json()["urgent_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reported", [False, True])
async def test_model_escalation_requires_current_patient_evidence(journey, monkeypatch, reported):
    from app.ai.dialogue import llm_client

    fixtures, app = journey
    answer = "I am vomiting blood right now." if reported else OPENING

    async def flagged(task, payload):
        result = json.loads(await fixtures.respond(task, payload))
        result.update(is_red_flag=True, should_stop=True, next_question=None, touch_options=[],
                      red_flag_details=answer if reported else "An emergency condition is possible.")
        return json.dumps(result)

    monkeypatch.setattr(llm_client, "complete_chat", flagged)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await sign_in(client, 4)
        response = await sse(client, answer)
        if reported:
            assert event(response, "done")["is_completed"]
            assert event(response, "red_flag")["message"] == "Please seek emergency medical help immediately."
            saved = fixtures.saved[event(response, "done")["review_id"]]["metadata"]["visit_review"]
            assert saved["urgent"]["patient_evidence"] == answer
        else:
            assert [item["event"] for item in response] == ["transcription", "error"]
            assert event(response, "error")["code"] == "no_valid_question"


@pytest.mark.asyncio
async def test_urgent_json_does_not_wait_for_summary(journey, monkeypatch):
    from app.api.v1.endpoints import interview

    _, app = journey
    save_started = asyncio.Event()
    allow_save = asyncio.Event()
    save_finished = asyncio.Event()

    async def slow_save(*_):
        save_started.set()
        await allow_save.wait()
        save_finished.set()

    monkeypatch.setattr(interview, "save_pending_review", slow_save)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await sign_in(client, 1)
        response = await asyncio.wait_for(client.post(JSON, data={
            "language": "en", "text_response": "I cannot breathe right now.",
        }), timeout=2)
        assert response.json()["red_flag_alert"]["is_red_flag"]
        assert response.json()["review_id"] is None
        assert not save_finished.is_set()
        await asyncio.wait_for(save_started.wait(), timeout=2)
        allow_save.set()
        await asyncio.wait_for(save_finished.wait(), timeout=2)


@pytest.mark.asyncio
async def test_voice_and_turn_limit_keep_unestablished_fields(journey, monkeypatch):
    from app.api.v1.endpoints import interview

    async def transcribe(**_):
        return {"transcript": OPENING, "english_transcript": OPENING}

    monkeypatch.setattr(interview.sarvam_asr, "transcribe_async", transcribe)
    fixtures, app = journey
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await sign_in(client, 4)
        response = await client.post(STREAM, data={"language": "en", "max_turns": "1"},
                                     files={"audio_file": ("synthetic.wav", b"synthetic", "audio/wav")})
        parsed = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
        assert event(parsed, "transcription")["english"] == OPENING
        saved = fixtures.saved[event(parsed, "done")["review_id"]]["metadata"]["visit_review"]
        assert saved["completion"] == "turn_limit"
        assert saved["symptoms"] == [{"key": "onset", "label": "When it began", "value": "Yesterday", "turn": 1}]
        assert "Whether it spread" in saved["missing"]


@pytest.mark.asyncio
async def test_ayurveda_keeps_separate_static_questions(journey):
    fixtures, app = journey
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        await sign_in(client, 4)
        data = {"language": "en", "hospital_type": "ayurveda"}
        first = (await client.post(JSON, data=data)).json()
        assert first["phase"] == "PRAKRITI" and first["turn_number"] == 1
        option = first["touch_options"][0]
        second = (await client.post(JSON, data={
            **data, "text_response": option["label"], "selected_option_id": option["id"],
        })).json()
        assert second["phase"] == "PRAKRITI" and second["turn_number"] == 2
        assert second["next_question"] != first["next_question"]
        assert fixtures.searches == [] and fixtures.model_calls == 0


def test_retrieved_visit_references_original_document_and_prior_interview_turn():
    from app.api.v1.endpoints.interview import _patient_history_evidence

    previous_review = {
        "date": "2026-11-01",
        "reason": {"text": OPENING, "turn": 3},
        "past_records": [{"findings": [
            {"record_ref": f"{A}#2", "document_id": A, "date": "2026-10-08",
             "page": 2, "text": FINDING_A},
        ]}],
    }
    rows = [
        {"id": A, "document_id": A, "category": "progress note", "content": FINDING_A,
         "metadata": {"source_page": 2}},
        {"id": LEGACY, "category": "clinical_interview", "metadata": {"visit_review": previous_review}},
    ]
    original, history = _patient_history_evidence(rows)
    assert original["document_id"] == A and original["page"] == 2
    assert history["prior_visit_id"] == LEGACY and history["prior_visit_turn"] == 3
    assert history["content"] == OPENING


def test_existing_localized_review_reuses_saved_labels_for_all_eight_rows():
    from app.core.visit_review import SYMPTOM_LABELS, review_payload

    missing = [label for key, label in SYMPTOM_LABELS.items() if key != "radiation"]
    translated_missing = [f"Localized {label}" for label in missing]
    saved_row = {"metadata": {
        "visit_review": {
            "date": "2026-12-04", "language": "hi", "symptoms": [{"key": "radiation"}], "missing": missing,
        },
        "patient_review": {
            "symptoms": [{"label": "क्या दर्द फैला", "value": "दर्द नहीं फैला"}],
            "missing": translated_missing,
        },
    }}
    rows = review_payload(saved_row)["view"]["symptom_details"]
    assert len(rows) == 8
    assert rows[3] == {"label": "क्या दर्द फैला", "value": "दर्द नहीं फैला"}
    assert rows[0] == {"label": translated_missing[0], "value": None}
