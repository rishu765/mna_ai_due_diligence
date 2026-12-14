"""Deal-scoped information requests and decisions linked to reviewed findings."""

from collections.abc import Callable
from datetime import UTC, date, datetime
from hashlib import sha256
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ma_due_diligence.api.pilot_runs import PilotRunService
from ma_due_diligence.domain import DiligenceWorkstream, MissingInformation, ReviewActionType
from ma_due_diligence.persistence.database import PersistenceConflictError, PilotDatabase
from ma_due_diligence.persistence.models import (
    JsonObject,
    PilotAuditEvent,
    PilotReviewEventType,
    StoredDocumentStatus,
    TrackerRevision,
)
from ma_due_diligence.security.errors import AuthorizationError
from ma_due_diligence.security.models import AuthPrincipal, DealRole, Permission, UserStatus
from ma_due_diligence.security.service import PilotAuthService

Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2400)]
Kind = Literal["request", "impact"]


class TrackerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RequestCreate(TrackerInput):
    title: Title | None = None
    reason: Note | None = None
    workstream: DiligenceWorkstream | None = None
    owner_id: Identifier
    due_date: date
    source_run_id: Identifier | None = None
    source_item_id: Identifier | None = None


class RequestUpdate(TrackerInput):
    version: Annotated[int, Field(ge=1)]
    owner_id: Identifier
    due_date: date
    status: Literal["open", "response_received", "resolved"]
    response: Note | None = None
    document_id: Identifier | None = None
    review_run_id: Identifier | None = None
    rationale: Note


class ImpactFields(TrackerInput):
    owner_id: Identifier
    category: Literal["valuation_assumption", "purchase_price", "deal_term", "closing_action"]
    status: Literal["proposed", "decided"]
    action: Note
    rationale: Note
    request_id: Identifier | None = None


class ImpactCreate(ImpactFields):
    source_run_id: Identifier
    finding_id: Identifier


class ImpactUpdate(ImpactFields):
    version: Annotated[int, Field(ge=1)]


def _entry_payload(entry: TrackerRevision) -> JsonObject:
    return {**entry.payload, "id": entry.entry_id, "version": entry.version}


