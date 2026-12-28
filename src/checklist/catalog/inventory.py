"""Build rule and directory indexes without applying any business rules."""
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile

from .docx import LayoutReadError, read_docx_layout


_WORD_SUFFIX = "材料清单.docx"
_GRC_SUFFIX = "GRC材料清单.docx"
_FIRST_COLUMNS = ("提供要求", "适用条件及材料要求", "规程依据")
_OBJECT_TYPES = frozenset(("通用", "自然人", "机构", "不动产", "动产", "权利"))
_GROUP_NO = re.compile(r"\d+(?:\.\d+)*")


class RuleLayoutError(ValueError):
    code = "RULE_LAYOUT_INVALID"

    def __init__(self, file: str, table: int, row: int, reason: str):
        self.file = file
        self.table = table
        self.row = row
        super().__init__(f"{file}: table {table}, row {row}: {reason}")


@dataclass(frozen=True, slots=True)
class Group:
    table: int
    row: int
    number: str
    title: str


@dataclass(frozen=True, slots=True)
class Rule:
    key: str
    source: str
    product: str
    table: int
    row: int
    number: str
    cells: tuple[str, ...]
    groups: tuple[Group, ...]
    kind: str
    policy_basis: str
    object_types: tuple[str, ...]
    roles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class WordIndex:
    file: str
    product: str
    source: str
    digest: str
    text: str
    groups: tuple[Group, ...]
    rules: tuple[Rule, ...]


def source_identity(file: str) -> tuple[str, str]:
    suffix = _GRC_SUFFIX if file.endswith(_GRC_SUFFIX) else _WORD_SUFFIX
    product = file.removesuffix(suffix).rstrip("_").strip()
    if not file.endswith(suffix) or not product:
        raise RuleLayoutError(file, 0, 0, "Missing product name or unsupported file name")
    source = "GRC" if suffix == _GRC_SUFFIX else "WORD"
    return source, product


def _scope(raw: str) -> tuple[str, ...]:
    return tuple(piece.strip() for piece in re.split(r"[、，,；;\n]", raw.strip()))


def index_word(file: str, raw: bytes) -> WordIndex:
    source, product = source_identity(file)
    digest = sha256(raw).hexdigest()
    try:
        layout = read_docx_layout(raw)
    except LayoutReadError as error:
        raise RuleLayoutError(file, error.table, error.row, str(error)) from None
    except (OSError, BadZipFile, ET.ParseError, KeyError, TypeError, ValueError):
        raise RuleLayoutError(file, 0, 0, "Unreadable Word document") from None
    if not layout.tables:
        raise RuleLayoutError(file, 0, 0, "Missing rules table")

    all_groups, rules = [], []
    for table in layout.tables:
        if not table.rows:
            raise RuleLayoutError(file, table.number, 1, "Missing table header")
        header, *rows = table.rows
        columns = tuple(cell.strip() for cell in header.cells)
        count = len(columns)
        expected_extra = {"适用对象类型", "适用角色"} if source == "GRC" else {"适用对象类型"}
        if (count not in ((6,) if source == "GRC" else (5, 6))
                or header.has_unsupported_merge or header.spans != (1,) * count
                or columns[0] != "编号" or columns[1] not in {"材料名称", "材料名称或核查事项"}
                or columns[2:5] != _FIRST_COLUMNS or (count == 6 and columns[5] not in expected_extra)):
            raise RuleLayoutError(file, table.number, 1, f"Invalid table header: {columns!r}")

        groups: list[Group] = []
        detail_count = len(rules)
        for row in rows:
            cells = row.cells
            locator = (file, table.number, row.number)
            if row.has_unsupported_merge:
                raise RuleLayoutError(*locator, "Unsupported merged cells")
            number = cells[0].strip() if cells else ""
            if row.spans == (1, count - 1) and _GROUP_NO.fullmatch(number.rstrip(".")) and cells[1].strip():
                number = number.rstrip(".")
                groups = [group for group in groups if number.startswith(group.number + ".")]
                group = Group(table.number, row.number, number, cells[1].strip())
                groups.append(group)
                all_groups.append(group)
                continue
            if row.spans != (1,) * count or not cells[1].strip():
                raise RuleLayoutError(*locator, "Incomplete rule row")
            scope = _scope(cells[5]) if count == 6 else ()
            if scope and ("" in scope or len(set(scope)) != len(scope)
                          or (source == "WORD" and not set(scope) <= _OBJECT_TYPES)):
                raise RuleLayoutError(*locator, "Invalid or repeated scope values")
            policy = "\n".join((*table.context, cells[4])).strip() if source == "GRC" else cells[4]
            rules.append(Rule(
                json.dumps([source, digest, table.number, row.number], separators=(",", ":")),
                source, product, table.number, row.number,
                number or f"table:{table.number}/row:{row.number}", cells, tuple(groups),
                "CHECK" if "核查项" in cells[2] else "MATERIAL", policy,
                scope if source == "WORD" else (), scope if source == "GRC" else (),
            ))
        if len(rules) == detail_count:
            raise RuleLayoutError(file, table.number, 1, "Table has no detail rows")
    return WordIndex(file, product, source, digest, layout.text, tuple(all_groups), tuple(rules))
