from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any

import pymupdf
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pytest import MonkeyPatch

from ma_due_diligence.api.local_models import LocalModels, Ollama, QualifiedModel
from ma_due_diligence.api.model_assistance import StructuredModel, StructuredModelRequest
from ma_due_diligence.api.pilot_ai import (
    AiProviderPolicy,
    ControlledAiDraftService,
    LocalGroundedDraftProvider,
)
from ma_due_diligence.api.pilot_app import PilotApiContext, create_pilot_app
from ma_due_diligence.api.pilot_runs import PilotRunService
from ma_due_diligence.api.pilot_runtime import PilotApplicationRuntime
from ma_due_diligence.domain import DiligenceWorkstream
from ma_due_diligence.persistence import PilotDatabase, PilotDealRecord
from ma_due_diligence.retrieval.models import RetrievalFilters, RetrievalResponse
from ma_due_diligence.retrieval.service import HybridDiligenceRetriever
from ma_due_diligence.security import DealRole
from ma_due_diligence.security.service import PilotAuthService
from ma_due_diligence.specialists.plans import ALL_PLANS
from ma_due_diligence.workflow_final import WorkflowApplication, build_workflow

_NOW = datetime(2026, 10, 25, 12, 0, tzinfo=UTC)
_DEMO_QUESTIONS = {
    "questions": [
        {"workstream": plan.workstreams[0].value, "text": query}
        for plan in ALL_PLANS
        for query in plan.queries
    ]
}


def _setup(
    tmp_path: Path,
    role: DealRole,
    *,
    model_assistance: StructuredModel | None = None,
    local_models: LocalModels | None = None,
) -> tuple[TestClient, str, PilotDatabase]:
    database = PilotDatabase(tmp_path / "pilot.sqlite3")
    database.initialize()
    deal = PilotDealRecord(
        deal_id="deal-a",
        name="Project Northstar",
        target_name="SecureTech",
        buyer_name="Northstar Holdings",
        transaction_type="acquisition",
        reporting_currency="GBP",
        as_of_date=date(2026, 6, 30),
        workstreams=("financial", "commercial", "legal_contractual", "operational"),
        created_by="user-admin",
        created_at=_NOW,
        updated_at=_NOW,
    )
    database.create_deal(deal)
    auth = PilotAuthService(database)
    admin = auth.provision_user(
        email="admin@example.com",
        display_name="Pilot Admin",
        password="admin password long enough",
        is_pilot_admin=True,
        user_id="user-admin",
        occurred_at=_NOW,
    )
    member = auth.provision_user(
        email="member@example.com",
        display_name="Deal Team Member",
        password="member password long enough",
        user_id="user-member",
        occurred_at=_NOW,
    )
    principal = auth.login(
        email=admin.email,
        password="admin password long enough",
    ).principal
    auth.assign_deal_role(
        actor=principal,
        deal_id=deal.deal_id,
        user_id=member.user_id,
        role=role,
        can_export=role is DealRole.REVIEWER,
    )
    runs = PilotRunService(database, WorkflowApplication(build_workflow()))
    ai = ControlledAiDraftService(
        database,
        LocalGroundedDraftProvider(),
        AiProviderPolicy(
            provider_id="local-controlled-demo",
            model_id="grounded-template-v1",
            external_processing=False,
            retention_policy="test deal retention policy",
            training_use=False,
        ),
    )
    client = TestClient(
        create_pilot_app(
            PilotApiContext(
                database,
                auth,
                runs,
                ai=ai,
                model_assistance=model_assistance,
                local_models=local_models,
            )
        )
    )
    login = client.post(
        "/pilot/auth/login",
        json={"email": member.email, "password": "member password long enough"},
    )
    return client, str(login.json()["access_token"]), database


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _admin_headers(client: TestClient) -> dict[str, str]:
    login = client.post(
        "/pilot/auth/login",
        json={"email": "admin@example.com", "password": "admin password long enough"},
    )
    login.raise_for_status()
    return _headers(str(login.json()["access_token"]))


def _information_decisions(
    run: dict[str, Any], *, action: str = "accept_information_exception"
) -> list[dict[str, str]]:
    return [
        {
            "subject_type": "missing_information",
            "subject_id": item["item_id"],
            "action": action,
            "rationale": "Verified the gap and accepted follow-up ownership for this synthetic test.",
        }
        for item in run["review_information_items"]
    ]


