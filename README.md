# M&A AI Due-Diligence Agent

## Problem

M&A diligence involves facts spread across financial statements, contracts, management materials,
data exports, and follow-up responses. A useful system must retain what sources say, expose
disagreement, distinguish facts from interpretation, keep unknown values unknown, and preserve
analyst decisions. A document summary alone cannot do that.

## Project Goal

This repository contains an evidence-first assistant for investigating a target-company virtual data room,
organizing materials, finding conflicts and gaps, supporting specialist analysis, quantifying
deterministic adjustments, and preparing an auditable diligence report for human approval.

The immutable standalone V1 baseline is recorded in
[V1 Baseline](docs/V1_BASELINE.md). Controlled pilot development follows the locked
[Pilot Implementation Plan](docs/PILOT_IMPLEMENTATION_PLAN.md) and
[Pilot Scope](docs/PILOT_SCOPE.md). V1 remains a tested portfolio prototype; these pilot documents
do not represent a claim of enterprise production readiness.
The proposed finance-reviewer journey and screen contracts are documented in
[Pilot UX and Wireframes](docs/PILOT_UX.md).
The Step 4 persistence boundary and its security assumptions are documented in
[Pilot Persistence and Encrypted Document Storage](docs/PILOT_STORAGE.md).
The Step 5 identity, session, role, permission, and isolation model is documented in
[Pilot Authentication and Deal Isolation](docs/PILOT_SECURITY.md).
The Step 6 finance-reviewer interface, local runtime, and deliberate upload boundary are documented
in [Pilot UI and Runtime](docs/PILOT_UI.md).
The Step 7 validation, scanning, OCR/table, chunk-persistence, and batch-status controls are
documented in [Pilot Document Processing](docs/PILOT_DOCUMENT_PROCESSING.md).
The Step 8 versioned policies, source hierarchy, assumptions, thresholds, and calculation traces are
documented in [Pilot Financial Methodology](docs/PILOT_FINANCIAL_METHODOLOGY.md).
The Step 9 per-finding dispositions, conflict resolution, and immutable event register are documented
in [Pilot Review Actions and Audit History](docs/PILOT_REVIEW_AND_AUDIT.md).
The Step 10 reviewed PDF, Excel findings register, financial schedules, download controls, and
export audit fingerprints are documented in [Pilot Report and Excel Exports](docs/PILOT_EXPORTS.md).
The Step 11 evidence-bound reviewer drafting, provider policy, validation, budget, provenance, and
human-approval controls are documented in [Pilot Controlled AI](docs/PILOT_CONTROLLED_AI.md).
The Step 12 HTTP hardening, login throttling, adversarial testing, encrypted backup/recovery,
coverage gate, and accepted residual risks are documented in
[Pilot Security and Test Gate](docs/PILOT_SECURITY_TESTING.md).
The Step 13 container, HTTPS proxy, persistent-volume, monitoring, backup, rollback, and operator
foundation is documented in [Pilot Deployment and Operations](docs/PILOT_DEPLOYMENT.md). A live
host and stable URL are still required before Step 13 can be marked complete.

M0 implements the typed domain foundation. M1/2 adds offline VDR ingestion, structure-aware
chunking, deterministic indexing, hybrid evidence retrieval, bounded RAG context construction,
evaluation, and a reproducible demo. M3 adds evidence-bound financial observations, source
reconciliation, QoE adjustment assessment, EBITDA, working-capital and net-debt bridges, financial
findings, evaluation, and an offline demo. M4/5 adds evidence-bound specialist analyzers,
cross-document investigation, finding consolidation, compound risks, and information requests.
M6/7 completes the checkpointed LangGraph workflow, focused analyst review, evidence-linked report,
final evaluation, offline demonstration, and local FastAPI interface.

## M&A Due-Diligence Workflow

The workflow establishes the engagement and scope, registers VDR documents, retrieves
evidence, extracts atomic candidate facts, compares facts across documents, develops workstream
findings and financial candidates, routes judgments to an analyst, and assembles approved content.

## Architecture

