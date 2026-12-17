# Step 7 Pilot Document Processing

## Purpose and boundary

Step 7 adds a real, deal-scoped document intake path to the controlled pilot. Each upload is
validated, screened before storage, encrypted, parsed independently, classified, chunked, and
reported with a durable processing status. A bad file cannot silently disappear or discard the rest
of its batch.

The analysis view supports both the synthetic demo VDR and analysis of documents uploaded to
the workspace. Uploaded analysis preserves each file's evidence locators and processing warnings.

## Supported input

The intake boundary accepts PDF, XLSX, CSV, UTF-8 TXT/Markdown, and basic HTML. The default maximum
is 50 MiB per file and can be reduced with `MADD_MAX_UPLOAD_BYTES`.

The server checks all of the following rather than trusting the browser:

- authenticated deal-level `document_write` permission;
- safe basename, bounded filename, and valid batch identifier;
- non-empty content and configured size limit while streaming the request;
- extension and media-type allow-list;
- PDF, XLSX, and text-content signatures;
- valid XLSX container structure, expansion bounds, entry count, embedded active files, and macros;
- the EICAR test signature and disguised Windows executable headers;
- exact duplicates within the deal using SHA-256.

Rejected attempts are not written to encrypted object storage. They are retained as append-only
audit events with batch, filename, reason code, actor, and timestamp. The local deterministic screen
is a pilot safety layer, not a claim of equivalence to a maintained enterprise anti-malware service.
The deployment/security stage must validate or replace it with the participating company's approved
scanner before external company data is accepted.

## Isolated intake and malware scanning

With Compose, the app sends one file at a time through a private Unix socket to a non-root parser
container. The container has no network access, application secrets, or deal-data volume. Each file
gets a subprocess with a 90-second timeout and an 8 MiB serialized-result limit. The parser container
has 768 MiB of memory, one CPU, and 128 MiB of temporary space. Document identity, classification,
and citation locators remain under the app's control.

A busy or unavailable parser returns HTTP 503 before a new original is stored, so a user can retry.
During analysis, the app stops the run on a service outage. A document that individually exceeds
processing limits becomes a named coverage exception. Direct local launches use the existing parser
unless `MADD_PARSER_SOCKET` is configured.

For firm deployments requiring maintained malware scanning, add `-f deploy/compose.clamav.yaml` to
the Compose command and set `MADD_CLAMAV_SOCKET_DIRECTORY` to the Linux host directory containing the
firm-managed `clamd.sock`. Grant the app user permission to connect. Keep the signature database
current, set the stream and inspection limits for the agreed document policy, and configure ClamAV
to flag scans that exceed inspection limits. Detected files are rejected. An unreachable scanner
or unconfirmed result returns HTTP 503. Previously uploaded files without a ClamAV result are
checked before they enter analysis under this profile.

