"""Deterministic finance for fixture and uploaded-evidence workflows."""

import re
from dataclasses import replace
from decimal import Decimal

from ma_due_diligence.domain import (
    DiligenceEngagement,
    DocumentType,
    FinancialPeriod,
    PeriodKind,
    SupportStatus,
)
from ma_due_diligence.financial.analytics import (
    analyze_nwc_trend,
    calculate_nwc_peg,
    customer_concentration,
)
from ma_due_diligence.financial.findings import FinancialFindingService
from ma_due_diligence.financial.fixtures import build_financial_fixture_case
from ma_due_diligence.financial.models import (
    CalculationWarning,
    CalculationWarningCode,
    CustomerConcentrationResult,
    CustomerRevenue,
    FinancialMetric,
    FinancialObservation,
    FinancialUnit,
    MetricBasis,
    NwcPegMethod,
    ReconciliationStatus,
    ReportingStatus,
)
from ma_due_diligence.financial.net_debt import calculate_adjusted_net_debt
from ma_due_diligence.financial.normalization import normalize_unit
from ma_due_diligence.financial.qoe import AdjustmentAssessmentService, build_ebitda_bridge
from ma_due_diligence.financial.reconciliation import FinancialReconciliationService
from ma_due_diligence.retrieval.models import evidence_from_chunk
from ma_due_diligence.vdr.models import DiligenceChunk, VdrCorpus
from ma_due_diligence.workflow_final.models import FinancialDiligenceSnapshot
from ma_due_diligence.workflow_final.uploaded_finance import (
    adjustment_inputs,
    customer_inputs,
    net_debt_inputs,
    working_capital_inputs,
)

_FINANCIAL_SOURCES = {
    DocumentType.FINANCIAL_STATEMENTS,
    DocumentType.MANAGEMENT_ACCOUNTS,
    DocumentType.GENERAL_LEDGER_EXPORT,
}
_METRIC = r"(?P<metric>Revenue|EBITDA)"
_PERIOD = r"(?P<period>FY\s*20\d{2})"
_CURRENCY = r"(?P<currency>GBP|USD|EUR|INR|AUD|CAD|CHF|JPY)"
_UNIT = r"(?P<unit>billion|bn|million|mn|m|thousand|k|units)"
_NUMBER = r"(?P<value>[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
_LABELED = re.compile(
    rf"^{_METRIC}\s*(?:[:|]\s*)?(?:{_PERIOD}\s+)?{_CURRENCY}\s+{_NUMBER}\s*{_UNIT}?\s*$",
    re.I,
)
_ROW_METRIC = re.compile(rf"^{_METRIC}\s+{_CURRENCY}\s+{_UNIT}$", re.I)
_FY = re.compile(_PERIOD, re.I)
_UNITS = {
    "billion": FinancialUnit.BILLION,
    "bn": FinancialUnit.BILLION,
    "million": FinancialUnit.MILLION,
    "mn": FinancialUnit.MILLION,
    "m": FinancialUnit.MILLION,
    "thousand": FinancialUnit.THOUSAND,
    "k": FinancialUnit.THOUSAND,
    "units": FinancialUnit.UNITS,
    "": FinancialUnit.UNITS,
}


def run_fixture_financial_diligence(engagement_id: str) -> FinancialDiligenceSnapshot:
    """Run M3 services; orchestration owns no financial arithmetic."""

    case = build_financial_fixture_case()
    revenue = tuple(
        item
        for item in case.observations
        if item.metric is FinancialMetric.REVENUE and item.period.label == "FY2025"
    )
    reconciliation = FinancialReconciliationService().reconcile(FinancialMetric.REVENUE, revenue)
    reported = next(
        item for item in case.observations if item.observation_id == "ebitda-audited-25"
    )
    bridge = build_ebitda_bridge(reported, AdjustmentAssessmentService().assess(case.adjustments))
    concentration = customer_concentration(case.customers)
    working_capital = analyze_nwc_trend(case.working_capital)
    peg = calculate_nwc_peg(working_capital, NwcPegMethod.TRAILING_AVERAGE)
    net_debt = calculate_adjusted_net_debt(case.net_debt_items)
    findings = FinancialFindingService().generate(
        engagement_id=engagement_id,
        reconciliations=(reconciliation,),
        concentration=concentration,
        bridge=bridge,
        nwc_trend=working_capital,
        net_debt=net_debt,
    )
    return FinancialDiligenceSnapshot(
        reconciliation,
        bridge,
        concentration,
        working_capital,
        peg,
        net_debt,
        findings,
        case.customers,
    )


