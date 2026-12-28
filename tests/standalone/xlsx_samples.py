from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Font


SHEET = "审批决议话术库对应材料"
HEADER = ("模块话术序号", "标准话术", "对应的放款影像材料")


def workbook(*, sheet=SHEET, rows=None, merge=None, rules=None):
    book = Workbook()
    page = book.active
    page.title = sheet
    page.append(HEADER)
    if rows is None:
        rows = {
            2: ("P-1", "有明确条件", "借款人：\n1.1 合同文件\n（1）同意函\n（2）授权书\n1.2 身份证明"),
            4: ("P-1", "有不同条件", "担保人：\n1.1 担保材料"),
        }
    for number, values in rows.items():
        for column, value in enumerate(values, 1):
            page.cell(row=number, column=column, value=value)
    page["A20"].font = Font(bold=True)
    if merge:
        page.merge_cells(merge)
    if rules is not None:
        mappings = book.create_sheet("材料匹配规则")
        mappings.append(["话术材料名称", "归属范围", "匹配清单名称", "一级目录", "二级目录", "空白合同优先批复材料"])
        for rule in rules:
            mappings.append(rule)
    stream = BytesIO()
    book.save(stream)
    book.close()
    return stream.getvalue()
