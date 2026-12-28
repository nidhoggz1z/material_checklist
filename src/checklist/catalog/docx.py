"""Read Word layout and physical rows from snapshot bytes."""
from dataclasses import dataclass
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from docx_reader import W, Numbering, value


@dataclass(frozen=True, slots=True)
class Row:
    number: int
    cells: tuple[str, ...]
    spans: tuple[int, ...]
    has_unsupported_merge: bool


@dataclass(frozen=True, slots=True)
class Table:
    number: int
    rows: tuple[Row, ...]
    context: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Layout:
    text: str
    tables: tuple[Table, ...]


def _blocks(container):
    for child in container:
        if child.tag in (W + "sdt", W + "sdtContent", W + "customXml"):
            yield from _blocks(child)
        elif child.tag in (W + "p", W + "tbl"):
            yield child
        elif child.tag not in (W + "sectPr", W + "tcPr", W + "sdtPr", W + "sdtEndPr"):
            raise ValueError("Unsupported Word block")


def _paragraph(element, numbering: Numbering) -> str:
    parts = []
    for node in element.iter():
        if node.tag == W + "t":
            parts.append(node.text or "")
        elif node.tag == W + "tab":
            parts.append("\t")
        elif node.tag in (W + "br", W + "cr"):
            parts.append("\n")
    return numbering.label(element) + "".join(parts)


def _read_row(row, number: int, numbering: Numbering) -> Row:
    texts, spans = [], []
    unsupported_merge = False
    if any(item.tag not in (W + "trPr", W + "tblPrEx", W + "tc") for item in row):
        raise ValueError("Unsupported Word table row")
    for cell in row.findall(W + "tc"):
        props = cell.find(W + "tcPr")
        if props is not None and any(props.find(W + name) is not None for name in ("vMerge", "hMerge")):
            unsupported_merge = True
        spans.append(int(value(props, "gridSpan", "1")))
        blocks = tuple(_blocks(cell))
        if any(block.tag != W + "p" for block in blocks):
            raise ValueError("Nested Word rule tables are unsupported")
        texts.append("\n".join(_paragraph(block, numbering) for block in blocks))
    return Row(number, tuple(texts), tuple(spans), unsupported_merge)


class LayoutReadError(ValueError):
    def __init__(self, table: int, row: int, message: str):
        self.table = table
        self.row = row
        super().__init__(message)


def read_docx_layout(raw: bytes) -> Layout:
    with ZipFile(BytesIO(raw)) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
        numbering = Numbering(archive)
    body = root.find(W + "body")
    if body is None:
        raise ValueError("Word document has no body")
    parts, context, tables = [], [], []
    for element in _blocks(body):
        if element.tag == W + "p":
            text = _paragraph(element, numbering)
            if text.strip():
                parts.append(text)
                context.append(text)
            continue

        table_number = len(tables) + 1
        if any(item.tag not in (W + "tblPr", W + "tblGrid", W + "tr") for item in element):
            raise LayoutReadError(table_number, 1, "Unsupported table layout")
        rows = []
        for row_number, element_row in enumerate(element.findall(W + "tr"), 1):
            try:
                rows.append(_read_row(element_row, row_number, numbering))
            except (TypeError, ValueError) as error:
                raise LayoutReadError(table_number, row_number, str(error)) from None
        tables.append(Table(table_number, tuple(rows), tuple(context)))
        parts.extend(("[表格开始]", *("\t".join(row.cells) for row in rows), "[表格结束]"))
    return Layout("\n".join(parts), tuple(tables))
