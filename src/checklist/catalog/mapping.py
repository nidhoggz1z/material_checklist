"""The optional, operator-maintained CP product to Word template workbook."""
from contextlib import closing
from io import BytesIO

from openpyxl import load_workbook

from .versions import PublicationError


MAPPING = "产品模板映射表.xlsx"


class MappingError(PublicationError):
    """Messages contain row numbers only, never private cell values."""


def product_templates(raw: bytes, templates: set[str]) -> dict[str, str]:
    try:
        with closing(load_workbook(BytesIO(raw), read_only=True, keep_links=False)) as book:
            if len(book.worksheets) != 1:
                raise MappingError("映射表应只有一个工作表")
            sheet = book.worksheets[0]
            sheet.reset_dimensions()
            result = {}
            for number, row in enumerate(sheet.rows, 1):
                if any(c.value is not None and c.data_type != "s" for c in row):
                    raise MappingError(f"映射表第 {number} 行须为纯文本")
                values = [(c.value or "").strip() for c in row]
                if number > 1 and not any(values):
                    continue
                if len(values) < 2 or not all(values[:2]) or any(values[2:]):
                    raise MappingError(f"映射表第 {number} 行须填写且只填写两列")
                product, template = values[:2]
                if number == 1:
                    if (product, template) != ("产品名称", "中间态产品模板"):
                        raise MappingError("映射表表头应为产品名称、中间态产品模板")
                elif product in result:
                    raise MappingError(f"映射表第 {number} 行产品名称重复")
                elif template not in templates:
                    raise MappingError(f"映射表第 {number} 行找不到对应的 Word 模板")
                else:
                    result[product] = template
            if not result:
                raise MappingError("产品模板映射表为空")
            return result
    except MappingError:
        raise
    except Exception as exc:
        # Invalid OOXML may raise parser-specific exceptions containing cell text.
        raise MappingError("无法解析产品模板映射表") from exc
