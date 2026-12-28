"""Combined CP and approval objects from different sources."""
import unittest

from checklist.domain.directives import resolve
from checklist.domain.ledger import build
from checklist.domain.normalize import normalize
from checklist.domain.phrase_match import expand
from checklist.models.decide import decide
from checklist.results.merge import merge
from checklist.results.owners import targets


class CombinedTests(unittest.IsolatedAsyncioTestCase):
    def sample(self, modern):
        assets = [dict(cltlId=str(i), cltlNm=f"示例路1号7层80{i}") for i in range(1, 7)]
        subs = [dict(gnrNm="示例有限公司", frmCtrTpNm="保证合同", subcontractNum="G1"),
                dict(gnrNm="张三", frmCtrTpNm="保证合同", subcontractNum="G2"),
                dict(gnrNm="甲公司", frmCtrTpNm="抵押合同", subcontractNum="M1")]
        subs[-1]["subcontractCollateralRelInfoList" if modern else "SubcontractCollateralRels"] = assets
        data = dict(cstNm="乙公司")
        data["subcontractInfoList" if modern else "subcontracts"] = subs
        facts = [dict(id="F1", name="押品", value="机器设备", negated=False),
                 dict(id="F2", name="保证人", value="李四", negated=False)]
        return normalize(data, facts)

    async def test_cp_materials_even_when_approval_only_mentions_equipment(self):
        def rule(name, types, condition, group):
            return dict(name=name, key=name, source="WORD", object_types=types,
                        condition=condition, directory=["签约", group])

        rules = [rule("保证合同", ["机构","自然人"], "采用保证担保时提供", "授信及担保合同"),
                 rule("抵押合同及抵押物清单", ["不动产","动产"], "采用抵押担保时提供", "授信及担保合同"),
                 rule("个人担保人身份证件", ["自然人"], "有个人担保人时提供", "个人担保人基本资料"),
                 rule("不动产权证", ["不动产"], "房产为押品时提供", "房产抵押"),
                 rule("借款合同或业务主合同", ["通用"], "办理本产品时提供", "授信及担保合同")]
        for modern in (True, False):
            graph = self.sample(modern)
            book = build(rules,graph,"签约")
            self.assertEqual([k[2] for k in book.expected if k[0]=="借款合同或业务主合同"], ["BUSINESS"])
            async def ask(node, batch, data, validator):
                return [dict(key=i["key"],action="UNKNOWN") for i in data["items"]]
            decisions = await decide(book,[],ask)
            kept = {row["key"][2] for row in decisions.rows if row["action"]=="KEEP"}
            self.assertEqual(kept, {"C1","C2","C3","R3","R5","A1","A2","A3","A4","A5","A6"})
            self.assertEqual(len(graph["contracts"][2]["assets"]),6)
            self.assertEqual(graph["roles"][-1]["name"], "李四")
            self.assertTrue(all("number" not in item["object"] for _,_,batch in decisions.batches
                                for item in batch["items"]))

    def test_equipment_once_and_six_distinguishable_property_titles(self):
        graph = self.sample(True)
        registry = targets(graph)
        orders = [dict(material="保险单",action="ADD",object=f"A{i}",quote="机器设备投保")
                  for i in range(1,7)]
        active,_ = resolve(orders,registry,[],"放款")
        self.assertEqual(list(active), [("A7","保险单")])
        rows = [dict(source="WORD",object=f"A{i}",name="产权证",key="W",product="甲",stage="签约")
                for i in range(1,7)]
        items,_ = merge(rows,graph,{})
        self.assertEqual(len(set(i["materialName"] for i in items)),6)
        self.assertIn("示例路1号7层801", items[0]["materialName"])

    def test_phrase_role_and_contract_match_word_once(self):
        graph = self.sample(False)
        row = dict(key="p",materials=[dict(key="m",name="保证合同",role="个人担保人（担保方式为保证）")])
        items,_,_ = expand([row],[dict(rowKey="p")],targets(graph),[],
                           {"保证合同": {"scope": "从合同"}})
        self.assertEqual([i["object"] for i in items],["C2"])
        word = dict(source="WORD",object="C2",key="w",name="保证合同",directory=["签约"],requirement="原件")
        result,_ = merge([dict(x,product="甲",stage="签约") for x in [word,*items]],graph,{})
        self.assertEqual(len(result),1)
        self.assertEqual(len(result[0]["sources"]),2)
        self.assertIn("G2",result[0]["materialName"])
