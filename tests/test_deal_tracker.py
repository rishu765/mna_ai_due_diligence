from __future__ import annotations

import sqlite3
from base64 import urlsafe_b64encode
from io import BytesIO
from pathlib import Path
from secrets import token_bytes
from typing import Any

import pymupdf
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pytest import MonkeyPatch

from ma_due_diligence.api.pilot_runtime import PilotApplicationRuntime

_PASSWORD = "Synthetic tracker test password"
_DEAL = {
    "name": "Project Northstar",
    "target_name": "SecureTech",
    "buyer_name": "Northstar Holdings",
    "transaction_type": "acquisition",
    "reporting_currency": "USD",
    "as_of_date": "2026-06-30",
    "workstreams": ["legal_contractual"],
}
_QUESTIONS = {
    "questions": [
        {
            "workstream": "legal_contractual",
            "text": "What does Section 7 of the Apex Retail agreement require, and has Apex given consent?",
        }
    ],
}
_CONSENT = "26_apex_signed_consent.txt"


def test_apex_tracker_distinguishes_response_review_and_deal_decision(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    for purpose in ("DOCUMENT", "CHECKPOINT"):
        monkeypatch.setenv(f"MADD_{purpose}_KEY", urlsafe_b64encode(token_bytes(32)).decode())
    monkeypatch.setenv("MADD_AI_MODE", "disabled")
    monkeypatch.setenv("MADD_BOOTSTRAP_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("MADD_BOOTSTRAP_ADMIN_PASSWORD", _PASSWORD)
    runtime = PilotApplicationRuntime(tmp_path)
    try:
        with TestClient(runtime.app) as client:
            _exercise(client, runtime)
    finally:
        runtime.close()


def _exercise(client: TestClient, runtime: PilotApplicationRuntime) -> None:
    def checked(response: Any, code: int) -> Any:
        assert response.status_code == code, response.text
        return response.json()

    def login(name: str) -> dict[str, str]:
        session = checked(
            client.post(
                "/pilot/auth/login",
                json={
                    "email": f"{name}@example.com",
                    "password": _PASSWORD,
                },
            ),
            200,
        )
        return {"Authorization": f"Bearer {session['access_token']}"}

    members = {
        role: runtime.auth.provision_user(
            email=f"{role}@example.com",
            display_name=role.title(),
            password=_PASSWORD,
        )
        for role in ("analyst", "reviewer", "viewer", "outsider")
    }
    admin = login("admin")
    analyst, reviewer, viewer, outsider = (login(role) for role in members)
    deal = checked(client.post("/pilot/deals", headers=admin, json=_DEAL), 201)
    other = checked(
        client.post("/pilot/deals", headers=admin, json={**_DEAL, "name": "Other"}), 201
    )
    path = f"/pilot/deals/{deal['deal_id']}"
    tracker = path + "/tracker"
    for role in ("analyst", "reviewer", "viewer"):
        checked(
            client.put(
                path + "/memberships",
                headers=admin,
                json={
                    "user_id": members[role].user_id,
                    "role": role,
                    "can_export": role == "reviewer",
                },
            ),
            200,
        )
    checked(
        client.put(
            path + "/review-policy",
            headers=admin,
            json={
                "layout": "individual",
                "allow_information_exceptions": False,
            },
        ),
        200,
    )

    def upload(url: str, name: str, content: bytes, headers: dict[str, str]) -> Any:
        item = checked(
            client.post(
                url + "/documents",
                headers={
                    **headers,
                    "X-Filename": name,
                    "X-Upload-Batch": "apex-test",
                    "Content-Type": "text/plain",
                },
                content=content,
            ),
            201,
        )
        assert item["status"] == "indexed"
        return item

    def run() -> Any:
        return checked(
            client.post(path + "/runs?source=uploaded", headers=analyst, json=_QUESTIONS), 201
        )

    def review(run: Any, document_id: str | None = None) -> Any:
        decisions = [
            {
                "subject_type": "finding",
                "subject_id": item["finding_id"],
                "action": "approve_finding",
                "rationale": "Verified the cited Apex Retail clause.",
            }
            for item in run["findings"]
        ]
        for item in run["review_information_items"]:
            decision = {
                "subject_type": "missing_information",
                "subject_id": item["item_id"],
                "action": "request_more_evidence",
                "rationale": "Executed consent is required.",
            }
            if document_id:
                decision.update(
                    action="confirm_information_evidence",
                    preferred_source_id=document_id,
                    rationale="Reviewed the signed Apex Retail consent.",
                )
            decisions.append(decision)
        return checked(
            client.post(
                f"{path}/runs/{run['run_id']}/review",
                headers=reviewer,
                json={
                    "decisions": decisions,
                    "rationale": "Reviewed the Northstar legal evidence.",
                },
            ),
            200,
        )

    upload(
        path,
        "apex_customer_contract.txt",
        b"Customer Agreement - Apex Retail\nSection 7 Change of Control. Apex consent is required before a change of control. Apex may terminate following an unapproved change of control.\n",
        analyst,
    )
    first = run()
    brief_path = path + "/brief"
    checked(client.get(brief_path, headers=outsider), 404)
    first_brief = checked(client.get(brief_path, headers=viewer), 200)
    assert first_brief["run_id"] == first["run_id"] and first_brief["comparison"] is None
    assert not first_brief["report_available"]
    assert any(item["status"] == "unassigned" for item in first_brief["open_requests"])
    assert all(item["review_status"] == "pending_review" for item in first_brief["findings"])
    item = next(
        row for row in first["review_information_items"] if "consent" in row["title"].lower()
    )
    owner = members["analyst"].user_id
    request_data = {
        "source_run_id": first["run_id"],
        "source_item_id": item["item_id"],
        "owner_id": owner,
        "due_date": "2026-06-30",
    }
    checked(client.get(tracker, headers=outsider), 404)
    checked(client.post(tracker + "/requests", headers=viewer, json=request_data), 403)
    checked(
        client.post(
            tracker + "/requests",
            headers=analyst,
            json={
                **request_data,
                "owner_id": members["outsider"].user_id,
            },
        ),
        400,
    )
    created = checked(client.post(tracker + "/requests", headers=analyst, json=request_data), 201)
    assert created["status"] == "open" and created["owner_name"] == "Analyst"
    checked(client.post(tracker + "/requests", headers=analyst, json=request_data), 409)
    request_url = f"{tracker}/requests/{created['id']}"
    open_requests = checked(client.get(brief_path, headers=viewer), 200)["open_requests"]
    assert [row["id"] for row in open_requests if "consent" in row["title"].lower()] == [
        created["id"]
    ]
    assert open_requests[0]["owner_name"] == "Analyst"
    assert review(first)["status"] == "waiting_for_information"

    outside_document = upload(
        f"/pilot/deals/{other['deal_id']}", "unrelated.txt", b"Other deal file.", admin
    )
    signed = upload(
        path,
        _CONSENT,
        b"Executed Apex Retail consent\nApex Retail hereby consents under Section 7 to Northstar Holdings acquiring SecureTech.\nSigned by Apex Retail authorized signatory.\n",
        analyst,
    )
    edit = {
        "version": 1,
        "owner_id": owner,
        "due_date": "2026-06-30",
        "status": "response_received",
        "response": "The seller sent the executed consent.",
        "document_id": signed["document_id"],
        "rationale": "Evidence received from the synthetic seller.",
    }
    checked(
        client.put(
            request_url,
            headers=analyst,
            json={
                **edit,
                "document_id": outside_document["document_id"],
            },
        ),
        400,
    )
    tracked = checked(client.put(request_url, headers=analyst, json=edit), 200)
    assert tracked["status"] == "response_received" and not tracked["review_event_id"]
    checked(client.put(request_url, headers=analyst, json=edit), 409)
    second = run()
    later_brief = checked(client.get(brief_path, headers=viewer), 200)
    assert later_brief["comparison"]["previous_run_id"] == first["run_id"]
    assert _CONSENT in later_brief["comparison"]["added_documents"]
    assert later_brief["open_requests"][0]["status"] == "response_received"
    first_run = f"{path}/runs/{first['run_id']}"
    second_run = f"{path}/runs/{second['run_id']}"
    close_request = {
        **edit,
        "version": 2,
        "status": "resolved",
        "review_run_id": second["run_id"],
        "rationale": "Verified the signed consent.",
    }
    checked(client.put(request_url, headers=analyst, json=close_request), 403)
    checked(client.put(request_url, headers=reviewer, json=close_request), 400)
    assert client.get(second_run + "/exports/report.pdf", headers=reviewer).status_code == 409
    finding = next(row for row in second["findings"] if "consent" in row["title"].lower())
    impact_data = {
        "source_run_id": second["run_id"],
        "finding_id": finding["finding_id"],
        "request_id": created["id"],
        "owner_id": owner,
        "category": "closing_action",
        "status": "proposed",
        "action": "Have counsel verify the consent covers this transaction.",
        "rationale": "The signed agreement requires Apex Retail consent under Section 7.",
    }
    checked(client.post(tracker + "/impacts", headers=analyst, json=impact_data), 403)
    checked(client.post(tracker + "/impacts", headers=reviewer, json=impact_data), 400)

    assert review(second, signed["document_id"])["report_available"]
    resolved = checked(client.put(request_url, headers=reviewer, json=close_request), 200)
    assert resolved["status"] == "resolved" and resolved["review_event_id"]
    impact = checked(client.post(tracker + "/impacts", headers=reviewer, json=impact_data), 201)
    assert (
        impact["evidence_ids"]
        and impact["approval_event_id"]
        and impact["request_id"] == created["id"]
    )
    impact_url = f"{tracker}/impacts/{impact['id']}"
    update = {
        key: value
        for key, value in impact_data.items()
        if key not in {"finding_id", "source_run_id"}
    }
    decision = checked(
        client.put(
            impact_url,
            headers=reviewer,
            json={
                **update,
                "version": 1,
                "status": "decided",
                "action": "Record the signed consent on the closing checklist.",
            },
        ),
        200,
    )
    assert decision["status"] == "decided" and decision["finding_id"] == finding["finding_id"]
    release_brief = checked(client.get(brief_path, headers=viewer), 200)
    assert release_brief["report_available"]
    assert not release_brief["open_requests"]
    assert release_brief["agreed_actions"][0]["owner_name"] == "Analyst"
    assert release_brief["agreed_actions"][0]["approval_event_id"] == impact["approval_event_id"]
    assert release_brief["comparison"]["tracker_updates"]
    assert any(
        row["review_status"] == "approved" and row["citations"] for row in release_brief["findings"]
    )
    assert [
        item["status"]
        for item in checked(client.get(request_url + "/history", headers=viewer), 200)["revisions"]
    ] == [
        "resolved",
        "response_received",
        "open",
    ]
    assert (
        len(checked(client.get(impact_url + "/history", headers=reviewer), 200)["revisions"]) == 2
    )
    assert client.get(first_run + "/exports/report.pdf", headers=reviewer).status_code == 409
    pdf = client.get(second_run + "/exports/report.pdf", headers=reviewer)
    assert pdf.status_code == 200
    with pymupdf.open(stream=pdf.content, filetype="pdf") as pages:  # type: ignore[no-untyped-call]
        assert _CONSENT in " ".join(page.get_text() for page in pages)
    workbook = client.get(second_run + "/exports/workbook.xlsx", headers=reviewer)
    assert workbook.status_code == 200
    with BytesIO(workbook.content) as stream:
        book = load_workbook(stream, read_only=True)
        try:
            assert any(
                _CONSENT in str(value) for row in book["Review History"].values for value in row
            )
        finally:
            book.close()
    with sqlite3.connect(runtime.database.path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM pilot_tracker_revisions WHERE typeof(payload_json) = 'blob'"
        ).fetchone() == (5,)
    assert (
        sum(
            event.action.startswith("tracker_")
            for event in runtime.database.list_audit_events(deal["deal_id"])
        )
        == 5
    )
    onboard = {
        "email": "pilot-new-analyst@example.com",
        "display_name": "Pilot Analyst",
        "role": "analyst",
        "can_export": False,
    }
    checked(client.post(path + "/memberships", headers=analyst, json=onboard), 403)
    enrollment = client.post(path + "/memberships", headers=admin, json=onboard)
    created_user = checked(enrollment, 201)
    assert enrollment.headers["cache-control"] == "no-store"
    checked(client.post(path + "/memberships", headers=admin, json=onboard), 409)
    login_response = checked(
        client.post(
            "/pilot/auth/login",
            json={
                "email": onboard["email"],
                "password": created_user["initial_password"],
            },
        ),
        200,
    )
    admitted = {"Authorization": f"Bearer {login_response['access_token']}"}
    checked(client.get(brief_path, headers=admitted), 200)
    checked(client.get(f"/pilot/deals/{other['deal_id']}/brief", headers=admitted), 404)
    assert (
        client.delete(f"{path}/memberships/{created_user['user_id']}", headers=admin).status_code
        == 204
    )
    checked(client.get(brief_path, headers=admitted), 404)
    member_events = runtime.database.list_audit_events(deal["deal_id"])
    assert {"deal_member.provisioned", "deal_member.revoked"} <= {
        item.action for item in member_events if item.object_id == created_user["user_id"]
    }
    assert all(created_user["initial_password"] not in str(item.detail) for item in member_events)
