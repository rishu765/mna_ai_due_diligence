"""Offline parsers preserving page, section, table, sheet, row, and cell provenance."""

from __future__ import annotations

import csv
import unicodedata
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, cast
from xml.etree import ElementTree
from zipfile import ZipFile

import pymupdf
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from ma_due_diligence.domain import VdrDocument
from ma_due_diligence.errors import DocumentParseError, UnsupportedDocumentError
from ma_due_diligence.vdr.models import (
    DocumentFormat,
    ElementKind,
    ParsedElement,
    ParsedVdrDocument,
)

_CLAUSE_PATTERN = __import__("re").compile(r"^(?P<number>\d+(?:\.\d+)*)[.)]?\s+(?P<body>.+)")
_WORD_NAMESPACES = (
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
)
_WORD_BODY_LIMIT = 16 * 1024 * 1024


def normalize_source_text(text: str) -> str:
    """Normalize encoding controls and line endings without rewriting values."""

    text = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    return "".join(
        character
        for character in text
        if character in {"\n", "\t"} or unicodedata.category(character) != "Cc"
    )


class VdrDocumentParser:
    def __init__(
        self,
        *,
        ocr_enabled: bool = False,
        pdf_table_extraction: bool = False,
    ) -> None:
        self._ocr_enabled = ocr_enabled
        self._pdf_table_extraction = pdf_table_extraction

    def parse(self, path: Path, document: VdrDocument) -> ParsedVdrDocument:
        suffix = path.suffix.casefold()
        try:
            if suffix == ".pdf":
                return self._pdf(path, document)
            if suffix in {".txt", ".md", ".markdown"}:
                format_ = DocumentFormat.MARKDOWN if suffix != ".txt" else DocumentFormat.TEXT
                return self._text(path, document, format_)
            if suffix == ".csv":
                return self._csv(path, document)
            if suffix == ".xlsx":
                return self._xlsx(path, document)
            if suffix == ".docx":
                return self._docx(path, document)
            if suffix in {".html", ".htm"}:
                return self._html(path, document)
        except DocumentParseError:
            raise
        except Exception as error:
            raise DocumentParseError(f"unable to parse {path.name}: {error}") from error
        raise UnsupportedDocumentError(f"unsupported document format: {path.suffix or '<none>'}")

    def _pdf(self, path: Path, document: VdrDocument) -> ParsedVdrDocument:
        elements: list[ParsedElement] = []
        warnings: list[str] = []
        try:
            with pymupdf.open(path) as pdf:  # type: ignore[no-untyped-call]
                if not pdf.is_pdf:
                    raise DocumentParseError("PDF contents are invalid")
                if pdf.page_count == 0:
                    raise DocumentParseError("PDF is empty")
                if pdf.needs_pass:
                    raise DocumentParseError("encrypted PDF is not supported")
                for page_index in range(pdf.page_count):
                    page_number = page_index + 1
                    try:
                        page = pdf.load_page(page_index)
                        # PDF newlines often mark visual line wraps within a paragraph.
                        blocks = cast(
                            list[tuple[float, float, float, float, str, int, int]],
                            page.get_text("blocks"),
                        )
                    except (RuntimeError, ValueError):
                        warnings.append(f"Page {page_number} could not be read.")
                        continue
                    text = normalize_source_text(
                        "\n\n".join(" ".join(block[4].split()) for block in blocks if block[6] == 0)
                    )
                    if not text.strip() and self._ocr_enabled:
                        text = self._ocr_page(page, page_index + 1, warnings)
                    if self._pdf_table_extraction:
                        elements.extend(self._pdf_tables(page, page_index + 1, warnings))
                    if not text.strip():
                        warnings.append(
                            f"Page {page_index + 1} has no extractable text after OCR."
                            if self._ocr_enabled
                            else f"Page {page_index + 1} has no extractable text; OCR not attempted."
                        )
                        continue
                    elements.extend(
                        _structured_text_elements(text, f"p{page_index + 1}", page_index + 1)
                    )
                page_count = pdf.page_count
        except DocumentParseError:
            raise
        except (pymupdf.EmptyFileError, pymupdf.FileDataError, RuntimeError) as error:
            raise DocumentParseError(f"invalid PDF: {error}") from error
        if not elements:
            raise DocumentParseError("PDF contains no extractable text")
        return ParsedVdrDocument(
            document, DocumentFormat.PDF, tuple(elements), page_count, tuple(warnings)
        )

    @staticmethod
    def _ocr_page(page: Any, page_number: int, warnings: list[str]) -> str:
        try:
            text_page = page.get_textpage_ocr(language="eng", dpi=150, full=True)
            return normalize_source_text(cast(str, page.get_text("text", textpage=text_page)))
        except (RuntimeError, ValueError):
            warnings.append(f"Page {page_number} OCR could not extract text.")
            return ""

    @staticmethod
    def _pdf_tables(
        page: Any,
        page_number: int,
        warnings: list[str],
    ) -> list[ParsedElement]:
        find_tables = getattr(page, "find_tables", None)
        if not callable(find_tables):
            return []
        try:
            finder = find_tables()
            tables = getattr(finder, "tables", ())
            elements: list[ParsedElement] = []
            for table_index, table in enumerate(tables, start=1):
                rows = table.extract()
                header = (
                    " | ".join("" if cell is None else str(cell) for cell in rows[0])
                    if rows
                    else None
                )
                for row_number, row in enumerate(rows, start=1):
                    cells = tuple("" if cell is None else str(cell) for cell in row)
                    if not any(cell.strip() for cell in cells):
                        continue
                    elements.append(
                        ParsedElement(
                            f"p{page_number}-table{table_index}-r{row_number}",
                            ElementKind.TABLE_ROW,
                            " | ".join(cells),
                            page_number,
                            page_number - 1,
                            table_id=f"p{page_number}-table{table_index}",
                            row_number=row_number,
                            cell_range=f"row:{row_number};columns:{len(cells)}",
                            nearby_context=None if row_number == 1 else header,
                        )
                    )
            return elements
        except Exception as error:
            warnings.append(f"Page {page_number} table extraction failed: {error}")
            return []

    def _text(
        self, path: Path, document: VdrDocument, format_: DocumentFormat
    ) -> ParsedVdrDocument:
        try:
            text = normalize_source_text(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as error:
            raise DocumentParseError(f"unable to read UTF-8 text: {error}") from error
        elements = _structured_text_elements(
            text, "text", None, markdown=format_ is DocumentFormat.MARKDOWN
        )
        if not elements:
            raise DocumentParseError("document is empty")
        return ParsedVdrDocument(document, format_, elements, None)

    def _csv(self, path: Path, document: VdrDocument) -> ParsedVdrDocument:
        elements: list[ParsedElement] = []
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle, strict=True))
        except (OSError, UnicodeDecodeError, csv.Error) as error:
            raise DocumentParseError(f"malformed CSV: {error}") from error
        nonempty = [row for row in rows if any(cell.strip() for cell in row)]
        if not nonempty:
            raise DocumentParseError("CSV is empty")
        header = " | ".join(nonempty[0])
        for row_number, row in enumerate(nonempty, start=1):
            last_column = get_column_letter(max(1, len(row)))
            text = " | ".join(row)
            context = None if row_number == 1 else header
            elements.append(
                ParsedElement(
                    f"csv-r{row_number}",
                    ElementKind.TABLE_ROW,
                    text,
                    table_id=path.stem,
                    row_number=row_number,
                    cell_range=f"A{row_number}:{last_column}{row_number}",
                    nearby_context=context,
                )
            )
        return ParsedVdrDocument(document, DocumentFormat.CSV, tuple(elements), None)

    def _xlsx(self, path: Path, document: VdrDocument) -> ParsedVdrDocument:
        try:
            workbook = load_workbook(path, read_only=True, data_only=True)
        except Exception as error:
            raise DocumentParseError(f"unreadable workbook: {error}") from error
        elements: list[ParsedElement] = []
        try:
            for sheet in workbook.worksheets:
                header: str | None = None
                for row_number, values in enumerate(sheet.iter_rows(values_only=True), start=1):
                    cells = tuple("" if value is None else str(value) for value in values)
                    if not any(value.strip() for value in cells):
                        continue
                    last_column = get_column_letter(max(1, len(cells)))
                    text = " | ".join(cells)
                    if header is None:
                        header = text
                    elements.append(
                        ParsedElement(
                            f"xlsx-{sheet.title}-r{row_number}",
                            ElementKind.SHEET_ROW,
                            text,
                            section=sheet.title,
                            table_id=f"{path.stem}:{sheet.title}",
                            sheet_name=sheet.title,
                            row_number=row_number,
                            cell_range=f"A{row_number}:{last_column}{row_number}",
                            nearby_context=None if row_number == 1 else header,
                        )
                    )
        finally:
            workbook.close()
        if not elements:
            raise DocumentParseError("workbook contains no populated cells")
        return ParsedVdrDocument(document, DocumentFormat.XLSX, tuple(elements), None)

    def _docx(self, path: Path, document: VdrDocument) -> ParsedVdrDocument:
        with ZipFile(path) as archive:
            with archive.open("word/document.xml") as handle:
                payload = handle.read(_WORD_BODY_LIMIT + 1)
            auxiliary = any(
                name.startswith(("word/header", "word/footer", "word/footnotes", "word/endnotes"))
                for name in archive.namelist()
            )
        if len(payload) > _WORD_BODY_LIMIT:
            raise DocumentParseError("Word body XML exceeds the 16 MiB limit")
        xml = payload.decode("utf-8-sig")
        if "<!DOCTYPE" in xml or "<!ENTITY" in xml or "\0" in xml:
            raise DocumentParseError("Word body contains an unsupported XML declaration")
        root = ElementTree.fromstring(xml)
        ns = next(
            (f"{{{uri}}}" for uri in _WORD_NAMESPACES if root.tag == f"{{{uri}}}document"), ""
        )
        body = root.find(f"{ns}body") if ns else None
        if body is None:
            raise DocumentParseError("Word document is missing its main body")
        revision_tags = {
            f"{ns}{tag}"
            for tag in (
                "ins",
                "del",
                "moveFrom",
                "moveTo",
                "moveFromRangeStart",
                "moveToRangeStart",
            )
        }
        if any(node.tag in revision_tags or node.tag.endswith("PrChange") for node in body.iter()):
            raise DocumentParseError("Accept or reject all tracked changes before uploading Word")
        elements: list[ParsedElement] = []
        section: str | None = None
        skipped = auxiliary
        for index, block in enumerate(body, start=1):
            block_id = f"docx-e{index}"
            if block.tag == f"{ns}tbl":
                elements.extend(_word_rows(block, ns, block_id, section))
                continue
            if block.tag != f"{ns}p":
                skipped |= block.tag != f"{ns}sectPr"
                continue
            text = _word_text(block, ns)
            if not text:
                continue
            style = block.find(f"{ns}pPr/{ns}pStyle")
            styled_heading = style is not None and style.get(f"{ns}val", "").casefold().startswith(
                "heading"
            )
            clause = _CLAUSE_PATTERN.match(text)
            kind = ElementKind.PARAGRAPH
            if styled_heading:
                section = text
                kind = ElementKind.HEADING
            elif clause:
                kind = ElementKind.CLAUSE
            elements.append(
                ParsedElement(
                    block_id,
                    kind,
                    text,
                    section=section,
                    clause_number=clause.group("number") if clause else None,
                )
            )
        skipped |= any(
            node.tag in {f"{ns}drawing", f"{ns}pict", f"{ns}sdt", f"{ns}object", f"{ns}altChunk"}
            for node in body.iter()
        )
        if not elements:
            raise DocumentParseError("Word body contains no readable paragraphs or table rows")
        warnings = (
            ("Word indexing covers main-body text and tables. Some content was skipped.",)
            if skipped
            else ()
        )
        return ParsedVdrDocument(document, DocumentFormat.DOCX, tuple(elements), None, warnings)

    def _html(self, path: Path, document: VdrDocument) -> ParsedVdrDocument:
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise DocumentParseError(f"unable to read HTML: {error}") from error
        parser = _StructuredHtmlParser()
        try:
            parser.feed(raw)
            parser.close()
        except Exception as error:
            raise DocumentParseError(f"malformed HTML: {error}") from error
        if not parser.elements:
            raise DocumentParseError("HTML contains no readable content")
        return ParsedVdrDocument(document, DocumentFormat.HTML, tuple(parser.elements), None)


