"""Keep retrieval reuse and finding comparisons scoped to one deal and source."""

from collections import Counter
from dataclasses import dataclass, replace
from hashlib import sha256
from os import environ

from ma_due_diligence.domain import EvidenceReference, HumanReviewAction
from ma_due_diligence.retrieval.models import evidence_from_chunk
from ma_due_diligence.retrieval.service import HybridRetrievalConfig
from ma_due_diligence.specialists.models import (
    AttributedFinding,
    DiligenceQuestion,
    QuestionEvidence,
)
from ma_due_diligence.specialists.plans import PLANS_BY_WORKSTREAM
from ma_due_diligence.vdr.models import DiligenceChunk, VdrCorpus

ChunkKey = tuple[str, int]
FindingKey = tuple[str, str, str, str]


@dataclass(frozen=True, slots=True)
class FindingSnapshot:
    finding_id: str
    key: FindingKey
    fingerprint: str


@dataclass(frozen=True, slots=True)
class RerunBaseline:
    run_id: str
    report_available: bool
    retrieval_signature: str | None
    chunks: dict[str, ChunkKey]
    questions: tuple[DiligenceQuestion, ...]
    evidence: tuple[QuestionEvidence, ...]
    findings: tuple[FindingSnapshot, ...]
    approvals: dict[str, HumanReviewAction]


def chunk_keys(corpus: VdrCorpus, *, demo: bool) -> dict[str, ChunkKey]:
    documents = {
        item.document.document_id: f"{index}:{item.document.filename}"
        if demo
        else item.document.document_id
        for index, item in enumerate(corpus.documents)
    }
    return {
        chunk.chunk_id: (documents[chunk.document_id], chunk.chunk_index) for chunk in corpus.chunks
    }


def retrieval_signature(corpus: VdrCorpus, keys: dict[str, ChunkKey], *, demo: bool) -> str:
    documents = tuple(
        (item.document.filename, None if demo else item.document.checksum_sha256)
        for item in corpus.documents
    )
    chunks = tuple(
        (
            keys[chunk.chunk_id],
            chunk.content_fingerprint,
            chunk.document_type,
            chunk.workstreams,
            chunk.page_numbers,
            chunk.physical_page_indexes,
            chunk.section,
            chunk.clause_number,
            chunk.table_id,
            chunk.sheet_name,
            chunk.row_numbers,
            chunk.cell_range,
            chunk.period,
        )
        for chunk in corpus.chunks
    )
    plans = tuple(
        (workstream, plan.top_k_per_query) for workstream, plan in PLANS_BY_WORKSTREAM.items()
    )
    return _fingerprint(
        (
            "hybrid-retrieval-v2",
            environ.get("MADD_RELEASE_SHA", "development"),
            HybridRetrievalConfig(),
            plans,
            demo,
            documents,
            chunks,
            tuple((issue.code, issue.message) for issue in corpus.issues),
        )
    )


def remap_evidence(
    previous: QuestionEvidence,
    previous_keys: dict[str, ChunkKey],
    chunks: dict[ChunkKey, DiligenceChunk],
    run_id: str,
) -> QuestionEvidence | None:
    mapped = []
    for match in previous.response.results:
        key = previous_keys.get(match.chunk_id)
        if key is None or key not in chunks:
            return None
        chunk = chunks[key]
        mapped.append(
            replace(
                match,
                engagement_id=run_id,
                document_id=chunk.document_id,
                source_path=chunk.source_path,
                chunk_id=chunk.chunk_id,
                evidence=evidence_from_chunk(chunk),
            )
        )
    return replace(
        previous, response=replace(previous.response, engagement_id=run_id, results=tuple(mapped))
    )


def finding_snapshots(
    findings: tuple[AttributedFinding, ...], corpus: VdrCorpus, *, demo: bool
) -> tuple[FindingSnapshot, ...]:
    documents = {
        item.document.document_id: (
            f"{index}:{item.document.filename}" if demo else item.document.document_id,
            None if demo else item.document.checksum_sha256,
        )
        for index, item in enumerate(corpus.documents)
    }

    def evidence_identity(evidence: EvidenceReference) -> str:
        return _fingerprint(
            (
                documents.get(evidence.document_id or ""),
                evidence.source_type,
                evidence.external_source_reference,
                evidence.source_text,
                evidence.page_numbers,
                evidence.section,
                evidence.table,
                evidence.row,
                evidence.column,
                evidence.sheet_name,
                evidence.cell_range,
                evidence.span_start,
                evidence.span_end,
                evidence.period,
            )
        )

    snapshots = []
    for item in findings:
        finding = item.finding
        key = (
            finding.workstream.value,
            finding.category,
            finding.affected_topic or "",
            finding.title,
        )
        fingerprint = _fingerprint(
            (
                key,
                finding.description,
                finding.finding_type,
                finding.severity,
                finding.materiality,
                finding.support_status,
                finding.status,
                finding.impact_areas,
                finding.potential_deal_impact,
                finding.recommended_follow_up,
                finding.risk,
                item.uncertainty,
                item.contributing_agents,
                tuple(sorted(evidence_identity(evidence) for evidence in finding.evidence)),
                bool(item.conflict_ids or finding.conflicting_fact_ids),
            )
        )
        snapshots.append(FindingSnapshot(finding.finding_id, key, fingerprint))
    return tuple(snapshots)


def compare_findings(
    previous: tuple[FindingSnapshot, ...], current: tuple[FindingSnapshot, ...]
) -> tuple[dict[str, str], tuple[tuple[str, FindingKey], ...]]:
    """Map exact, unambiguous equivalents and list additions, changes and removals."""
    prior_counts = Counter(item.key for item in previous)
    current_counts = Counter(item.key for item in current)
    prior_by_key = {item.key: item for item in previous}
    current_by_key = {item.key: item for item in current}
    equivalent = {}
    changes: list[tuple[str, FindingKey]] = []
    for key, finding in current_by_key.items():
        prior = prior_by_key.get(key)
        if prior is None:
            changes.append(("added", key))
        elif (
            prior_counts[key] == current_counts[key] == 1
            and prior.fingerprint == finding.fingerprint
        ):
            equivalent[finding.finding_id] = prior.finding_id
        else:
            changes.append(("changed", key))
    changes.extend(("removed", key) for key in prior_by_key if key not in current_by_key)
    return equivalent, tuple(changes)


def _fingerprint(value: object) -> str:
    return sha256(repr(value).encode()).hexdigest()
