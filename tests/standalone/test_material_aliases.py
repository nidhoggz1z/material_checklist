import unittest

from checklist.catalog.phrases import index_phrases
from checklist.domain.normalize import normalize
from .xlsx_samples import workbook
from checklist.results.merge import merge
from checklist.results.projection import project


def row(name, obj, source="WORD", stage=None):
    return dict(name=name, object=obj, source=source, key=obj + name, product="贷",
                stage=stage or ("签约" if source == "WORD" else "放款、签约"),
                directory=["合同签约资料"] if source == "WORD" else [])


MORTGAGE = "抵押合同及抵押物清单"
EQUIPMENT = "抵押物清单（含机器设备机身序列编号）"
FAMILY = "个人担保人单身证明、婚姻证明及配偶身份证件"
ID = "个人担保人及配偶身份证件"
CREDIT = "担保人及配偶征信查询件"
MARRIAGE = "个人担保人婚姻证明/单身证明"


class MaterialAliases(unittest.TestCase):
    def setUp(self):
        self.rules = index_phrases(workbook(rules=[
            ("借款合同", "整笔", "借款合同或业务主合同", "合同签约资料", "授信及担保合同"),
            ("担保确认书（核保专用）", "主体", "担保确认书", "合同签约资料", "核保材料"),
            (FAMILY, "主体", None, "合同签约资料", "个人担保人基本资料"),
            (MORTGAGE, "从合同", None, None, None, EQUIPMENT),
            ("抵押合同", "从合同", MORTGAGE, None, None, EQUIPMENT),
            (ID, "主体", FAMILY), (MARRIAGE, "主体", FAMILY), (CREDIT, "主体", FAMILY),
        ])).rules

    def test_empty_subcontracts_and_phrase_aliases(self):
        graph = normalize(dict(cstNm="甲公司", grtstlRcmbNm="保证、抵押", subcontracts=[{}, {}, {}]),
                          [dict(name="保证人", value="张三", id="F1", negated=False)])
        rows = [row(MORTGAGE, c) for c in ("C1", "C2", "C3")]
        self.assertEqual(len(merge(rows, graph, {}, self.rules)[0]), 1)
        rows += [row(EQUIPMENT, "R1", "APPROVAL"), row("借款合同或业务主合同", "BUSINESS"),
                 row("借款合同", "R1", "PHRASE"), row("担保确认书", "R5"), row(FAMILY, "R5")]
        rows += [row(m, "R5", "PHRASE") for m in (ID, MARRIAGE, CREDIT, "担保确认书（核保专用）")]
        items, trace = merge(rows, graph, {}, self.rules)
        self.assertCountEqual([i["materialName"] for i in items], [
            "甲公司-" + EQUIPMENT, "甲公司-合同签约资料-借款合同或业务主合同",
            "张三-合同签约资料-担保确认书", "张三-合同签约资料-" + FAMILY])
        self.assertEqual(len(trace), len(rows))
        self.assertEqual(sum(t["status"] == "OUTPUT" for t in trace), 4)
        self.assertEqual(items, merge(rows[::-1], graph, {}, self.rules)[0])
        self.assertEqual(len(project(items, "2026-12-24")["rows"]), 4)

    def test_keep_real_contracts_and_unrelated_credit(self):
        graph = normalize(dict(cstNm="甲公司", subcontracts=[
            dict(gnrNm="张三", subcontractNum=k, frmCtrTpNm="抵押合同") for k in ("A", "B")]))
        rows = [row(MORTGAGE, "C1"), row(MORTGAGE, "C2"), row("抵押合同", "C1", "PHRASE"),
                row(EQUIPMENT, "R1", "APPROVAL"), row(ID, "R2", "PHRASE"),
                row(CREDIT, "R2", "PHRASE"), row(CREDIT, "R3", "PHRASE"),
                row("个人担保人征信查询件", "R2", stage="放款")]
        items, _ = merge(rows, graph, {}, self.rules)
        self.assertCountEqual([(i["name"], i["object"]) for i in items], [
            (MORTGAGE, "C1"), (MORTGAGE, "C2"), (EQUIPMENT, "R1"), (ID, "R2"),
            (CREDIT, "R3"), ("个人担保人征信查询件", "R2")])

    def test_phrase_only_names_and_waiver(self):
        graph = normalize(dict(cstNm="甲公司", subcontracts=[dict(gnrNm="张三")]))
        rows = [row(FAMILY, "R2", "PHRASE"), row("担保确认书", "R2", "PHRASE"),
                row("借款合同或业务主合同", "R1", "PHRASE")]
        rules = index_phrases(workbook(rules=[
            (FAMILY, "主体", None, "合同签约资料", "个人担保人基本资料"),
            ("担保确认书", "主体", None, "合同签约资料", "核保材料"),
            ("借款合同或业务主合同", "整笔", None, "合同签约资料", "授信及担保合同")
        ])).rules
        items, _ = merge(rows, graph, {}, rules)
        self.assertCountEqual([i["name"] for i in items], [FAMILY, "担保确认书", "借款合同或业务主合同"])
        self.assertEqual({i["directory"][0] for i in items}, {"合同签约资料"})
        items, trace = merge(rows, graph, {("R2", FAMILY): {"action": "WAIVE"}}, rules)
        self.assertEqual(len(items), 2)
        self.assertEqual(sum(t["status"] == "WAIVE" for t in trace), 1)

    def test_editing_the_sheet_controls_names_and_waivers(self):
        graph = normalize(dict(cstNm="甲公司"))
        rows = [row("自定义合同", "R1", "PHRASE"), row("主文件", "BUSINESS")]
        self.assertEqual(index_phrases(workbook()).rules, {})
        self.assertEqual(len(merge(rows, graph, {})[0]), 2)
        rules = index_phrases(workbook(rules=[("自定义合同", "整笔", "主文件", "自定义目录")])).rules
        items, _ = merge(rows, graph, {}, rules)
        self.assertEqual([i["name"] for i in items], ["主文件"])
        items, _ = merge(rows[:1], graph, {}, rules)
        self.assertEqual(items[0]["materialName"], "甲公司-自定义目录-自定义合同")
        items, _ = merge(rows, graph, {("BUSINESS", "主文件"): {"action": "WAIVE"}}, rules)
        self.assertFalse(items)
