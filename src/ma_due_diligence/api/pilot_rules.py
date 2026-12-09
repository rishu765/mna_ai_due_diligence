"""Validation and JSON presentation for the deal rule editor."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from ma_due_diligence.deal_rules import (
    METRICS,
    OPERATORS,
    DealRule,
    DealRulePolicy,
    RuleCondition,
    RuleMatch,
    RuleMetric,
    RuleOperator,
    RuleResult,
    rule_payload,
)
from ma_due_diligence.domain import Severity

from .schemas import ReportResponse


class PilotDealReportResponse(ReportResponse):
    rule_policy: dict[str, object] | None = None
    rule_results: list[dict[str, object]] = Field(default_factory=list)


class RuleConditionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric: RuleMetric
    operator: RuleOperator
    threshold: Decimal = Field(max_digits=16, decimal_places=6)

    @model_validator(mode="after")
    def validate_threshold(self) -> RuleConditionRequest:
        self.condition()
        return self

    def condition(self) -> RuleCondition:
        return RuleCondition(self.metric, self.operator, self.threshold)


class DealRuleFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=96)]
    severity: Severity
    enabled: bool
    match: RuleMatch
    conditions: tuple[RuleConditionRequest, ...] = Field(min_length=1, max_length=8)


class DealRuleRequest(DealRuleFields):
    rule_id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")

    def rule(self) -> DealRule:
        return DealRule(
            self.rule_id,
            self.title,
            self.severity,
            self.enabled,
            self.match,
            tuple(item.condition() for item in self.conditions),
        )


class DealRulePolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0)
    rules: tuple[DealRuleRequest, ...] = Field(max_length=40)

    @model_validator(mode="after")
    def unique_ids(self) -> DealRulePolicyRequest:
        if len({rule.rule_id for rule in self.rules}) != len(self.rules):
            raise ValueError("Rule IDs must be unique within a deal.")
        return self


def policy_payload(policy: DealRulePolicy) -> dict[str, object]:
    return {"version": policy.version, "rules": [rule_payload(rule) for rule in policy.rules]}


def rule_catalog(currency: str) -> dict[str, object]:
    return {
        "metrics": [
            {
                "id": key.value,
                "label": item.label,
                "unit": f"{currency} millions" if item.unit == "millions" else item.unit,
            }
            for key, item in METRICS.items()
        ],
        "operators": [{"id": key.value, "label": value[0]} for key, value in OPERATORS.items()],
        "severities": [item.value for item in Severity],
    }


def rule_results_payload(results: tuple[RuleResult, ...]) -> list[dict[str, object]]:
    return [
        {
            "rule_id": result.rule_id,
            "outcome": result.outcome.value,
            "explanation": result.explanation,
            "evidence_ids": [item.evidence_id for item in result.evidence],
        }
        for result in results
    ]