```mermaid
flowchart LR
    A[Target / Engagement] --> B[VDR Documents]
    B --> C[Classification / Ingestion]
    C --> D[Retrieval / Evidence]
    D --> E[Fact Extraction]
    E --> F[Cross-Document Verification]
    F --> G[Specialist Diligence Analysis]
    G --> H[Findings / Adjustments / Missing Info]
    H --> I[Human Review]
    I --> J[Diligence Report]
    K[M0-M5: domain and analysis services] -. called by .-> L[M6/7 LangGraph workflow]
    L -. checkpoints and routes .-> C
    L -. pauses at .-> I
    L -. validates .-> J
```

Frozen dataclasses and string enums form the provider-neutral domain. Narrow protocols reserve
future provider and analyzer boundaries. Schema-versioned serialization retains enums, `Decimal`,
dates, timestamps, and tuples. The future graph state is a typed contract only.

M1/2 implements the left side through evidence retrieval. M3 implements deterministic financial
analysis and candidate financial findings. M4/5 implements specialist conclusions and
cross-document investigation. M6/7 composes these existing services as thin graph nodes; business
rules and financial arithmetic remain outside the graph.

## Final Workflow, Review, Report, and API

The M6/7 workflow validates the engagement, ingests the VDR, builds the hybrid index, retrieves
core evidence, runs M3 finance, runs the M4/5 coordinator, decides whether analyst review is
required, applies immutable review decisions, prioritizes findings, generates the report, evaluates
the run, and records a terminal result. A trusted process-local checkpoint store supports the
offline proof of concept. One specialist failure is retained as data while other results continue.

Review is required for unresolved conflicts, critical or high uncertain findings, compound risks,
and urgent or blocking missing information. The analyst can approve or reject a finding, change
severity, mark it nonmaterial, resolve a conflict, or request more evidence. Every applied action
retains the reviewer, rationale, timestamp, prior state, and resulting state. A request for more
evidence ends in `waiting_for_information` without creating a final report.

Report priority is deterministic and visible: severity first, then key deal impact, then support
ambiguity, with stable finding-ID tie breaking. The report contains an executive summary, red
flags, four workstream sections, QoE, working capital, net debt, conflicts, missing information,
requests, review decisions, and limitations. Numerical summaries are copied from M3 outputs and
validated before release. Findings cite their original evidence references.

The local FastAPI proof of concept provides health, fixture-run creation, run status, review
submission, and report retrieval endpoints. It requires no credentials. Run `madd-agent-demo` for an
offline pause/resume demonstration, `madd-evaluate` for the 14-scenario evaluation, or `madd-api`
for the API. See [Final agent architecture](docs/final-agent-architecture.md).

The authenticated local pilot is started with `madd-pilot-api`. It serves the minimum Step 6 browser
journey for sign-in, scoped deal workspaces, the V1 synthetic diligence run, evidence and financial
review, the human approval gate, and the final report. It uses the persistent, encrypted, and
deal-isolated pilot services from Steps 4–5. Step 7 adds the real-document intake and transparent
processing inventory while preserving the synthetic label on the current analysis run.

A separate [public equity research workspace](docs/EQUITY_RESEARCH.md) reviews uploaded public
company documents through source-linked topic cards, evidence search, and a Markdown working
paper. It is an offline research aid without live market data or investment recommendations.

The Step 7 document inventory now accepts supported real files and makes indexed, partial, failed,
and rejected outcomes visible. Accepted sources are encrypted and converted to durable deal-scoped
chunks, but the V1 analysis button deliberately continues to use the labelled synthetic VDR until a
later stage verifies the real-evidence retrieval and model-control boundary.

## Specialist Diligence and Investigation

M4/5 provides financial, commercial, legal/contractual, and operational analyzers behind one typed
interface. Each analyzer has an explicit retrieval plan and receives only relevant evidence plus
shared claims and prior structured results. The financial specialist consumes M3 outputs without
recalculating them.

The cross-document investigator compares typed claims with period, entity, version, and source
authority context. It retains unresolved numeric, Boolean, and date conflicts; marks older document
revisions as superseded; and never overwrites a source value. Consolidation merges overlapping
findings while retaining contributing agents and evidence. A bounded rule combines customer
concentration, near-term expiry, and change-of-control consent into one compound candidate risk.

