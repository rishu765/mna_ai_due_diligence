"""Draft explicitly supported rule edits without guessing a target or a threshold."""

from __future__ import annotations

import re
from decimal import Decimal
from uuid import uuid4

from pydantic import ValidationError

from ma_due_diligence.deal_rules import METRICS, RuleMatch, RuleMetric, RuleOperator
from ma_due_diligence.domain import Severity

from .pilot_rules import DealRulePolicyRequest, DealRuleRequest, RuleConditionRequest

NUMBER = r"-?\d+(?:,\d{3})*(?:\.\d+)?"
EDIT = re.compile(
    r"(?P<verb>change|raise|lower|set|update) (?:the )?(?P<name>.+?)"
    r"(?:['’]s)?(?:\s+(?:rule['’]s\s+)?threshold)?"
    r"(?: from (?P<previous>.+?))? to (?P<value>.+)",
    re.I,
)
ACTION = re.compile(r"(disable|enable|remove|delete) (?:the )?(.+)", re.I)
ADD = re.compile(
    r"add (?:an? )?(?P<before>(?:(?:enabled|disabled|low|medium|high|critical)(?:-severity)? )+)"
    r"rule (?:called|named) ['\"](?P<title>[^'\"]+)['\"]"
    r"(?:\s*(?:when|where|if)|\.\s*trigger (?:only )?if) (?P<conditions>.+)",
    re.I,
)
COMPARISONS = {
    "is at least": RuleOperator.GTE,
    "is at most": RuleOperator.LTE,
    "is greater than": RuleOperator.GT,
    "exceeds": RuleOperator.GT,
    "is below": RuleOperator.LT,
    "is less than": RuleOperator.LT,
    "equals": RuleOperator.EQ,
    ">=": RuleOperator.GTE,
    "<=": RuleOperator.LTE,
    ">": RuleOperator.GT,
    "<": RuleOperator.LT,
    "=": RuleOperator.EQ,
}
CONDITION = re.compile(
    r"(.+?)\s+(" + "|".join(re.escape(word) for word in COMPARISONS) + r")\s+(.+)", re.I
)
ALIASES = {
    RuleMetric.CUSTOMER_SHARE: ("customer concentration", "customer share", "largest customer"),
    RuleMetric.SUPPLIER_SHARE: (
        "supplier concentration",
        "supplier share",
        "largest supplier spend",
        "largest supplier spend concentration",
    ),
    RuleMetric.CUSTOMER_RENEWAL_DAYS: ("nearest customer contract expiry",),
}


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def _names(rule: DealRuleRequest) -> set[str]:
    names = {_words(rule.title), _words(rule.rule_id)}
    if len(rule.conditions) == 1:
        metric = rule.conditions[0].metric
        names.update(_words(alias) for alias in (*ALIASES.get(metric, ()), METRICS[metric].label))
    return names


def _threshold(value: str, metric: RuleMetric, currency: str) -> Decimal:
    unit = METRICS[metric].unit
    if unit == "millions":
        match = re.fullmatch(rf"([A-Z]{{3}})\s+({NUMBER})(?:\s+(million|millions))?", value, re.I)
        if not match or match[1].upper() != currency.upper():
            raise ValueError(f"Specify the amount in {currency}.")
        amount = Decimal(match[2].replace(",", ""))
        return amount if match[3] else amount / Decimal(1_000_000)
    suffix = r"\s*%" if unit == "%" else r"\s+days?"
    match = re.fullmatch(rf"({NUMBER}){suffix}", value, re.I)
    if not match:
        raise ValueError(f"Specify a threshold in {unit}.")
    return Decimal(match[1].replace(",", ""))


