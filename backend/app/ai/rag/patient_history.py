"""Patient history query interpretation and ranking."""
import re
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, Field


class HistoryFilters(BaseModel):
    start: date | None = None
    end: date | None = None
    kind: Literal["tests", "prescriptions", "other"] | None = None
    condition: str = Field(default="", max_length=100)
    facility: str = Field(default="", max_length=100)
    test: str = Field(default="", max_length=100)
    medicine: str = Field(default="", max_length=100)


class HistoryQuery(BaseModel):
    query: str = Field(default="", max_length=250)
    filters: HistoryFilters = Field(default_factory=HistoryFilters)
    applied: HistoryFilters | None = None
    sort: Literal["newest", "oldest", "relevance"] | None = None
    offset: int = Field(default=0, ge=0)
    mode: Literal["hybrid", "vector"] = "hybrid"
    demo: bool = False


YEAR = r"(19\d{2}|20\d{2}|2100)"
DATE = r"((?:19\d{2}|20\d{2}|2100)(?:-\d{2}-\d{2})?)"


def interpret(request: HistoryQuery, today: date | None = None):
    """Extract explicit constraints, leaving clinical wording for retrieval."""
    today = today or date.today()
    phrase = request.query.strip(" ?.")
    if request.applied is not None:
        return phrase, request.applied, request.sort or ("relevance" if phrase else "newest"), []
    values = {}
    sort = "relevance"
    notes = []
    if re.search(r"\b(latest|newest|most recent)\b", phrase, re.I):
        sort = "newest"
        phrase = re.sub(r"\b(latest|newest|most recent)\b", "", phrase, flags=re.I)
    if re.search(r"\b(oldest|earliest)\b", phrase, re.I):
        sort = "oldest"
        phrase = re.sub(r"\b(oldest|earliest)\b", "", phrase, flags=re.I)

    def boundary(value, end=False):
        return date.fromisoformat(value if len(value) > 4 else f"{value}-{'12-31' if end else '01-01'}")

    try:
        interval = re.search(rf"\b(?:between {DATE} and {DATE}|from {DATE} (?:to|through) {DATE})\b", phrase, re.I)
        relative = re.search(r"\b(?:in |from )?last (year|month|\d{1,3} days?)\b", phrase, re.I)
        single = re.search(rf"\b(since|before|after|in|from|during|on) {DATE}\b", phrase, re.I)
        if interval:
            first, last = [part for part in interval.groups() if part]
            values.update(start=boundary(first), end=boundary(last, end=True))
            phrase = phrase.replace(interval[0], " ")
        elif relative:
            period = relative[1].lower()
            if period == "year":
                values.update(start=date(today.year - 1, 1, 1), end=date(today.year - 1, 12, 31))
            elif period == "month":
                last_day = today.replace(day=1) - timedelta(days=1)
                values.update(start=last_day.replace(day=1), end=last_day)
            else:
                values.update(start=today - timedelta(days=max(0, int(period.split()[0]) - 1)), end=today)
            phrase = phrase.replace(relative[0], " ")
        elif single:
            relation, value = (item.lower() for item in single.groups())
            if relation == "before":
                values["end"] = boundary(value) - timedelta(days=1)
            elif relation == "after":
                values["start"] = boundary(value, end=True) + timedelta(days=1)
            elif relation == "since":
                values["start"] = boundary(value)
            else:
                values.update(start=boundary(value), end=boundary(value, end=True))
            phrase = phrase.replace(single[0], " ")
        else:
            year = re.search(rf"\b{YEAR}$", phrase)
            if year:
                values.update(start=boundary(year[1]), end=boundary(year[1], end=True))
                phrase = phrase[:year.start()]
    except ValueError:
        notes.append("Check the date in your search or use the date filters.")

    for kind, pattern in (
        ("prescriptions", r"\b(?:prescriptions?|medication orders?)\b"),
        ("tests", r"\b(?:lab reports?|test reports?|blood tests?|tests?)\b"),
        ("other", r"\b(?:discharge summaries|discharge summary|visit summaries|visit summary)\b"),
    ):
        if re.search(pattern, phrase, re.I):
            values["kind"] = kind
            # Keep specific test or document wording as a search term.
            if kind != "other":
                phrase = re.sub(r"\b(?:prescriptions?|medication orders?|lab reports?|test reports?|tests?)\b", " ", phrase, flags=re.I)
            break

    for field, pattern in (
        ("facility", r'\b(?:at|from)\s+(".*?"|[\w .&-]+?\b(?:hospital|clinic|laboratory|lab|centre|center))(?=\s|$)'),
        ("condition", r'\b(?:diagnosed with|diagnosis of|condition:)\s*(".*?"|[^,]+?)(?=\s+(?:at|from|with|mentioning)\b|,|$)'),
        ("medicine", r'\b(?:mention(?:s|ing)?|containing|medicine:)\s*(".*?"|[^,]+?)(?=\s+(?:at|from)\b|,|$)'),
        ("test", r'\btest:\s*(".*?"|[^,]+?)(?=\s+(?:at|from)\b|,|$)'),
    ):
        if field == "medicine" and values.get("kind") != "prescriptions" and not re.search(r"\bmedicine:", phrase, re.I):
            continue
        match = re.search(pattern, phrase, re.I)
        if match and 0 < len(match[1].strip(' "')) <= 100:
            values[field] = match[1].strip(' "')
            phrase = phrase.replace(match[0], " ")

    phrase = re.sub(r"^(?:(?:show|find|list|search|give|me|my|the|all)\b\s*)+", "", phrase.strip(), flags=re.I)
    phrase = re.sub(r"\b(?:records?|documents?)\b", " ", phrase, flags=re.I)
    phrase = re.sub(r"(?:^\s*(?:for|about|related to|(?:that\s+)?mentions?|mentioning)\s+|\b(?:that|for|with)\s*$)", "", phrase, flags=re.I)
    phrase = " ".join(phrase.strip(" ,?.\"").split())
    if re.search(r"\b(?:last|past)\s+\d+\s+(?:weeks?|months?|years?)\b|\b(?:without|exclude|except)\b", phrase, re.I):
        notes.append("Some wording was searched as text. Check the applied filters.")
    if values.get("start") and values.get("end") and values["start"] > values["end"]:
        notes.append("The date range is reversed. Choose a start date before the end date.")
    applied = HistoryFilters(**{**values, **request.filters.model_dump(exclude_defaults=True)})
    if not phrase and sort == "relevance":
        sort = "newest"
    return phrase, applied, request.sort or sort, notes


def rank_documents(lexical: list[dict], semantic: list[dict]) -> dict[str, float]:
    """Fuse ranks without comparing incompatible keyword and cosine scores."""
    scores: dict[str, float] = {}
    for channel in (lexical, semantic):
        for rank, item in enumerate(channel, 1):
            key = str(item["id"])
            scores[key] = scores.get(key, 0) + 1 / (60 + rank)
            if item.get("exact"):
                scores[key] += 1 / 60
    return scores
