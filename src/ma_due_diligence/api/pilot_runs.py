"""Deal-scoped workflow application service for the pilot UI."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from ma_due_diligence.domain import (
    DealType,
    DiligenceEngagement,
    DiligenceScope,
    DiligenceWorkstream,
    EntityReference,
    HumanReviewAction,
    ReviewActionType,
    TransactionContext,
)
from ma_due_diligence.financial.methodology import default_financial_methodology
from ma_due_diligence.financial.models import CalculationLine
from ma_due_diligence.persistence import (
    PilotAuditEvent,
    PilotDatabase,
    PilotReviewEvent,
    PilotReviewEventType,
    PilotRunRecord,
)
from ma_due_diligence.persistence.models import DealReviewPolicy, JsonObject
from ma_due_diligence.specialists.fixtures import (
    build_specialist_engagement,
    create_specialist_fixture_vdr,
)
from ma_due_diligence.specialists.models import AttributedFinding, DiligenceQuestion
from ma_due_diligence.workflow_final import (
    HumanReviewSubmission,
    WorkflowApplication,
    WorkflowRequest,
)
from ma_due_diligence.workflow_final.models import (
    FinancialDiligenceSnapshot,
    ReviewPolicy,
    WorkflowState,
    WorkflowStatus,
    citation_from_evidence,
)
from ma_due_diligence.workflow_final.rerun import RerunBaseline, chunk_keys, finding_snapshots
from ma_due_diligence.workflow_final.review import reviewable_documents

from .pilot_documents import PilotDocumentProcessingService
from .pilot_rules import policy_payload, rule_results_payload


class PilotRunService:
    """Run fixture or uploaded evidence through the same deal-scoped workflow."""

    def __init__(
        self,
        database: PilotDatabase,
        application: WorkflowApplication,
        documents: PilotDocumentProcessingService | None = None,
    ) -> None:
        self._database = database
        self._application = application
        self._documents = documents
        self._fixture_directories: dict[str, TemporaryDirectory[str]] = {}

    def start_demo_run(
        self, *, deal_id: str, actor_id: str, questions: tuple[DiligenceQuestion, ...]
    ) -> WorkflowState:
        deal = self._database.get_deal(deal_id)
        if deal is None:
            raise KeyError(f"deal not found: {deal_id}")
        run_id = f"run-{uuid4().hex}"
        directory = TemporaryDirectory(prefix="madd-pilot-demo-")
        self._fixture_directories[run_id] = directory
        manifest = create_specialist_fixture_vdr(Path(directory.name))
        base = build_specialist_engagement()
        target = replace(
            base.target,
            entity_id=f"{run_id}-target",
            legal_name=deal.target_name,
            alternative_names=(),
        )
        engagement = replace(
            base,
            engagement_id=run_id,
            target=target,
            as_of_date=deal.as_of_date,
            reporting_currency=deal.reporting_currency,
        )
        state = self._application.start(
            WorkflowRequest(run_id, engagement, manifest),
            thread_id=run_id,
            questions=questions,
            rerun_baseline=self._rerun_baseline(deal_id, demo=True),
            rule_policy=self._database.deal_rule_policy(deal_id),
        )
        self._save_started_run(state, deal_id=deal_id, actor_id=actor_id)
        return state

    def start_uploaded_run(
        self, *, deal_id: str, actor_id: str, questions: tuple[DiligenceQuestion, ...]
    ) -> WorkflowState:
        deal = self._database.get_deal(deal_id)
        if deal is None:
            raise KeyError(f"deal not found: {deal_id}")
        if self._documents is None:
            raise ValueError("Uploaded document analysis is unavailable.")
        run_id = f"run-{uuid4().hex}"
        corpus = self._documents.load_analysis_corpus(deal_id=deal_id, run_id=run_id)
        if not corpus.chunks:
            raise ValueError("No usable evidence was found in the uploaded documents.")
        engagement = DiligenceEngagement(
            run_id,
            EntityReference(f"{deal_id}-target", deal.target_name),
            None
            if deal.buyer_name is None
            else EntityReference(f"{deal_id}-buyer", deal.buyer_name),
            TransactionContext(DealType(deal.transaction_type), deal.name),
            DiligenceScope(
                tuple(DiligenceWorkstream(value) for value in deal.workstreams)
                or (
                    DiligenceWorkstream.FINANCIAL,
                    DiligenceWorkstream.COMMERCIAL,
                    DiligenceWorkstream.LEGAL_CONTRACTUAL,
                    DiligenceWorkstream.OPERATIONAL,
                )
            ),
            deal.as_of_date,
            deal.reporting_currency,
        )
        state = self._application.start(
            WorkflowRequest(run_id, engagement, None, ReviewPolicy.ALWAYS),
            thread_id=run_id,
            uploaded_corpus=corpus,
            questions=questions,
            rerun_baseline=self._rerun_baseline(deal_id, demo=False),
            rule_policy=self._database.deal_rule_policy(deal_id),
        )
        self._save_started_run(state, deal_id=deal_id, actor_id=actor_id)
        return state

    def _rerun_baseline(self, deal_id: str, *, demo: bool) -> RerunBaseline | None:
        record = self._database.get_latest_run(deal_id)
        if record is None:
            return None
        run_id = record.run_id
        state = self._application.state(thread_id=run_id)
        request = state.get("request")
        corpus = state.get("corpus")
        coordinator = state.get("specialist_result")
        if request is None or corpus is None or coordinator is None:
            return None
        if (request.manifest_path is not None) != demo:
            return None
        approvals = {}
        if "report" in state:
            approvals = dict(state.get("carried_approvals", {}))
            approvals.update(
                (action.subject_id, action)
                for action in state.get("review_actions", ())
                if action.action is ReviewActionType.APPROVE_FINDING
            )
        snapshots = state.get("finding_snapshots")
        if snapshots is None:
            snapshots = finding_snapshots(coordinator.findings, corpus, demo=demo)
        return RerunBaseline(
            run_id=run_id,
            report_available=report_is_releasable(state),
            retrieval_signature=state.get("retrieval_signature"),
            chunks=chunk_keys(corpus, demo=demo),
            questions=state.get("questions", ()),
            evidence=state.get("question_evidence", ()),
            findings=snapshots,
            approvals=approvals,
        )

    def _save_started_run(self, state: WorkflowState, *, deal_id: str, actor_id: str) -> None:
        request = state["request"]
        timestamp = datetime.now(UTC)
        self._database.save_run(
            PilotRunRecord(
                run_id=request.run_id,
                deal_id=deal_id,
                status=state["status"].value,
                review_policy=request.review_policy.value,
                state=_state_summary(state),
                created_by=actor_id,
                created_at=timestamp,
                updated_at=timestamp,
            )
        )

    def state(self, *, deal_id: str, run_id: str) -> WorkflowState:
        record = self._database.get_run(deal_id, run_id)
        if record is None:
            raise KeyError(f"run not found: {run_id}")
        return self._load_state(record)

    def _load_state(self, record: PilotRunRecord) -> WorkflowState:
        state = self._application.state(thread_id=record.run_id)
        # A graph checkpoint can get ahead of the transaction that records review events.
        if state.get("report") is not None and record.state.get("report_available") is not True:
            state = state.copy()
            state.pop("report")
        return state

    def latest_state(self, *, deal_id: str) -> tuple[str, WorkflowState] | None:
        record = self._database.get_latest_run(deal_id)
        if record is None:
            return None
        state = self._load_state(record)
        if not state:
            raise RuntimeError(f"workflow checkpoint is unavailable for run {record.run_id}")
        return record.run_id, state

    def resume(
        self,
        *,
        deal_id: str,
        run_id: str,
        actor_id: str,
        submission: HumanReviewSubmission,
        ai_draft_ids: dict[tuple[str, str], str] | None = None,
        deal_review_policy: DealReviewPolicy | None = None,
        reviewed_models: tuple[JsonObject, ...] = (),
    ) -> WorkflowState:
        record = self._database.get_run(deal_id, run_id)
        if record is None:
            raise KeyError(f"run not found: {run_id}")
        state = self._application.resume(thread_id=run_id, submission=submission)
        updated = replace(
            record,
            status=state["status"].value,
            state=_state_summary(state),
            updated_at=datetime.now(UTC),
        )
        events = _review_events(
            deal_id=deal_id,
            run_id=run_id,
            actor_id=actor_id,
            submission=submission,
            actions=state.get("review_actions", ()),
            ai_draft_ids=ai_draft_ids or {},
        )
        report = state.get("report")
        policy = state.get("rule_policy")
        release = (
            {
                "report_id": report.report_id,
                "rule_version": None if policy is None else policy.version,
                "input_documents": [
                    {"document_id": document.document_id, "sha256": document.checksum_sha256}
                    for document in state.get("documents", ())
                ],
                "report_evidence_ids": sorted(
                    {
                        citation.evidence_id
                        for section in report.sections
                        for finding in section.findings
                        for citation in finding.citations
                    }
                ),
                "review_action_ids": list(report.review_action_ids),
                "reviewed_ai_drafts": list(reviewed_models),
            }
            if report is not None and report_is_releasable(state)
            else None
        )
        self._database.save_run_with_review_events(
            updated,
            events,
            PilotAuditEvent(
                event_id=f"audit-{uuid4().hex}",
                deal_id=deal_id,
                actor_id=actor_id,
                action="review_submitted",
                object_type="run",
                object_id=run_id,
                detail={
                    "decision_count": len(submission.decisions),
                    "ai_assisted_decision_count": len(ai_draft_ids or {}),
                    "status": state["status"].value,
                    **({"release": release} if release is not None else {}),
                    **(
                        {"deal_review_policy": asdict(deal_review_policy)}
                        if deal_review_policy is not None
                        else {}
                    ),
                },
                occurred_at=submission.recorded_at,
            ),
        )
        return state

    def review_history(self, *, deal_id: str, run_id: str) -> tuple[PilotReviewEvent, ...]:
        if self._database.get_run(deal_id, run_id) is None:
            raise KeyError(f"run not found: {run_id}")
        return self._database.list_review_events(deal_id, run_id)

    def close(self) -> None:
        for directory in self._fixture_directories.values():
            directory.cleanup()
        self._fixture_directories.clear()


def report_is_releasable(state: WorkflowState) -> bool:
    request = state.get("review_request")
    addressed = {
        action.subject_id
        for action in state.get("review_actions", ())
        if action.subject_type == "missing_information"
        and action.action
        in {
            ReviewActionType.ACCEPT_INFORMATION_EXCEPTION,
            ReviewActionType.CONFIRM_INFORMATION_EVIDENCE,
        }
    }
    return (
        state.get("status") in {WorkflowStatus.COMPLETED, WorkflowStatus.COMPLETED_WITH_WARNINGS}
        and state.get("report") is not None
        and (request is None or set(request.missing_item_ids).issubset(addressed))
    )


def run_payload(run_id: str, state: WorkflowState) -> dict[str, object]:
    coordinator = state.get("specialist_result")
    attributed_findings: tuple[AttributedFinding, ...] = tuple(
        item.finding for item in state.get("final_findings", ())
    )
    if not attributed_findings and coordinator is not None:
        attributed_findings = coordinator.findings
    findings = []
    if attributed_findings:
        findings = [
            {
                "finding_id": item.finding.finding_id,
                "title": item.finding.title,
                "description": item.finding.description,
                "severity": item.finding.severity.value,
                "workstream": item.finding.workstream.value,
                "status": item.finding.status.value,
                "analyst_review_status": item.finding.analyst_review_status.value,
                "support_status": item.finding.support_status.value,
                "deal_impact": item.finding.potential_deal_impact,
                "evidence": [
                    {
                        "evidence_id": evidence.evidence_id,
                        "document_id": evidence.document_id,
                        "pages": list(evidence.page_numbers),
                        "section": evidence.section,
                        "table": evidence.table,
                        "row": evidence.row,
                        "column": evidence.column,
                        "sheet_name": evidence.sheet_name,
                        "cell_range": evidence.cell_range,
                        "chunk_id": evidence.chunk_id,
                        "source_text": evidence.source_text,
                    }
                    for evidence in item.finding.evidence
                ],
            }
            for item in attributed_findings
        ]
    conflicts = [
        {
            "conflict_id": item.conflict_id,
            "topic": item.topic,
            "observation_fact_ids": list(item.observation_fact_ids),
            "status": item.status.value,
        }
        for item in state.get("conflicts", ())
    ]
    financial = state.get("financial")
    financial_payload: dict[str, object] | None = None
    if financial is not None:
        financial_payload = {
            "reported_ebitda": _decimal_string(financial.ebitda_bridge.reported_ebitda.value),
            "accepted_adjustments": _decimal_string(financial.ebitda_bridge.total_adjustment),
            "adjusted_ebitda": _decimal_string(financial.ebitda_bridge.final_adjusted_ebitda),
            "largest_customer_percent": _decimal_string(
                financial.concentration.largest_customer_percent
            ),
            "normalized_nwc": _decimal_string(financial.nwc_peg.normalized_nwc),
            "adjusted_net_debt": _decimal_string(financial.net_debt.adjusted_net_debt),
            "currency": financial.ebitda_bridge.reported_ebitda.currency,
            "unit": financial.ebitda_bridge.unit.value,
            "methodology": default_financial_methodology().payload(),
            "calculation_trace": _financial_calculation_trace(financial),
        }
    request = state.get("review_request")
    workflow_request = state.get("request")
    baseline = state.get("rerun_baseline")
    rule_policy = state.get("rule_policy")
    questions = state.get("questions", ())
    active_questions = set(questions)
    reused_questions = set(state.get("reused_questions", ()))
    carried = state.get("carried_approvals", {})
    removed_questions = (
        ()
        if baseline is None
        else tuple(item for item in baseline.questions if item not in active_questions)
    )
    document_names = {item.document_id: item.filename for item in state.get("documents", ())}
    return {
        "run_id": run_id,
        "rule_policy": None if rule_policy is None else policy_payload(rule_policy),
        "rule_results": rule_results_payload(state.get("rule_results", ())),
        "source": None
        if workflow_request is None
        else ("uploaded" if workflow_request.manifest_path is None else "demo"),
        "review_evidence_documents": [
            {"document_id": document_id, "filename": filename}
            for document_id, filename in reviewable_documents(state).items()
        ]
        if state.get("status") is WorkflowStatus.REVIEW_REQUIRED
        else [],
        "source_documents": [
            {"document_id": item.document_id, "filename": item.filename}
            for item in state.get("documents", ())
        ],
        "questions": [
            {"workstream": item.workstream.value, "text": item.text} for item in questions
        ],
        "question_results": [
            {
                "workstream": item.workstream.value,
                "text": item.response.query,
                "reused": DiligenceQuestion(item.workstream, item.response.query)
                in reused_questions,
                "matches": [
                    {
                        "filename": document_names.get(match.document_id, match.document_id),
                        "locator": citation_from_evidence(match.evidence).locator,
                        "excerpt": match.text,
                    }
                    for match in item.response.results
                ],
                "warnings": [warning.message for warning in item.response.warnings],
            }
            for item in state.get("question_evidence", ())
        ],
        "rerun": None
        if baseline is None
        else {
            "previous_run_id": baseline.run_id,
            "previous_report_available": baseline.report_available,
            "searched_count": len(state.get("question_evidence", ()))
            - len(state.get("reused_questions", ())),
            "reused_count": len(state.get("reused_questions", ())),
            "removed_questions": [
                {"workstream": item.workstream.value, "text": item.text}
                for item in removed_questions
            ],
            "finding_changes": [
                {"change": change, "workstream": key[0], "title": key[3]}
                for change, key in state.get("finding_changes", ())
            ],
        },
        "carried_approvals": [
            {
                "finding_id": finding_id,
                "run_id": action.engagement_id,
                "action_id": action.action_id,
                "reviewer": action.reviewer,
                "recorded_at": action.occurred_at.isoformat(),
                "rationale": action.rationale,
            }
            for finding_id, action in carried.items()
        ],
        "status": state.get("status", WorkflowStatus.CREATED).value,
        "document_count": len(state.get("documents", ())),
        "finding_count": len(findings),
        "findings": findings,
        "conflicts": conflicts,
        "review_required": state.get("status") is WorkflowStatus.REVIEW_REQUIRED,
        "review_reasons": [] if request is None else list(request.reasons),
        "review_finding_ids": [] if request is None else list(request.finding_ids),
        "review_conflict_ids": [] if request is None else list(request.conflict_ids),
        "review_information_items": [
            {
                "item_id": item.missing_item_id,
                "title": item.requested_item,
                "reason": item.reason_needed,
            }
            for item in (() if coordinator is None else coordinator.missing_information)
            if request is not None and item.missing_item_id in request.missing_item_ids
        ],
        "warnings": list(state.get("warnings", ())),
        "errors": [item.message for item in state.get("errors", ())],
        "financial": financial_payload,
        "report_available": report_is_releasable(state),
        "review_action_count": len(state.get("review_actions", ())) + len(carried),
    }


def review_history_payload(events: tuple[PilotReviewEvent, ...]) -> dict[str, object]:
    return {
        "events": [
            {
                "event_id": event.event_id,
                "subject_type": event.subject_type,
                "subject_id": event.subject_id,
                "event_type": event.event_type.value,
                "actor_id": event.actor_id,
                "actor_display_name": event.actor_display_name,
                "rationale": event.rationale,
                "prior_state": event.prior_state,
                "resulting_state": event.resulting_state,
                "metadata": event.metadata,
                "occurred_at": event.occurred_at.isoformat(),
            }
            for event in events
        ],
        "event_count": len(events),
    }


def _state_summary(state: WorkflowState) -> dict[str, object]:
    request = state.get("review_request")
    coordinator = state.get("specialist_result")
    return {
        "source": "uploaded" if state["request"].manifest_path is None else "demo",
        "document_count": len(state.get("documents", ())),
        "finding_count": len(state.get("final_findings", ()))
        or len(coordinator.findings if coordinator is not None else ()),
        "review_reasons": [] if request is None else list(request.reasons),
        "warning_count": len(state.get("warnings", ())),
        "error_count": len(state.get("errors", ())),
        "report_available": report_is_releasable(state),
    }


def _decimal_string(value: object) -> str | None:
    return None if value is None else str(value)


_REVIEW_EVENT_TYPE = {
    ReviewActionType.APPROVE_FINDING: PilotReviewEventType.APPROVED,
    ReviewActionType.REJECT_FINDING: PilotReviewEventType.REJECTED,
    ReviewActionType.CHANGE_SEVERITY: PilotReviewEventType.SEVERITY_CHANGED,
    ReviewActionType.MARK_NONMATERIAL: PilotReviewEventType.EDITED,
    ReviewActionType.REQUEST_MORE_EVIDENCE: PilotReviewEventType.INFORMATION_REQUESTED,
    ReviewActionType.RESOLVE_CONFLICT: PilotReviewEventType.CONFLICT_RESOLVED,
    ReviewActionType.CONFIRM_INFORMATION_EVIDENCE: PilotReviewEventType.INFORMATION_EVIDENCE_CONFIRMED,
    ReviewActionType.ACCEPT_INFORMATION_EXCEPTION: PilotReviewEventType.INFORMATION_EXCEPTION_ACCEPTED,
}


def _review_events(
    *,
    deal_id: str,
    run_id: str,
    actor_id: str,
    submission: HumanReviewSubmission,
    actions: tuple[HumanReviewAction, ...],
    ai_draft_ids: dict[tuple[str, str], str],
) -> tuple[PilotReviewEvent, ...]:
    events = [
        PilotReviewEvent(
            event_id=f"review-event-{uuid4().hex}",
            deal_id=deal_id,
            run_id=run_id,
            subject_type="run",
            subject_id=run_id,
            event_type=PilotReviewEventType.COMMENTED,
            actor_id=actor_id,
            actor_display_name=submission.reviewer,
            rationale=submission.rationale,
            metadata={"decision_count": len(actions)},
            occurred_at=submission.recorded_at,
        )
    ]
    for action in actions:
        ai_draft_id = ai_draft_ids.get((action.subject_type, action.subject_id))
        events.append(
            PilotReviewEvent(
                event_id=f"review-event-{uuid4().hex}",
                deal_id=deal_id,
                run_id=run_id,
                subject_type=action.subject_type,
                subject_id=action.subject_id,
                event_type=PilotReviewEventType.ASSIGNED,
                actor_id=actor_id,
                actor_display_name=submission.reviewer,
                rationale=f"Assigned to {submission.reviewer} for decision.",
                resulting_state={"assignee_id": actor_id, "assignee": submission.reviewer},
                metadata={"review_action_id": action.action_id},
                occurred_at=action.occurred_at,
            )
        )
        events.append(
            PilotReviewEvent(
                event_id=f"review-event-{uuid4().hex}",
                deal_id=deal_id,
                run_id=run_id,
                subject_type=action.subject_type,
                subject_id=action.subject_id,
                event_type=_REVIEW_EVENT_TYPE[action.action],
                actor_id=actor_id,
                actor_display_name=submission.reviewer,
                rationale=action.rationale,
                prior_state={item.name: item.value for item in action.prior_state},
                resulting_state={item.name: item.value for item in action.resulting_state},
                metadata={
                    "review_action_id": action.action_id,
                    "workflow_action": action.action.value,
                    "ai_assisted": ai_draft_id is not None,
                    **({"ai_draft_id": ai_draft_id} if ai_draft_id is not None else {}),
                },
                occurred_at=action.occurred_at,
            )
        )
    return tuple(events)


def _financial_calculation_trace(
    financial: FinancialDiligenceSnapshot,
) -> dict[str, object]:
    ebitda_lines = _calculation_lines(financial.ebitda_bridge.lines)
    net_debt_lines = _calculation_lines(financial.net_debt.lines)
    working_capital = [
        {
            "period": item.period.label,
            "formula": "AR + inventory + other operating current assets - AP - other operating current liabilities",
            "lines": _calculation_lines(item.lines),
            "result": _decimal_string(item.net_working_capital),
            "reconciles": None
            if item.net_working_capital is None
            else _line_total(item.lines) == item.net_working_capital,
            "warnings": [warning.message for warning in item.warnings],
        }
        for item in financial.working_capital.results
    ]
    customers = [
        {
            "customer_id": item.customer_id,
            "revenue": str(item.revenue),
            "currency": item.currency,
            "unit": item.unit.value,
            "period": item.period.label,
            "evidence_ids": [value.evidence_id for value in item.evidence],
        }
        for item in financial.customer_revenues
    ]
    reconciliation = financial.revenue_reconciliation
    return {
        "revenue_reconciliation": {
            "metric": reconciliation.metric.value,
            "period": None if reconciliation.period is None else reconciliation.period.label,
            "preferred_observation_id": reconciliation.preferred_observation_id,
            "absolute_variance": _decimal_string(reconciliation.absolute_variance),
            "percent_variance": _decimal_string(reconciliation.percent_variance),
            "status": reconciliation.status.value,
            "rationale": reconciliation.rationale,
            "observations": [
                {
                    "observation_id": item.observation_id,
                    "value": _decimal_string(item.value),
                    "currency": item.currency,
                    "unit": item.unit.value,
                    "period": item.period.label,
                    "basis": item.basis.value,
                    "reporting_status": item.reporting_status.value,
                    "source_document_type": item.source_document_type.value,
                    "evidence_ids": [value.evidence_id for value in item.evidence],
                }
                for item in reconciliation.observations
            ],
        },
        "ebitda_bridge": {
            "formula": "reported EBITDA + accepted increases - accepted decreases",
            "lines": ebitda_lines,
            "result": _decimal_string(financial.ebitda_bridge.final_adjusted_ebitda),
            "reconciles": None
            if financial.ebitda_bridge.final_adjusted_ebitda is None
            else _line_total(financial.ebitda_bridge.lines)
            == financial.ebitda_bridge.final_adjusted_ebitda,
            "rejected_adjustment_ids": [
                item.adjustment_id for item in financial.ebitda_bridge.rejected_adjustments
            ],
            "warnings": [item.message for item in financial.ebitda_bridge.warnings],
        },
        "customer_concentration": {
            "formula": "customer revenue / total identified customer revenue × 100",
            "customers": customers,
            "total_revenue": _decimal_string(financial.concentration.total_revenue),
            "largest_customer_percent": _decimal_string(
                financial.concentration.largest_customer_percent
            ),
            "top_five_percent": _decimal_string(financial.concentration.top_five_percent),
            "top_ten_percent": _decimal_string(financial.concentration.top_ten_percent),
            "warnings": [item.message for item in financial.concentration.warnings],
        },
        "working_capital": working_capital,
        "nwc_peg": {
            "method": financial.nwc_peg.method.value,
            "period_labels": list(financial.nwc_peg.period_labels),
            "normalized_nwc": _decimal_string(financial.nwc_peg.normalized_nwc),
            "current_nwc": _decimal_string(financial.nwc_peg.current_nwc),
            "surplus_or_shortfall": _decimal_string(financial.nwc_peg.surplus_or_shortfall),
            "warnings": [item.message for item in financial.nwc_peg.warnings],
        },
        "net_debt": {
            "formula": "debt + debt-like items - unrestricted cash - accepted cash-like items",
            "lines": net_debt_lines,
            "result": _decimal_string(financial.net_debt.adjusted_net_debt),
            "reconciles": None
            if financial.net_debt.adjusted_net_debt is None
            else _line_total(financial.net_debt.lines) == financial.net_debt.adjusted_net_debt,
            "warnings": [item.message for item in financial.net_debt.warnings],
        },
    }


def _calculation_lines(lines: tuple[CalculationLine, ...]) -> list[dict[str, object]]:
    return [
        {
            "label": item.label,
            "amount": str(item.amount),
            "operation": item.operation,
            "source_ids": list(item.source_ids),
            "evidence_ids": [value.evidence_id for value in item.evidence],
        }
        for item in lines
    ]


def _line_total(lines: tuple[CalculationLine, ...]) -> Decimal:
    return sum((item.amount for item in lines), start=Decimal("0"))