def _word_text(paragraph: ElementTree.Element, ns: str) -> str:
    pieces = []
    for child in paragraph:
        runs = (child,) if child.tag == f"{ns}r" else child.findall(f"{ns}r")
        for run in runs:
            for part in run:
                if part.tag == f"{ns}t":
                    pieces.append(part.text or "")
                elif part.tag in {f"{ns}tab", f"{ns}br", f"{ns}cr"}:
                    pieces.append(" ")
    return " ".join(normalize_source_text("".join(pieces)).split())


def _word_rows(
    table: ElementTree.Element, ns: str, table_id: str, section: str | None
) -> list[ParsedElement]:
    elements = []
    header: str | None = None
    for row_number, row in enumerate(table.findall(f"{ns}tr"), start=1):
        cells = [
            " ".join(filter(None, (_word_text(p, ns) for p in cell.findall(f"{ns}p"))))
            for cell in row.findall(f"{ns}tc")
        ]
        if not any(cells):
            continue
        text = " | ".join(cells)
        elements.append(
            ParsedElement(
                f"{table_id}-r{row_number}",
                ElementKind.TABLE_ROW,
                text,
                section=section,
                table_id=table_id,
                row_number=row_number,
                cell_range=f"row:{row_number};columns:{len(cells)}",
                nearby_context=header,
            )
        )
        if header is None:
            header = text
    return elements


