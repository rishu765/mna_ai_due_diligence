"""Public schemas for the authenticated pilot API."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, field_validator

from ma_due_diligence.domain import DiligenceWorkstream, ReviewActionType, Severity
from ma_due_diligence.persistence.models import DealIncidentMode, DealStatus
from ma_due_diligence.security.models import DealRole
from ma_due_diligence.specialists.plans import PLANS_BY_WORKSTREAM


class PilotLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class PilotPrincipalResponse(BaseModel):
    user_id: str
    email: str
    display_name: str
    is_pilot_admin: bool


class PilotLoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: datetime
    user: PilotPrincipalResponse


class PilotDealResponse(BaseModel):
    deal_id: str
    name: str
    target_name: str
    buyer_name: str | None
    transaction_type: str
    reporting_currency: str
    as_of_date: date
    materiality_threshold: str | None
    unit: str
    workstreams: tuple[str, ...]
    notes: str | None
    status: DealStatus


class DealIncidentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: DealIncidentMode
    reference: Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9]*-[0-9]+$", max_length=40)]


class DealReviewPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    layout: Literal["individual", "demo_grouped"]
    allow_information_exceptions: StrictBool


class CreatePilotDealRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    target_name: str = Field(min_length=1, max_length=160)
    buyer_name: str | None = Field(default=None, max_length=160)
    transaction_type: str = Field(min_length=1, max_length=80)
    reporting_currency: str = Field(min_length=3, max_length=3)
    as_of_date: date
    materiality_threshold: str | None = Field(default=None, max_length=80)
    unit: str = Field(default="units", min_length=1, max_length=40)
    workstreams: tuple[str, ...] = ()
    notes: str | None = Field(default=None, max_length=2_000)


class EquitySearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=500)


class PilotDiligenceQuestionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workstream: DiligenceWorkstream
    text: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=500, pattern=r"^[^\r\n]+$"
        ),
    ]

    @field_validator("workstream")
    @classmethod
    def supported_workstream(cls, value: DiligenceWorkstream) -> DiligenceWorkstream:
        if value not in PLANS_BY_WORKSTREAM:
            raise ValueError("Choose Financial, Commercial, Legal, or Operational.")
        return value


class PilotStartRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    questions: tuple[PilotDiligenceQuestionRequest, ...] = Field(min_length=1)


class EquityScenarioRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currency: str = Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")
    period: str = Field(min_length=1, max_length=80)
    share_price: Decimal = Field(gt=0, max_digits=12, decimal_places=6)
    diluted_shares_millions: Decimal = Field(gt=0, max_digits=12, decimal_places=6)
    debt_millions: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=6)
    cash_millions: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=6)
    revenue_millions: Decimal | None = Field(default=None, max_digits=12, decimal_places=6)
    ebitda_millions: Decimal | None = Field(default=None, max_digits=12, decimal_places=6)
    net_income_millions: Decimal | None = Field(default=None, max_digits=12, decimal_places=6)
    operating_cash_flow_millions: Decimal | None = Field(
        default=None, max_digits=12, decimal_places=6
    )
    capex_millions: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=6)


class ProvisionDealMemberRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=254)]
    display_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ]
    role: DealRole
    can_export: StrictBool = False


class AssignDealRoleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str | None = Field(default=None, min_length=1, max_length=160)
    email: str | None = Field(default=None, min_length=3, max_length=254)
    role: DealRole
    can_export: bool = False


class DealMembershipResponse(BaseModel):
    deal_id: str
    user_id: str
    role: DealRole
    assigned_by: str
    assigned_at: datetime
    can_export: bool
    email: str


class ApprovedModelBuild(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class DealModelPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    models: list[ApprovedModelBuild] = Field(max_length=32)


class PilotDocumentIssueResponse(BaseModel):
    code: str
    message: str


class PilotUploadRejectionResponse(PilotDocumentIssueResponse):
    filename: str


class PilotDocumentResponse(BaseModel):
    document_id: str
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    status: str
    batch_id: str | None
    processing_stage: str | None
    document_type: str | None
    workstreams: list[str]
    page_count: int | None
    element_count: int | None
    table_row_count: int | None
    chunk_count: int | None
    warnings: list[str]
    issues: list[PilotDocumentIssueResponse]
    created_at: datetime


class PilotDocumentBatchResponse(BaseModel):
    batch_id: str
    document_count: int
    rejection_count: int
    status_counts: dict[str, int]
    complete: bool
    documents: list[PilotDocumentResponse]
    rejections: list[PilotUploadRejectionResponse]


class PilotReviewDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_type: str = Field(min_length=1, max_length=40)
    subject_id: str = Field(min_length=1, max_length=180)
    action: ReviewActionType
    rationale: str = Field(min_length=1, max_length=2_000)
    severity: Severity | None = None
    preferred_source_id: str | None = Field(default=None, max_length=180)
    ai_draft_id: str | None = Field(default=None, max_length=180)


class PilotReviewSubmissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rationale: str = Field(min_length=1, max_length=2_000)
    decisions: list[PilotReviewDecisionRequest] = Field(max_length=200)
