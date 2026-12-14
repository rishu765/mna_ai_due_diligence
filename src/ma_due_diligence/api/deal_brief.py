"""Read-only decision brief for a deal and its latest analysis run."""

from datetime import datetime

from ma_due_diligence.api.pilot_runs import PilotRunService, report_is_releasable
from ma_due_diligence.domain import FindingStatus, QualitativeMateriality, Severity
from ma_due_diligence.persistence.database import PilotDatabase
from ma_due_diligence.persistence.models import JsonObject, PilotReviewEventType
from ma_due_diligence.security.models import DealRole, UserStatus
from ma_due_diligence.workflow_final.models import (
    WorkflowState,
    WorkflowStatus,
    citation_from_evidence,
)

_SEVERITY = {Severity.CRITICAL: 0, Severity.HIGH: 1}


def _owner_available(database: PilotDatabase, deal_id: str, payload: JsonObject) -> bool:
    owner_id = payload.get("owner_id")
    if not isinstance(owner_id, str):
        return False
    member = database.get_deal_membership(deal_id, owner_id)
    user = database.get_user(owner_id)
    return (
        member is not None
        and member.role in {DealRole.ANALYST, DealRole.REVIEWER}
        and user is not None
        and user.status is UserStatus.ACTIVE
    )


def _after(value: object, timestamp: datetime) -> bool:
    return isinstance(value, str) and datetime.fromisoformat(value) >= timestamp


def build_deal_brief(database: PilotDatabase, runs: PilotRunService, deal_id: str) -> JsonObject:
    latest = runs.latest_state(deal_id=deal_id)
    run_id, state = latest if latest else (None, WorkflowState())
    events = runs.review_history(deal_id=deal_id, run_id=run_id) if run_id else ()
    released = report_is_releasable(state)
    committed_approvals = {
        event.subject_id
        for event in events
        if event.subject_type == "finding" and event.event_type is PilotReviewEventType.APPROVED
    }
    # Carried approvals are derived from unchanged evidence on a previously released run.
    approved = committed_approvals | set(state.get("carried_approvals", {}))
    rejected = {
        event.subject_id
        for event in events
        if event.subject_type == "finding" and event.event_type is PilotReviewEventType.REJECTED
    }
    coordinator = state.get("specialist_result")
    candidates = tuple(item.finding.finding for item in state.get("final_findings", ()))
    if "final_findings" not in state and coordinator is not None:
        candidates = tuple(item.finding for item in coordinator.findings)
    documents = {item.document_id: item.filename for item in state.get("documents", ())}
    material = sorted(
        (
            finding
            for finding in candidates
            if finding.finding_id not in rejected
            and finding.status is not FindingStatus.CLOSED
            and finding.materiality.qualitative is not QualitativeMateriality.IMMATERIAL
            and (
                finding.severity in _SEVERITY
                or finding.materiality.qualitative is QualitativeMateriality.HIGH
            )
        ),
        key=lambda finding: (
            _SEVERITY.get(finding.severity, 2),
            finding.workstream.value,
            finding.title,
        ),
    )
    findings: list[JsonObject] = []
    for finding in material:
        review_status = "approved" if finding.finding_id in approved else "pending_review"
        findings.append(
            {
                "id": finding.finding_id,
                "title": finding.title,
                "severity": finding.severity.value,
                "workstream": finding.workstream.value,
                "description": finding.description,
                "support": finding.support_status.value,
                "review_status": review_status,
                "citations": [
                    {
                        "filename": documents.get(item.document_id or "")
                        or item.external_source_reference,
                        "document_id": item.document_id,
                        "evidence_id": item.evidence_id,
                        "locator": citation_from_evidence(item).locator,
                    }
                    for item in finding.evidence
                ],
            }
        )

    requests = [
        {
            **entry.payload,
            "id": entry.entry_id,
            "owner_available": _owner_available(database, deal_id, entry.payload),
        }
        for entry in database.tracker_revisions(deal_id, "request")
    ]
    actions = [
        {
            **entry.payload,
            "id": entry.entry_id,
            "from_earlier_run": entry.payload.get("source_run_id") != run_id,
            "owner_available": _owner_available(database, deal_id, entry.payload),
        }
        for entry in database.tracker_revisions(deal_id, "impact")
    ]
    open_requests = [row for row in requests if row.get("status") != "resolved"]
    tracked = {
        (row.get("title"), row.get("reason"), row.get("workstream"))
        for row in requests
        if row.get("source_item_id") and row.get("status") != "resolved"
    }
    verified = {
        event.subject_id
        for event in events
        if event.event_type is PilotReviewEventType.INFORMATION_EVIDENCE_CONFIRMED
    }
    exceptions = {
        event.subject_id
        for event in events
        if event.event_type is PilotReviewEventType.INFORMATION_EXCEPTION_ACCEPTED
    }
    review_request = state.get("review_request")
    if review_request and coordinator is not None:
        for item in coordinator.missing_information:
            key = (item.requested_item, item.reason_needed, item.workstream.value)
            if (
                item.missing_item_id in review_request.missing_item_ids
                and item.missing_item_id not in verified
                and key not in tracked
            ):
                open_requests.append(
                    {
                        "id": item.missing_item_id,
                        "title": item.requested_item,
                        "reason": item.reason_needed,
                        "workstream": item.workstream.value,
                        "owner_available": False,
                        "status": "exception_accepted"
                        if item.missing_item_id in exceptions
                        else "unassigned",
                        "source_run_id": run_id,
                    }
                )
    open_requests.sort(
        key=lambda item: (str(item.get("due_date") or "9999-12-31"), str(item.get("title")))
    )

    comparison: JsonObject | None = None
    baseline = state.get("rerun_baseline")
    if baseline is not None and run_id is not None:
        previous_record = database.get_run(deal_id, baseline.run_id)
        if previous_record is not None:
            previous = runs.state(deal_id=deal_id, run_id=baseline.run_id)
            previous_files = {
                (doc.filename, doc.checksum_sha256) for doc in previous.get("documents", ())
            }
            current_files = {
                (doc.filename, doc.checksum_sha256) for doc in state.get("documents", ())
            }
            comparison = {
                "previous_run_id": baseline.run_id,
                "added_documents": sorted(name for name, _ in current_files - previous_files),
                "removed_documents": sorted(name for name, _ in previous_files - current_files),
                "finding_changes": [
                    {"change": change, "workstream": key[0], "title": key[3]}
                    for change, key in state.get("finding_changes", ())
                ],
                "tracker_updates": [
                    {
                        "title": item.get("title") or item.get("finding_title"),
                        "status": item.get("status"),
                        "owner_name": item.get("owner_name"),
                        "updated_at": item.get("updated_at"),
                    }
                    for item in [*requests, *actions]
                    if _after(item.get("updated_at"), previous_record.created_at)
                ],
            }

    return {
        "run_id": run_id,
        "run_status": (state.get("status", WorkflowStatus.CREATED).value if run_id else None),
        "report_available": released,
        "findings": findings,
        "open_requests": open_requests,
        "agreed_actions": [row for row in actions if row.get("status") == "decided"],
        "proposed_actions": [row for row in actions if row.get("status") == "proposed"],
        "comparison": comparison,
    }