def test_local_picker_answer_and_rules_keep_their_review_boundaries(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    digest = "a" * 64
    monkeypatch.setattr("ma_due_diligence.api.local_models.available_ram_mib", lambda: 4096)

    class FakeOllama(Ollama):
        online = True
        answer_calls = 0
        time_out = False

        def installed(self) -> dict[str, str]:
            if not self.online:
                raise OSError("runtime stopped")
            return {"local:test": digest}

        def request(
            self, path: str, body: dict[str, object] | None = None, *, timeout: int = 3
        ) -> dict[str, object]:
            assert path == "/api/chat"
            assert body is not None
            self.answer_calls += 1
            assert timeout == 240
            assert body["keep_alive"] == "5m"
            if self.time_out:
                raise TimeoutError("cold runtime exceeded the answer deadline")
            content = '{"status":"answered","selections":["S1.1"]}'
            return {"done_reason": "stop", "message": {"content": content}}

    adapter = FakeOllama("http://127.0.0.1:11434")
    local = LocalModels(
        adapter,
        tmp_path / "local.sqlite3",
        (
            QualifiedModel(
                name="local:test",
                digest=digest,
                minimum_ram_mib=1000,
                qualification="Test fixture",
            ),
        ),
    )
    client, token, database = _setup(tmp_path, DealRole.REVIEWER, local_models=local)
    path = "/pilot/deals/deal-a"
    headers = _headers(token)
    assert client.put(f"{path}/assistance", json={"mode": "off"}).status_code == 401
    assert client.get(f"{path}/assistance", headers=headers).json()["configured"] is False
    policy = f"{path}/model-policy"
    admin = _admin_headers(client)
    approval = {"models": [{"name": "local:test", "digest": digest}]}
    assert client.put(policy, headers=headers, json=approval).status_code == 403
    assert (
        client.put(
            policy, headers=admin, json={"models": [{"name": "local:test", "digest": "f" * 64}]}
        ).status_code
        == 422
    )
    assert client.put(policy, headers=admin, json=approval).json()["approved"] == approval["models"]
    other = database.get_deal("deal-a")
    assert other is not None
    database.create_deal(replace(other, deal_id="deal-b"))
    assert client.get("/pilot/deals/deal-b/assistance", headers=admin).json()["configured"] is False
    assert (
        client.put(
            f"{path}/assistance",
            headers=headers,
            json={
                "mode": "manual",
                "name": "unqualified",
            },
        ).status_code
        == 422
    )
    manual = client.put(
        f"{path}/assistance",
        headers=headers,
        json={
            "mode": "manual",
            "name": "local:test",
        },
    )
    assert manual.json()["local"]["selected"] == "local:test"
    auto = client.put(f"{path}/assistance", headers=headers, json={"mode": "auto"})
    assert auto.json()["local"]["mode"] == "auto"
    assert auto.json()["local"]["selected"] == "local:test"
    assert adapter.answer_calls == 0
    run = client.post(
        f"{path}/runs",
        headers=headers,
        json={
            "questions": [
                {"workstream": "legal_contractual", "text": "change of control consent"},
            ]
        },
    ).json()
    endpoint = f"{path}/runs/{run['run_id']}/questions/0/answer"
    answer = client.post(endpoint, headers=headers)
    assert answer.status_code == 200, answer.text
    assert adapter.answer_calls == 1
    assert answer.json()["model"] == {"name": "local:test", "digest": digest}
    assert answer.json()["points"][0]["text"] == answer.json()["points"][0]["citations"][0]["quote"]
    assert database.list_audit_events("deal-a")[-1].action == "question_answer.drafted"
    assert database.list_review_events("deal-a", run["run_id"]) == ()

    current = client.get(f"{path}/rules", headers=headers).json()
    draft = client.post(
        f"{path}/rules/suggest",
        headers=headers,
        json={
            "instruction": "Raise customer concentration to 45%.",
            "expected_version": current["version"],
            "rules": current["rules"],
        },
    )
    assert draft.status_code == 200, draft.text
    assert draft.json()["operation"] == "update"
    assert database.deal_rule_policy("deal-a").version == current["version"]
    adapter.time_out = True
    timed_out = client.post(endpoint, headers=headers)
    assert timed_out.status_code == 502
    assert "finish in four minutes" in timed_out.json()["detail"]
    adapter.time_out = False
    assert client.post(endpoint, headers=headers).status_code == 200
    assert adapter.answer_calls == 3
    adapter.online = False
    assert client.post(endpoint, headers=headers).status_code == 503
    assert client.get(f"{path}/runs/{run['run_id']}", headers=headers).status_code == 200
    adapter.online = True
    assert client.put(policy, headers=admin, json={"models": []}).status_code == 200
    assert client.post(endpoint, headers=headers).status_code == 503
    assert adapter.answer_calls == 3


class FakeStructuredModel:
    def __init__(self) -> None:
        self.calls: list[StructuredModelRequest] = []
        self.output: object = None

    def generate(self, request: StructuredModelRequest) -> object:
        self.calls.append(request)
        return self.output


def test_question_answer_has_no_unapproved_provider_fallback(tmp_path: Path) -> None:
    model = FakeStructuredModel()
    client, token, _ = _setup(tmp_path, DealRole.REVIEWER, model_assistance=model)
    headers = _headers(token)
    path = "/pilot/deals/deal-a"
    assert client.get(f"{path}/assistance", headers=headers).json() == {"configured": False}
    run = client.post(
        f"{path}/runs",
        headers=headers,
        json={
            "questions": [{"workstream": "legal_contractual", "text": "change of control consent"}]
        },
    ).json()
    assert run["question_results"][0]["matches"]
    base = f"{path}/runs/{run['run_id']}/questions"
    assert client.post(f"{base}/0/answer", headers=headers).status_code == 503
    assert client.post(f"{base}/-1/answer", headers=headers).status_code == 404
    assert (
        client.post(
            f"/pilot/deals/other/runs/{run['run_id']}/questions/0/answer", headers=headers
        ).status_code
        == 404
    )
    assert not model.calls


def test_model_rule_changes_are_validated_drafts_until_explicitly_published(tmp_path: Path) -> None:
    model = FakeStructuredModel()
    client, token, database = _setup(tmp_path, DealRole.REVIEWER, model_assistance=model)
    headers = _headers(token)
    path = "/pilot/deals/deal-a/rules"
    original = client.get(path, headers=headers).json()
    assert original["can_suggest"] is True
    current = original["rules"][0]
    replacement = {key: value for key, value in current.items() if key != "rule_id"}
    replacement["conditions"] = [{"metric": "customer_share", "operator": "gte", "threshold": "25"}]
    form = {"expected_version": 0, "rules": [current], "instruction": "Flag concentration at 25%."}
    model.output = {
        "operation": "update",
        "target_rule_id": current["rule_id"],
        "rule": replacement,
        "message": "Raise the threshold.",
    }
    suggestion = client.post(f"{path}/suggest", headers=headers, json=form)
    assert suggestion.status_code == 200, suggestion.text
    updated = suggestion.json()["rules"]
    assert updated[0]["conditions"][0]["threshold"] == "25"
    assert database.deal_rule_policy("deal-a").version == 0
    assert model.calls[-1].task == "rule_change"
    assert set(model.calls[-1].context) == {"instruction", "rules", "catalog"}

    model.output = {
        "operation": "add",
        "target_rule_id": None,
        "rule": replacement,
        "message": "Add one new rule.",
    }
    addition = client.post(f"{path}/suggest", headers=headers, json=form).json()["rules"]
    assert addition[0] == current
    assert len(addition) == 2 and addition[1]["rule_id"].startswith("rule-")
    model.output = {
        "operation": "remove",
        "target_rule_id": "other-deals-rule",
        "rule": None,
        "message": "Remove.",
    }
    assert client.post(f"{path}/suggest", headers=headers, json=form).status_code == 502
    model.output = {
        "operation": "remove",
        "target_rule_id": current["rule_id"],
        "rule": None,
        "message": "Remove.",
    }
    assert client.post(f"{path}/suggest", headers=headers, json=form).json()["rules"] == []
    published = client.put(path, headers=headers, json={"expected_version": 0, "rules": updated})
    assert published.status_code == 200
    assert published.json()["version"] == 1
    assert client.post(f"{path}/suggest", headers=headers, json=form).status_code == 409


def test_deal_rules_are_versioned_isolated_and_applied_to_findings(tmp_path: Path) -> None:
    client, token, database = _setup(tmp_path, DealRole.REVIEWER)
    headers = _headers(token)
    path = "/pilot/deals/deal-a/rules"
    default = client.get(path, headers=headers).json()
    assert default["can_edit"] is True
    assert default["version"] == 0
    assert default["rules"][0]["conditions"][0]["threshold"] == "20"
    other = database.get_deal("deal-a")
    assert other is not None
    database.create_deal(replace(other, deal_id="deal-b"))

    custom = {
        "rule_id": "ebitda-check",
        "title": "EBITDA and net debt check",
        "severity": "high",
        "enabled": True,
        "match": "all",
        "conditions": [
            {"metric": "reported_ebitda", "operator": "gt", "threshold": "13"},
            {"metric": "adjusted_ebitda", "operator": "gte", "threshold": "15"},
        ],
    }
    updated_default = default["rules"][0]
    updated_default["conditions"][0]["threshold"] = "60"
    first = {"expected_version": 0, "rules": [updated_default, custom]}
    preview = client.post(f"{path}/preview", headers=headers, json=first).json()
    assert preview["run_id"] is None
    assert all(item["outcome"] == "unknown" for item in preview["proposed"])
    assert client.put(path, headers=headers, json=first).json()["version"] == 1
    assert client.put(path, headers=headers, json=first).status_code == 409
    assert database.deal_rule_policy("deal-b").version == 0
    assert client.get("/pilot/deals/deal-b/rules", headers=headers).status_code == 404

    run_path = "/pilot/deals/deal-a/runs"
    response = client.post(run_path, headers=headers, json=_DEMO_QUESTIONS)
    assert response.status_code == 201, response.text
    run = response.json()
    assert run["rule_policy"]["version"] == 1
    assert any(item["title"] == custom["title"] and item["evidence"] for item in run["findings"])
    assert all(item["title"] != "High customer concentration" for item in run["findings"])
    assert Decimal(run["financial"]["largest_customer_percent"]) == Decimal("42")
    decisions = [
        {
            "subject_type": "finding",
            "subject_id": item["finding_id"],
            "action": "approve_finding",
            "rationale": "Reviewed supporting evidence.",
        }
        for item in run["findings"]
    ] + [
        {
            "subject_type": "conflict",
            "subject_id": item["conflict_id"],
            "action": "resolve_conflict",
            "rationale": "Selected the direct evidence.",
            "preferred_source_id": item["observation_fact_ids"][0],
        }
        for item in run["conflicts"]
        if item["conflict_id"] in run["review_conflict_ids"]
    ]
    prior_run = f"{run_path}/{run['run_id']}"
    reviewed = client.post(
        f"{prior_run}/review",
        headers=headers,
        json={
            "rationale": "Completed review.",
            "decisions": decisions + _information_decisions(run),
        },
    )
    assert reviewed.status_code == 200, reviewed.text

    altered = {**custom, "enabled": False}
    second = {"expected_version": 1, "rules": [altered]}
    preview = client.post(f"{path}/preview", headers=headers, json=second).json()
    assert preview["run_id"] == run["run_id"]
    assert preview["proposed"][0]["outcome"] == "disabled"
    assert client.put(path, headers=headers, json=second).json()["version"] == 2
    latest = client.get(f"{run_path}/{run['run_id']}", headers=headers).json()
    assert latest["rule_policy"] == run["rule_policy"]
    assert latest["rule_results"] == run["rule_results"]
    report = client.get(f"{prior_run}/report", headers=headers).json()
    assert report["rule_policy"]["version"] == 1
    exported = client.get(f"{prior_run}/exports/workbook.xlsx", headers=headers)
    assert exported.status_code == 200
    workbook = load_workbook(BytesIO(exported.content))
    assert workbook["Deal Rules"]["A2"].value == 1
    rerun = client.post(run_path, headers=headers, json=_DEMO_QUESTIONS).json()
    assert rerun["rule_policy"]["version"] == 2
    assert all(item["title"] != custom["title"] for item in rerun["findings"])
    assert (
        len(
            [
                event
                for event in database.list_audit_events("deal-a")
                if event.action == "deal_rules.published"
            ]
        )
        == 2
    )


def test_deal_analyst_can_read_rules_but_cannot_publish(tmp_path: Path) -> None:
    client, token, _ = _setup(tmp_path, DealRole.ANALYST)
    headers = _headers(token)
    path = "/pilot/deals/deal-a/rules"
    assert client.get(path, headers=headers).json()["can_edit"] is False
    assert (
        client.put(path, headers=headers, json={"expected_version": 0, "rules": []}).status_code
        == 403
    )


def test_packaged_ui_is_served_with_accessible_sign_in(tmp_path: Path) -> None:
    client, _, _ = _setup(tmp_path, DealRole.REVIEWER)

    response = client.get("/")
    script = client.get("/assets/app.js")
    styles = client.get("/assets/styles.css")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"
    assert "DealLens" in response.text
    assert "Sign in to your deal workspace" in response.text
    assert script.status_code == 200
    assert "Evidence ID" in script.text
    assert "evidenceLocator" in script.text
    assert "/runs/latest" in script.text
    assert "Opening workspace" in script.text
    assert styles.status_code == 200


def test_runtime_bootstraps_configured_administrator(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "MADD_CHECKPOINT_KEY",
        "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",
    )
    monkeypatch.setenv(
        "MADD_DOCUMENT_KEY",
        "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",
    )
    monkeypatch.setenv("MADD_BOOTSTRAP_ADMIN_EMAIL", "pilot@example.com")
    monkeypatch.setenv("MADD_BOOTSTRAP_ADMIN_PASSWORD", "pilot password long enough")
    monkeypatch.setenv("MADD_BOOTSTRAP_ADMIN_NAME", "Pilot Reviewer")
    runtime = PilotApplicationRuntime(tmp_path / "pilot-data")
    try:
        response = TestClient(runtime.app).post(
            "/pilot/auth/login",
            json={
                "email": "pilot@example.com",
                "password": "pilot password long enough",
            },
        )
    finally:
        runtime.close()

    assert response.status_code == 200
    assert response.json()["user"]["is_pilot_admin"] is True


def test_uploaded_run_uses_only_workspace_evidence_and_releases_after_review(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    key = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="
    monkeypatch.setenv("MADD_CHECKPOINT_KEY", key)
    monkeypatch.setenv("MADD_DOCUMENT_KEY", key)
    monkeypatch.setenv("MADD_BOOTSTRAP_ADMIN_EMAIL", "upload-demo@example.com")
    monkeypatch.setenv("MADD_BOOTSTRAP_ADMIN_PASSWORD", "upload demo password long enough")
    runtime = PilotApplicationRuntime(tmp_path)
    try:
        client = TestClient(runtime.app)
        login = client.post(
            "/pilot/auth/login",
            json={
                "email": "upload-demo@example.com",
                "password": "upload demo password long enough",
            },
        )
        headers = _headers(str(login.json()["access_token"]))
        deal = {
            "name": "Maple acquisition",
            "target_name": "Maple Instruments",
            "buyer_name": "Evergreen Holdings",
            "transaction_type": "acquisition",
            "reporting_currency": "GBP",
            "as_of_date": "2026-06-30",
            "workstreams": ["financial", "commercial", "legal_contractual", "operational"],
        }
        deal_id = client.post("/pilot/deals", headers=headers, json=deal).json()["deal_id"]
        other_id = client.post(
            "/pilot/deals",
            headers=headers,
            json={**deal, "name": "Unrelated deal", "target_name": "Other Instruments"},
        ).json()["deal_id"]
        upload_headers = {
            **headers,
            "Content-Type": "text/plain",
            "X-Upload-Batch": "batch-uploaded",
        }

        def upload(workspace: str, name: str, content: bytes) -> str:
            result = client.post(
                f"/pilot/deals/{workspace}/documents",
                headers={**upload_headers, "X-Filename": name},
                content=content,
            )
            assert result.status_code == 201, result.text
            assert result.json()["status"] == "indexed"
            return str(result.json()["document_id"])

        upload(
            other_id,
            "audited_financial_statements_FY2025.txt",
            b"Audited financial statements\nEBITDA | FY2025 GBP 999 million",
        )
        run_path = f"/pilot/deals/{deal_id}/runs"
        questions = {
            "questions": [
                {"workstream": "legal_contractual", "text": "Does Spruce Shops require consent?"},
                {"workstream": "financial", "text": "What was FY2025 EBITDA?"},
                *[{"workstream": "operational", "text": f"🐙{index}"} for index in range(16)],
            ]
        }
        empty = client.post(f"{run_path}?source=uploaded", headers=headers, json=questions)
        assert empty.status_code == 409
        assert "Upload at least one" in empty.json()["detail"]

        financial_id = upload(
            deal_id,
            "audited_financial_statements_FY2025.txt",
            b"Audited financial statements\nRevenue | FY2025 GBP 80 million\n"
            b"EBITDA | FY2025 GBP 7.5 million",
        )
        legal_id = upload(
            deal_id,
            "spruce_customer_contract.txt",
            b"Customer agreement - Spruce Shops\n"
            b"Section 7 Change of control. Spruce Shops consent is required before a change of control.",
        )
        broken = client.post(
            f"/pilot/deals/{deal_id}/documents",
            headers={
                **upload_headers,
                "X-Filename": "unreadable_appendix.pdf",
                "Content-Type": "application/pdf",
            },
            content=b"%PDF-1.7\ntruncated appendix",
        )
        assert broken.status_code == 201 and broken.json()["status"] == "failed"
        invalid_payloads: tuple[object, ...] = (
            None,
            {"questions": []},
            {"questions": [{"workstream": "financial", "text": "  "}]},
            {"questions": [{"workstream": "tax", "text": "What taxes are outstanding?"}]},
        )
        for invalid in invalid_payloads:
            assert (
                client.post(
                    f"{run_path}?source=uploaded", headers=headers, json=invalid
                ).status_code
                == 422
            )
        response = client.post(f"{run_path}?source=uploaded", headers=headers, json=questions)
        assert response.status_code == 201, response.text
        run = response.json()
        assert run["source"] == "uploaded"
        assert run["document_count"] == 2
        assert {item["document_id"] for item in run["source_documents"]} == {financial_id, legal_id}
        assert run["review_required"] is True
        assert run["financial"]["reported_ebitda"] == "7.5"
        assert run["financial"]["adjusted_ebitda"] is None
        assert run["financial"]["normalized_nwc"] is None
        assert run["financial"]["adjusted_net_debt"] is None
        assert run["questions"] == questions["questions"]
        assert [item["text"] for item in run["question_results"]] == [
            item["text"] for item in questions["questions"]
        ]
        legal_result, financial_result, *unmatched = run["question_results"]
        assert any("Spruce Shops consent" in match["excerpt"] for match in legal_result["matches"])
        assert all(
            match["filename"] == "spruce_customer_contract.txt" for match in legal_result["matches"]
        )
        assert any("GBP 7.5 million" in match["excerpt"] for match in financial_result["matches"])
        assert all(not item["matches"] and item["warnings"] for item in unmatched)
        assert any(
            "Spruce Shops" in evidence["source_text"] and evidence["document_id"] == legal_id
            for finding in run["findings"]
            for evidence in finding["evidence"]
        )
        status_path = f"{run_path}/{run['run_id']}"
        assert client.get(f"{status_path}/report", headers=headers).status_code == 409
        reviewed = client.post(
            f"{status_path}/review",
            headers=headers,
            json={
                "rationale": "Review of the uploaded test case.",
                "decisions": [
                    {
                        "subject_type": "finding",
                        "subject_id": item["finding_id"],
                        "action": "approve_finding",
                        "rationale": "Verified the test source.",
                    }
                    for item in run["findings"]
                ]
                + _information_decisions(run),
            },
        )
        assert reviewed.status_code == 200, reviewed.text
        report = client.get(f"{status_path}/report", headers=headers)
        assert report.status_code == 200, report.text
        persisted = runtime.runs.state(deal_id=deal_id, run_id=run["run_id"])
        assert "uploaded data room" in persisted["report"].limitations[0]
        assert any(
            "unreadable_appendix.pdf" in item and "coverage" in item
            for item in report.json()["report"]["limitations"]
        )
        assert any("coverage is incomplete" in warning for warning in legal_result["warnings"])
        assert (
            client.get(status_path, headers=headers).json()["question_results"]
            == run["question_results"]
        )
        searched: list[str] = []
        retrieve = HybridDiligenceRetriever.retrieve

        def track_search(
            self: HybridDiligenceRetriever,
            query: str,
            *,
            filters: RetrievalFilters,
            top_k: int = 5,
            preferred_workstream: DiligenceWorkstream | None = None,
        ) -> RetrievalResponse:
            searched.append(query)
            return retrieve(
                self, query, filters=filters, top_k=top_k, preferred_workstream=preferred_workstream
            )

        monkeypatch.setattr(HybridDiligenceRetriever, "retrieve", track_search)
        submitted = {
            "questions": [
                questions["questions"][1],
                {"workstream": "operational", "text": "🐙"},
            ]
        }
        response = client.post(f"{run_path}?source=uploaded", headers=headers, json=submitted)
        assert response.status_code == 201, response.text
        rerun = response.json()
        assert searched == ["🐙"]
        assert rerun["rerun"]["previous_run_id"] == run["run_id"]
        assert rerun["rerun"]["reused_count"] == 1
        assert rerun["rerun"]["searched_count"] == 1
        assert len(rerun["rerun"]["removed_questions"]) == 17
        assert [match["excerpt"] for match in rerun["question_results"][0]["matches"]] == [
            match["excerpt"] for match in financial_result["matches"]
        ]
        assert any(
            item["change"] == "removed" and item["workstream"] == "legal_contractual"
            for item in rerun["rerun"]["finding_changes"]
        )
        assert all(item["workstream"] != "legal_contractual" for item in rerun["findings"])
        assert client.get(f"{status_path}/report", headers=headers).json() == report.json()

        searched.clear()
        upload(deal_id, "supplemental_notes.txt", b"Additional evidence for the same workspace.")
        refreshed = client.post(f"{run_path}?source=uploaded", headers=headers, json=submitted)
        assert refreshed.status_code == 201, refreshed.text
        assert searched == ["What was FY2025 EBITDA?", "🐙"]
        assert refreshed.json()["rerun"]["reused_count"] == 0
        assert refreshed.json()["carried_approvals"] == []
    finally:
        runtime.close()


def test_latest_run_is_rehydrated_after_application_restart(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "MADD_CHECKPOINT_KEY",
        "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",
    )
    monkeypatch.setenv(
        "MADD_DOCUMENT_KEY",
        "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",
    )
    monkeypatch.setenv("MADD_BOOTSTRAP_ADMIN_EMAIL", "pilot@example.com")
    monkeypatch.setenv("MADD_BOOTSTRAP_ADMIN_PASSWORD", "pilot password long enough")
    data_directory = tmp_path / "pilot-data"

    first_runtime = PilotApplicationRuntime(data_directory)
    try:
        first_client = TestClient(first_runtime.app)
        login = first_client.post(
            "/pilot/auth/login",
            json={"email": "pilot@example.com", "password": "pilot password long enough"},
        )
        headers = _headers(str(login.json()["access_token"]))
        created = first_client.post(
            "/pilot/deals",
            headers=headers,
            json={
                "name": "Project Northstar",
                "target_name": "SecureTech",
                "buyer_name": "Northstar Holdings",
                "transaction_type": "acquisition",
                "reporting_currency": "GBP",
                "as_of_date": "2026-06-30",
                "workstreams": [
                    "financial",
                    "commercial",
                    "legal_contractual",
                    "operational",
                ],
            },
        )
        deal_id = str(created.json()["deal_id"])
        paused = first_client.post(
            f"/pilot/deals/{deal_id}/runs", headers=headers, json=_DEMO_QUESTIONS
        )
        assert paused.status_code == 201
        run_id = str(paused.json()["run_id"])
    finally:
        first_runtime.close()

    second_runtime = PilotApplicationRuntime(data_directory)
    try:
        second_client = TestClient(second_runtime.app)
        login = second_client.post(
            "/pilot/auth/login",
            json={"email": "pilot@example.com", "password": "pilot password long enough"},
        )
        latest = second_client.get(
            f"/pilot/deals/{deal_id}/runs/latest",
            headers=_headers(str(login.json()["access_token"])),
        )
    finally:
        second_runtime.close()

    assert latest.status_code == 200
    assert latest.json()["run_id"] == run_id
    assert latest.json()["status"] == "review_required"
    assert latest.json()["finding_count"] == 14


def test_reviewer_can_run_review_and_retrieve_report_through_pilot_api(tmp_path: Path) -> None:
    client, token, database = _setup(tmp_path, DealRole.REVIEWER)
    headers = _headers(token)

    assert client.get("/pilot/deals/deal-a/runs/latest", headers=headers).status_code == 204

    started = client.post("/pilot/deals/deal-a/runs", headers=headers, json=_DEMO_QUESTIONS)
    assert started.status_code == 201
    paused = started.json()
    assert paused["status"] == "review_required"
    assert paused["document_count"] == 25
    assert paused["finding_count"] == 14
    assert paused["findings"]
    assert paused["financial"]["adjusted_ebitda"] == "15"
    latest = client.get("/pilot/deals/deal-a/runs/latest", headers=headers)
    assert latest.status_code == 200
    assert latest.json()["run_id"] == paused["run_id"]
    revenue_finding = next(
        item for item in paused["findings"] if item["title"] == "Material revenue discrepancy"
    )
    assert {item["evidence_id"] for item in revenue_finding["evidence"]} == {
        "ev-audited",
        "ev-deck",
        "ev-management",
        "ev-sales",
    }
    assert any("Revenue GBP 92.0m" in item["source_text"] for item in revenue_finding["evidence"])
    assert all("chunk_id" in item and "cell_range" in item for item in revenue_finding["evidence"])

    decisions = [
        {
            "subject_type": "finding",
            "subject_id": finding_id,
            "action": "approve_finding",
            "rationale": "Reviewed supporting evidence.",
        }
        for finding_id in [item["finding_id"] for item in paused["findings"]]
    ]
    for conflict in paused["conflicts"]:
        if conflict["conflict_id"] in paused["review_conflict_ids"]:
            decisions.append(
                {
                    "subject_type": "conflict",
                    "subject_id": conflict["conflict_id"],
                    "action": "resolve_conflict",
                    "rationale": "Selected direct source for presentation.",
                    "preferred_source_id": conflict["observation_fact_ids"][0],
                }
            )
    review_path = f"/pilot/deals/deal-a/runs/{paused['run_id']}/review"
    assert any(
        "change-of-control consent" in item["title"] for item in paused["review_information_items"]
    )
    incomplete = client.post(
        review_path,
        headers=headers,
        json={"rationale": "Findings and conflicts only.", "decisions": decisions},
    )
    assert incomplete.status_code == 400
    assert "blocking information" in incomplete.json()["detail"]
    decisions.extend(_information_decisions(paused))
    reviewed = client.post(
        review_path,
        headers=headers,
        json={"rationale": "Completed material review.", "decisions": decisions},
    )
    assert reviewed.status_code == 200
    assert reviewed.json()["report_available"] is True
    assert reviewed.json()["review_action_count"] == len(decisions)

    history = client.get(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/review-history",
        headers=headers,
    )
    assert history.status_code == 200
    events = history.json()["events"]
    assert history.json()["event_count"] == 1 + (2 * len(decisions))
    assert events[0]["event_type"] == "commented"
    assert {item["event_type"] for item in events} >= {
        "assigned",
        "approved",
        "conflict_resolved",
        "information_exception_accepted",
    }
    decided_finding_ids = {
        item["subject_id"]
        for item in events
        if item["subject_type"] == "finding" and item["event_type"] == "approved"
    }
    assert decided_finding_ids == {item["finding_id"] for item in paused["findings"]}

    report = client.get(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/report",
        headers=headers,
    )
    assert report.status_code == 200
    assert report.json()["report"]["target_name"] == "SecureTech"
    assert any("remains unverified" in line for line in report.json()["report"]["limitations"])

    record = database.get_run("deal-a", paused["run_id"])
    assert record is not None
    # Model the checkpoint getting ahead of the durable record after an interrupted write.
    database.save_run(replace(record, state={**record.state, "report_available": False}))
    path = f"/pilot/deals/deal-a/runs/{paused['run_id']}"
    assert client.get(path, headers=headers).json()["report_available"] is False
    for suffix in ("/report", "/exports/report.pdf", "/exports/workbook.xlsx"):
        assert client.get(f"{path}{suffix}", headers=headers).status_code == 409


def test_incident_mode_enforces_access_on_active_sessions_and_audits_reads(tmp_path: Path) -> None:
    client, token, database = _setup(tmp_path, DealRole.REVIEWER)
    reviewer = _headers(token)
    admin = _admin_headers(client)
    deal = "/pilot/deals/deal-a"
    run = client.post(deal + "/runs", headers=reviewer, json=_DEMO_QUESTIONS).json()
    path = f"{deal}/runs/{run['run_id']}"
    incident = {"mode": "pause_ai", "reference": "INC-100"}
    assert client.put(deal + "/incident", json=incident, headers=reviewer).status_code == 403
    assert client.put(deal + "/incident", json=incident, headers=admin).status_code == 200

    assert client.get(path, headers=reviewer).status_code == 200
    assert client.get(deal + "/ai-policy", headers=reviewer).json()["enabled"] is False
    assert client.get(deal + "/assistance", headers=reviewer).json()["configured"] is False
    assert client.post(path + "/questions/0/answer", headers=reviewer).status_code == 409
    finding_id = run["findings"][0]["finding_id"]
    assert (
        client.post(path + f"/ai-drafts/findings/{finding_id}", headers=reviewer).status_code == 409
    )

    previous = database.get_deal("deal-a")
    assert previous is not None
    database.create_deal(replace(previous, deal_id="deal-b"))
    assert client.get("/pilot/deals/deal-b/incident", headers=admin).json()["mode"] == "normal"

    incident["mode"] = "suspend_access"
    assert client.put(deal + "/incident", json=incident, headers=admin).status_code == 200
    assert client.get("/pilot/me", headers=reviewer).status_code == 200
    assert client.get("/pilot/deals", headers=reviewer).json() == []
    assert client.get(path, headers=reviewer).status_code == 404
    assert client.get(path + "/exports/report.pdf", headers=reviewer).status_code == 404
    assert client.get(path + "/exports/workbook.xlsx", headers=reviewer).status_code == 404
    assert client.get(deal + "/audit", headers=reviewer).status_code == 403
    assert client.post(path + "/questions/0/answer", headers=admin).status_code == 409

    first = client.get(deal + "/audit?limit=1", headers=admin).json()
    assert first["events"][0]["detail"] == {
        "from": "pause_ai",
        "to": "suspend_access",
        "reference": "INC-100",
    }
    older = client.get(f"{deal}/audit?before={first['next_before']}&limit=1", headers=admin).json()[
        "events"
    ][0]
    assert older["action"] == "run_evidence.viewed"
    assert older["actor_id"] == "user-member"
    assert older["detail"] == {}

    incident["mode"] = "normal"
    assert client.put(deal + "/incident", json=incident, headers=admin).status_code == 200
    assert client.get(path, headers=reviewer).status_code == 200


def test_deal_policy_can_require_evidence_before_release(tmp_path: Path) -> None:
    client, token, database = _setup(tmp_path, DealRole.REVIEWER)
    reviewer = _headers(token)
    admin = _admin_headers(client)
    deal = "/pilot/deals/deal-a"
    policy_path = f"{deal}/review-policy"
    assert client.get(policy_path, headers=reviewer).json() == {
        "layout": "demo_grouped",
        "allow_information_exceptions": True,
    }
    previous = database.get_deal("deal-a")
    assert previous is not None
    database.create_deal(replace(previous, deal_id="elsewhere"))
    assert client.get("/pilot/deals/elsewhere/review-policy", headers=reviewer).status_code == 404

    run = client.post(f"{deal}/runs", headers=reviewer, json=_DEMO_QUESTIONS).json()
    strict = {"layout": "individual", "allow_information_exceptions": False}
    assert client.put(policy_path, headers=reviewer, json=strict).status_code == 403
    assert client.put(policy_path, headers=admin, json=strict).json() == strict
    assert client.get(policy_path, headers=reviewer).json() == strict
    assert database.deal_review_policy("elsewhere").allow_information_exceptions

    path = f"{deal}/runs/{run['run_id']}"
    decisions = [
        {
            "subject_type": "finding",
            "subject_id": item["finding_id"],
            "action": "approve_finding",
            "rationale": "Reviewed the supporting sources.",
        }
        for item in run["findings"]
    ] + [
        {
            "subject_type": "conflict",
            "subject_id": item["conflict_id"],
            "action": "resolve_conflict",
            "preferred_source_id": item["observation_fact_ids"][0],
            "rationale": "Reviewed the conflicting sources.",
        }
        for item in run["conflicts"]
        if item["conflict_id"] in run["review_conflict_ids"]
    ]
    exceptions = _information_decisions(run)
    assert exceptions
    response = client.post(
        f"{path}/review",
        headers=reviewer,
        json={"rationale": "Release request", "decisions": decisions + exceptions},
    )
    assert response.status_code == 400
    assert "requires evidence before release" in response.json()["detail"]
    assert database.list_review_events("deal-a", run["run_id"]) == ()

    held = client.post(
        f"{path}/review",
        headers=reviewer,
        json={
            "rationale": "Request the missing evidence",
            "decisions": decisions
            + [{**exception, "action": "request_more_evidence"} for exception in exceptions],
        },
    )
    assert held.status_code == 200, held.text
    assert held.json()["status"] == "waiting_for_information"
    for endpoint in ("/report", "/exports/report.pdf", "/exports/workbook.xlsx"):
        assert client.get(path + endpoint, headers=reviewer).status_code == 409
    audited = {event.action: event.detail for event in database.list_audit_events("deal-a")}
    assert audited["deal_review_policy.updated"] == strict
    assert audited["review_submitted"]["deal_review_policy"] == strict


def test_review_rejects_partial_finding_disposition_without_history(tmp_path: Path) -> None:
    client, token, _ = _setup(tmp_path, DealRole.REVIEWER)
    headers = _headers(token)
    paused = client.post("/pilot/deals/deal-a/runs", headers=headers, json=_DEMO_QUESTIONS).json()

    response = client.post(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/review",
        headers=headers,
        json={
            "rationale": "Incomplete review should not release a report.",
            "decisions": [
                {
                    "subject_type": "finding",
                    "subject_id": paused["findings"][0]["finding_id"],
                    "action": "approve_finding",
                    "rationale": "Only one finding was reviewed.",
                }
            ],
        },
    )

    assert response.status_code == 400
    assert "every released finding" in response.json()["detail"]
    history = client.get(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/review-history",
        headers=headers,
    )
    assert history.json() == {"events": [], "event_count": 0}


def test_edit_reject_severity_and_information_request_events_are_retained(
    tmp_path: Path,
) -> None:
    client, token, _ = _setup(tmp_path, DealRole.REVIEWER)
    headers = _headers(token)
    paused = client.post("/pilot/deals/deal-a/runs", headers=headers, json=_DEMO_QUESTIONS).json()
    actions = [
        ("reject_finding", {}),
        ("change_severity", {"severity": "medium"}),
        ("mark_nonmaterial", {}),
        ("request_more_evidence", {}),
    ]
    decisions = []
    for index, finding in enumerate(paused["findings"]):
        action, extra = actions[index] if index < len(actions) else ("approve_finding", {})
        decisions.append(
            {
                "subject_type": "finding",
                "subject_id": finding["finding_id"],
                "action": action,
                "rationale": f"Reviewer disposition for finding {index + 1}.",
                **extra,
            }
        )
    for conflict in paused["conflicts"]:
        if conflict["conflict_id"] in paused["review_conflict_ids"]:
            decisions.append(
                {
                    "subject_type": "conflict",
                    "subject_id": conflict["conflict_id"],
                    "action": "resolve_conflict",
                    "rationale": "Selected the controlling source.",
                    "preferred_source_id": conflict["observation_fact_ids"][0],
                }
            )

    reviewed = client.post(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/review",
        headers=headers,
        json={
            "rationale": "Completed independent dispositions.",
            "decisions": decisions + _information_decisions(paused, action="request_more_evidence"),
        },
    )

    assert reviewed.status_code == 200
    assert reviewed.json()["status"] == "waiting_for_information"
    assert reviewed.json()["report_available"] is False
    assert reviewed.json()["findings"][0]["status"] == "closed"
    assert reviewed.json()["findings"][1]["severity"] == "medium"
    history = client.get(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/review-history",
        headers=headers,
    ).json()
    event_types = {item["event_type"] for item in history["events"]}
    assert event_types >= {
        "assigned",
        "commented",
        "rejected",
        "severity_changed",
        "edited",
        "information_requested",
        "conflict_resolved",
    }


def test_analyst_can_run_analysis_but_cannot_submit_review(tmp_path: Path) -> None:
    client, token, _ = _setup(tmp_path, DealRole.ANALYST)
    headers = _headers(token)
    started = client.post("/pilot/deals/deal-a/runs", headers=headers, json=_DEMO_QUESTIONS)
    run_id = str(started.json()["run_id"])

    review = client.post(
        f"/pilot/deals/deal-a/runs/{run_id}/review",
        headers=headers,
        json={
            "rationale": "Attempted review.",
            "decisions": [
                {
                    "subject_type": "finding",
                    "subject_id": started.json()["review_finding_ids"][0],
                    "action": "approve_finding",
                    "rationale": "Not authorized.",
                }
            ],
        },
    )

    assert review.status_code == 403


def test_controlled_ai_draft_requires_explicit_human_use_and_retains_provenance(
    tmp_path: Path,
) -> None:
    client, token, database = _setup(tmp_path, DealRole.REVIEWER)
    headers = _headers(token)
    paused = client.post("/pilot/deals/deal-a/runs", headers=headers, json=_DEMO_QUESTIONS).json()
    first_finding = paused["findings"][0]

    policy = client.get("/pilot/deals/deal-a/ai-policy", headers=headers)
    draft = client.post(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/ai-drafts/findings/{first_finding['finding_id']}",
        headers=headers,
    )

    assert policy.status_code == 200
    assert policy.json()["human_approval_required"] is True
    assert policy.json()["may_change_financials"] is False
    assert draft.status_code == 201
    draft_payload = draft.json()
    assert draft_payload["approval_required"] is True
    assert draft_payload["applied"] is False
    assert set(draft_payload["citation_ids"]) <= {
        item["evidence_id"] for item in first_finding["evidence"]
    }
    unchanged = client.get(f"/pilot/deals/deal-a/runs/{paused['run_id']}", headers=headers).json()
    assert unchanged["status"] == "review_required"
    assert unchanged["review_action_count"] == 0

    decisions = []
    for index, finding in enumerate(paused["findings"]):
        decision = {
            "subject_type": "finding",
            "subject_id": finding["finding_id"],
            "action": "approve_finding",
            "rationale": "Reviewed cited evidence independently.",
        }
        if index == 0:
            decision["rationale"] = draft_payload["narrative"]
            decision["ai_draft_id"] = draft_payload["draft_id"]
        decisions.append(decision)
    decisions.extend(
        {
            "subject_type": "conflict",
            "subject_id": conflict["conflict_id"],
            "action": "resolve_conflict",
            "rationale": "Selected the controlling source independently.",
            "preferred_source_id": conflict["observation_fact_ids"][0],
        }
        for conflict in paused["conflicts"]
        if conflict["conflict_id"] in paused["review_conflict_ids"]
    )
    reviewed = client.post(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/review",
        headers=headers,
        json={
            "rationale": "Completed human review after inspecting the optional draft.",
            "decisions": decisions + _information_decisions(paused),
        },
    )

    assert reviewed.status_code == 200
    history = client.get(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/review-history",
        headers=headers,
    ).json()["events"]
    assisted = next(
        item
        for item in history
        if item["subject_id"] == first_finding["finding_id"] and item["event_type"] == "approved"
    )
    assert assisted["metadata"]["ai_assisted"] is True
    assert assisted["metadata"]["ai_draft_id"] == draft_payload["draft_id"]
    artifacts = database.list_artifacts("deal-a", paused["run_id"])
    assert artifacts[0].payload["approval_status"] == "pending_human_review"
    audit_actions = [item.action for item in database.list_audit_events("deal-a")]
    assert "ai_draft_generated" in audit_actions
    review_audit = next(
        item for item in database.list_audit_events("deal-a") if item.action == "review_submitted"
    )
    assert review_audit.detail["ai_assisted_decision_count"] == 1


def test_ai_draft_from_another_finding_cannot_be_attached(tmp_path: Path) -> None:
    client, token, _ = _setup(tmp_path, DealRole.REVIEWER)
    headers = _headers(token)
    paused = client.post("/pilot/deals/deal-a/runs", headers=headers, json=_DEMO_QUESTIONS).json()
    draft = client.post(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/ai-drafts/findings/{paused['findings'][0]['finding_id']}",
        headers=headers,
    ).json()
    decisions = [
        {
            "subject_type": "finding",
            "subject_id": finding["finding_id"],
            "action": "approve_finding",
            "rationale": "Reviewed independently.",
            **({"ai_draft_id": draft["draft_id"]} if index == 1 else {}),
        }
        for index, finding in enumerate(paused["findings"])
    ]
    decisions.extend(
        {
            "subject_type": "conflict",
            "subject_id": conflict["conflict_id"],
            "action": "resolve_conflict",
            "rationale": "Selected controlling source.",
            "preferred_source_id": conflict["observation_fact_ids"][0],
        }
        for conflict in paused["conflicts"]
        if conflict["conflict_id"] in paused["review_conflict_ids"]
    )

    response = client.post(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/review",
        headers=headers,
        json={
            "rationale": "Attempted mismatched draft use.",
            "decisions": decisions + _information_decisions(paused),
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "policy_blocked"
    unchanged = client.get(f"/pilot/deals/deal-a/runs/{paused['run_id']}", headers=headers).json()
    assert unchanged["status"] == "review_required"


def test_released_report_and_workbook_exports_match_application_state(tmp_path: Path) -> None:
    client, token, database = _setup(tmp_path, DealRole.REVIEWER)
    headers = _headers(token)
    paused = client.post("/pilot/deals/deal-a/runs", headers=headers, json=_DEMO_QUESTIONS).json()
    decisions = [
        {
            "subject_type": "finding",
            "subject_id": finding["finding_id"],
            "action": "approve_finding",
            "rationale": f"Approved {finding['finding_id']} against cited evidence.",
        }
        for finding in paused["findings"]
    ]
    decisions.extend(
        {
            "subject_type": "conflict",
            "subject_id": conflict["conflict_id"],
            "action": "resolve_conflict",
            "rationale": "Selected the controlling direct source.",
            "preferred_source_id": conflict["observation_fact_ids"][0],
        }
        for conflict in paused["conflicts"]
        if conflict["conflict_id"] in paused["review_conflict_ids"]
    )
    reviewed = client.post(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/review",
        headers=headers,
        json={
            "rationale": "Completed export release review.",
            "decisions": decisions + _information_decisions(paused),
        },
    ).json()
    report_payload = client.get(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/report",
        headers=headers,
    ).json()["report"]

    pdf = client.get(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/exports/report.pdf",
        headers=headers,
    )
    workbook_response = client.get(
        f"/pilot/deals/deal-a/runs/{paused['run_id']}/exports/workbook.xlsx",
        headers=headers,
    )

    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["cache-control"] == "no-store"
    assert pdf.headers["x-content-type-options"] == "nosniff"
    assert pdf.headers["x-export-sha256"] == sha256(pdf.content).hexdigest()
    assert "SecureTech-reviewed-diligence-report.pdf" in pdf.headers["content-disposition"]
    with pymupdf.open(stream=pdf.content, filetype="pdf") as document:  # type: ignore[no-untyped-call]
        pdf_text = "\n".join(page.get_text() for page in document)
    assert "Reviewed M&A Due-Diligence Report" in pdf_text
    assert "Diligence-adjusted EBITDA" in pdf_text
    assert "GBP 15m" in pdf_text
    assert "Explicit limitations" in pdf_text
    assert report_payload["limitations"][0] in pdf_text

    assert workbook_response.status_code == 200
    assert workbook_response.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert (
        workbook_response.headers["x-export-sha256"]
        == sha256(workbook_response.content).hexdigest()
    )
    workbook = load_workbook(BytesIO(workbook_response.content), data_only=False)
    assert workbook.sheetnames == [
        "Read Me",
        "Findings Register",
        "Citations",
        "Financial Summary",
        "EBITDA Bridge",
        "Working Capital",
        "NWC Peg",
        "Customer Concentration",
        "Net Debt",
        "Revenue Reconciliation",
        "Review History",
        "Limitations",
    ]
    findings_sheet = workbook["Findings Register"]
    assert findings_sheet.max_row == reviewed["finding_count"] + 1
    finding_headers = [cell.value for cell in findings_sheet[1]]
    first_finding = dict(
        zip(finding_headers, [cell.value for cell in findings_sheet[2]], strict=True)
    )
    assert first_finding["Finding ID"] == reviewed["findings"][0]["finding_id"]
    assert first_finding["Severity"] == reviewed["findings"][0]["severity"]
    assert first_finding["Review status"] == reviewed["findings"][0]["analyst_review_status"]
    assert first_finding["Decision"] == "approved"
    summary = {
        row[0].value: row[1].value for row in workbook["Financial Summary"].iter_rows(min_row=2)
    }
    assert summary["Diligence-adjusted EBITDA"] == 15
    assert summary["Normalized NWC"] == float(reviewed["financial"]["normalized_nwc"])
    limitations = [row[1].value for row in workbook["Limitations"].iter_rows(min_row=2)]
    assert limitations == report_payload["limitations"]
    assert workbook["Review History"].max_row == 2 + (2 * reviewed["review_action_count"])
    audit = database.list_audit_events("deal-a")
    assert [event.action for event in audit[-2:]] == ["report_exported", "workbook_exported"]
    assert audit[-1].detail["sha256"] == workbook_response.headers["x-export-sha256"]
    assert "content" not in audit[-1].detail

    deal_path = "/pilot/deals/deal-a"
    run_path = f"{deal_path}/runs/{paused['run_id']}"
    admin = _admin_headers(client)
    assert (
        client.put(
            f"{deal_path}/memberships",
            headers=admin,
            json={"email": "member@example.com", "role": "viewer", "can_export": False},
        ).status_code
        == 200
    )
    assert client.get(f"{run_path}/report", headers=headers).status_code == 200
    assert (
        client.post(f"{deal_path}/runs", headers=headers, json=_DEMO_QUESTIONS).status_code == 404
    )
    for suffix in ("report.pdf", "workbook.xlsx"):
        assert client.get(f"{run_path}/exports/{suffix}", headers=headers).status_code == 403
    assert (
        client.put(
            f"{deal_path}/memberships",
            headers=admin,
            json={"user_id": "user-member", "role": "viewer", "can_export": True},
        ).status_code
        == 200
    )
    assert client.get(f"{run_path}/exports/report.pdf", headers=headers).status_code == 200
    assert client.delete(f"{deal_path}/memberships/user-member", headers=admin).status_code == 204
    assert client.get(f"{deal_path}/permissions", headers=headers).status_code == 404
    assert client.get(f"{run_path}/report", headers=headers).status_code == 404
    assert client.get(f"{run_path}/exports/report.pdf", headers=headers).status_code == 404


def test_exports_fail_closed_before_release_and_across_deals(tmp_path: Path) -> None:
    client, token, _ = _setup(tmp_path, DealRole.REVIEWER)
    headers = _headers(token)
    paused = client.post("/pilot/deals/deal-a/runs", headers=headers, json=_DEMO_QUESTIONS).json()
    path = f"/pilot/deals/deal-a/runs/{paused['run_id']}/exports/report.pdf"

    assert client.get(path, headers=headers).status_code == 409
    assert client.get(path).status_code == 401
    assert (
        client.get(
            f"/pilot/deals/deal-b/runs/{paused['run_id']}/exports/report.pdf",
            headers=headers,
        ).status_code
        == 404
    )