Specialists also emit missing-information items and follow-up questions. The coordinator isolates
agent failures, prepares a consolidated request list, and builds a full finding-to-document trace.
Optional explanation providers may only cite evidence already attached to a finding.

See [Specialist diligence and investigation](docs/specialist-agents-investigation.md). Run
`madd-specialist-demo` for the offline workflow and ten-category evaluation.

## Financial Due Diligence and Quality of Earnings

M3 retrieves financial evidence through M1/2 and retains metric, value, currency, unit, period,
actual/forecast status, reported/adjusted basis, source, evidence, and support status in typed
observations. A deterministic extractor is available offline, with a validated optional provider
boundary for LLM candidates.

Source reconciliation preserves audited, management, board, presentation, sales, debt, and bank
observations instead of overwriting disagreements. The visible source-priority policy is
configurable by metric. Period and currency mismatches remain unresolved without implicit FY/LTM
or FX conversion.

QoE rules assess recurring add-backs, duplicates, missing evidence, and unrealized run-rate items.
Only accepted adjustments enter the deterministic reported-to-diligence-adjusted EBITDA bridge.
Other deterministic services calculate revenue growth, gross and EBITDA margins, customer
concentration, historical NWC, indicative NWC peg, and adjusted net debt while preserving complete
calculation lines.

Candidate financial findings cover material revenue discrepancies, concentration, repeated
one-time items, working-capital volatility, and restricted cash. See
[Financial diligence and QoE](docs/financial-diligence-qoe.md).

Run `madd-financial-demo` for the end-to-end offline M3 demonstration.

## VDR Ingestion

`VdrIngestionPipeline` accepts a folder, an explicit file list, or a typed/JSON manifest. Each file
is hashed, parsed, classified, chunked, and added independently so a corrupt or unsupported file
does not discard the usable corpus. The corpus remains tied to one engagement.

Supported formats are PDF, UTF-8 TXT/Markdown, CSV, XLSX, and basic HTML. PDF parsing uses PyMuPDF;
XLSX parsing uses openpyxl; the other parsers use the Python standard library. OCR, legacy `.xls`,
images, archives, and macros are outside M1/2.

## Classification and Metadata

The offline classifier applies visible filename/title/content phrase rules to the M0 document
taxonomy and assigns one primary workstream plus ordered secondary workstreams. A manifest can
override type and workstreams. Ambiguous unmatched documents remain `OTHER` instead of receiving
invented certainty.

Documents retain title, filename, absolute source path, checksum, type, workstreams, entity and
period when supplied/inferred, version markers, retrieval timestamp, confidentiality, format, and
parse status.

## Table and Spreadsheet Handling

CSV and XLSX rows remain atomic parsed elements. Chunks retain table ID, sheet name, row number,
cell range, and header context. XLSX ingestion reads displayed values with `data_only=True`; it does
not evaluate formulas, reconstruct formatting, or provide a full Excel engine. PDF table handling
is intentionally heuristic and does not attempt OCR or geometric table reconstruction.

## Diligence-Aware Chunking

Narrative paragraphs, headings, contract clauses, PDF table-like rows, CSV rows, and spreadsheet
rows are represented separately. Contract clause numbers and section headings remain attached.
Table rows include their headers so periods and numeric values stay together. Every chunk carries
engagement, document, type, workstreams, pages/indexes, section, clause, table/sheet/range, period,
entity, source path, and a deterministic content fingerprint.

## Semantic, Lexical, and Hybrid Retrieval

The offline `DeterministicHashEmbedder` provides normalized feature-hashing vectors for tests and
the demo. It is a replaceable semantic-retrieval boundary, not a production embedding model.

Lexical search uses BM25 over normalized tokens and phrase bigrams. Hybrid retrieval combines
nonnegative cosine similarity and max-normalized BM25 using transparent weights: 55% semantic and
45% lexical. Deterministic score and chunk-ID ordering resolves ties.

Filters support engagement, document ID, document type, workstream, period, entity, page, and sheet.
Engagement filtering is mandatory. Cross-document retrieval groups evidence by source without
selecting an authoritative value.

