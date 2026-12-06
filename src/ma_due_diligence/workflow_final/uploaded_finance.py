"""Map recognized uploaded schedules to evidence-backed finance inputs."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from ma_due_diligence.domain import (
    AdjustmentDirection,
    AdjustmentType,
    AnalystDecision,
    FinancialAdjustment,
    FinancialPeriod,
    Money,
    PeriodKind,
    ProposalStatus,
    Recurrence,
    SupportStatus,
)
from ma_due_diligence.financial.models import (
    ClassificationStatus,
    CustomerRevenue,
    FinancialUnit,
    NetDebtCategory,
    NetDebtItem,
    WorkingCapitalPeriod,
)
from ma_due_diligence.retrieval.models import evidence_from_chunk
from ma_due_diligence.vdr.models import DiligenceChunk, VdrCorpus

_UNIT = FinancialUnit.MILLION
_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_MONTH = re.compile(r"(20[0-9]{2})-(0[1-9]|1[0-2])")
_BALANCE_DATE = re.compile(r"\bBalances as at (\d{1,2} [A-Za-z]+ 20\d{2})\.", re.I)


@dataclass(frozen=True, slots=True)
class Schedule:
    text: str
    rows: tuple[tuple[tuple[str, ...], DiligenceChunk], ...]


def _money(value: str) -> Decimal:
    if not _NUMBER.fullmatch(value):
        raise ValueError("Missing or malformed amount")
    return Decimal(value)


def _unique(values: tuple[str, ...]) -> bool:
    return all(values) and len({value.casefold() for value in values}) == len(values)


def _schedule(corpus: VdrCorpus, currency: str, header: tuple[str, ...]) -> Schedule | None:
    matches = []
    for document in corpus.documents:
        chunks = document.chunks
        text = "\n".join(chunk.text.splitlines()[-1] for chunk in chunks)
        if f"All amounts are {currency} millions" not in text:
            continue
        rows = []
        seen = False
        for chunk in chunks:
            line = chunk.text.splitlines()[-1]
            if not line.startswith("|") or not line.endswith("|"):
                continue
            cells = tuple(cell.strip() for cell in line[1:-1].split("|"))
            if cells == header:
                if seen:
                    return None
                seen = True
            elif seen and not all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
                if len(cells) != len(header):
                    return None
                rows.append((cells, chunk))
        if seen:
            matches.append(Schedule(text, tuple(rows)))
    return matches[0] if len(matches) == 1 and matches[0].rows else None


def adjustment_inputs(
    corpus: VdrCorpus, currency: str, period: FinancialPeriod
) -> tuple[FinancialAdjustment, ...]:
    schedule = _schedule(
        corpus,
        currency,
        (
            f"{period.label} item",
            f"Proposed add-back ({currency} m)",
            "Diligence assessment",
            "Rationale",
        ),
    )
    if schedule is None:
        return ()
    if not _unique(tuple(cells[0] for cells, _ in schedule.rows)):
        return ()
    items = []
    try:
        for (label, amount, decision, reason), chunk in schedule.rows:
            if decision not in {"Accepted", "Rejected"} or not reason:
                return ()
            accepted = decision == "Accepted"
            items.append(
                FinancialAdjustment(
                    chunk.chunk_id,
                    corpus.engagement_id,
                    AdjustmentType.ADD_BACK,
                    "ebitda",
                    Money(_money(amount), currency),
                    period,
                    AdjustmentDirection.INCREASE,
                    Recurrence.NONRECURRING if accepted else Recurrence.UNCERTAIN,
                    ProposalStatus.ACCEPTED if accepted else ProposalStatus.REJECTED,
                    f"{label}: {reason}",
                    (evidence_from_chunk(chunk),),
                    SupportStatus.SOURCE_BACKED,
                    AnalystDecision.ACCEPT if accepted else AnalystDecision.REJECT,
                    unit=_UNIT.value,
                )
            )
    except (ValueError, InvalidOperation):
        return ()
    return tuple(items)


def customer_inputs(
    corpus: VdrCorpus, currency: str, period: FinancialPeriod, expected_revenue: Decimal
) -> tuple[CustomerRevenue, ...]:
    schedule = _schedule(corpus, currency, ("Customer", f"{period.label} revenue ({currency} m)"))
    if schedule is None:
        return ()
    try:
        totals = [
            _money(amount) for (name, amount), _ in schedule.rows if name.casefold() == "total"
        ]
        items = tuple(
            CustomerRevenue(
                name, _money(amount), currency, _UNIT, period, (evidence_from_chunk(chunk),)
            )
            for (name, amount), chunk in schedule.rows
            if name.casefold() != "total"
        )
    except (ValueError, InvalidOperation):
        return ()
    if (
        totals != [expected_revenue]
        or not _unique(tuple(item.customer_id for item in items))
        or sum(item.revenue for item in items) != expected_revenue
    ):
        return ()
    return items


def working_capital_inputs(
    corpus: VdrCorpus, currency: str, as_of: date
) -> tuple[WorkingCapitalPeriod, ...]:
    schedule = _schedule(
        corpus,
        currency,
        (
            "Month end",
            "Accounts receivable",
            "Inventory",
            "Accounts payable",
            "Other operating current assets",
            "Other operating current liabilities",
        ),
    )
    if schedule is None:
        return ()
    items = []
    month_numbers = []
    try:
        for (month, ar, stock, ap, other_assets, other_liabilities), chunk in schedule.rows:
            match = _MONTH.fullmatch(month)
            if match is None or month > as_of.strftime("%Y-%m"):
                return ()
            month_numbers.append(int(match[1]) * 12 + int(match[2]))
            items.append(
                WorkingCapitalPeriod(
                    FinancialPeriod(PeriodKind.MONTH, month),
                    _money(ar),
                    _money(stock),
                    _money(ap),
                    _money(other_assets),
                    _money(other_liabilities),
                    currency,
                    _UNIT,
                    (evidence_from_chunk(chunk),),
                )
            )
    except (ValueError, InvalidOperation):
        return ()
    if len(month_numbers) != 12 or sorted(month_numbers) != list(
        range(min(month_numbers), min(month_numbers) + 12)
    ):
        return ()
    return tuple(sorted(items, key=lambda item: item.period.label))


def net_debt_inputs(corpus: VdrCorpus, currency: str, as_of: date) -> tuple[NetDebtItem, ...]:
    debt = _schedule(
        corpus, currency, ("Facility", "Lender", f"Outstanding ({currency} m)", "Maturity")
    )
    cash = _schedule(
        corpus,
        currency,
        ("Account", f"Balance ({currency} m)", "Availability for adjusted net debt"),
    )
    debt_like = _schedule(
        corpus, currency, ("Item", f"Outstanding ({currency} m)", "Diligence assessment")
    )
    if debt is None or cash is None or debt_like is None:
        return ()
    dates = set()
    try:
        for schedule in (debt, cash, debt_like):
            match = _BALANCE_DATE.search(schedule.text)
            if match is None:
                return ()
            dates.add(datetime.strptime(match[1], "%d %B %Y").date())
        if len(dates) != 1 or next(iter(dates)) > as_of:
            return ()
        balance_date = next(iter(dates))
        amounts = [(cells[0], _money(cells[2]), cells[1], chunk) for cells, chunk in debt.rows]
        total = [amount for label, amount, _, _ in amounts if label.casefold().startswith("total ")]
        principal = [
            (label, amount, lender, chunk)
            for label, amount, lender, chunk in amounts
            if not label.casefold().startswith("total ")
        ]
        if not principal or total != [sum(item[1] for item in principal)]:
            return ()
        rows = [
            (label, amount, lender, chunk, NetDebtCategory.REPORTED_DEBT, False)
            for label, amount, lender, chunk in principal
        ]
        for (label, amount_text, treatment), chunk in cash.rows:
            if treatment.startswith("Accepted cash-like item"):
                category, restricted = NetDebtCategory.CASH_LIKE, False
            elif treatment.startswith("Unrestricted cash"):
                category, restricted = NetDebtCategory.CASH, False
            elif treatment.startswith("Restricted"):
                category, restricted = NetDebtCategory.CASH, True
            else:
                return ()
            rows.append((label, _money(amount_text), treatment, chunk, category, restricted))
        for (label, amount_text, treatment), chunk in debt_like.rows:
            if not treatment.startswith("Include as debt-like."):
                return ()
            rows.append(
                (label, _money(amount_text), treatment, chunk, NetDebtCategory.DEBT_LIKE, False)
            )
        if not _unique(tuple(row[0] for row in rows)) or any(not row[2] for row in rows):
            return ()
        return tuple(
            NetDebtItem(
                chunk.chunk_id,
                label,
                category,
                amount,
                currency,
                _UNIT,
                balance_date,
                ClassificationStatus.ACCEPTED,
                reason,
                (evidence_from_chunk(chunk),),
                restricted,
            )
            for label, amount, reason, chunk, category, restricted in rows
        )
    except (ValueError, InvalidOperation):
        return ()
