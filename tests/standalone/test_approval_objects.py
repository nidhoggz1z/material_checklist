import unittest
from types import SimpleNamespace

from checklist.domain.normalize import normalize
from checklist.domain.ledger import build
from checklist.models.decide import decide
from checklist.models.profiles import Profile
from checklist.sources.ocr import PageText


class ApprovalObjects(unittest.IsolatedAsyncioTestCase):
    async def test_personal_guarantee_without_model_decisions(self):
        names = ("个人担保人身份证件", "个人担保人单身证明、婚姻证明及配偶身份证件",
                 "担保确认书", "核保影像", "个人担保人征信查询件", "个人担保人全国法院被执行人信息查询件")
        rules = [dict(key=str(i), source="WORD", name=n, object_types=["自然人"], roles=["担保人"],
                      directory=["合同签约资料" if i < 4 else "放款资料"],
                      condition=("有企业或个人保证人，或由第三方质押存单或结构性存款时提供"
                                 if i in (2, 3) else "有个人担保人时提供")) for i,n in enumerate(names)]
        async def ask(*args):
            self.fail("Personal guarantee requirements should be resolved locally")
        for name in ("张三", "张三（单身）", "张三(无法识别)", "张三（婚姻状态未知"):
            facts = [dict(id="F1", name="保证人", value=name, negated=False)]
            graph = normalize(dict(cstNm="甲公司"), facts)
            self.assertEqual(graph["roles"][-1]["name"], "张三")
            for stage, count in (("签约、放款", 6), ("签约", 4), ("放款", 2)):
                result = await decide(build(rules, graph, stage), facts, ask)
                self.assertEqual(sum(r["action"] == "KEEP" for r in result.rows), count)
        cp = dict(subcontracts=[dict(gnrNm="张三（未识别）", frmCtrTpNm="保证合同"),
                                dict(gnrNm="甲公司（上海）", frmCtrTpNm="保证合同")])
        self.assertEqual([r["name"] for r in normalize(cp, facts)["roles"][1:]], ["张三", "甲公司（上海）"])

    def test_equipment_from_separate_ocr_fragments(self):
        from checklist.domain.equipment import schedule
        text = "设备机型\n数量（台）\nAA41\n2\nBB32\n3\n合计\n5\nPIFU123"
        page = PageText.build(1, text, method="PADDLE_OCR", quality="ok")
        self.assertEqual(list(schedule([page])), ["AA41", "BB32"])

    def test_models_per_equipment_and_not_summary(self):
        from checklist.domain.equipment import expand_equipment
        text = "附件：抵押物清单\n设备机型数量（台）\nAA41\nBB32\nCC55\n合计 7"
        pages = [PageText.build(1, text, method="ocr", quality="ok")]
        rules = [dict(key=str(i), source="WORD", name="保险单", directory=["放款资料", group],
                      object_types=["动产"]) for i,group in enumerate(("机器设备、原辅材料及产品抵押","其他抵押物","机动车抵押"))]
        for values in ([("机器设备", None)], [("机器设备", None), ("AA41、BB32、CC55机器设备（合计7台）","机器设备")],
                       [("AA41设备", None), ("BB32机器设备", None), ("CC55", "机器设备")]):
            facts = [dict(name="押品", id=f"F{i}", value=v, parent=p, negated=False) for i,(v,p) in enumerate(values)]
            graph = normalize({}, expand_equipment(facts, pages))
            self.assertEqual([a["asset"] for a in graph["assets"]], ["AA41设备","BB32设备","CC55设备"])
            self.assertEqual([k[0] for k in build(rules,graph,"放款").expected], ["0"]*3+["1"]*3)
        self.assertFalse(expand_equipment([], pages))

    async def test_checks_participate_in_both_rule_sources(self):
        rows = [dict(key=s, source=s, name="核查资料", provide="放款核查项", kind="CHECK")
                for s in ("WORD", "GRC")]
        book = build(rows, normalize({}), "放款")
        async def ask(node, batch, data, validator):
            item, = data["items"]
            self.assertEqual(item["rule"]["provide"], "放款核查项")
            return [dict(key=item["key"], action="KEEP")]
        result = await decide(book, [], ask)
        self.assertEqual({r["key"][0] for r in result.rows}, {"WORD", "GRC"})

    def test_prompts_collect_all_product_scopes(self):
        for node in ("approval_facts", "approval_directives"):
            prompt = Profile.bundled(node, "local", "test").prompt
            self.assertIn("所有产品", prompt)
            self.assertNotIn("只处理 targetProduct", prompt)
            self.assertNotIn("其他产品专属信息不输出", prompt)

    def test_low_temperature(self):
        cfg = SimpleNamespace(model_kind="deepseek")
        self.assertEqual(Profile.bundled("approval_facts", "local", "test").body(cfg, {})["temperature"], 0)
