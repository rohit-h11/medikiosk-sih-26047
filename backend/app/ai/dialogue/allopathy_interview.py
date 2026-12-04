"""Allopathy question selection and evidence tracked across interview turns."""

import json
import re

from app.ai.dialogue.intake_safety import SAFETY_GUIDANCE
from app.ai.dialogue.llm_client import reported_urgent_alert
from app.ai.dialogue.models import DialogueTurnResult, RedFlagAlert, SocratesState, TouchOption
from app.ai.dialogue.response_schema import response_model
from app.core.pipeline import PipelineError, log_event


def clean(text):
    return " ".join(str(text or "").split())


def message_text(message):
    return clean(message.get("content") or message.get("text"))


def opening_only(text):
    return clean(text).casefold().strip("!., ") in {
        "", "hi", "hello", "hey", "namaste", "start", "begin", "good morning", "good evening",
    }


def immediate_alert(text):
    """Use the fast path for unqualified, first-person, active breathing distress."""
    normalized = clean(text).replace("’", "'")
    if re.fullmatch(
        r"I (?:cannot breathe|can't breathe|am gasping(?: and (?:cannot|can't) breathe)?)"
        r"(?: right now)?[.! ]*", normalized, flags=re.IGNORECASE,
    ):
        return RedFlagAlert(
            is_red_flag=True, severity="CRITICAL", category="Respiratory Emergency",
            emergency_message="Please seek emergency medical help immediately.",
        )
    return None


def _ending(text, last_kind):
    text = clean(text).casefold().replace("’", "'").strip(".! ")
    if last_kind == "wrap_up" and text in {"no", "nothing else", "no thank you", "no, thank you"}:
        return True
    return bool(re.fullmatch(
        r"^(?:no,? )?(?:that's all|that is all|nothing else|please stop|i (?:want|would like) to stop|"
        r"i (?:do not|don't) want to continue)(?:,? (?:please|thank you))?", text,
    ))


def _chart_finding(candidate, records):
    record = records.get(candidate.get("record_ref"))
    quote = clean(candidate.get("quote"))
    if not record or len(quote) < 8 or len(quote) > 440 or quote not in clean(record["content"]):
        return None
    return {
        "record_ref": record["record_ref"], "document_id": record.get("document_id"),
        "date": record.get("encounter_date") or None, "page": record.get("page"),
        "prior_visit_id": record.get("prior_visit_id"), "prior_visit_turn": record.get("prior_visit_turn"),
        "text": quote, "relevance": candidate["relevance"],
    }


def _question_key(text):
    return re.sub(r"[^\w ]", "", clean(text.rsplit(".", 1)[-1]).casefold())


def _touch_options(raw):
    options = [TouchOption(**item) for item in raw if clean(item["label"]) and clean(item["value"])]
    if len({option.label.casefold() for option in options}) != len(options):
        return []
    if len({option.value.casefold() for option in options}) != len(options):
        return []
    if len({option.id for option in options}) != len(options):
        return []
    return options[:4]


def _grounded_follow_up(proposal, history, previous_questions, available_slots):
    if not proposal:
        return None
    question = clean(proposal.get("question"))
    quote = clean(proposal.get("patient_quote"))
    slots = proposal.get("question_slots") or []
    if question.count("?") != 1 or _question_key(question) in previous_questions or not set(slots) <= available_slots:
        return None
    if 8 <= len(quote) <= 300 and any(
        quote in message_text(item) for item in history if item["role"] in {"patient", "user"}
    ):
        return question, slots
    return None


