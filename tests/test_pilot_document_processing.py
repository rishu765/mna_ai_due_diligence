from __future__ import annotations

import errno
import os
from contextlib import suppress
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import gettempdir

import pymupdf
import pytest
from fastapi.testclient import TestClient

from ma_due_diligence.api.intake import IntakeUnavailable
from ma_due_diligence.api.pilot_app import PilotApiContext, create_pilot_app
from ma_due_diligence.api.pilot_documents import (
    PilotDocumentProcessingService,
    UploadPolicy,
    UploadRejectedError,
)
from ma_due_diligence.persistence import (
    EncryptedLocalDocumentStore,
    PilotDatabase,
    PilotDealRecord,
    PilotDocumentService,
    StoredDocumentStatus,
)
from ma_due_diligence.security import DealRole
from ma_due_diligence.security.service import PilotAuthService
from ma_due_diligence.specialists.fixtures import create_specialist_fixture_vdr
from ma_due_diligence.vdr import VdrIngestionPipeline
from ma_due_diligence.vdr.ingestion import manifest_from_json

_NOW = datetime(2026, 10, 25, 12, 0, tzinfo=UTC)
_EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!"


def _deal(deal_id: str = "deal-a") -> PilotDealRecord:
    return PilotDealRecord(
        deal_id=deal_id,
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


def _services(
    tmp_path: Path,
    *,
    policy: UploadPolicy | None = None,
) -> tuple[PilotDatabase, PilotDocumentProcessingService]:
    database = PilotDatabase(tmp_path / "pilot.sqlite3")
    database.initialize()
    database.create_deal(_deal())
    store = EncryptedLocalDocumentStore(tmp_path / "documents", bytes(range(32)))
    processor = PilotDocumentProcessingService(
        database,
        PilotDocumentService(database, store),
        policy=policy,
    )
    return database, processor


def test_valid_csv_is_scanned_encrypted_parsed_and_indexed(tmp_path: Path) -> None:
    database, processor = _services(tmp_path)

    record = processor.process_upload(
        deal_id="deal-a",
        encoded_filename="revenue_by_customer.csv",
        content_type="text/csv",
        content=b"customer,revenue\nAlpha,42000000\nBeta,12000000\n",
        actor_id="user-analyst",
        batch_id="batch-1",
    )

    assert record.status is StoredDocumentStatus.INDEXED
    assert record.metadata["document_type"] == "sales_report"
    assert record.metadata["table_row_count"] == 3
    assert record.metadata["chunk_count"] == 3
    assert database.get_document("deal-a", record.document_id) == record
    chunks = database.list_document_chunks("deal-a", record.document_id)
    assert len(chunks) == 3
    assert chunks[1]["row_numbers"] == [2]
    assert [event.action for event in database.list_audit_events("deal-a")] == [
        "document_stored",
        "document_processing_completed",
    ]


def test_parser_outage_does_not_store_an_upload_or_block_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database, processor = _services(tmp_path)

    def unavailable(*args: object, **kwargs: object) -> None:
        raise IntakeUnavailable("The parser is temporarily unavailable.")

    def upload() -> StoredDocumentStatus:
        return processor.process_upload(
            deal_id="deal-a",
            encoded_filename="minutes.txt",
            content_type="text/plain",
            content=b"The board will meet on Tuesday.",
            actor_id="user-analyst",
            batch_id="batch-1",
        ).status

    with monkeypatch.context() as patch:
        patch.setattr(VdrIngestionPipeline, "ingest", unavailable)
        with pytest.raises(IntakeUnavailable):
            upload()
    assert database.list_documents("deal-a") == ()
    assert upload() is StoredDocumentStatus.INDEXED


def test_upload_replay_returns_the_same_document_without_a_second_write(tmp_path: Path) -> None:
    database, processor = _services(tmp_path)

    def upload(batch: str, upload_id: str) -> str:
        return processor.process_upload(
            deal_id="deal-a",
            encoded_filename="minutes.txt",
            content_type="text/plain",
            content=b"The board will meet on Tuesday.",
            actor_id="user-analyst",
            batch_id=batch,
            upload_id=upload_id,
        ).document_id

    first = upload("batch-1", "request-1")
    assert upload("batch-1", "request-1") == first
    with pytest.raises(UploadRejectedError, match="Exact duplicate"):
        upload("batch-2", "request-2")
    assert len(database.list_documents("deal-a")) == 1


@pytest.mark.parametrize("exhausted", [False, True])
def test_analysis_stages_at_most_one_original_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exhausted: bool
) -> None:
    _, processor = _services(tmp_path)
    records = [
        processor.process_upload(
            deal_id="deal-a",
            encoded_filename=f"document_{index}.txt",
            content_type="text/plain",
            content=f"Operational evidence for document {index}.".encode(),
            actor_id="user-analyst",
            batch_id="batch-capacity",
        )
        for index in range(2)
    ]
    originals: list[Path] = []
    write_bytes = Path.write_bytes

    def limited_scratch(path: Path, data: bytes) -> int:
        # Simulate a volume that has room for one original, even after a partial write.
        if any(previous.exists() for previous in originals):
            raise OSError(errno.ENOSPC, "scratch full")
        originals.append(path)
        if exhausted and len(originals) == 2:
            write_bytes(path, data[:1])
            raise OSError(errno.ENOSPC, "scratch full")
        return write_bytes(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_bytes", limited_scratch)
        if exhausted:
            with pytest.raises(ValueError, match="Temporary analysis storage is full"):
                processor.load_analysis_corpus(deal_id="deal-a", run_id="first-attempt")
        else:
            corpus = processor.load_analysis_corpus(deal_id="deal-a", run_id="first-attempt")
            assert {chunk.document_id for chunk in corpus.chunks} == {
                record.document_id for record in records
            }
    assert len(originals) == 2
    assert not any(path.parent.exists() for path in originals)

    if exhausted:
        retry = processor.load_analysis_corpus(deal_id="deal-a", run_id="retry")
        assert {item.document.document_id for item in retry.documents} == {
            record.document_id for record in records
        }


def test_parse_failure_is_persisted_without_discarding_document(tmp_path: Path) -> None:
    database, processor = _services(tmp_path)

    record = processor.process_upload(
        deal_id="deal-a",
        encoded_filename="broken.pdf",
        content_type="application/pdf",
        content=b"%PDF-1.7\nnot a real document",
        actor_id="user-analyst",
        batch_id="batch-2",
    )

    assert record.status is StoredDocumentStatus.FAILED
    assert record.metadata["processing_stage"] == "failed"
    assert record.metadata["issues"]
    assert str(Path(gettempdir())) not in str(record.metadata["issues"])
    assert "broken.pdf" in str(record.metadata["issues"])
    assert database.get_document("deal-a", record.document_id) == record
    assert database.list_document_chunks("deal-a", record.document_id) == ()


def test_malware_signature_and_duplicate_are_rejected_and_audited(tmp_path: Path) -> None:
    database, processor = _services(tmp_path)
    with pytest.raises(UploadRejectedError, match="failed the local malware"):
        processor.process_upload(
            deal_id="deal-a",
            encoded_filename="eicar.txt",
            content_type="text/plain",
            content=_EICAR,
            actor_id="user-analyst",
            batch_id="batch-3",
        )

    clean = b"metric,value\nrevenue,100\n"
    processor.process_upload(
        deal_id="deal-a",
        encoded_filename="metrics.csv",
        content_type="text/csv",
        content=clean,
        actor_id="user-analyst",
        batch_id="batch-3",
    )
    with pytest.raises(UploadRejectedError, match="Exact duplicate"):
        processor.process_upload(
            deal_id="deal-a",
            encoded_filename="renamed.csv",
            content_type="text/csv",
            content=clean,
            actor_id="user-analyst",
            batch_id="batch-3",
        )

    assert database.list_audit_events("deal-a")[0].action == "document_upload_rejected"


def test_validation_rejects_unsafe_mismatched_and_oversized_files(tmp_path: Path) -> None:
    _, processor = _services(tmp_path, policy=UploadPolicy(maximum_file_bytes=16))
    cases = (
        ("../escape.txt", "text/plain", b"safe", "Filename is unsafe"),
        ("report.pdf", "application/pdf", b"not a pdf", "not a PDF"),
        ("report.exe", "application/octet-stream", b"MZ", "Unsupported file type"),
        ("large.txt", "text/plain", b"a" * 17, "upload limit"),
    )
    for filename, content_type, content, message in cases:
        with pytest.raises(UploadRejectedError, match=message):
            processor.process_upload(
                deal_id="deal-a",
                encoded_filename=filename,
                content_type=content_type,
                content=content,
                actor_id="user-analyst",
                batch_id="batch-4",
            )


def test_authenticated_api_uploads_and_reports_batch_status(tmp_path: Path) -> None:
    database, processor = _services(tmp_path)
    database.create_deal(_deal("deal-b"))
    auth = PilotAuthService(database)
    admin = auth.provision_user(
        email="admin@example.com",
        display_name="Pilot Admin",
        password="admin password long enough",
        is_pilot_admin=True,
        user_id="user-admin",
        occurred_at=_NOW,
    )
    analyst = auth.provision_user(
        email="analyst@example.com",
        display_name="Deal Analyst",
        password="analyst password long enough",
        user_id="user-analyst",
        occurred_at=_NOW,
    )
    principal = auth.login(email=admin.email, password="admin password long enough").principal
    auth.assign_deal_role(
        actor=principal,
        deal_id="deal-a",
        user_id=analyst.user_id,
        role=DealRole.ANALYST,
        occurred_at=_NOW,
    )
    client = TestClient(create_pilot_app(PilotApiContext(database, auth, documents=processor)))
    login = client.post(
        "/pilot/auth/login",
        json={"email": analyst.email, "password": "analyst password long enough"},
    )
    headers = {
        "Authorization": f"Bearer {login.json()['access_token']}",
        "Content-Type": "text/csv",
        "X-Filename": "revenue.csv",
        "X-Upload-Batch": "batch-api",
    }

    uploaded = client.post(
        "/pilot/deals/deal-a/documents",
        headers=headers,
        content=b"period,revenue\nFY2025,100\n",
    )
    duplicate = client.post(
        "/pilot/deals/deal-a/documents",
        headers={**headers, "X-Filename": "renamed.csv"},
        content=b"period,revenue\nFY2025,100\n",
    )
    hidden = client.post(
        "/pilot/deals/deal-b/documents",
        headers=headers,
        content=b"period,revenue\nFY2025,100\n",
    )
    batch = client.get(
        "/pilot/deals/deal-a/document-batches/batch-api",
        headers={"Authorization": headers["Authorization"]},
    )

    assert uploaded.status_code == 201
    assert uploaded.json()["status"] == "indexed"
    assert duplicate.status_code == 409
    assert hidden.status_code == 404
    assert batch.status_code == 200
    assert batch.json()["complete"] is True
    assert batch.json()["status_counts"]["indexed"] == 1
    assert batch.json()["rejection_count"] == 1
    assert batch.json()["rejections"][0]["filename"] == "renamed.csv"


def test_representative_vdr_produces_complete_transparent_batch_report(tmp_path: Path) -> None:
    _, processor = _services(tmp_path)
    manifest_path = create_specialist_fixture_vdr(tmp_path / "representative-vdr")
    manifest = manifest_from_json(manifest_path)
    content_types = {
        ".csv": "text/csv",
        ".htm": "text/html",
        ".html": "text/html",
        ".md": "text/markdown",
        ".pdf": "application/pdf",
        ".txt": "text/plain",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }

    for entry in manifest.entries:
        source = Path(entry.source_path)
        with suppress(UploadRejectedError):
            processor.process_upload(
                deal_id="deal-a",
                encoded_filename=source.name,
                content_type=content_types.get(
                    source.suffix.casefold(), "application/octet-stream"
                ),
                content=source.read_bytes(),
                actor_id="user-analyst",
                batch_id="batch-representative",
            )

    report = processor.batch_payload("deal-a", "batch-representative")
    document_count = report["document_count"]
    rejection_count = report["rejection_count"]
    status_counts = report["status_counts"]
    assert isinstance(document_count, int)
    assert isinstance(rejection_count, int)
    assert isinstance(status_counts, dict)
    assert report["complete"] is True
    assert document_count + rejection_count == len(manifest.entries)
    assert status_counts["stored"] == 0
    assert status_counts["processing"] == 0
    assert status_counts["indexed"] > 0


def _contract_pdf(*, scanned: bool, blank_second_page: bool) -> bytes:
    with pymupdf.open() as source, pymupdf.open() as result:  # type: ignore[no-untyped-call]
        page = source.new_page(width=720, height=360)
        page.insert_text(
            (48, 82),
            "Section 7. Apex Retail consent is required before a change of control.",
            fontsize=16,
        )
        if scanned:
            raster = page.get_pixmap(dpi=190, alpha=False)
            result.new_page(width=720, height=360).insert_image(page.rect, pixmap=raster)
        else:
            result.insert_pdf(source)
        if blank_second_page:
            result.new_page()
        return bytes(result.tobytes())


@pytest.mark.parametrize("scanned", [False, True])
def test_northstar_contract_retains_readable_page_and_flags_blank_page(
    tmp_path: Path, scanned: bool
) -> None:
    if scanned:
        try:
            pymupdf.get_tessdata()  # type: ignore[no-untyped-call]
        except RuntimeError as error:
            if os.environ.get("DEALLENS_REQUIRE_OCR") == "1":
                pytest.fail(f"Required English OCR runtime is unavailable: {error}")
            pytest.skip("Optional native OCR runtime is unavailable")
    database, processor = _services(tmp_path)
    result = processor.process_upload(
        deal_id="deal-a",
        encoded_filename="apex_contract.pdf",
        content_type="application/pdf",
        content=_contract_pdf(scanned=scanned, blank_second_page=True),
        actor_id="user-analyst",
        batch_id="scan",
    )
    assert result.status is StoredDocumentStatus.PARTIAL
    assert "Page 2" in str(result.metadata["warnings"])
    chunks = database.list_document_chunks("deal-a", result.document_id)
    assert any(
        "Apex Retail consent" in str(chunk["text"]) and chunk["page_numbers"] == [1]
        for chunk in chunks
    )
    assert all(chunk["page_numbers"] == [1] for chunk in chunks)
    corpus = processor.load_analysis_corpus(deal_id="deal-a", run_id="scan-run")
    assert corpus.documents[0].parsed.page_count == 2
    assert any(
        issue.source_path == "apex_contract.pdf" and "Page 2" in issue.message
        for issue in corpus.issues
    )