Validate the scanner, signature updates, files at the proposed limits, and recovery on the firm's
host before using confidential documents. See the [OWASP upload guidance](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html)
and [ClamAV protocol reference](https://docs.clamav.net/manual/Usage/ClamdProtocol.html).

## Storage and processing flow

```mermaid
flowchart LR
    A[Authenticated raw upload] --> B[Filename, size, type, signature validation]
    B --> D[Deal-level SHA-256 duplicate check]
    D --> C[Content screen and configured malware scan]
    C --> F[Independent parser]
    F --> G[Classification and structure-aware chunking]
    G --> E[AES-256-GCM encrypted object]
    E --> H[(Persistent deal-scoped chunks)]
    E --> I[Indexed, partial, or failed status]
    I --> J[UI inventory and batch report]
```

Blob registration and the initial upload audit event remain atomic. Processing then replaces that
document's persisted chunk set and writes its final status plus processing audit event in one
transaction. Document-specific failures retain the encrypted source, failure reason, and empty chunk
set for authorized diagnosis.

## OCR and table handling

The pilot parser can request OCR for PDF pages without extractable text through PyMuPDF's Tesseract
integration. Missing OCR support or a page-level OCR failure is visible in the warnings and may make
the document partial or failed; it never fabricates text.

PDF table discovery is enabled for the pilot path. Extracted rows retain page, table, row, and header
context. CSV and XLSX rows continue to remain atomic, with sheet, row, cell-range, and header
provenance. The parser never evaluates spreadsheet formulas or executes macros.

Word contracts can be uploaded as `.docx`. The parser indexes main-body paragraphs, explicitly
numbered clauses, headings, and table rows, with section, clause, or row citations when available.
For page numbers, automatic list labels, or evidence in images, comments, footnotes, and headers,
use a finalized PDF that includes those details. DealLens blocks
tracked changes, embedded objects, and macros. The main-body XML limit is 16 MiB within the overall
file limit.

## Durable processing report

Every accepted document exposes:

- encrypted-source checksum and byte size;
- batch and processing stage;
- indexed, partial, or failed status;
- deterministic document type and workstreams;
- page, parsed-element, table-row, and chunk counts;
- parser warnings and structured failure issues;
- append-only upload and processing audit events.

Each normalized chunk is persisted under the deal and stored document ID with its text, workstreams,
document type, page indexes, section, clause, table/sheet/row coordinates, content fingerprint, and
source filename. Temporary plaintext parsing files are deleted after each attempt.

The batch endpoint reports accepted status counts and rejected items. The browser uploads selected
files independently, reports per-file rejection reasons, and refreshes the durable inventory when the
batch finishes.

## API

- `GET /pilot/deals/{deal_id}/documents`
- `POST /pilot/deals/{deal_id}/documents`
- `GET /pilot/deals/{deal_id}/document-batches/{batch_id}`
- `GET /pilot/deals/{deal_id}/work-status`

Upload bodies contain one raw file. Required headers are `X-Filename`, `X-Upload-Batch`,
`Content-Type`, and the bearer authorization header. The server does not rely on UI visibility for
authorization.

The app queues uploads and analysis in arrival order within each workspace. Across workspaces,
one upload and up to two analyses may run at once. They share the scratch and parser capacity one
file at a time. The workspace status endpoint exposes its waiting counts and current operation to
members with read access. An uploaded analysis takes its document inventory when it starts.

Clients can send `X-Upload-Request-Id` and reuse it for a retry of the same file and batch. A retry
after a lost response returns the original document record. Other exact duplicates still return
the duplicate error. The browser supplies this identifier and retries temporary upload failures.
When the parser restarts, the service retries the interrupted parse for up to 30 seconds. If
recovery takes longer, the user can retry using the existing evidence.

The request queue lives in the pilot app process. An app restart closes active HTTP requests.
Completed uploads and analyses remain persisted, and clients can resubmit interrupted uploads
with the same request identifier. Keep one app process per pilot stack.

## Scratch storage during uploaded analysis

Uploaded analysis decrypts and stages one original at a time, then removes its temporary copy
before loading the next file. The corpus retains parsed content, source locators, and stable upload
IDs. The scratch volume must accommodate the largest individual file and any parser overhead.
If temporary space is exhausted, the run stops with a capacity message and can be retried from
the encrypted originals.

## Known limitations and next controls

- The local content screen is deliberately bounded; approved enterprise malware scanning is still a
  deployment/security gate.
- OCR requires a working Tesseract integration on the host and remains best-effort.
- Password-protected PDFs and legacy `.xls` files are rejected or fail transparently.
- Scanned tables, complex merged cells, charts, images, and formula semantics may require specialist
  extraction adapters.
- Uploaded chunks are persisted but are not yet allowed to influence the synthetic report.
- Replacement, deletion, and richer version-management interactions remain future UI work.

## Verification

Automated tests cover successful CSV processing and chunk persistence, encrypted-source metadata,
recoverable PDF parse failure, malicious-content rejection, duplicate rejection, validation and
size limits, audit history, batch status, authorization, and cross-deal denial. The original VDR
ingestion suite remains unchanged to prove the optional OCR/table settings do not alter the frozen
default parser behavior.

## Scanned and incomplete PDF evidence

The pilot image includes English Tesseract OCR. Image-only pages are read with OCR, and
retrievable passages retain physical page numbers. If individual pages are unreadable, DealLens
keeps the readable pages and records a partial document. A file with no readable content stays
failed and is excluded from analysis. Analysis and released reports disclose incomplete coverage,
including affected files and available page-level warnings.
