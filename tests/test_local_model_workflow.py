from pathlib import Path

import pytest

from ma_due_diligence.api.local_models import LocalModels, ModelPreference, Ollama, QualifiedModel
from ma_due_diligence.api.model_assistance import (
    ModelAssistanceError,
    StructuredModelRequest,
    draft_evidence_selection,
)
from ma_due_diligence.api.pilot_rules import DealRulePolicyRequest
from ma_due_diligence.api.rule_intent import draft_explicit_rule


@pytest.fixture
def policy() -> DealRulePolicyRequest:
    return DealRulePolicyRequest.model_validate(
        {
            "expected_version": 3,
            "rules": [
                {
                    "rule_id": f"{party}-concentration",
                    "title": f"Largest {party} concentration",
                    "severity": severity,
                    "enabled": True,
                    "match": "all",
                    "conditions": [
                        {"metric": f"{party}_share", "operator": "gt", "threshold": cutoff}
                    ],
                }
                for party, severity, cutoff in (
                    ("customer", "high", 25),
                    ("supplier", "medium", 40),
                )
            ],
        }
    )


@pytest.mark.parametrize(
    ("instruction", "operation"),
    [
        (
            "Add a high-severity enabled rule called 'High adjusted debt' when adjusted net debt exceeds USD 75 million.",
            "add",
        ),
        (
            "Change the largest-customer rule's threshold from 25% to 35%. Preserve the other settings.",
            "update",
        ),
        ("Disable the supplier concentration rule and keep it available for later use.", "update"),
        ("Remove the customer concentration rule entirely.", "remove"),
        ("Flag a deal if its enterprise-value-to-EBITDA multiple exceeds 15x.", "clarify"),
        ("Raise the concentration threshold to 45%.", "clarify"),
        (
            "Add an enabled medium rule called 'Renewal and concentration'. Trigger only if customer concentration is at least 30% AND nearest customer contract expiry is at most 60 days.",
            "add",
        ),
        (
            "Add an enabled high rule called 'Debt or EBITDA'. Trigger if adjusted net debt exceeds USD 80 million OR diligence-adjusted EBITDA is below USD 20 million.",
            "add",
        ),
        ("Set the largest supplier spend concentration threshold to 125%.", "clarify"),
        (
            "Add an enabled high rule called 'Low working capital' where normalized working capital is at most USD 26,500,000.",
            "add",
        ),
        ("Raise customer concentration to 45%.", "update"),
        ("Change customer concentration from 99% to 45%.", "clarify"),
        ("Raise customer concentration to 10%.", "clarify"),
        (
            "Add a high rule called 'Wrong currency' when adjusted net debt exceeds EUR 75 million.",
            "clarify",
        ),
    ],
)
def test_explicit_rule_intent(
    policy: DealRulePolicyRequest,
    instruction: str,
    operation: str,
) -> None:
    before = policy.model_dump(mode="json")["rules"]
    result = draft_explicit_rule(instruction, policy, "USD")
    assert result["operation"] == operation, result
    if operation == "clarify":
        assert result["rules"] == before


def test_only_the_requested_threshold_changes(policy: DealRulePolicyRequest) -> None:
    before = policy.model_dump(mode="json")["rules"]
    before[0]["conditions"][0]["threshold"] = "45"
    assert (
        draft_explicit_rule("Raise customer concentration to 45%.", policy, "USD")["rules"]
        == before
    )


def test_compound_rule_preserves_logic_and_converts_amounts(policy: DealRulePolicyRequest) -> None:
    original = policy.model_dump(mode="json")["rules"]
    result = draft_explicit_rule(
        "Add an enabled high rule called 'Review funding'. Trigger if "
        "adjusted net debt exceeds USD 81,500,000 OR normalized working capital is below USD 19 million.",
        policy,
        "USD",
    )
    assert result["operation"] == "add"
    rules = DealRulePolicyRequest.model_validate({"expected_version": 3, "rules": result["rules"]})
    assert rules.model_dump(mode="json")["rules"][:-1] == original
    created = rules.rules[-1]
    assert created.match.value == "any"
    assert [
        (item.metric.value, item.operator.value, str(item.threshold)) for item in created.conditions
    ] == [
        ("adjusted_net_debt", "gt", "81.5"),
        ("normalized_nwc", "lt", "19"),
    ]


