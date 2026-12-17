"""Clients for the isolated parser and local malware scanner."""

from __future__ import annotations

import http.client
import socket
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep
from typing import Final

from pydantic import TypeAdapter

from ma_due_diligence.domain import VdrDocument
from ma_due_diligence.errors import DocumentParseError
from ma_due_diligence.vdr.models import DocumentFormat, ParsedElement, ParsedVdrDocument

MAX_PARSE_RESULT: Final = 8 * 1024 * 1024
PARSE_TIMEOUT: Final = 90
SUPPORTED_SUFFIXES: Final = frozenset(
    {".pdf", ".txt", ".md", ".markdown", ".csv", ".xlsx", ".docx", ".html", ".htm"}
)


class IntakeUnavailable(ValueError):
    """The configured service could not produce a trustworthy result."""


@dataclass(frozen=True)
class ParseResult:
    document_format: DocumentFormat
    elements: tuple[ParsedElement, ...]
    page_count: int | None
    warnings: tuple[str, ...]


PARSE_RESULT = TypeAdapter(ParseResult)


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: str) -> None:
        super().__init__("localhost", timeout=PARSE_TIMEOUT + 10)
        self._socket_path = socket_path

    def connect(self) -> None:
        with socket.socket(socket.AddressFamily["AF_UNIX"], socket.SOCK_STREAM) as client:
            client.settimeout(self.timeout)
            client.connect(self._socket_path)
            self.sock = client.dup()


class IsolatedDocumentParser:
    def __init__(self, socket_path: str, *, recovery_seconds: float = 0) -> None:
        self._socket_path = socket_path
        self._recovery_seconds = recovery_seconds

    def parse(self, path: Path, document: VdrDocument) -> ParsedVdrDocument:
        try:
            return self._parse_once(path, document)
        except _ParserInterrupted:
            deadline = monotonic() + self._recovery_seconds
            while monotonic() < deadline:
                sleep(min(0.5, max(0, deadline - monotonic())))
                try:
                    return self._parse_once(path, document)
                except _ParserInterrupted:
                    continue
            raise IntakeUnavailable(
                "Document parser is temporarily unavailable. Retry shortly."
            ) from None

    def _parse_once(self, path: Path, document: VdrDocument) -> ParsedVdrDocument:
        connection = _UnixHTTPConnection(self._socket_path)
        try:
            with path.open("rb") as source:
                connection.request(
                    "POST",
                    f"/parse/{path.suffix.casefold()}",
                    body=source,
                    headers={"Content-Length": str(path.stat().st_size)},
                )
                response = connection.getresponse()
                payload = response.read(MAX_PARSE_RESULT + 1)
                if len(payload) > MAX_PARSE_RESULT:
                    raise DocumentParseError("Extracted content exceeds the parser output limit.")
                if response.status == 422:
                    raise DocumentParseError(payload.decode("utf-8", errors="replace"))
                if response.status == 503:
                    raise _ParserInterrupted
                if response.status != 200:
                    raise IntakeUnavailable(
                        "Document parser is temporarily unavailable. Retry shortly."
                    )
                result = PARSE_RESULT.validate_json(payload)
                return ParsedVdrDocument(
                    document,
                    result.document_format,
                    result.elements,
                    result.page_count,
                    result.warnings,
                )
        except IntakeUnavailable:
            raise
        except (OSError, http.client.HTTPException) as error:
            raise _ParserInterrupted from error
        except ValueError as error:
            raise IntakeUnavailable(
                "Document parser is temporarily unavailable. Retry shortly."
            ) from error
        finally:
            connection.close()


class _ParserInterrupted(RuntimeError):
    pass


class ClamAVScanner:
    def __init__(self, socket_path: str) -> None:
        self._socket_path = socket_path

    def clean(self, content: bytes) -> bool:
        try:
            with socket.socket(socket.AddressFamily["AF_UNIX"], socket.SOCK_STREAM) as client:
                client.settimeout(20)
                client.connect(self._socket_path)
                client.sendall(b"zINSTREAM\0")
                view = memoryview(content)
                for offset in range(0, len(view), 65536):
                    chunk = view[offset : offset + 65536]
                    client.sendall(len(chunk).to_bytes(4, "big"))
                    client.sendall(chunk)
                client.sendall(b"\0" * 4)
                with client.makefile("rb") as response:
                    reply = bytearray()
                    while len(reply) < 1024:
                        byte = response.read(1)
                        if byte == b"\0":
                            if reply == b"stream: OK":
                                return True
                            if reply.startswith(b"stream: ") and reply.endswith(b" FOUND"):
                                return False
                            break
                        if not byte:
                            break
                        reply.extend(byte)
        except OSError as error:
            raise IntakeUnavailable(
                "Malware scanner is temporarily unavailable. Retry shortly."
            ) from error
        raise IntakeUnavailable(
            "Malware scanner did not confirm a clean result. Retry or contact an administrator."
        )
