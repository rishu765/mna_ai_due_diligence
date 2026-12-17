"""Conservative checks for high-impact diligence answer drafts."""

from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal
from pathlib import PurePath

_SECTION = re.compile(r"\bsection\s+(\d+(?:\.\d+)*)\b", re.IGNORECASE)
_AMENDS = re.compile(
    r"\b(?:amends?|replaces?|supersedes?|restates?)\s+(?:the\s+)?section\s+(\d+(?:\.\d+)*)\b",
    re.IGNORECASE,
)
_CONSENT_EVENT = re.compile(
    r"\b(?:(?:has|have|had|did)\b[^?]{0,85}\b(?:given|approved|granted|provided|obtained|received|executed|signed)"
    r"\b[^?]{0,26}\b(?:consent|waiver)|"
    r"(?:has|have|had|was|were|is)\b[^?]{0,55}\b(?:consent|waiver)\b[^?]{0,45}\b"
    r"(?:given|approved|granted|provided|obtained|received|executed|signed)|"
    r"(?:evidence|proof|copy)\s+of\s+(?:(?:signed|executed|granted)\s+)?(?:consent|waiver))\b",
    re.IGNORECASE,
)
_PROOF = re.compile(
    r"\b(?:hereby\s+(?:consents?|grants?\s+consent)|"
    r"(?:consent|waiver)\s+(?:was|has been|had been)\s+(?:not\s+)?"
    r"(?:given|granted|provided|obtained|received|executed|signed)|"
    r"(?:granted|gave|provided|received|obtained)\s+(?:its\s+|written\s+)?consent)\b",
    re.IGNORECASE,
)
_CONDITIONAL = re.compile(
    r"\b(?:if|unless|provided that|only after|until|assuming|subject to)\b", re.IGNORECASE
)
_NON_EXECUTED = re.compile(r"\b(?:draft|unsigned|unexecuted|template)\b", re.IGNORECASE)
_REQUIREMENT_QUESTION = re.compile(r"\brequir(?:e|es|ed|ement|ements)\b", re.I)
_CONSENT_REQUIREMENT = re.compile(
    r"\b(?:consent|waiver)\s+(?:is\s+required|must\s+be\s+obtained)\b|"
    r"\b(?:must|shall)\s+(?:obtain|secure)\s+(?:prior\s+|written\s+)*(?:consent|waiver)\b",
    re.I,
)
_NO_CONSENT_REQUIREMENT = re.compile(
    r"\b(?:consent|waiver)\s+(?:is\s+not\s+required|is\s+waived)\b|"
    r"\b(?:does\s+not\s+require|no)\s+(?:prior\s+|written\s+)*(?:consent|waiver)\b",
    re.I,
)
_NAMED_SOURCE = re.compile(
    r"\bwhat\s+(?:does|did)\s+(?:the\s+)?(?P<name>[^?.,]{4,100}?)\s+"
    r"(?:say|state|show|report|indicate)\b(?=\s+(?:about|on|regarding|for|that)\b|[?.]|$)",
    re.I,
)
_DOCUMENT_KIND = re.compile(r"\b(?:report|schedule|statement|contract|agreement|memo)\b", re.I)
_YEAR = re.compile(r"\bFY\s*(20\d{2})\b", re.IGNORECASE)
_FISCAL_LABEL = re.compile(
    r"\b(?:Q([1-4])\s+FY\s*(20\d{2})|FY\s*(20\d{2})(?:\s+Q([1-4]))?)\b",
    re.IGNORECASE,
)
_METRIC = re.compile(r"\b(?:ebitda|revenue|net debt)\b", re.IGNORECASE)
_BASIS = re.compile(r"\b(?:reported|adjusted|forecast|budgeted|actual)\b", re.IGNORECASE)
_FIGURE = re.compile(
    r"\bFY\s*(?P<year>20\d{2})\s+"
    r"(?P<basis>reported|adjusted|forecast|budgeted|actual)\s+"
    r"(?P<metric>net debt|ebitda|revenue)\s*(?::|=|was|is)?\s*"
    r"(?P<currency>USD|GBP|EUR|\$|£|€)\s*"
    r"(?P<value>[+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*"
    r"(?P<unit>billions?|millions?|thousands?|bn|mn|m|k)\b",
    re.IGNORECASE,
)
_SCALE = {
    "billion": 10**9,
    "bn": 10**9,
    "million": 10**6,
    "mn": 10**6,
    "m": 10**6,
    "thousand": 10**3,
    "k": 10**3,
}


def asks_for_consent_event(question: str) -> bool:
    return bool(_CONSENT_EVENT.search(question))


def supports_consent_event(passage: str, filename: str) -> bool:
    return bool(
        _PROOF.search(passage)
        and not _CONDITIONAL.search(passage)
        and not _NON_EXECUTED.search(f"{filename.replace('_', ' ')} {passage}")
    )


def requested_consent_section(question: str) -> str | None:
    section = _SECTION.search(question)
    if section and _REQUIREMENT_QUESTION.search(question) and asks_for_consent_event(question):
        return section[1]
    return None


