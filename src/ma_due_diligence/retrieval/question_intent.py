"""Recognize explicit reported EBITDA and accepted adjustment requests."""

import re

_REPORTED_EBITDA = re.compile(
    r"\b(?:reported\s+(?:FY\s*20\d{2}\s+)?EBITDA|EBITDA\s+as\s+reported)\b", re.I
)
_ADJUSTMENT = re.compile(r"\b(?:adjustments?|add[- ]?backs?)\b", re.I)
_ACCEPTANCE = re.compile(r"\b(?:accept(?:ed|s)?|approv(?:e|ed|es))\b", re.I)
_ACCEPTED_ROW = re.compile(
    r"^\s*\|\s*[^|\n]+\|\s*(?:(?:USD|GBP|EUR)\s+|[£$€])?[+-]?\d[\d,.]*"
    r"(?:\s*(?:millions?|m|thousands?|k))?\s*\|\s*"
    r"(?:accepted|approved)\s*\|",
    re.I | re.M,
)
_ADJUSTMENT_CONTEXT = re.compile(r"\b(?:EBITDA|add[- ]?backs?)\b", re.I)
_TABLE_UNITS = re.compile(
    r"\b(?:adjustments?|add[- ]?backs?)\s*\((?:USD|GBP|EUR|[£$€])"
    r"(?:\s*(?:m|mn|k|millions?|thousands?))?\)",
    re.I,
)
_INLINE_ADJUSTMENT_UNITS = re.compile(
    r"^\s*\|\s*[^|\n]+\|\s*(?:(?:USD|GBP|EUR)\s+|[£$€])[+-]?\d[\d,.]*"
    r"\s*(?:millions?|mn|m|thousands?|k)\s*\|",
    re.I | re.M,
)
_REPORTED_AMOUNT = re.compile(
    r"\b(?:reported\s+(?:FY\s*20\d{2}\s+)?EBITDA|FY\s*20\d{2}\s+reported\s+EBITDA)"
    r"\s*(?:(?:of|was|is)\s+|[:=]\s*)?(?:[A-Z]{3}\s+|[£$€])\s*[+-]?\d",
    re.I,
)


def asks_for_reported_ebitda_and_accepted_adjustment(question: str) -> bool:
    return bool(
        _REPORTED_EBITDA.search(question)
        and _ADJUSTMENT.search(question)
        and _ACCEPTANCE.search(question)
    )


def is_reported_ebitda_amount(passage: str) -> bool:
    return bool(_REPORTED_AMOUNT.search(passage))


def is_accepted_adjustment_row(passage: str) -> bool:
    # Markdown and structured table rows keep the item, value, and disposition together.
    return bool(_ACCEPTED_ROW.search(passage) and _ADJUSTMENT_CONTEXT.search(passage))


def is_adjustment_units_header(passage: str) -> bool:
    return bool(_TABLE_UNITS.search(passage))


def has_inline_adjustment_units(passage: str) -> bool:
    return bool(_INLINE_ADJUSTMENT_UNITS.search(passage))