def _structured_text_elements(
    text: str, prefix: str, page_number: int | None, *, markdown: bool = False
) -> tuple[ParsedElement, ...]:
    blocks = [" ".join(block.split()) for block in text.split("\n\n") if block.strip()]
    if markdown:
        blocks = [
            part
            for block in text.split("\n\n")
            if block.strip()
            for part in (
                [line.strip() for line in block.splitlines()]
                if all(line.strip().startswith("|") for line in block.splitlines())
                else [" ".join(block.split())]
            )
        ]
    if len(blocks) == 1 and "\n" in text:
        blocks = [line.strip() for line in text.splitlines() if line.strip()]
    elements: list[ParsedElement] = []
    section: str | None = None
    for index, block in enumerate(blocks):
        stripped = block.lstrip("# ").strip()
        heading = block.startswith("#") or (len(stripped) < 100 and stripped.isupper())
        clause = _CLAUSE_PATTERN.match(stripped)
        table_like = "|" in stripped or "\t" in block
        if heading:
            kind = ElementKind.HEADING
            section = stripped
        elif clause:
            kind = ElementKind.CLAUSE
        elif table_like:
            kind = ElementKind.TABLE_ROW
        else:
            kind = ElementKind.PARAGRAPH
        elements.append(
            ParsedElement(
                f"{prefix}-e{index}",
                kind,
                stripped,
                page_number,
                None if page_number is None else page_number - 1,
                section,
                clause.group("number") if clause else None,
                f"{prefix}-table" if table_like else None,
            )
        )
    return tuple(elements)