async def plan_allopathy(ctx, history, current_state, records, protocol, max_turns,
                         call_llm):
    state = dict(current_state or {})
    visit = dict(state.get("_visit") or {})
    history = [item for item in history if message_text(item)]
    latest = history[-1] if history and history[-1]["role"] in {"patient", "user"} else {}
    answer = message_text(latest)
    turn = len(history)
    last_question = next((message_text(item) for item in reversed(history) if item["role"] == "assistant"), "")
    previous = visit.get("last_question") or {}
    pending_guidance = visit.pop("next_safety_guidance", None) or {}
    active_topic = pending_guidance.get("topic") if (
        latest and previous.get("kind") == "safety" and pending_guidance.get("requested_on") == turn - 2
        and not _ending(answer, previous.get("kind"))
        and last_question == pending_guidance.get("question")
    ) else None
    used_clarification = bool(
        visit.get("record_clarification_used") or state.get("patient_history_clarifications")
        or any(str(item.get("slot_tag") or "").startswith("patient_history:") for item in history)
    )
    asked = set(visit.get("asked_axes") or ())
    facts = list(visit.get("chart_facts") or [])
    chart_replies = list(visit.get("chart_replies") or [])
    symptom_turns = dict(visit.get("symptom_turns") or {})
    concerns = list(visit.get("concerns") or [])
    record_index = {str(record["record_ref"]): record for record in records}
    alert = immediate_alert(answer)
    prior_answered = {slot for slot in protocol.target_slots if state.get(slot)}
    output = {}
    if not alert:
        guidelines = []
        if active_topic in SAFETY_GUIDANCE:
            excerpt, source = SAFETY_GUIDANCE[active_topic]
            guidelines.append(f"{active_topic} ({source}). {excerpt}")
        log_event("llm.safety_guidance", guideline_count=len(guidelines), topic=active_topic)
        output = await call_llm(
            protocol.build_system_prompt(ctx, guidelines),
            json.dumps({
                "complaint": ctx.chief_complaint,
                "patient_age": ctx.age,
                "history": [{"turn": i, "role": item["role"], "text": message_text(item)}
                            for i, item in enumerate(history, 1)],
                "current_state": {slot: state.get(slot) for slot in protocol.target_slots},
                "chart_candidates": records,
                "already_relevant_chart_facts": facts,
                "chart_replies": chart_replies,
                "last_question": previous,
                "standalone_record_clarification_used": used_clarification,
                "patient_wants_to_stop": _ending(answer, previous.get("kind")),
                "turn_limit_reached": sum(item["role"] in {"patient", "user"} for item in history) >= max_turns,
                "instructions": "Use the most valuable question for this visit. Mark a previously requested "
                                "test's completion as unknown unless there is evidence. Cite only offered record refs.",
            }, ensure_ascii=False),
            response_model(protocol.target_slots, "allopathy"),
        )
    for slot in protocol.target_slots:
        value = (output.get("state") or {}).get(slot)
        if value and value != state.get(slot) and latest:
            state[slot] = value
            symptom_turns[slot] = turn
    if answer and not opening_only(answer) and not visit.get("reason"):
        visit["reason"] = {"text": answer, "turn": turn}
    concern = clean(output.get("patient_concern"))
    if concern and concern in answer and all(item["text"] != concern for item in concerns):
        concerns.append({"text": concern, "turn": turn})

    for item in output.get("chart_findings", [])[:5]:
        finding = _chart_finding(item, record_index)
        if finding and not any(
            (fact["record_ref"], fact["text"]) == (finding["record_ref"], finding["text"]) for fact in facts
        ):
            facts.append(finding)
    fact_refs = {fact["record_ref"] for fact in facts}

    if latest and not _ending(answer, previous.get("kind")):
        reply_record = previous.get("record_ref") or output.get("chart_response_record")
        if reply_record in fact_refs and output.get("chart_reply"):
            reply = {
                "record_ref": reply_record, "status": output["chart_reply"], "question": last_question or None,
                "answer": answer, "turn": turn,
            }
            ordered_test = next((
                fact for fact in facts if fact["record_ref"] == reply_record and fact["relevance"] == "test"
            ), None)
            if ordered_test and (result := output.get("linked_test_result")):
                linked = _chart_finding({**result, "relevance": "test"}, record_index)
                if linked and linked["text"] != ordered_test["text"]:
                    reply["test_result"] = linked
            chart_replies.append(reply)

    emergency_evidence = clean(output.get("red_flag_details"))
    alert = alert or reported_urgent_alert(answer, output.get("is_red_flag", False), emergency_evidence)

    normalized = protocol.normalize_state(state)
    limit = sum(item["role"] in {"patient", "user"} for item in history) >= max_turns
    routine_stop = output.get("should_stop") and not output.get("is_red_flag")
    should_stop = bool(alert or limit or _ending(answer, previous.get("kind")) or routine_stop)
    direct_answer = clean(output.get("patient_question_answer")).rstrip(" ?.!")
    if len(direct_answer) >= 12 and direct_answer.casefold() in answer.casefold():
        direct_answer = ""

    next_question = None
    next_guidance = None
    options = []
    tag = None
    if not should_stop:
        next_question = clean(output.get("next_question"))
        kind = output.get("question_kind")
        proposed_slots = output.get("question_slots") or []
        slots = [slot for slot in proposed_slots if slot in protocol.target_slots]
        ref = output.get("question_record")
        is_chart_question = kind in {"chart_symptom", "record_clarification"}
        room_for_clarification = kind != "record_clarification" or not used_clarification
        previous_questions = {
            _question_key(message_text(item)) for item in history if item["role"] == "assistant"
        }
        known = prior_answered | set(normalized["covered_slots"])
        # A comparison can use known dimensions in its premise. A standalone
        # symptom question needs at least one unanswered target.
        allowed = (
            next_question.count("?") == 1 and _question_key(next_question) not in previous_questions and kind is not None
            and len(slots) == len(proposed_slots)
            and (not is_chart_question or ref in fact_refs)
            and (is_chart_question or not ref)
            and room_for_clarification
            and (kind != "symptom" or (bool(slots) and set(slots).isdisjoint(known | asked)))
            and (kind != "chart_symptom" or not slots or bool(set(slots) - known - asked))
        )
        alternative = None
        if not allowed and not output.get("is_red_flag") and kind != "safety":
            alternative = _grounded_follow_up(
                output.get("conversation_follow_up"), history, previous_questions,
                set(protocol.target_slots) - known - asked,
            )
        question_source = "model"
        if allowed:
            options = _touch_options(output.get("touch_options", []))
            if kind == "safety" and (requested := output.get("safety_guidance_request")):
                quote = clean(requested.get("patient_quote"))
                reason = clean(requested.get("reason"))
                topic = requested.get("topic")
                if latest and topic in SAFETY_GUIDANCE and (
                    8 <= len(quote) <= 300 and quote in answer and 12 <= len(reason) <= 200
                ):
                    next_guidance = {"topic": topic, "patient_quote": quote, "reason": reason, "requested_on": turn}
        elif alternative:
            next_question, slots = alternative
            ref = None
            kind = "symptom" if slots else "follow_up"
            question_source = "conversation_follow_up"
        else:
            raise PipelineError(
                "llm", "no_valid_question",
                "The interview could not prepare the next question. Please try again.",
                retryable=True,
            )
        log_event("dialogue.question_chosen", source=question_source, kind=kind)
        if direct_answer:
            next_question = f"{direct_answer}. {next_question}"
        tag = ("patient_history:" + ref if kind == "record_clarification" and ref else
               (slots[0] if kind == "symptom" and len(slots) == 1 else kind))
        # A link and its scope belong to the question, independent of its chips.
        for option in options:
            option.slot_tag = None
        asked.update(slots)
        visit["last_question"] = {"kind": kind, "slots": slots, "record_ref": ref}
        if next_guidance:
            visit["next_safety_guidance"] = {**next_guidance, "question": next_question}
        used_clarification |= kind == "record_clarification"

    visit.update({
        "asked_axes": sorted(asked), "record_clarification_used": used_clarification,
        "symptom_turns": symptom_turns, "concerns": concerns, "chart_facts": facts,
        "chart_replies": chart_replies, "unresolved": [clean(item) for item in output.get("unresolved", visit.get("unresolved", []))[:5]],
        "completion": ("urgent" if alert else "turn_limit" if limit else
                       "patient_ended" if _ending(answer, previous.get("kind")) else "routine") if should_stop else None,
        "urgent": {
            "turn": turn, "category": alert.category, "instructions": alert.emergency_message,
            "patient_evidence": emergency_evidence or answer,
        } if alert else None,
    })
    state["_visit"] = visit
    closing = None
    if should_stop and not alert:
        closing = (f"{direct_answer}. " if direct_answer else "") + "Thank you for telling us about your visit."
    return DialogueTurnResult(
        should_stop=should_stop, next_question=next_question, touch_options=options, question_tag=tag,
        state=state, socrates_state=SocratesState(**state), covered_slots=normalized["covered_slots"],
        missing_slots=normalized["missing_slots"], red_flag_alert=alert,
        closing_message=closing,
    )