class FixedAnswer:
    def __init__(self, output: object) -> None:
        self.output = output

    def generate(self, request: StructuredModelRequest) -> object:
        assert request.task == "question_answer"
        return self.output


def test_extractive_answer_and_invalid_selection() -> None:
    evidence = {
        "E1": {"filename": "fixture", "locator": "p.1", "excerpt": "Q2 revenue was USD 7m."}
    }
    answer = draft_evidence_selection(
        FixedAnswer({"status": "answered", "selections": ["E1.1"]}), "Q2 revenue?", evidence
    )
    assert answer == {
        "status": "answered",
        "points": [
            {
                "text": "Q2 revenue was USD 7m.",
                "citations": [
                    {
                        "source_id": "E1",
                        "filename": "fixture",
                        "locator": "p.1",
                        "quote": "Q2 revenue was USD 7m.",
                    }
                ],
            }
        ],
    }
    for status, ids in (
        ("answered", ["E2.1"]),
        ("insufficient", ["E1.1"]),
        ("conflicting", ["E1.1"]),
    ):
        with pytest.raises(ModelAssistanceError):
            draft_evidence_selection(
                FixedAnswer({"status": status, "selections": ids}), "Q2?", evidence
            )


@pytest.mark.parametrize(
    ("question", "excerpts", "expected"),
    [
        (
            "Has Apex Retail given consent to the change of control?",
            {
                "master.txt": "Section 7. Apex Retail consent is required before a change of control."
            },
            "insufficient",
        ),
        (
            "What does Section 7 say about change of control?",
            {
                "master.txt": "Section 7. Apex Retail consent is required before a change of control.",
                "amendment.txt": "Signed Amendment 1 replaces Section 7. Apex Retail does not require consent for a change of control.",
            },
            "review_required",
        ),
        (
            "What was FY2025 reported EBITDA?",
            {
                "management.txt": "FY2025 reported EBITDA: USD 14 million.",
                "board.txt": "FY2025 reported EBITDA: USD 11 million.",
            },
            "conflicting",
        ),
    ],
)
def test_stress_answer_checks_material_evidence_before_using_model_selection(
    question: str, excerpts: dict[str, str], expected: str
) -> None:
    evidence = {
        f"S{index}": {"filename": filename, "locator": "p.1", "excerpt": excerpt}
        for index, (filename, excerpt) in enumerate(excerpts.items(), 1)
    }
    answer = draft_evidence_selection(
        FixedAnswer({"status": "answered", "selections": ["S1.1"]}), question, evidence
    )
    assert answer["status"] == expected
    points = answer["points"]
    assert isinstance(points, list)
    assert len(points) == (0 if expected == "insufficient" else 2)


def test_financial_stress_does_not_confuse_period_basis_or_scale() -> None:
    excerpts = {
        "S1": {
            "filename": "reported.txt",
            "locator": "1",
            "excerpt": "FY2025 reported EBITDA: USD 14 million.",
        },
        "S2": {
            "filename": "forecast.txt",
            "locator": "1",
            "excerpt": "FY2025 forecast EBITDA: USD 17 million.",
        },
        "S3": {
            "filename": "prior.txt",
            "locator": "1",
            "excerpt": "FY2024 reported EBITDA: USD 11 million.",
        },
        "S4": {
            "filename": "equivalent.txt",
            "locator": "1",
            "excerpt": "FY2025 reported EBITDA: USD 14,000 thousand.",
        },
    }
    answer = draft_evidence_selection(
        FixedAnswer({"status": "answered", "selections": ["S1.1"]}),
        "What was FY2025 reported EBITDA?",
        excerpts,
    )
    assert answer["status"] == "answered"


def test_draft_consent_letter_does_not_verify_execution() -> None:
    result = draft_evidence_selection(
        FixedAnswer({"status": "answered", "selections": ["S1.1"]}),
        "Has Apex Retail given consent?",
        {
            "S1": {
                "filename": "draft_consent.txt",
                "locator": "1",
                "excerpt": "Apex Retail hereby consents.",
            }
        },
    )
    assert result["status"] == "insufficient"


def test_actual_consent_answer_admits_direct_evidence() -> None:
    result = draft_evidence_selection(
        FixedAnswer({"status": "answered", "selections": ["S2.1"]}),
        "Has Apex Retail given consent?",
        {
            "S1": {"filename": "clause.txt", "locator": "7", "excerpt": "Consent is required."},
            "S2": {
                "filename": "letter.txt",
                "locator": "1",
                "excerpt": "Apex Retail hereby consents to the change of control.",
            },
        },
    )
    assert result["status"] == "answered"