class _StructuredHtmlParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements: list[ParsedElement] = []
        self._tag: str | None = None
        self._buffer: list[str] = []
        self._section: str | None = None
        self._row: list[str] = []
        self._cell: list[str] | None = None
        self._row_number = 0
        self._div_depth = 0
        self._div_text: list[str] = []
        self._ignored_tag: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if self._ignored_tag:
            return
        if tag in {"script", "style"}:
            self._ignored_tag = tag
            return
        if tag in {"div", "h1", "h2", "h3", "p", "li", "table"}:
            self._flush_div_text()
        if tag == "div":
            self._div_depth += 1
        if tag == "br" and self._div_depth and self._tag is None and self._cell is None:
            self._div_text.append(" ")
        if tag in {"h1", "h2", "h3", "p", "li"}:
            self._tag = tag
            self._buffer = []
        elif tag == "tr":
            self._row = []
        elif tag in {"td", "th"}:
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._ignored_tag:
            return
        if self._tag is not None:
            self._buffer.append(data)
        if self._cell is not None:
            self._cell.append(data)
        elif self._tag is None and self._div_depth:
            self._div_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._ignored_tag:
            if tag == self._ignored_tag:
                self._ignored_tag = None
            return
        if tag in {"td", "th"}:
            value = " ".join("".join(self._cell or []).split())
            self._row.append(value)
            self._cell = None
        elif tag == "tr" and self._row:
            self._row_number += 1
            text = " | ".join(self._row)
            self.elements.append(
                ParsedElement(
                    f"html-row-{self._row_number}",
                    ElementKind.TABLE_ROW,
                    text,
                    section=self._section,
                    table_id="html-table",
                    row_number=self._row_number,
                    cell_range=f"row:{self._row_number}",
                )
            )
            self._row = []
        elif tag == self._tag:
            text = " ".join("".join(self._buffer).split())
            if text:
                heading = tag.startswith("h")
                if heading:
                    self._section = text
                self.elements.append(
                    ParsedElement(
                        f"html-e{len(self.elements)}",
                        ElementKind.HEADING if heading else ElementKind.PARAGRAPH,
                        text,
                        section=self._section,
                    )
                )
            self._tag = None
            self._buffer = []
        elif tag == "div" and self._div_depth:
            self._flush_div_text()
            self._div_depth -= 1

    def _flush_div_text(self) -> None:
        text = " ".join("".join(self._div_text).split())
        self._div_text.clear()
        if text:
            self.elements.append(
                ParsedElement(
                    f"html-e{len(self.elements)}",
                    ElementKind.PARAGRAPH,
                    text,
                    section=self._section,
                )
            )
