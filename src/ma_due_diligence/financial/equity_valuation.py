"""Deterministic, user-supplied public-equity valuation scenario arithmetic."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from typing_extensions import TypedDict


class ScenarioCalculation(TypedDict):
    label: str
    formula: str
    value: str
    unit: str


class EquityScenarioPayload(TypedDict):
    currency: str
    period: str
    basis: str
    calculations: list[ScenarioCalculation]
    gaps: list[str]
    warning: str


@dataclass(frozen=True, slots=True)
class EquityScenarioInputs:
    currency: str
    period: str
    share_price: Decimal
    diluted_shares_millions: Decimal
    debt_millions: Decimal | None = None
    cash_millions: Decimal | None = None
    revenue_millions: Decimal | None = None
    ebitda_millions: Decimal | None = None
    net_income_millions: Decimal | None = None
    operating_cash_flow_millions: Decimal | None = None
    capex_millions: Decimal | None = None


def equity_scenario(inputs: EquityScenarioInputs) -> EquityScenarioPayload:
    """Calculate only when all required inputs are supplied and denominators are positive."""

    market_cap = inputs.share_price * inputs.diluted_shares_millions
    calculations: list[ScenarioCalculation] = []
    gaps: list[str] = []

    def add(label: str, formula: str, value: Decimal, unit: str) -> None:
        calculations.append(
            {
                "label": label,
                "formula": formula,
                "value": str(value.quantize(Decimal("0.01"))),
                "unit": unit,
            }
        )

    add(
        "Market capitalization",
        "Share price × diluted shares",
        market_cap,
        f"{inputs.currency} million",
    )
    enterprise_value: Decimal | None = None
    if inputs.debt_millions is None or inputs.cash_millions is None:
        gaps.append("Enterprise value needs both debt and cash on the same as-of date.")
    else:
        enterprise_value = market_cap + inputs.debt_millions - inputs.cash_millions
        add(
            "Enterprise value",
            "Market capitalization + debt − cash",
            enterprise_value,
            f"{inputs.currency} million",
        )

    if enterprise_value is not None:
        if inputs.revenue_millions is not None and inputs.revenue_millions > 0:
            add(
                "EV / revenue",
                "Enterprise value ÷ revenue",
                enterprise_value / inputs.revenue_millions,
                "x",
            )
        else:
            gaps.append("EV/revenue needs positive revenue for the stated period.")
        if inputs.ebitda_millions is not None and inputs.ebitda_millions > 0:
            add(
                "EV / EBITDA",
                "Enterprise value ÷ EBITDA",
                enterprise_value / inputs.ebitda_millions,
                "x",
            )
        else:
            gaps.append("EV/EBITDA needs positive EBITDA for the stated period.")
    if inputs.net_income_millions is not None and inputs.net_income_millions > 0:
        add(
            "P / E",
            "Market capitalization ÷ net income",
            market_cap / inputs.net_income_millions,
            "x",
        )
    else:
        gaps.append("P/E needs positive net income for the stated period.")

    if inputs.operating_cash_flow_millions is not None and inputs.capex_millions is not None:
        free_cash_flow = inputs.operating_cash_flow_millions - inputs.capex_millions
        add(
            "Free cash flow",
            "Operating cash flow − capital expenditure",
            free_cash_flow,
            f"{inputs.currency} million",
        )
        add(
            "FCF yield",
            "Free cash flow ÷ market capitalization × 100",
            free_cash_flow / market_cap * 100,
            "%",
        )
    else:
        gaps.append("Free cash flow needs operating cash flow and capital expenditure.")

    return {
        "currency": inputs.currency,
        "period": inputs.period,
        "basis": "User-entered, unverified scenario inputs; no live market data.",
        "calculations": calculations,
        "gaps": gaps,
        "warning": "Check source, currency, unit, diluted share basis, and matching reporting periods before using these outputs.",
    }
