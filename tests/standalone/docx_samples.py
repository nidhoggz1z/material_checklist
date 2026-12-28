from io import BytesIO
from xml.sax.saxutils import escape
from zipfile import ZipFile


HEADERS = ("编号", "材料名称", "提供要求", "适用条件及材料要求", "规程依据")


def document(rows, *, header="示例规则依据"):
    def paragraph(text, numbered=False):
        num = '<w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>' if numbered else ""
        return f"<w:p>{num}<w:r><w:t>{escape(text)}</w:t></w:r></w:p>"

    contents = []
    for row in rows:
        cells = []
        for cell in row:
            text, span = cell if isinstance(cell, tuple) else (cell, 1)
            properties = f'<w:tcPr><w:gridSpan w:val="{span}"/></w:tcPr>' if span != 1 else ""
            cells.append(f'<w:tc>{properties}{paragraph("" if text is None else text, text is None)}</w:tc>')
        contents.append("<w:tr>" + "".join(cells) + "</w:tr>")
    namespace = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("word/document.xml",
                         f'<w:document xmlns:w="{namespace}"><w:body>{paragraph(header)}'
                         + "<w:tbl>" + "".join(contents) + "</w:tbl></w:body></w:document>")
        archive.writestr("word/numbering.xml", f'<w:numbering xmlns:w="{namespace}">'
                         '<w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0">'
                         '<w:start w:val="1"/><w:lvlText w:val="%1"/></w:lvl></w:abstractNum>'
                         '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>')
    return data.getvalue()


def rule_document(title="示例材料"):
    return document([HEADERS, ("1", ("签约", 4)), ("1.1", title, "必须", "", "示例条款")])


def grc_document(title="示例 GRC 材料"):
    return document([(*HEADERS, "适用对象类型"), ("1", ("放款", 5)),
                     ("1.1", title, "必须", "", "示例条款", "借款人、经办行")])
