"""Declarative deal rules. Configuration can only compare supported measured values."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from operator import eq, ge, gt, le, lt
from typing import TypedDict

from ma_due_diligence.domain import DiligenceWorkstream, EvidenceReference, Severity


class RuleMetric(StrEnum):
    CUSTOMER_SHARE = "customer_share"
    SUPPLIER_SHARE = "supplier_share"
    REPORTED_EBITDA = "reported_ebitda"
    ADJUSTED_EBITDA = "adjusted_ebitda"
    NORMALIZED_NWC = "normalized_nwc"
    ADJUSTED_NET_DEBT = "adjusted_net_debt"
    CUSTOMER_RENEWAL_DAYS = "customer_renewal_days"


@dataclass(frozen=True, slots=True)
class MetricDefinition:
    label: str
    unit: str
    workstream: DiligenceWorkstream


METRICS = {
    RuleMetric.CUSTOMER_SHARE: MetricDefinition(
        "Largest customer revenue share", "%", DiligenceWorkstream.COMMERCIAL
    ),
    RuleMetric.SUPPLIER_SHARE: MetricDefinition(
        "Largest evidenced supplier spend share", "%", DiligenceWorkstream.OPERATIONAL
    ),
    RuleMetric.REPORTED_EBITDA: MetricDefinition(
        "Reported EBITDA", "millions", DiligenceWorkstream.FINANCIAL
    ),
    RuleMetric.ADJUSTED_EBITDA: MetricDefinition(
        "Diligence-adjusted EBITDA", "millions", DiligenceWorkstream.FINANCIAL
    ),
    RuleMetric.NORMALIZED_NWC: MetricDefinition(
        "Normalized working capital", "millions", DiligenceWorkstream.FINANCIAL
    ),
    RuleMetric.ADJUSTED_NET_DEBT: MetricDefinition(
        "Adjusted net debt", "millions", DiligenceWorkstream.FINANCIAL
    ),
    RuleMetric.CUSTOMER_RENEWAL_DAYS: MetricDefinition(
        "Days to nearest evidenced customer contract expiry", "days", DiligenceWorkstream.COMMERCIAL
    ),
}


class RuleOperator(StrEnum):
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    EQ = "eq"


OPERATORS = {
    RuleOperator.GT: (">", gt),
    RuleOperator.GTE: ("≥", ge),
    RuleOperator.LT: ("<", lt),
    RuleOperator.LTE: ("≤", le),
    RuleOperator.EQ: ("=", eq),
}


class RuleMatch(StrEnum):
    ALL = "all"
    ANY = "any"


@dataclass(frozen=True, slots=True)
class RuleCondition:
    metric: RuleMetric
    operator: RuleOperator
    threshold: Decimal

    def __post_init__(self) -> None:
        definition = METRICS[self.metric]
        if not self.threshold.is_finite():
            raise ValueError("Thresholds must be finite.")
        if definition.unit == "%" and not 0 <= self.threshold <= 100:
            raise ValueError("Percentage thresholds must be between 0 and 100.")
        if definition.unit == "days" and self.threshold != self.threshold.to_integral_value():
            raise ValueError("Expiry thresholds must use whole days.")


@dataclass(frozen=True, slots=True)
class DealRule:
    rule_id: str
    title: str
    severity: Severity
    enabled: bool
    match: RuleMatch
    conditions: tuple[RuleCondition, ...]


class RuleConditionPayload(TypedDict):
    metric: str
    operator: str
    threshold: str


class DealRulePayload(TypedDict):
    rule_id: str
    title: str
    severity: str
    enabled: bool
    match: str
    conditions: list[RuleConditionPayload]


def rule_payload(rule: DealRule) -> DealRulePayload:
    return {
        "rule_id": rule.rule_id,
        "title": rule.title,
        "severity": rule.severity.value,
        "enabled": rule.enabled,
        "match": rule.match.value,
        "conditions": [
            {
                "metric": entry.metric.value,
                "operator": entry.operator.value,
                "threshold": str(entry.threshold),
            }
            for entry in rule.conditions
        ],
    }


def describe_conditions(rule: DealRule) -> str:
    terms = []
    for condition in rule.conditions:
        metric = METRICS[condition.metric]
        terms.append(
            f"{metric.label} {OPERATORS[condition.operator][0]} {condition.threshold} {metric.unit}"
        )
    return (" AND " if rule.match is RuleMatch.ALL else " OR ").join(terms)


def rule_from_payload(rule: DealRulePayload) -> DealRule:
    return DealRule(
        rule["rule_id"],
        rule["title"],
        Severity(rule["severity"]),
        rule["enabled"],
        RuleMatch(rule["match"]),
        tuple(
            RuleCondition(
                RuleMetric(item["metric"]),
                RuleOperator(item["operator"]),
                Decimal(item["threshold"]),
            )
            for item in rule["conditions"]
        ),
    )


@dataclass(frozen=True, slots=True)
class DealRulePolicy:
    version: int
    rules: tuple[DealRule, ...]


CUSTOMER_CONCENTRATION = "customer-concentration"
DEFAULT_POLICY = DealRulePolicy(
    0,
    (
        DealRule(
            CUSTOMER_CONCENTRATION,
            "High customer concentration",
            Severity.HIGH,
            True,
            RuleMatch.ALL,
            (RuleCondition(RuleMetric.CUSTOMER_SHARE, RuleOperator.GTE, Decimal("20")),),
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class RuleInput:
    value: Decimal
    evidence: tuple[EvidenceReference, ...]


class RuleOutcome(StrEnum):
    TRIGGERED = "triggered"
    NOT_TRIGGERED = "not_triggered"
    UNKNOWN = "unknown"
    DISABLED = "disabled"


@dataclass(frozen=True, slots=True)
class RuleResult:
    rule_id: str
    outcome: RuleOutcome
    explanation: str
    evidence: tuple[EvidenceReference, ...] = ()


def evaluate_rules(
    policy: DealRulePolicy, inputs: dict[RuleMetric, RuleInput]
) -> tuple[RuleResult, ...]:
    results = []
    for rule in policy.rules:
        if not rule.enabled:
            results.append(
                RuleResult(rule.rule_id, RuleOutcome.DISABLED, "Disabled for this deal.")
            )
            continue
        checks: list[bool | None] = []
        explanations = []
        evidence: dict[str, EvidenceReference] = {}
        for condition in rule.conditions:
            metric = METRICS[condition.metric]
            symbol, compare = OPERATORS[condition.operator]
            measured = inputs.get(condition.metric)
            if measured is None or not measured.evidence:
                checks.append(None)
                explanations.append(f"{metric.label}: unknown")
                continue
            passed = compare(measured.value, condition.threshold)
            checks.append(passed)
            explanations.append(
                f"{metric.label}: {measured.value} {metric.unit} {symbol} "
                f"{condition.threshold} {metric.unit} ({'met' if passed else 'not met'})"
            )
            if passed:
                evidence.update((item.evidence_id, item) for item in measured.evidence)
        if (rule.match is RuleMatch.ALL and all(checks)) or (
            rule.match is RuleMatch.ANY and True in checks
        ):
            outcome = RuleOutcome.TRIGGERED
        elif (rule.match is RuleMatch.ALL and False in checks) or (
            rule.match is RuleMatch.ANY and all(check is False for check in checks)
        ):
            outcome = RuleOutcome.NOT_TRIGGERED
        else:
            outcome = RuleOutcome.UNKNOWN
        results.append(
            RuleResult(rule.rule_id, outcome, " · ".join(explanations), tuple(evidence.values()))
        )
    return tuple(results)
