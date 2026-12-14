from __future__ import annotations

import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pymupdf
import pytest

from ma_due_diligence.api.intake import ClamAVScanner, IntakeUnavailable


@pytest.mark.skipif(
    sys.platform != "linux", reason="Unix scanner socket is exercised by the Linux deployment"
)
@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (b"stream: OK\0", True),
        (b"stream: Test.Signature FOUND\0", False),
        (b"INSTREAM size limit exceeded. ERROR\0", None),
        (b"stream: OK", None),
    ],
)
def test_scanner_requires_a_complete_clean_reply(reply: bytes, expected: bool) -> None:
    # Linux abstract sockets avoid the pathname length limit for the pytest temp directory.
    from secrets import token_hex

    address = "\0madd-intake-" + token_hex(8)
    source = b"benign scanner integration fixture" * 3000
    with (
        socket.socket(socket.AddressFamily["AF_UNIX"], socket.SOCK_STREAM) as server,
        ThreadPoolExecutor() as worker,
    ):
        server.bind(address)
        server.listen()
        server.settimeout(3)

        def receive() -> bytes:
            session, _ = server.accept()
            with session, session.makefile("rb") as stream:
                assert stream.read(10) == b"zINSTREAM\0"
                chunks: list[bytes] = []
                while length := int.from_bytes(stream.read(4), "big"):
                    chunks.append(stream.read(length))
                session.sendall(reply)
                return b"".join(chunks)

        capture = worker.submit(receive)
        scanner = ClamAVScanner(address)
        if expected is None:
            with pytest.raises(IntakeUnavailable):
                scanner.clean(source)
        else:
            assert scanner.clean(source) is expected
        assert capture.result(timeout=4) == source


def test_disabled_socket_is_unavailable(tmp_path: Path) -> None:
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("Unix sockets unavailable")
    with pytest.raises(IntakeUnavailable):
        ClamAVScanner(str(tmp_path / "missing.sock")).clean(b"sample")


@pytest.mark.skipif(sys.platform != "linux", reason="Isolated parser runs in a Linux container")
def test_isolated_parser_roundtrip_and_failure(tmp_path: Path) -> None:
    import os
    import subprocess
    import time
    from tempfile import TemporaryDirectory

    from ma_due_diligence.api.intake import IsolatedDocumentParser
    from ma_due_diligence.domain import DiligenceWorkstream, DocumentType, VdrDocument
    from ma_due_diligence.errors import DocumentParseError

    path = tmp_path / "minutes.txt"
    path.write_text("7. Prior written consent is required.", encoding="utf-8")
    document = VdrDocument(
        "doc-1",
        "deal-1",
        path.name,
        DocumentType.OTHER,
        (DiligenceWorkstream.LEGAL_CONTRACTUAL,),
        path.name,
    )
    with TemporaryDirectory(prefix="madd-test-") as directory:
        address = str(Path(directory) / "parser.sock")
        parser = IsolatedDocumentParser(address)
        with pytest.raises(IntakeUnavailable):
            parser.parse(path, document)
        with subprocess.Popen(
            [sys.executable, "-m", "ma_due_diligence.intake_worker_cli"],
            env={**os.environ, "MADD_PARSER_SOCKET": address, "MADD_MAX_UPLOAD_BYTES": "2048"},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as worker:
            try:
                for _ in range(80):
                    if Path(address).exists():
                        break
                    assert worker.poll() is None
                    time.sleep(0.1)
                parsed = parser.parse(path, document)
                assert parsed.document is document
                assert parsed.elements[0].clause_number == "7"
                assert parsed.elements[0].text == "7. Prior written consent is required."
                pdf = tmp_path / "minutes.pdf"
                with pymupdf.open() as source:  # type: ignore[no-untyped-call]
                    page = source.new_page()
                    page.insert_text((50, 60), "7. Prior written consent is required.")
                    source.save(pdf)
                parsed_pdf = parser.parse(pdf, document)
                assert parsed_pdf.elements[0].page_number == 1
                assert "consent" in parsed_pdf.elements[0].text
                path.write_bytes(b"x" * 2049)
                with pytest.raises(DocumentParseError, match="input policy"):
                    parser.parse(path, document)
                broken = tmp_path / "broken.pdf"
                broken.write_bytes(b"%PDF-1.7\ntruncated")
                with pytest.raises(DocumentParseError, match="invalid PDF"):
                    parser.parse(broken, document)
            finally:
                worker.terminate()
                worker.wait(timeout=8)