class TestRuntime(Ollama):
    __test__ = False

    def __init__(self) -> None:
        super().__init__("http://127.0.0.1:11434")
        self.tags = {"local:a": "a" * 64, "local:b": "b" * 64}
        self.fail = False
        self.loaded: list[dict[str, object]] = []

    def installed(self) -> dict[str, str]:
        if self.fail:
            raise OSError("unavailable")
        return self.tags

    def request(
        self, path: str, body: dict[str, object] | None = None, *, timeout: int = 3
    ) -> dict[str, object]:
        if path == "/api/ps":
            return {"models": self.loaded}
        assert path == "/api/chat"
        return {"done_reason": "stop", "message": {"content": '{"source":"A1"}'}}


def test_compound_contract_question_cites_requirement_and_execution() -> None:
    evidence = {
        "S1": {
            "filename": "agreement.txt",
            "locator": "7",
            "excerpt": "Section 7. Consent is required before a change of control.",
        },
        "S2": {
            "filename": "signed-consent.txt",
            "locator": "1",
            "excerpt": "The customer hereby consents under Section 7.",
        },
    }
    question = "What does Section 7 require, and has consent been granted?"
    answer = draft_evidence_selection(FixedAnswer(None), question, evidence)
    assert answer["status"] == "answered"
    assert answer["method"] == "evidence_check"
    points = answer["points"]
    assert isinstance(points, list)
    assert [item["text"] for item in points] == [row["excerpt"] for row in evidence.values()]
    assert (
        draft_evidence_selection(FixedAnswer(None), question, {"S2": evidence["S2"]})["status"]
        == "insufficient"
    )
    evidence["S3"] = {
        "filename": "second-version.txt",
        "locator": "7",
        "excerpt": "Section 7. Consent is not required for a change of control.",
    }
    assert (
        draft_evidence_selection(FixedAnswer(None), question, evidence)["status"]
        == "review_required"
    )


def test_compound_ebitda_answer_includes_reported_amount_item_and_units() -> None:
    evidence = {
        f"S{i}": {"filename": "adjustments.md", "locator": str(i), "excerpt": line}
        for i, line in enumerate(
            (
                "FY2025 reported EBITDA was USD 14.00 million.",
                "Section: FY2025 EBITDA adjustments\n| Item | Add-back (USD m) | Assessment |",
                "Section: FY2025 EBITDA adjustments\n| Migration cost | 1.00 | Accepted |",
                "Section: FY2025 EBITDA adjustments\n| Rent | 2.00 | Rejected |",
            ),
            1,
        )
    }
    answer = draft_evidence_selection(
        FixedAnswer(None),
        "What was FY2025 reported EBITDA and what adjustment did diligence accept?",
        evidence,
    )
    assert answer["status"] == "answered"
    assert answer["method"] == "evidence_check"
    points = answer["points"]
    assert isinstance(points, list)
    assert [item["text"] for item in points] == [
        evidence[key]["excerpt"] for key in ("S1", "S2", "S3")
    ]
    assert (
        draft_evidence_selection(
            FixedAnswer(None),
            "What was FY2025 reported EBITDA and what adjustment did diligence accept?",
            {key: row for key, row in evidence.items() if key != "S2"},
        )["status"]
        == "insufficient"
    )


def test_question_about_named_report_uses_only_that_report() -> None:
    evidence = {
        "S1": {"filename": "management.txt", "locator": "1", "excerpt": "No concentration issue."},
        "S2": {
            "filename": "03_customer_sales_report_FY2025.md",
            "locator": "2",
            "excerpt": "Largest customer accounts for 35% of FY2025 revenue.",
        },
    }

    class ReportOnly:
        def generate(self, request: StructuredModelRequest) -> object:
            assert request.context["passages"] == {"S2.1": evidence["S2"]["excerpt"]}
            return {"status": "answered", "selections": ["S2.1"]}

    question = "What does the customer sales report say about concentration?"
    assert draft_evidence_selection(ReportOnly(), question, evidence)["status"] == "answered"
    assert (
        draft_evidence_selection(FixedAnswer(None), question, {"S1": evidence["S1"]})["status"]
        == "insufficient"
    )