def build_tracker_router(
    database: PilotDatabase,
    auth: PilotAuthService,
    runs: PilotRunService | None,
    principal: Callable[..., AuthPrincipal],
) -> APIRouter:
    router = APIRouter(prefix="/pilot/deals/{deal_id}/tracker")

    def access(deal_id: str, actor: AuthPrincipal, permission: Permission) -> None:
        try:
            auth.require_permission(actor, deal_id, Permission.DEAL_READ)
        except AuthorizationError as error:
            raise HTTPException(404, "Deal not found.") from error
        deal = database.get_deal(deal_id)
        if deal is None or deal.transaction_type == "equity_research":
            raise HTTPException(404, "Deal not found.")
        try:
            auth.require_permission(actor, deal_id, permission)
        except AuthorizationError as error:
            raise HTTPException(403, "Access denied.") from error

    def owner(deal_id: str, owner_id: str) -> str:
        member = database.get_deal_membership(deal_id, owner_id)
        user = database.get_user(owner_id)
        if (
            member is None
            or member.role not in {DealRole.ANALYST, DealRole.REVIEWER}
            or user is None
            or user.status is not UserStatus.ACTIVE
        ):
            raise HTTPException(400, "Choose an active analyst or reviewer assigned to this deal.")
        return user.display_name

    def run_service() -> PilotRunService:
        if runs is None:
            raise HTTPException(503, "Diligence workflow is unavailable.")
        return runs

    def missing_item(deal_id: str, run_id: str, item_id: str) -> MissingInformation:
        try:
            result = run_service().state(deal_id=deal_id, run_id=run_id).get("specialist_result")
        except KeyError as error:
            raise HTTPException(404, "Source run not found.") from error
        item = (
            next(
                (item for item in result.missing_information if item.missing_item_id == item_id),
                None,
            )
            if result is not None
            else None
        )
        if item is None:
            raise HTTPException(404, "Information request not found on the source run.")
        return item

    def latest(deal_id: str, kind: Kind, entry_id: str) -> TrackerRevision:
        entries = database.tracker_revisions(deal_id, kind, entry_id)
        if not entries:
            raise HTTPException(404, "Tracker entry not found.")
        return entries[0]

    def save(
        deal_id: str,
        kind: Kind,
        entry_id: str,
        version: int,
        payload: JsonObject,
        actor: AuthPrincipal,
    ) -> JsonObject:
        now = datetime.now(UTC)
        revision = TrackerRevision(
            entry_id,
            deal_id,
            kind,
            version,
            {
                **payload,
                "updated_at": now.isoformat(),
                "updated_by": actor.display_name,
            },
        )
        try:
            database.append_tracker_revision(
                revision,
                PilotAuditEvent(
                    event_id=f"audit-{uuid4().hex}",
                    deal_id=deal_id,
                    actor_id=actor.user_id,
                    action=f"tracker_{kind}_{'created' if version == 1 else 'updated'}",
                    object_type=f"diligence_{kind}",
                    object_id=entry_id,
                    detail={"version": version, "status": payload["status"]},
                    occurred_at=now,
                ),
            )
        except PersistenceConflictError as error:
            raise HTTPException(409, str(error)) from error
        return _entry_payload(revision)

    @router.get("")
    def tracker(deal_id: str, actor: Annotated[AuthPrincipal, Depends(principal)]) -> JsonObject:
        access(deal_id, actor, Permission.DEAL_READ)
        can_write = can_review = False
        try:
            auth.require_permission(actor, deal_id, Permission.FINDING_DRAFT)
            can_write = True
            auth.require_permission(actor, deal_id, Permission.REVIEW_DECIDE)
            can_review = True
        except AuthorizationError:
            pass
        owners: list[JsonObject] = []
        if can_write:
            for member in database.list_deal_memberships(deal_id):
                user = database.get_user(member.user_id)
                if (
                    user is not None
                    and user.status is UserStatus.ACTIVE
                    and member.role in {DealRole.ANALYST, DealRole.REVIEWER}
                ):
                    owners.append({"id": user.user_id, "name": user.display_name})
        return {
            "requests": [
                _entry_payload(item) for item in database.tracker_revisions(deal_id, "request")
            ],
            "impacts": [
                _entry_payload(item) for item in database.tracker_revisions(deal_id, "impact")
            ],
            "owners": owners,
            "can_write": can_write,
            "can_review": can_review,
        }

    @router.get("/{kind}s/{entry_id}/history")
    def history(
        deal_id: str,
        kind: Kind,
        entry_id: str,
        actor: Annotated[AuthPrincipal, Depends(principal)],
    ) -> JsonObject:
        access(deal_id, actor, Permission.DEAL_READ)
        entries = database.tracker_revisions(deal_id, kind, entry_id)
        if not entries:
            raise HTTPException(404, "Tracker entry not found.")
        return {"revisions": [_entry_payload(entry) for entry in entries]}

    @router.post("/requests", status_code=201)
    def create_request(
        deal_id: str,
        fields: RequestCreate,
        actor: Annotated[AuthPrincipal, Depends(principal)],
    ) -> JsonObject:
        access(deal_id, actor, Permission.FINDING_DRAFT)
        owner_name = owner(deal_id, fields.owner_id)
        title, reason, workstream = fields.title, fields.reason, fields.workstream
        entry_id = f"req-{uuid4().hex}"
        if fields.source_run_id and fields.source_item_id:
            source = missing_item(deal_id, fields.source_run_id, fields.source_item_id)
            title, reason, workstream = (
                source.requested_item,
                source.reason_needed,
                source.workstream,
            )
            digest = sha256(f"{workstream.value}\n{title}\n{reason}".encode()).hexdigest()
            entry_id = f"req-{digest}"
        elif fields.source_run_id or fields.source_item_id:
            raise HTTPException(400, "Choose both the run and its information request.")
        if not title or not reason or workstream is None:
            raise HTTPException(400, "Enter a title, reason, and workstream for the request.")
        return save(
            deal_id,
            "request",
            entry_id,
            1,
            {
                "title": title,
                "reason": reason,
                "workstream": workstream.value,
                "status": "open",
                "owner_id": fields.owner_id,
                "owner_name": owner_name,
                "due_date": fields.due_date.isoformat(),
                "source_run_id": fields.source_run_id,
                "source_item_id": fields.source_item_id,
            },
            actor,
        )

    @router.put("/requests/{entry_id}")
    def update_request(
        deal_id: str,
        entry_id: str,
        fields: RequestUpdate,
        actor: Annotated[AuthPrincipal, Depends(principal)],
    ) -> JsonObject:
        access(deal_id, actor, Permission.FINDING_DRAFT)
        current = latest(deal_id, "request", entry_id).payload
        if fields.status == "resolved" or current["status"] == "resolved":
            access(deal_id, actor, Permission.REVIEW_DECIDE)
        if fields.status != "open" and not fields.response:
            raise HTTPException(400, "Record the response received before advancing the request.")
        owner_name = owner(deal_id, fields.owner_id)
        document = (
            database.get_document(deal_id, fields.document_id) if fields.document_id else None
        )
        if fields.document_id and (
            document is None
            or document.status not in {StoredDocumentStatus.INDEXED, StoredDocumentStatus.PARTIAL}
        ):
            raise HTTPException(400, "Choose a readable document from this deal.")
        confirmed_event_id = None
        if fields.status == "resolved":
            if document is None:
                raise HTTPException(400, "Attach the document that supports resolution.")
            if current.get("source_item_id"):
                if not fields.review_run_id:
                    raise HTTPException(
                        400, "Select the run where a reviewer confirmed the evidence."
                    )
                try:
                    events = run_service().review_history(
                        deal_id=deal_id, run_id=fields.review_run_id
                    )
                except KeyError as error:
                    raise HTTPException(404, "Review run not found.") from error
                for event in events:
                    if (
                        event.event_type is PilotReviewEventType.INFORMATION_EVIDENCE_CONFIRMED
                        and event.resulting_state.get("document_id") == document.document_id
                    ):
                        item = missing_item(deal_id, fields.review_run_id, event.subject_id)
                        if (item.requested_item, item.reason_needed, item.workstream.value) == (
                            current["title"],
                            current["reason"],
                            current["workstream"],
                        ):
                            confirmed_event_id = event.event_id
                            break
                if confirmed_event_id is None:
                    raise HTTPException(
                        400, "Review must confirm this document for the same information request."
                    )
        return save(
            deal_id,
            "request",
            entry_id,
            fields.version + 1,
            {
                **current,
                "owner_id": fields.owner_id,
                "owner_name": owner_name,
                "due_date": fields.due_date.isoformat(),
                "status": fields.status,
                "response": fields.response,
                "document_id": fields.document_id,
                "document_name": document.original_filename if document else None,
                "review_run_id": fields.review_run_id if confirmed_event_id else None,
                "review_event_id": confirmed_event_id,
                "rationale": fields.rationale,
            },
            actor,
        )

    def impact_details(deal_id: str, fields: ImpactFields) -> JsonObject:
        name = owner(deal_id, fields.owner_id)
        if fields.request_id:
            latest(deal_id, "request", fields.request_id)
        return {
            **fields.model_dump(mode="json", exclude={"source_run_id", "finding_id", "version"}),
            "owner_name": name,
        }

    @router.post("/impacts", status_code=201)
    def create_impact(
        deal_id: str,
        fields: ImpactCreate,
        actor: Annotated[AuthPrincipal, Depends(principal)],
    ) -> JsonObject:
        access(deal_id, actor, Permission.REVIEW_DECIDE)
        try:
            state = run_service().state(deal_id=deal_id, run_id=fields.source_run_id)
            events = run_service().review_history(deal_id=deal_id, run_id=fields.source_run_id)
        except KeyError as error:
            raise HTTPException(404, "Finding run not found.") from error
        result = state.get("specialist_result")
        finding = (
            next(
                (
                    item.finding
                    for item in result.findings
                    if item.finding.finding_id == fields.finding_id
                ),
                None,
            )
            if result
            else None
        )
        if finding is None:
            raise HTTPException(404, "Finding not found on this run.")
        approval = next(
            (
                event
                for event in reversed(events)
                if event.subject_id == fields.finding_id
                and event.subject_type == "finding"
                and event.event_type
                in {PilotReviewEventType.APPROVED, PilotReviewEventType.REJECTED}
            ),
            None,
        )
        carried = state.get("carried_approvals", {}).get(fields.finding_id)
        if (
            approval is None
            and carried is not None
            and carried.action is ReviewActionType.APPROVE_FINDING
        ):
            origin_events = run_service().review_history(
                deal_id=deal_id, run_id=carried.engagement_id
            )
            approval = next(
                (
                    event
                    for event in origin_events
                    if event.event_type is PilotReviewEventType.APPROVED
                    and event.metadata.get("review_action_id") == carried.action_id
                ),
                None,
            )
        if (
            approval is None
            or approval.event_type is not PilotReviewEventType.APPROVED
            or not finding.evidence
        ):
            raise HTTPException(400, "Choose a cited finding approved by a reviewer on this run.")
        return save(
            deal_id,
            "impact",
            f"impact-{uuid4().hex}",
            1,
            {
                **impact_details(deal_id, fields),
                "source_run_id": fields.source_run_id,
                "finding_id": fields.finding_id,
                "finding_title": finding.title,
                "approval_event_id": approval.event_id,
                "approval_run_id": approval.run_id,
                "evidence_ids": [evidence.evidence_id for evidence in finding.evidence],
            },
            actor,
        )

    @router.put("/impacts/{entry_id}")
    def update_impact(
        deal_id: str,
        entry_id: str,
        fields: ImpactUpdate,
        actor: Annotated[AuthPrincipal, Depends(principal)],
    ) -> JsonObject:
        access(deal_id, actor, Permission.REVIEW_DECIDE)
        current = latest(deal_id, "impact", entry_id).payload
        return save(
            deal_id,
            "impact",
            entry_id,
            fields.version + 1,
            {
                **current,
                **impact_details(deal_id, fields),
            },
            actor,
        )

    return router