def run_uploaded_financial_diligence(
    engagement: DiligenceEngagement, corpus: VdrCorpus
) -> FinancialDiligenceSnapshot:
    """Calculate from comparable actuals and supported, evidence-backed schedules."""
    observations = tuple(
        item
        for chunk in corpus.chunks
        if chunk.document_type in _FINANCIAL_SOURCES
        for item in _reported_actuals(chunk)
    )
    service = FinancialReconciliationService()
    revenue = service.reconcile(
        FinancialMetric.REVENUE, _latest_actuals(observations, FinancialMetric.REVENUE)
    )
    ebitda = service.reconcile(
        FinancialMetric.EBITDA, _latest_actuals(observations, FinancialMetric.EBITDA)
    )
    currency = engagement.reporting_currency
    as_of = FinancialPeriod(PeriodKind.AS_OF, engagement.as_of_date.isoformat())
    reported = next(
        (
            item
            for item in ebitda.observations
            if item.observation_id == ebitda.preferred_observation_id
        ),
        None,
    )
    if (
        reported is None
        or reported.currency != currency
        or ebitda.status
        in {ReconciliationStatus.CONFLICTING, ReconciliationStatus.CURRENCY_MISMATCH}
    ):
        reported = FinancialObservation(
            "unavailable-reported-ebitda",
            engagement.engagement_id,
            FinancialMetric.EBITDA,
            None,
            currency,
            FinancialUnit.MILLION,
            as_of,
            ReportingStatus.ACTUAL,
            MetricBasis.REPORTED,
            DocumentType.OTHER,
            "Uploaded data room",
            (),
            SupportStatus.UNVERIFIED,
            "deterministic",
        )
    reported = normalize_unit(reported, FinancialUnit.MILLION)
    adjustments = (
        adjustment_inputs(corpus, currency, reported.period) if reported.value is not None else ()
    )
    bridge = build_ebitda_bridge(reported, AdjustmentAssessmentService().assess(adjustments))
    if not adjustments or len(bridge.accepted_adjustments) != sum(
        item.analyst_decision.value == "accept" for item in adjustments
    ):
        bridge = replace(
            bridge,
            final_adjusted_ebitda=None,
            total_adjustment=None,
            uplift_percent=None,
            warnings=(
                *bridge.warnings,
                CalculationWarning(
                    CalculationWarningCode.MISSING_INPUT,
                    "Diligence adjustments have not been assessed against a reviewed schedule.",
                ),
            ),
        )
    concentration = CustomerConcentrationResult(
        as_of,
        None,
        None,
        None,
        None,
        0,
        None,
        (
            CalculationWarning(
                CalculationWarningCode.MISSING_INPUT,
                "No verified complete customer revenue schedule was applied.",
            ),
        ),
    )
    revenue_observation = next(
        (
            item
            for item in revenue.observations
            if item.observation_id == revenue.preferred_observation_id
        ),
        None,
    )
    customers: tuple[CustomerRevenue, ...] = ()
    if (
        revenue_observation is not None
        and revenue_observation.currency == currency
        and revenue.status
        not in {ReconciliationStatus.CONFLICTING, ReconciliationStatus.CURRENCY_MISMATCH}
    ):
        revenue_millions = normalize_unit(revenue_observation, FinancialUnit.MILLION).value
        if revenue_millions is not None and revenue_millions > 0:
            customers = customer_inputs(
                corpus, currency, revenue_observation.period, revenue_millions
            )
    if customers:
        concentration = customer_concentration(customers)
    working_capital = analyze_nwc_trend(
        working_capital_inputs(corpus, currency, engagement.as_of_date)
    )
    peg = replace(
        calculate_nwc_peg(working_capital, NwcPegMethod.TRAILING_AVERAGE), currency=currency
    )
    net_debt = replace(
        calculate_adjusted_net_debt(net_debt_inputs(corpus, currency, engagement.as_of_date)),
        currency=currency,
    )
    findings = FinancialFindingService().generate(
        engagement_id=engagement.engagement_id, reconciliations=(revenue, ebitda)
    )
    return FinancialDiligenceSnapshot(
        revenue,
        bridge,
        concentration,
        working_capital,
        peg,
        net_debt,
        findings,
        customers,
    )


def _reported_actuals(chunk: DiligenceChunk) -> tuple[FinancialObservation, ...]:
    lines = chunk.text.strip().splitlines()
    if not lines:
        return ()
    cells = [value.strip() for value in lines[-1].split("|")]
    header = [
        value.strip()
        for line in lines
        if line.startswith("Headers: ")
        for value in line.removeprefix("Headers: ").split("|")
    ]
    row_match = _ROW_METRIC.fullmatch(cells[0])
    if row_match is not None and len(header) == len(cells) > 1 and header[0].casefold() == "metric":
        return tuple(
            _observation(chunk, row_match, cell, year)
            for label, cell in zip(header[1:], cells[1:], strict=True)
            if (year := _FY.fullmatch(label)) is not None and re.fullmatch(_NUMBER, cell)
        )
    match = _LABELED.fullmatch(lines[-1].strip())
    if match is None:
        return ()
    year = _FY.fullmatch(match["period"] or (chunk.period.label if chunk.period else ""))
    return () if year is None else (_observation(chunk, match, match["value"], year),)


def _observation(
    chunk: DiligenceChunk, label: re.Match[str], value: str, year: re.Match[str]
) -> FinancialObservation:
    period = FinancialPeriod(PeriodKind.FISCAL_YEAR, year["period"].upper().replace(" ", ""))
    metric = FinancialMetric(label["metric"].casefold())
    return FinancialObservation(
        f"{chunk.chunk_id}:{metric.value}:{period.label}",
        chunk.engagement_id,
        metric,
        Decimal(value.replace(",", "")),
        label["currency"].upper(),
        _UNITS[(label["unit"] or "").casefold()],
        period,
        ReportingStatus.ACTUAL,
        MetricBasis.REPORTED,
        chunk.document_type,
        chunk.source_path,
        (replace(evidence_from_chunk(chunk), period=period),),
        SupportStatus.SINGLE_SOURCE,
        "deterministic",
    )


def _latest_actuals(
    observations: tuple[FinancialObservation, ...], metric: FinancialMetric
) -> tuple[FinancialObservation, ...]:
    selected = tuple(item for item in observations if item.metric is metric)
    latest = max((item.period.label for item in selected), default=None)
    # Repeated identical figures in one document do not constitute independent observations.
    return tuple(
        {
            (item.evidence[0].document_id, item.currency, item.unit, item.value): item
            for item in selected
            if item.period.label == latest
        }.values()
    )