def consent_section_evidence(
    passages: dict[str, dict[str, str]], section: str
) -> tuple[tuple[str, ...], str | None, bool]:
    requirements: dict[str, str] = {}
    positions = set()
    execution = None
    for key, value in passages.items():
        quote = value["quote"]
        if section not in _SECTION.findall(quote):
            continue
        required = bool(_CONSENT_REQUIREMENT.search(quote))
        waived = bool(_NO_CONSENT_REQUIREMENT.search(quote))
        if (required or waived) and not _NON_EXECUTED.search(
            f"{value['filename'].replace('_', ' ')} {quote}"
        ):
            # Keep the competing language of distinct versions visible when it differs.
            requirements.setdefault(" ".join(quote.casefold().split()), key)
            positions.add(waived)
        if execution is None and supports_consent_event(quote, value["filename"]):
            execution = key
    return tuple(requirements.values()), execution, len(positions) > 1


def named_document(question: str) -> str | None:
    match = _NAMED_SOURCE.search(question)
    if match is None:
        return None
    name = _document_words(match["name"])
    if len(name.split()) >= 3 and _DOCUMENT_KIND.search(name):
        return name
    return None


def matches_named_document(name: str, filename: str) -> bool:
    stem = PurePath(filename.replace("\\", "/")).stem
    return f" {name} " in f" {_document_words(stem)} "


def _document_words(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def matches_requested_fiscal_period(question: str, quote: str, filename: str) -> bool:
    """Exclude a known competing fiscal period. Passage labels take priority over file labels."""
    asked = _fiscal_periods(question)
    if len(asked) != 1:
        return True
    year, quarter = next(iter(asked))
    observed = _fiscal_periods(quote) or _fiscal_periods(filename)
    return not observed or any(
        observed_year == year
        and (not quarter or not observed_quarter or quarter == observed_quarter)
        for observed_year, observed_quarter in observed
    )


def _fiscal_periods(text: str) -> set[tuple[str, str]]:
    return {
        (year_after or year_before, quarter_before or quarter_after)
        for quarter_before, year_after, year_before, quarter_after in _FISCAL_LABEL.findall(
            text.replace("_", " ").replace("-", " ")
        )
    }


def missing_evidence_reason(question: str) -> str:
    """Describe which supporting record would help without asserting it is absent from the deal."""
    query = question.casefold()
    if re.search(r"\bworking[ -]capital\b", query) and "peg" in query:
        return (
            "The retrieved passages do not establish the agreed working-capital peg. "
            "Look for the approved definition and peg schedule with supporting monthly balances."
        )
    if re.search(r"\bincident[ -]response\b", query) and "roster" in query:
        return (
            "The retrieved passages do not establish the incident-response assignments. "
            "Look for the approved staffing roster or operational handover plan."
        )
    return "The retrieved passages do not directly establish the requested facts."


def amendment_pair(
    question: str, passages: dict[str, dict[str, str]], documents: dict[str, str]
) -> tuple[str, str] | None:
    section = _SECTION.search(question)
    if section is None and "change of control" not in question.casefold():
        return None
    for amendment_id, amendment in passages.items():
        quote = amendment["quote"]
        if "amendment" not in quote.casefold():
            continue
        changed = _AMENDS.search(quote)
        if changed is None or (section is not None and changed[1] != section[1]):
            continue
        for original_id, original in passages.items():
            if documents[original_id] == documents[amendment_id]:
                continue
            original_section = _SECTION.search(original["quote"])
            if (
                original_section is not None
                and original_section[1] == changed[1]
                and (section is not None or "change of control" in original["quote"].casefold())
            ):
                return amendment_id, original_id
    return None


def financial_conflict(
    question: str, passages: dict[str, dict[str, str]], documents: dict[str, str]
) -> tuple[str, str] | None:
    years = set(_YEAR.findall(question))
    metrics = {match[0].casefold() for match in _METRIC.finditer(question)}
    bases = {match[0].casefold() for match in _BASIS.finditer(question)}
    if len(years) != 1 or len(metrics) != 1 or len(bases) > 1:
        return None

    groups: dict[tuple[str, str], list[tuple[str, Decimal]]] = defaultdict(list)
    for passage_id, passage in passages.items():
        for figure in _FIGURE.finditer(passage["quote"]):
            basis = figure["basis"].casefold()
            if figure["year"] not in years or figure["metric"].casefold() not in metrics:
                continue
            if bases and basis not in bases:
                continue
            amount = (
                Decimal(figure["value"].replace(",", ""))
                * _SCALE[figure["unit"].casefold().rstrip("s")]
            )
            currency = figure["currency"].upper()
            currency = {"$": "USD", "£": "GBP", "€": "EUR"}.get(currency, currency)
            group = groups[basis, currency]
            for previous_id, previous_amount in group:
                if documents[previous_id] != documents[passage_id] and previous_amount != amount:
                    return previous_id, passage_id
            group.append((passage_id, amount))
    return None
