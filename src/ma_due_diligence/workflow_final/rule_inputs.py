"""Feed deal rules with the workflow's existing sourced financials and claims."""

from decimal import Decimal

from ma_due_diligence.deal_rules import (
    METRICS,
    DealRulePolicy,
    RuleInput,
    RuleMetric,
    RuleOutcome,
    RuleResult,
)
from ma_due_diligence.domain import (
    DealImpactArea,
    DiligenceFinding,
    DiligenceWorkstream,
    DocumentType,
    EvidenceReference,
    FindingType,
    LikelihoodBand,
    MaterialityAssessment,
    QualitativeMateriality,
    RiskAssessment,
    Severity,
    SupportStatus,
)
from ma_due_diligence.financial.models import CalculationLine, FinancialUnit
from ma_due_diligence.specialists.claims import extract_claims
from ma_due_diligence.specialists.models import AgentId, AttributedFinding
from ma_due_diligence.workflow_final.models import WorkflowState


def available_rule_inputs(state: WorkflowState) -> dict[RuleMetric, RuleInput]:
    financial = state.get("financial")
    request = state.get("request")
    if financial is None or request is None:
        return {}
    currency = request.engagement.reporting_currency
    bridge = financial.ebitda_bridge
    peg = financial.nwc_peg
    net_debt = financial.net_debt
    values: dict[RuleMetric, RuleInput] = {}

    def add(
        metric: RuleMetric, value: Decimal | None, evidence: tuple[EvidenceReference, ...]
    ) -> None:
        if value is not None and evidence:
            values[metric] = RuleInput(
                value, tuple({item.evidence_id: item for item in evidence}.values())
            )

    if bridge.currency == currency and bridge.unit is FinancialUnit.MILLION:
        add(
            RuleMetric.REPORTED_EBITDA,
            bridge.reported_ebitda.value,
            bridge.reported_ebitda.evidence,
        )
        add(RuleMetric.ADJUSTED_EBITDA, bridge.final_adjusted_ebitda, _line_evidence(bridge.lines))
    if net_debt.currency == currency and net_debt.unit is FinancialUnit.MILLION:
        add(
            RuleMetric.ADJUSTED_NET_DEBT, net_debt.adjusted_net_debt, _line_evidence(net_debt.lines)
        )
    if peg.currency == currency and peg.unit is FinancialUnit.MILLION:
        add(
            RuleMetric.NORMALIZED_NWC,
            peg.normalized_nwc,
            tuple(
                evidence
                for item in financial.working_capital.results
                if item.period.label in peg.period_labels
                for evidence in _line_evidence(item.lines)
            ),
        )
    add(
        RuleMetric.CUSTOMER_SHARE,
        financial.concentration.largest_customer_percent,
        tuple(
            evidence for customer in financial.customer_revenues for evidence in customer.evidence
        ),
    )
    claims = extract_claims(
        state.get("retrieved_evidence", ()),
        state.get("documents", ()),
        use_demo_rules=request.manifest_path is not None,
    )
    concentration_claims = tuple(
        claim
        for claim in claims
        if claim.topic == "customer_concentration_percent"
        and claim.numeric_value is not None
        and 0 <= claim.numeric_value <= 100
    )
    has_disclaimer = any(
        claim.topic == "customer_concentration_present" and claim.boolean_value is False
        for claim in claims
    )
    if (
        RuleMetric.CUSTOMER_SHARE not in values
        and not has_disclaimer
        and len({claim.numeric_value for claim in concentration_claims}) == 1
    ):
        add(
            RuleMetric.CUSTOMER_SHARE,
            concentration_claims[0].numeric_value,
            tuple(claim.evidence for claim in concentration_claims),
        )
    suppliers = [
        claim
        for claim in claims
        if claim.topic == "supplier_concentration_percent"
        and claim.numeric_value is not None
        and 0 <= claim.numeric_value <= 100
    ]
    if suppliers and all(
        len(
            {
                item.numeric_value
                for item in suppliers
                if item.subject.casefold() == claim.subject.casefold()
            }
        )
        == 1
        for claim in suppliers
    ):
        supplier = max(suppliers, key=lambda claim: claim.numeric_value or Decimal(0))
        add(RuleMetric.SUPPLIER_SHARE, supplier.numeric_value, (supplier.evidence,))
    expiries = [
        (claim.date_value, claim.evidence)
        for claim in claims
        if claim.topic == "contract_expiry"
        and claim.date_value is not None
        and claim.document_type is DocumentType.CUSTOMER_CONTRACT
        and claim.date_value >= request.engagement.as_of_date
    ]
    if expiries:
        expiry, evidence = min(expiries, key=lambda item: item[0])
        add(
            RuleMetric.CUSTOMER_RENEWAL_DAYS,
            Decimal((expiry - request.engagement.as_of_date).days),
            (evidence,),
        )
    return values


def rule_findings(
    run_id: str, policy: DealRulePolicy, results: tuple[RuleResult, ...]
) -> tuple[AttributedFinding, ...]:
    agents = {
        DiligenceWorkstream.COMMERCIAL: AgentId.COMMERCIAL,
        DiligenceWorkstream.OPERATIONAL: AgentId.OPERATIONAL,
        DiligenceWorkstream.FINANCIAL: AgentId.FINANCIAL,
    }
    findings = []
    for rule, result in zip(policy.rules, results, strict=True):
        if result.outcome is not RuleOutcome.TRIGGERED:
            continue
        workstream = METRICS[rule.conditions[0].metric].workstream
        finding_id = f"deal-rule-{rule.rule_id}"
        finding = DiligenceFinding(
            finding_id,
            run_id,
            workstream,
            "deal_rule",
            rule.title,
            f"Deal rule matched ({rule.match.value} conditions). {result.explanation}",
            FindingType.RISK,
            rule.severity,
            MaterialityAssessment(
                QualitativeMateriality.HIGH
                if rule.severity in {Severity.CRITICAL, Severity.HIGH}
                else QualitativeMateriality.UNASSESSED,
                rationale="Severity selected in the deal rule policy.",
            ),
            SupportStatus.DERIVED,
            affected_topic=rule.rule_id,
            evidence=result.evidence,
            impact_areas=(DealImpactArea.DEAL_THESIS,),
            risk=RiskAssessment(
                rule.rule_id,
                LikelihoodBand.UNKNOWN,
                (DealImpactArea.DEAL_THESIS,),
                "The configured deal rule matched the available evidence.",
            ),
        )
        findings.append(AttributedFinding(finding, (agents[workstream],), (finding_id,)))
    return tuple(findings)


def _line_evidence(lines: tuple[CalculationLine, ...]) -> tuple[EvidenceReference, ...]:
    return tuple(evidence for line in lines for evidence in line.evidence)