def _add(match: re.Match[str], currency: str) -> DealRuleRequest:
    flags = match["before"].lower().replace("-severity", "").split()
    severities = [Severity(word) for word in flags if word not in {"enabled", "disabled"}]
    if len(severities) != 1 or {"enabled", "disabled"} <= set(flags):
        raise ValueError("Specify one severity and one enabled state.")
    parts = re.split(r"\s+(and|or)\s+", match["conditions"], flags=re.I)
    joins = {word.casefold() for word in parts[1::2]}
    if len(joins) > 1:
        raise ValueError("Use the rule editor for mixed AND and OR conditions.")
    conditions: list[RuleConditionRequest] = []
    for part in parts[::2]:
        clause = CONDITION.fullmatch(part)
        if clause is None:
            raise ValueError("Specify a supported metric, comparison, and threshold.")
        metrics = [
            metric
            for metric, definition in METRICS.items()
            if _words(clause[1])
            in {_words(name) for name in (metric.value, definition.label, *ALIASES.get(metric, ()))}
        ]
        if len(metrics) != 1:
            raise ValueError("Choose a metric from the rule editor.")
        metric = metrics[0]
        conditions.append(
            RuleConditionRequest(
                metric=metric,
                operator=COMPARISONS[clause[2].lower()],
                threshold=_threshold(clause[3], metric, currency),
            )
        )
    return DealRuleRequest(
        rule_id=f"rule-{uuid4()}",
        title=match["title"],
        severity=severities[0],
        enabled="disabled" not in flags,
        match=RuleMatch.ANY if "or" in joins else RuleMatch.ALL,
        conditions=tuple(conditions),
    )


def draft_explicit_rule(
    instruction: str, policy: DealRulePolicyRequest, currency: str
) -> dict[str, object]:
    text = instruction.strip().rstrip(".!?").strip()
    text = re.sub(
        r"(?:\. preserve the other settings| and keep it available for later use)$",
        "",
        text,
        flags=re.I,
    )
    edit, action, add = EDIT.fullmatch(text), ACTION.fullmatch(text), ADD.fullmatch(text)
    rules = list(policy.rules)
    operation = "clarify"
    message = "Name the rule and the exact change, or use the rule editor for custom conditions."
    try:
        if add is not None:
            rules.append(_add(add, currency))
            operation, message = "add", "Review the new rule before publishing."
        elif edit is not None or action is not None:
            label = _words(edit["name"] if edit else action[2] if action else "")
            label = re.sub(r" (?:rule|entirely)$", "", label)
            label = re.sub(r" rule$", "", label)
            targets = [index for index, rule in enumerate(rules) if label in _names(rule)]
            if len(targets) != 1:
                choices = ", ".join(rule.title for rule in rules)
                message = f"Which rule should change? Use its exact name. Current rules: {choices}."
            else:
                index = targets[0]
                target = rules[index]
                if edit is not None:
                    if len(target.conditions) != 1:
                        raise ValueError(
                            "Use the rule editor to specify which condition to change."
                        )
                    data = target.model_dump()
                    condition = target.conditions[0]
                    threshold = _threshold(edit["value"], condition.metric, currency)
                    if (
                        edit["previous"]
                        and _threshold(edit["previous"], condition.metric, currency)
                        != condition.threshold
                    ):
                        raise ValueError("The current threshold differs from the one specified.")
                    verb = edit["verb"].lower()
                    if (verb == "raise" and threshold < condition.threshold) or (
                        verb == "lower" and threshold > condition.threshold
                    ):
                        raise ValueError("The threshold and requested direction disagree.")
                    data["conditions"] = (
                        {
                            **condition.model_dump(),
                            "threshold": threshold,
                        },
                    )
                    rules[index] = DealRuleRequest.model_validate(data)
                    operation, message = "update", "Review the threshold change before publishing."
                elif action is not None and action[1].lower() in {"remove", "delete"}:
                    del rules[index]
                    operation, message = "remove", "Review the removal before publishing."
                elif action is not None:
                    rules[index] = target.model_copy(
                        update={"enabled": action[1].lower() == "enable"}
                    )
                    operation, message = "update", "Review the enabled state before publishing."
        validated = DealRulePolicyRequest(
            expected_version=policy.expected_version, rules=tuple(rules)
        )
    except ValidationError:
        operation, message, validated = "clarify", "Check the threshold and rule limits.", policy
    except ValueError as error:
        operation, message, validated = "clarify", str(error), policy
    return {
        "operation": operation,
        "message": message,
        "rules": [rule.model_dump(mode="json") for rule in validated.rules],
    }