## Retrieval Signals and RAG Context

Responses can flag no evidence, weak matches, single-source support, conflicting contexts, stale
period filters, wrong-workstream filters, duplicate evidence, and corpus parse failures. These are
review signals rather than confidence percentages.

`RagContextBuilder` retrieves, deduplicates, applies filters, preserves citations, and fits evidence
into a character budget. M1/2 does not generate an answer; later extraction and analysis consume
this grounded context.

## Index Lifecycle and Versions

The lifecycle is `ingest -> parse -> classify -> chunk -> index -> retrieve`. Index updates validate
all pending vectors before mutation and support explicit rebuilding. SHA-256 detects renamed exact
duplicates, which are recorded and skipped. Distinct `v1`, `v2`, `revised`, `draft`, and `final`
documents remain available and are grouped as versions rather than overwritten.

## Retrieval Evaluation

The seven-case synthetic benchmark covers narrative and table evidence. Current offline results at
K=5 are Hit@5 `1.000`, Recall@5 `0.929`, MRR `0.857`, source correctness `0.714`, metadata-filter
correctness `1.000`, and narrative/table Hit@5 `1.000`. This tiny fixture benchmark validates
plumbing and regression behavior; it does not establish production retrieval quality.

## Offline Demo

Run `madd-vdr-demo`. It generates the fictitious VDR, ingests and indexes it, retrieves revenue,
customer, contract, debt, and EBITDA-adjustment evidence, groups unresolved revenue contexts by
source, builds bounded RAG context, demonstrates insufficient evidence, and runs the benchmark.

## Workstreams

The taxonomy covers financial, commercial, legal/contractual, and operational diligence. Tax, HR,
technology, cyber, regulatory, and ESG are extension categories; M0 does not implement specialist
analysis for them.

## Domain Models

- `DiligenceEngagement` records the target, optional buyer, transaction, scope, reporting currency,
  as-of date, materiality assumptions, and review status.
- `VdrDocument` records identity, document type, workstreams, entity, period, version,
  confidentiality, parse state, source metadata, and optional checksum.
- `DiligenceFact` represents one numeric, textual, date, or Boolean observation. Missing facts have
  `value=None`; unknown never becomes zero.
- `DiligenceFinding` represents an analyst-relevant conclusion with facts, evidence, severity,
  materiality, support, impact areas, risk context, and follow-up.

## Evidence / Provenance

`EvidenceReference` identifies a document or external source and may locate pages, section, table,
row, column, chunk, source-text span, period, and retrieval context. `ProvenanceChain` makes lineage
explicit: `Finding or Adjustment -> Fact -> Evidence -> Document`. Derived facts additionally
reference deterministic derivation metadata and input facts.

## Findings and Risks

Finding types distinguish red flags, risks, inconsistencies, adjustments, missing information,
follow-up needs, positive findings, and informational observations. Risks use qualitative likelihood
and narrative rationale, avoiding synthetic numeric confidence. Deal-impact categories include
valuation, purchase price, QoE, net debt, working capital, legal protections, closing, integration,
deal thesis, financing, and post-close operations.

## Severity / Materiality

Severity expresses the seriousness of a finding using unassessed, low, medium, high, or critical.
Materiality is modeled separately and may retain a qualitative band, amount, percentage with its
benchmark, threshold, and rationale. M0 does not infer one from the other or calculate either.

## Financial Adjustments

`FinancialAdjustment` records a proposed type, metric, nonnegative amount, explicit direction,
period, recurrence, evidence, support status, and analyst decision. `BalanceSheetItem` prepares
working-capital, debt-like, cash-like, and off-balance-sheet classifications. M0 performs no QoE,
working-capital, or net-debt calculation.

## Missing Information

`MissingInformation` retains the requested item, workstream, importance, reason, status, blocking
flag, and follow-up wording. `FollowUpQuestion` supports a structured request list and can later
retain responses with evidence.

## Human Review

`HumanReviewAction` records reviewer, action, rationale, timezone-aware timestamp, subject, prior
state, and resulting state. M6/7 applies finding approval/rejection, severity changes, conflict
resolution, nonmaterial conclusions, and requests for more evidence through a real checkpointed
pause/resume boundary. Adjustment actions remain in the M0 contract for later data-source adapters.