def test_contract_question_keeps_related_continuity_evidence() -> None:
    evidence = {
        "S1": {
            "filename": "orion_supplier_contract.txt",
            "locator": "7",
            "excerpt": "Orion supplies a sole-source alloy.",
        },
        "S2": {
            "filename": "supplier_continuity_plan.txt",
            "locator": "1",
            "excerpt": "A signed contingency plan provides backup inventory.",
        },
    }
    answer = draft_evidence_selection(
        FixedAnswer({"status": "answered", "selections": ["S1.1", "S2.1"]}),
        "What does the Orion supplier contract say about continuity?",
        evidence,
    )
    assert answer["status"] == "answered"


def test_picker_checks_build_memory_and_persists_per_user(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ma_due_diligence.api.local_models.available_ram_mib", lambda: 4096)
    qualified = tuple(
        QualifiedModel(
            name=f"local:{name}",
            digest=name * 64,
            minimum_ram_mib=2048,
            qualification="Fixture",
        )
        for name in ("a", "b")
    )
    approved = frozenset((row.name, row.digest) for row in qualified)
    runtime = TestRuntime()
    database = tmp_path / "models.sqlite3"
    settings = LocalModels(runtime, database, qualified)
    assert settings.resolve("first", frozenset())[0] is None
    assert settings.resolve("first", frozenset({("local:b", "b" * 64)}))[1]["selected"] == "local:b"
    assert settings.resolve("first", approved)[1]["selected"] == "local:a"
    settings.save("first", ModelPreference(mode="manual", name="local:b"))
    restarted = LocalModels(runtime, database, qualified)
    assert restarted.resolve("first", approved)[1]["selected"] == "local:b"
    assert restarted.resolve("second", approved)[1]["selected"] == "local:a"
    runtime.tags["local:b"] = "c" * 64
    assert restarted.resolve("first", approved)[0] is None
    assert restarted.resolve("second", approved)[0] is not None
    monkeypatch.setattr("ma_due_diligence.api.local_models.available_ram_mib", lambda: 800)
    assert restarted.resolve("second", approved)[0] is None
    runtime.loaded = [{"name": "local:a", "digest": "a" * 64, "context_length": 4096}]
    assert restarted.resolve("second", approved)[1]["selected"] == "local:a"
    runtime.loaded[0]["context_length"] = 2048
    assert restarted.resolve("second", approved)[0] is None
    runtime.fail = True
    assert "unavailable" in str(restarted.resolve("second", approved)[1]["reason"])
    with pytest.raises(ValueError, match="loopback"):
        Ollama("https://external.example")


@pytest.mark.parametrize(
    ("question", "record"),
    [
        ("Is there an agreed normalized working-capital peg?", "peg schedule"),
        ("Who is on the incident-response roster?", "staffing roster"),
    ],
)
def test_insufficient_draft_explains_which_record_to_request(question: str, record: str) -> None:
    answer = draft_evidence_selection(
        FixedAnswer({"status": "insufficient", "selections": []}),
        question,
        {
            "S1": {
                "filename": "profile.txt",
                "locator": "1",
                "excerpt": "The company posted updates.",
            }
        },
    )
    assert answer["status"] == "insufficient"
    assert answer["points"] == []
    assert record in str(answer["reason"])


def test_question_draft_excludes_different_fiscal_periods() -> None:
    class CheckPeriodSelection:
        def generate(self, request: StructuredModelRequest) -> object:
            assert request.context["passages"] == {
                "S2.1": "The quarterly customer count was 851.",
                "S3.1": "Q3 FY2024 customer count increased 97 year over year.",
            }
            return {"status": "answered", "selections": ["S2.1", "S3.1"]}

    answer = draft_evidence_selection(
        CheckPeriodSelection(),
        "What was the customer count and year-over-year change in Q3 FY2024?",
        {
            "S1": {
                "filename": "results_FY2023.html",
                "locator": "1",
                "excerpt": "The customer count was 790.",
            },
            "S2": {
                "filename": "results_FY2024_Q3.html",
                "locator": "1",
                "excerpt": "The quarterly customer count was 851.",
            },
            "S3": {
                "filename": "results_FY2025_Q3.html",
                "locator": "2",
                "excerpt": "Q3 FY2024 customer count increased 97 year over year.",
            },
            "S4": {
                "filename": "results_FY2024_Q4.html",
                "locator": "1",
                "excerpt": "The quarterly customer count was 907.",
            },
        },
    )
    assert answer["status"] == "answered"
