"""Deal-isolated, evidence-only equity research over uploaded public documents."""

from __future__ import annotations

from dataclasses import dataclass

from typing_extensions import TypedDict

from ma_due_diligence.domain import DiligenceWorkstream, DocumentType
from ma_due_diligence.persistence import PilotDatabase, StoredDocumentStatus
from ma_due_diligence.retrieval.embedding import DeterministicHashEmbedder
from ma_due_diligence.retrieval.index import InMemoryDiligenceIndex
from ma_due_diligence.retrieval.models import RetrievalFilters
from ma_due_diligence.retrieval.service import HybridDiligenceRetriever
from ma_due_diligence.vdr.models import DiligenceChunk


@dataclass(frozen=True, slots=True)
class ResearchTopic:
    key: str
    title: str
    question: str
    keywords: tuple[str, ...]


TOPICS = (
    ResearchTopic(
        "business",
        "Business model",
        "products services customers revenue segments",
        ("product", "service", "customer", "segment", "business"),
    ),
    ResearchTopic(
        "growth",
        "Revenue and growth",
        "revenue sales growth year quarter period",
        ("revenue", "sales", "growth"),
    ),
    ResearchTopic(
        "profitability",
        "Profitability",
        "gross margin operating profit EBITDA net income",
        ("margin", "profit", "ebitda", "income"),
    ),
    ResearchTopic(
        "cash",
        "Cash flow and balance sheet",
        "operating cash flow free cash flow debt liquidity",
        ("cash", "debt", "liquidity"),
    ),
    ResearchTopic(
        "risks",
        "Risks and outlook",
        "risk uncertainty guidance outlook competition",
        ("risk", "guidance", "outlook", "competition"),
    ),
    ResearchTopic(
        "valuation",
        "Valuation inputs",
        "shares outstanding earnings per share enterprise value",
        ("shares", "earnings", "valuation", "enterprise"),
    ),
)


class EvidenceCard(TypedDict):
    document_id: str
    filename: str
    chunk_id: str
    pages: list[int]
    sheet_name: str | None
    cell_range: str | None
    section: str | None
    text: str
    score: float


class ResearchSectionPayload(TypedDict):
    key: str
    title: str
    question: str
    status: str
    evidence: list[EvidenceCard]


class ResearchBriefPayload(TypedDict):
    workspace_id: str
    company: str
    as_of_date: str
    document_count: int
    chunk_count: int
    method: str
    sections: list[ResearchSectionPayload]
    limitations: list[str]


class ResearchSearchPayload(TypedDict):
    question: str
    evidence: list[EvidenceCard]
    warning: str


