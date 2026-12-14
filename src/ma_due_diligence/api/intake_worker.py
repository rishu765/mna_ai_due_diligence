"""Network-disabled parser service. Only its Unix socket is shared with the app."""

from __future__ import annotations

import os
import sys
from multiprocessing import get_context
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from typing import Annotated

import uvicorn
from fastapi import FastAPI, Header, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse

from ma_due_diligence.domain import DiligenceWorkstream, DocumentType, VdrDocument
from ma_due_diligence.errors import DocumentParseError
from ma_due_diligence.vdr.parsing import VdrDocumentParser

from .intake import MAX_PARSE_RESULT, PARSE_RESULT, PARSE_TIMEOUT, SUPPORTED_SUFFIXES, ParseResult

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
_slot = BoundedSemaphore()
_UNREADABLE = 2
_MODULE = "ma_due_diligence.api.intake_worker"


@app.post("/parse/{suffix}", response_model=None)
async def parse(
    suffix: str, request: Request, content_length: Annotated[int, Header(gt=0)]
) -> Response:
    maximum = int(os.environ.get("MADD_MAX_UPLOAD_BYTES", 50 * 1024 * 1024))
    if suffix not in SUPPORTED_SUFFIXES or content_length > maximum:
        return PlainTextResponse("File exceeds the parser input policy.", status_code=422)
    if not _slot.acquire(blocking=False):
        return PlainTextResponse("Document parser is busy.", status_code=503)
    try:
        with TemporaryDirectory(prefix="madd-worker-") as folder:
            source = Path(folder) / f"document{suffix}"
            written = 0
            with source.open("wb") as target:
                async for block in request.stream():
                    written += len(block)
                    if written > content_length:
                        return PlainTextResponse("Invalid parser input length.", status_code=422)
                    target.write(block)
            if written != content_length:
                return PlainTextResponse("Invalid parser input length.", status_code=422)
            return await run_in_threadpool(_parse_job, source)
    finally:
        _slot.release()


def _parse_job(source: Path) -> Response:
    output = source.with_suffix(".result")
    # A clean fork server preloads the parser once. Each document still runs in a fresh process.
    context = get_context("forkserver")
    job = context.Process(target=_run_child, args=(source, output))  # type: ignore[attr-defined, unused-ignore]
    job.start()
    try:
        job.join(PARSE_TIMEOUT)
        if job.is_alive():
            job.kill()
            job.join()
            return PlainTextResponse("Document exceeded the parser time limit.", status_code=422)
        result = job.exitcode
    finally:
        job.close()
    if not output.is_file():
        return PlainTextResponse(
            "Document could not be processed within parser limits.", status_code=422
        )
    with output.open("rb") as stream:
        payload = stream.read(MAX_PARSE_RESULT + 1)
    if len(payload) > MAX_PARSE_RESULT:
        return PlainTextResponse(
            "Extracted content exceeds the parser output limit.", status_code=422
        )
    if result == _UNREADABLE and payload:
        return Response(payload[:2000], status_code=422, media_type="text/plain")
    if result != 0 or not payload:
        return PlainTextResponse(
            "Document could not be processed within parser limits.", status_code=422
        )
    return Response(payload, media_type="application/json")


def _run_child(source: Path, output: Path) -> None:
    # Parser and native-library output may contain private details. Only return the bounded result.
    with open(os.devnull, "wb") as stream:
        os.dup2(stream.fileno(), 1)
        os.dup2(stream.fileno(), 2)
    raise SystemExit(_child(source, output))


def _child(source: Path, output: Path) -> int:
    if sys.platform != "linux":
        raise RuntimeError("The isolated parser worker requires Linux.")
    import resource

    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_PARSE_RESULT + 1,) * 2)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    document = VdrDocument(
        "parser-input",
        "intake",
        source.name,
        DocumentType.OTHER,
        (DiligenceWorkstream.OPERATIONAL,),
        source.name,
    )
    try:
        parsed = VdrDocumentParser(ocr_enabled=True, pdf_table_extraction=True).parse(
            source, document
        )
    except DocumentParseError as error:
        output.write_bytes(str(error).replace(str(source), source.name).encode("utf-8")[:2000])
        return _UNREADABLE
    # Native libraries can write diagnostics to process output. The wire result has its own file.
    output.write_bytes(
        PARSE_RESULT.dump_json(
            ParseResult(parsed.document_format, parsed.elements, parsed.page_count, parsed.warnings)
        )
    )
    return 0


if __name__ == "__main__":
    get_context("forkserver").set_forkserver_preload([_MODULE])
    uvicorn.run(
        f"{_MODULE}:app",
        uds=os.environ["MADD_PARSER_SOCKET"],
        access_log=False,
        server_header=False,
    )
