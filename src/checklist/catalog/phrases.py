"""Read and index the authoritative phrase workbook from frozen bytes."""
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import re
from xml.etree import ElementTree
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from phrase_rules import FILENAME, HEADER, SHEET_NAME

from checklist.domain.directives import semantic


_NUMBERED = re.compile(r"(\d+(?:\.\d+)+)(?![\d.])\s*(\S.*)")
_CHILD = re.compile(r"[（(](\d+)[）)]\s*(\S.*)")


class PhraseLayoutError(ValueError):
    code = "RULE_LAYOUT_INVALID"

    def __init__(self, position: str, reason: str):
        self.file = FILENAME
        self.sheet = SHEET_NAME
        self.position = position
        super().__init__(f"{FILENAME}/{SHEET_NAME}/{position}: {reason}")


@dataclass(frozen=True, slots=True)
class PhraseMaterial:
    key: str
    name: str
    role: str | None
    group: str | None
    item: int
    original_line: str


@dataclass(frozen=True, slots=True)
class PhraseRow:
    key: str
    row: int
    display_id: str
    phrase: str
    original_material_text: str
    materials: tuple[PhraseMaterial, ...]


@dataclass(frozen=True, slots=True)
class PhraseIndex:
    sheet: str
    digest: str
    rows: tuple[PhraseRow, ...]
    rules: dict[str, dict]

    def find(self, keys) -> tuple[PhraseRow, ...]:
        wanted = frozenset(keys)
        return tuple(row for row in self.rows if row.key in wanted)


def _materials(text: str, row: int) -> tuple[PhraseMaterial, ...]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    role = group = None
    group_number = item = 0
    result = []
    role_start = None

    for index, line in enumerate(lines):
        if line.endswith(("：", ":")):
            if role_start == len(result):
                raise PhraseLayoutError(f"C{row}", "Role heading has no material entries")
            role, group = line[:-1].strip(), None
            if not role:
                raise PhraseLayoutError(f"C{row}", "Missing role name")
            role_start = len(result)
            continue
        numbered, child = _NUMBERED.fullmatch(line), _CHILD.fullmatch(line)
        if numbered:
            group_number += 1
            item = 0
            group = None
            if index + 1 < len(lines) and _CHILD.fullmatch(lines[index + 1]):
                group = numbered[2].strip()
                continue
            name = numbered[2].strip()
        elif child and group is not None:
            name = child[2].strip()
        else:
            raise PhraseLayoutError(f"C{row}", "Ambiguous material number or group")
        item += 1
        if not name:
            raise PhraseLayoutError(f"C{row}", "Missing material name")
        result.append(PhraseMaterial(f"{SHEET_NAME}/{row}/{group_number}/{item}", name, role, group, item, line))

    if not result or role_start == len(result):
        raise PhraseLayoutError(f"C{row}", "Material entries are incomplete")
    return tuple(result)


def _data_rows(sheet):
    for cells in sheet.iter_rows():
        values = []
        for cell in cells:
            if cell.data_type == "f":
                raise PhraseLayoutError(cell.coordinate, "Formula cells are unsupported")
            if cell.value is None or (isinstance(cell.value, str) and not cell.value.strip()):
                continue
            if cell.column > 3:
                raise PhraseLayoutError(cell.coordinate, "Unexpected extra column")
            values.append(cell)
        if values:
            yield values


def _matching_rules(workbook):
    """Optional worksheet. Ignore headings and the maintenance notes below the rows."""
    sheet = "材料匹配规则"
    if sheet not in workbook.sheetnames:
        return {}
    rules = {}
    for cells in workbook[sheet].iter_rows(min_row=2, max_col=6, values_only=True):
        name, scope, match, first, second, preferred = (str(v or "").strip() for v in cells)
        if name and scope:
            rules[semantic(name)] = dict(scope=scope, match=semantic(match or name),
                                         directory=[s for s in (first, second) if s],
                                         preferred=semantic(preferred))
    return rules


def index_phrases(raw: bytes) -> PhraseIndex:
    try:
        workbook = load_workbook(BytesIO(raw), read_only=False, data_only=False, keep_links=False)
    except (OSError, ValueError, TypeError, BadZipFile, ElementTree.ParseError, KeyError, InvalidFileException):
        raise PhraseLayoutError("workbook", "Unreadable XLSX file") from None
    try:
        if SHEET_NAME not in workbook.sheetnames:
            raise PhraseLayoutError("workbook", "Required worksheet is missing")
        sheet = workbook[SHEET_NAME]
        for merged in sheet.merged_cells.ranges:
            if merged.min_col <= 3:
                raise PhraseLayoutError(str(merged), "Merged data cells are ambiguous")
        source_rows = _data_rows(sheet)
        header = next(source_rows, ())
        if [cell.value for cell in header] != HEADER:
            raise PhraseLayoutError(f"row {header[0].row if header else 1}", "Incorrect column headers")
        rows = []
        for cells in source_rows:
            row = cells[0].row
            if len(cells) != 3:
                raise PhraseLayoutError(f"row {row}", "Incomplete phrase or material data")
            identity, phrase, materials = cells
            if type(identity.value) not in (str, int, float) or identity.is_date:
                raise PhraseLayoutError(identity.coordinate, "Invalid display ID")
            for cell in (phrase, materials):
                if not isinstance(cell.value, str) or cell.data_type == "e":
                    raise PhraseLayoutError(cell.coordinate, "Expected text")
            rows.append(PhraseRow(f"{SHEET_NAME}/{row}", row, str(identity.value).strip(), phrase.value.strip(),
                                  materials.value, _materials(materials.value, row)))
        if not rows:
            raise PhraseLayoutError("worksheet", "No phrase rows")
        return PhraseIndex(SHEET_NAME, sha256(raw).hexdigest(), tuple(rows), _matching_rules(workbook))
    finally:
        workbook.close()