class EquityResearchService:
    """Build inspectable evidence cards; never infer an investment conclusion."""

    def __init__(self, database: PilotDatabase) -> None:
        self._database = database

    def brief(self, deal_id: str) -> ResearchBriefPayload:
        deal = self._database.get_deal(deal_id)
        if deal is None:
            raise KeyError("workspace not found")
        if deal.transaction_type != "equity_research":
            raise ValueError("equity research requires an equity workspace")
        retriever, filenames, document_count, chunk_count = self._retriever(deal_id)
        sections: list[ResearchSectionPayload] = []
        for topic in TOPICS:
            evidence = self._retrieve(retriever, deal_id, topic.question, filenames, topic.keywords)
            sections.append(
                {
                    "key": topic.key,
                    "title": topic.title,
                    "question": topic.question,
                    "status": "evidence_to_review" if evidence else "evidence_gap",
                    "evidence": evidence,
                }
            )
        return {
            "workspace_id": deal_id,
            "company": deal.target_name,
            "as_of_date": deal.as_of_date.isoformat(),
            "document_count": document_count,
            "chunk_count": chunk_count,
            "method": "Offline token-hash/BM25 hybrid retrieval; excerpts are leads, not verified conclusions.",
            "sections": sections,
            "limitations": [
                "Company identity, filing period, accounting basis, and source authority need analyst verification.",
                "No live prices, filings feed, valuation, target price, or investment recommendation.",
                "A match does not establish that the excerpt answers the research question.",
            ],
        }

    def search(self, deal_id: str, question: str) -> ResearchSearchPayload:
        if not question.strip() or len(question) > 500:
            raise ValueError("question must contain 1 to 500 characters")
        deal = self._database.get_deal(deal_id)
        if deal is None:
            raise KeyError("workspace not found")
        if deal.transaction_type != "equity_research":
            raise ValueError("equity research requires an equity workspace")
        retriever, filenames, _, _ = self._retriever(deal_id)
        evidence = self._retrieve(retriever, deal_id, question, filenames, ())
        return {
            "question": question.strip(),
            "evidence": evidence,
            "warning": "No supported answer found."
            if not evidence
            else "Review the cited excerpts before drawing a conclusion.",
        }

    def _retriever(self, deal_id: str) -> tuple[HybridDiligenceRetriever, dict[str, str], int, int]:
        records = tuple(
            record
            for record in self._database.list_documents(deal_id)
            if record.status in {StoredDocumentStatus.INDEXED, StoredDocumentStatus.PARTIAL}
        )
        chunks: list[DiligenceChunk] = []
        filenames: dict[str, str] = {}
        for record in records:
            filenames[record.document_id] = record.original_filename
            for raw in self._database.list_document_chunks(deal_id, record.document_id):
                text = raw.get("text")
                if not isinstance(text, str) or not text.strip():
                    continue
                chunk_index = raw.get("chunk_index")
                if not isinstance(chunk_index, int):
                    continue
                type_value = raw.get("document_type")
                stream_values = raw.get("workstreams")
                document_type = (
                    DocumentType(type_value) if isinstance(type_value, str) else DocumentType.OTHER
                )
                workstreams = (
                    tuple(
                        DiligenceWorkstream(item) for item in stream_values if isinstance(item, str)
                    )
                    if isinstance(stream_values, list)
                    else ()
                )
                chunks.append(
                    DiligenceChunk(
                        chunk_id=f"{record.document_id}:chunk:{chunk_index}",
                        engagement_id=deal_id,
                        document_id=record.document_id,
                        chunk_index=chunk_index,
                        text=text,
                        document_type=document_type,
                        workstreams=workstreams or (DiligenceWorkstream.FINANCIAL,),
                        source_path=record.original_filename,
                        page_numbers=_integer_tuple(raw.get("page_numbers")),
                        physical_page_indexes=_integer_tuple(raw.get("physical_page_indexes")),
                        section=_optional_text(raw.get("section")),
                        sheet_name=_optional_text(raw.get("sheet_name")),
                        row_numbers=_integer_tuple(raw.get("row_numbers")),
                        cell_range=_optional_text(raw.get("cell_range")),
                        content_fingerprint=str(
                            raw.get("content_fingerprint", record.plaintext_sha256)
                        ),
                    )
                )
        index = InMemoryDiligenceIndex(DeterministicHashEmbedder())
        index.index(tuple(chunks))
        return HybridDiligenceRetriever(index), filenames, len(records), len(chunks)

    @staticmethod
    def _retrieve(
        retriever: HybridDiligenceRetriever,
        deal_id: str,
        question: str,
        filenames: dict[str, str],
        keywords: tuple[str, ...],
    ) -> list[EvidenceCard]:
        response = retriever.retrieve(question, filters=RetrievalFilters(deal_id), top_k=12)
        selected = [
            item
            for item in response.results
            if item.lexical_score > 0
            and (not keywords or any(word in item.text.casefold() for word in keywords))
        ][:3]
        return [
            {
                "document_id": item.document_id,
                "filename": filenames[item.document_id],
                "chunk_id": item.chunk_id,
                "pages": list(item.evidence.page_numbers),
                "sheet_name": item.evidence.sheet_name,
                "cell_range": item.evidence.cell_range,
                "section": item.evidence.section,
                "text": item.text[:1200],
                "score": round(item.fused_score, 3),
            }
            for item in selected
        ]


def _integer_tuple(value: object) -> tuple[int, ...]:
    return tuple(item for item in value if isinstance(item, int)) if isinstance(value, list) else ()


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def brief_markdown(brief: ResearchBriefPayload) -> str:
    """Export the unapproved evidence working paper, without invented synthesis."""

    lines = [
        f"# Equity research evidence working paper: {brief['company']}",
        "",
        f"Workspace as-of date: {brief['as_of_date']}",
        f"Indexed documents: {brief['document_count']}",
        "",
        "This is a source review aid, not a verified research report or investment recommendation.",
        "",
    ]
    for section in brief["sections"]:
        lines.extend([f"## {section['title']}", ""])
        evidence = section["evidence"]
        if not evidence:
            lines.extend(["Evidence gap: no matching excerpt was found.", ""])
            continue
        for item in evidence:
            locator = ", ".join(str(page) for page in item["pages"]) or "page unavailable"
            lines.extend(
                [
                    f"- Source: {item['filename']} | {item['chunk_id']} | pages: {locator}",
                    f"  Excerpt: {str(item['text']).replace(chr(10), ' ')}",
                ]
            )
        lines.append("")
    lines.extend(["## Limitations", ""])
    for limitation in brief["limitations"]:
        lines.append(f"- {limitation}")
    return "\n".join(lines) + "\n"
