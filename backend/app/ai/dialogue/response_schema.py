"""Strict provider schema for either clinical protocol; no fabricated defaults."""
from typing import Optional, ClassVar

from pydantic import BaseModel, ConfigDict, create_model, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ModelOption(StrictModel):
    id: str
    label: str
    value: str
    slot_tag: Optional[str]


class ModelTurn(StrictModel):
    require_summary: ClassVar[bool] = True
    should_stop: bool
    next_question: Optional[str]
    touch_options: list[ModelOption]
    covered_slots: list[str]
    missing_slots: list[str]
    primary_impression: Optional[str]
    provisional_differentials: list[str]
    clinical_summary: Optional[str]
    closing_message: Optional[str]
    is_red_flag: bool
    red_flag_details: Optional[str]
    reasoning: str

    @model_validator(mode="after")
    def validate_turn(self):
        if self.is_red_flag and (not self.should_stop or not self.red_flag_details):
            raise ValueError("Emergency response must stop and explain the alert")
        if self.should_stop:
            if (self.require_summary and not self.clinical_summary) or not self.closing_message or self.next_question or self.touch_options:
                raise ValueError("Completed turn requires summary/closing and no further question/options")
        elif not self.next_question or not self.next_question.strip() or not self.touch_options:
            raise ValueError("Continuing turn requires a question and touch options")
        return self


class AyurvedaPlanningTurn(ModelTurn):
    require_summary: ClassVar[bool] = False
    clinical_summary: None


class FinalAyurvedaSummary(StrictModel):
    completion_token_limit: ClassVar[int] = 1536
    thinking_level: ClassVar[str] = "LOW"
    clinical_summary: str
    closing_message: str

    @model_validator(mode="after")
    def nonempty(self):
        if not self.clinical_summary.strip() or not self.closing_message.strip():
            raise ValueError("Final summary and closing message must be nonempty")
        return self


def response_model(target_slots: list[str], hospital_type: str):
    slots = list(target_slots)
    if hospital_type in {"ayurveda", "ayush"}:
        slots.append("provisional_namaste_code")
    fields = {
        name: (list[str] if name in {"associations", "ahara_vihara_triggers"} else Optional[str], ...)
        for name in slots
    }
    ayurveda = hospital_type.lower() in {"ayurveda", "ayush"}
    if ayurveda:
        fields["provisional_namaste_code"] = (type(None), ...)
    state = create_model("ClinicalState", __base__=StrictModel, **fields)
    return create_model("ClinicalTurn", __base__=AyurvedaPlanningTurn if ayurveda else ModelTurn, state=(state, ...))