## Report / Summary Contracts

`ReportSectionContract` defines future report sections and their referenced findings, adjustments,
missing items, limitations, workstream, and approval requirement. `DiligenceSummary` and
`WorkstreamSummary` provide typed counts and review status for future graph, API, and reporting
layers. They contain structured state only and generate no report text in M0.

## AI vs Deterministic Logic

Future AI assistance may classify documents, interpret text, propose candidate facts and red flags,
compare semantic statements, draft grounded explanations, and propose follow-up questions. These
outputs remain candidates tied to evidence and review status.

The controlled pilot now implements one such candidate path: an optional finding-review rationale
draft bounded to attached evidence. It validates citations, numerical claims, token/cost limits, and
provider policy, then requires explicit reviewer use and the ordinary human review submission. The
default local demonstration provider exercises these controls without claiming a live model call;
approved external HTTPS providers remain opt-in configuration.

Deterministic Python will own arithmetic, normalization, reconciliation, QoE, working-capital and
net-debt calculations, thresholds, rule-based checks, and explicit severity/materiality policies.
The LLM will not be the authoritative calculator.

## LangChain vs LangGraph

LangGraph is used for durable-in-process state transitions, conditional routing, bounded retry
loops, checkpointing, and the real analyst interrupt/resume boundary. LangChain is not used as a
general orchestration layer. This project keeps provider protocols and retrieval services small and
framework-neutral; the offline V1 requires no live model.

## Design lineage from the original portfolio

M0 has no runtime imports from Projects 1–4. Those are independent packages without a shared stable
API. This project adapts their proven patterns inside its own bounded context and exposes protocols for
later adapters. See [Project 1–4 reuse](docs/project-1-4-reuse.md).

M1/2 adapts Project 1's conservative normalization, page/index provenance, provider-neutral
embedding boundary, and retrieval contracts. It adapts Project 4's BM25, weighted hybrid fusion,
metadata filters, atomic index updates, and quality warnings. No private cross-project module is
imported. See [VDR intelligence and RAG](docs/vdr-intelligence-rag.md).

M4/5 adapts Project 4's retained-conflict, source-priority, grounded-explanation, and failure-data
patterns. It adds no cross-project runtime import and no LangChain or LangGraph dependency. See
[Project 1–4 reuse](docs/project-1-4-reuse.md).

## Development

```powershell
py -3.11 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -e ".[dev]"
& .\.venv\Scripts\python.exe -m ruff check .
& .\.venv\Scripts\python.exe -m ruff format --check .
& .\.venv\Scripts\python.exe -m mypy
& .\.venv\Scripts\python.exe -m pytest
```

The offline Northstar fixture covers clean financial data, conflicting revenue, an EBITDA add-back,
customer concentration, a change-of-control clause, missing debt data, debt-like and working-capital
items, a high-severity finding, and an analyst review action.

## Roadmap

- **M0 — Architecture + Due-Diligence Data Models: implemented**
- **M1/2 — Virtual Data Room Intelligence + RAG: implemented**
- **M3 — Financial Due Diligence + Quality of Earnings: implemented**
- **M4/5 — Specialist Due-Diligence Agents + Cross-Document Risk Investigation: implemented**
- **M6/7 — LangGraph Orchestration + Human Review + Diligence Report + Evaluation + API/Demo: implemented**

**Version 1.0.0 is complete.**

## Project quick reference

| Topic | V1 answer |
| --- | --- |
| Business problem | Find, quantify, review, and report material VDR risks with evidence |
| Inputs / outputs | Engagement plus VDR files → calculations, findings, conflicts, review decisions, report |
| AI / M&A concepts | Hybrid RAG, specialist agents, LangGraph/HITL / QoE, EBITDA, NWC, net debt |
| Demo / tests / evaluation | `madd-agent-demo`; commands above; 14 deterministic scenarios |
| Relationship | Supplies diligence finance, risks, and evidence to P6 through a native-local adapter |
| Limitation | Synthetic VDR, bounded workstreams, trusted local checkpoints, no production confidentiality controls |
