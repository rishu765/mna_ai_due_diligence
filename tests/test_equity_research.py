"""Public-document research stays evidence-bound and isolated from M&A runs."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from ma_due_diligence.api.equity_research import EquityResearchService, brief_markdown
from ma_due_diligence.api.pilot_app import PilotApiContext, create_pilot_app
from ma_due_diligence.api.pilot_documents import PilotDocumentProcessingService
from ma_due_diligence.financial.equity_valuation import EquityScenarioInputs, equity_scenario
from ma_due_diligence.persistence import (
    EncryptedLocalDocumentStore,
    PilotDatabase,
    PilotDealRecord,
    PilotDocumentService,
)
from ma_due_diligence.security import DealRole
from ma_due_diligence.security.service import PilotAuthService

_NOW = datetime(2026, 11, 28, tzinfo=UTC)


def _deal(deal_id: str, kind: str = "equity_research") -> PilotDealRecord:
    return PilotDealRecord(
        deal_id=deal_id,
        name=f"Research {deal_id}",
        target_name="Aster Cloud",
        buyer_name=None,
        transaction_type=kind,
        reporting_currency="USD",
        as_of_date=date(2026, 11, 28),
        created_by="admin",
        created_at=_NOW,
        updated_at=_NOW,
    )


def test_equity_brief_uses_uploaded_chunks_and_keeps_gaps(tmp_path: Path) -> None:
    database = PilotDatabase(tmp_path / "pilot.sqlite3")
    database.initialize()
    database.create_deal(_deal("equity-a"))
    processor = PilotDocumentProcessingService(
        database,
        PilotDocumentService(
            database, EncryptedLocalDocumentStore(tmp_path / "documents", bytes(range(32)))
        ),
    )
    empty = EquityResearchService(database).brief("equity-a")
    assert empty["document_count"] == 0
    assert all(section["status"] == "evidence_gap" for section in empty["sections"])

    uploaded = processor.process_upload(
        deal_id="equity-a",
        encoded_filename="aster_annual_report.txt",
        content_type="text/plain",
        content=(
            b"Aster Cloud annual report FY2025. Revenue increased to USD 120 million "
            b"from USD 100 million in FY2024.\n\n"
            b"Operating cash flow was USD 30 million. Debt was USD 40 million."
        ),
        actor_id="analyst",
        batch_id="batch-equity",
    )
    brief = EquityResearchService(database).brief("equity-a")
    growth = next(section for section in brief["sections"] if section["key"] == "growth")
    assert growth["status"] == "evidence_to_review"
    assert growth["evidence"][0]["document_id"] == uploaded.document_id
    assert "Revenue increased" in growth["evidence"][0]["text"]
    assert "Source: aster_annual_report.txt" in brief_markdown(brief)
    search = EquityResearchService(database).search("equity-a", "operating cash flow")
    assert search["evidence"]
    assert search["evidence"][0]["document_id"] == uploaded.document_id


def test_equity_api_enforces_workspace_access_and_audits_export(tmp_path: Path) -> None:
    database = PilotDatabase(tmp_path / "pilot.sqlite3")
    database.initialize()
    database.create_deal(_deal("equity-a"))
    database.create_deal(_deal("equity-b"))
    database.create_deal(_deal("mna", "acquisition"))
    auth = PilotAuthService(database)
    admin = auth.provision_user(
        email="admin@example.com",
        display_name="Admin",
        password="admin password long enough",
        is_pilot_admin=True,
        user_id="admin",
        occurred_at=_NOW,
    )
    analyst = auth.provision_user(
        email="analyst@example.com",
        display_name="Analyst",
        password="analyst password long enough",
        user_id="analyst",
        occurred_at=_NOW,
    )
    admin_principal = auth.login(email=admin.email, password="admin password long enough").principal
    auth.assign_deal_role(
        actor=admin_principal,
        deal_id="equity-a",
        user_id=analyst.user_id,
        role=DealRole.ANALYST,
        occurred_at=_NOW,
    )
    client = TestClient(create_pilot_app(PilotApiContext(database, auth)))
    token = auth.login(email=analyst.email, password="analyst password long enough").token
    headers = {"Authorization": f"Bearer {token}"}

    assert (
        client.get("/pilot/deals/equity-a/equity-research/brief", headers=headers).status_code
        == 200
    )
    assert (
        client.get("/pilot/deals/equity-b/equity-research/brief", headers=headers).status_code
        == 404
    )
    assert (
        client.get(
            "/pilot/deals/mna/equity-research/brief",
            headers={
                "Authorization": f"Bearer {auth.login(email=admin.email, password='admin password long enough').token}"
            },
        ).status_code
        == 409
    )
    assert client.get("/pilot/deals/equity-a/equity-research/brief").status_code == 401
    invalid = client.post(
        "/pilot/deals/equity-a/equity-research/search",
        headers=headers,
        json={"question": ""},
    )
    assert invalid.status_code == 422
    scenario = client.post(
        "/pilot/deals/equity-a/equity-research/scenario",
        headers=headers,
        json={
            "currency": "USD",
            "period": "FY2025",
            "share_price": "20",
            "diluted_shares_millions": "10",
        },
    )
    assert scenario.status_code == 200
    assert scenario.json()["calculations"][0]["value"] == "200.00"
    wrong_currency = client.post(
        "/pilot/deals/equity-a/equity-research/scenario",
        headers=headers,
        json={
            "currency": "GBP",
            "period": "FY2025",
            "share_price": "20",
            "diluted_shares_millions": "10",
        },
    )
    assert wrong_currency.status_code == 422
    assert (
        client.get("/pilot/deals/equity-a/equity-research/export.md", headers=headers).status_code
        == 403
    )
    auth.assign_deal_role(
        actor=admin_principal,
        deal_id="equity-a",
        user_id=analyst.user_id,
        role=DealRole.ANALYST,
        can_export=True,
        occurred_at=_NOW,
    )
    export = client.get("/pilot/deals/equity-a/equity-research/export.md", headers=headers)
    assert export.status_code == 200
    assert "not a verified research report" in export.text
    assert database.list_audit_events("equity-a")[-1].action == "equity_working_paper_exported"


def test_equity_valuation_keeps_missing_inputs_unknown_and_traces_formulas() -> None:
    limited = equity_scenario(
        EquityScenarioInputs(
            currency="USD",
            period="FY2025",
            share_price=Decimal("20"),
            diluted_shares_millions=Decimal("10"),
        )
    )
    assert limited["calculations"] == [
        {
            "label": "Market capitalization",
            "formula": "Share price × diluted shares",
            "value": "200.00",
            "unit": "USD million",
        }
    ]
    assert "Enterprise value needs" in limited["gaps"][0]

    full = equity_scenario(
        EquityScenarioInputs(
            currency="USD",
            period="FY2025",
            share_price=Decimal("20"),
            diluted_shares_millions=Decimal("10"),
            debt_millions=Decimal("40"),
            cash_millions=Decimal("10"),
            revenue_millions=Decimal("100"),
            ebitda_millions=Decimal("20"),
            net_income_millions=Decimal("10"),
            operating_cash_flow_millions=Decimal("15"),
            capex_millions=Decimal("5"),
        )
    )
    values = {item["label"]: item["value"] for item in full["calculations"]}
    assert values == {
        "Market capitalization": "200.00",
        "Enterprise value": "230.00",
        "EV / revenue": "2.30",
        "EV / EBITDA": "11.50",
        "P / E": "20.00",
        "Free cash flow": "10.00",
        "FCF yield": "5.00",
    }
