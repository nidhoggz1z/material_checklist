import unittest

from checklist.domain.ledger import build
from checklist.domain.normalize import normalize
from checklist.domain.reconcile import reconcile
from checklist.models.decide import decide


def fact(key, name, value, **extra):
    return dict(id=key, name=name, value=value, negated=False, **extra)


def machine_book(condition="机器设备、原辅材料或产品为押品时提供", method="抵押", count=4):
    data = dict(cstNm="甲公司", grtstlRcmbNm=method)
    facts = [fact(f"F{i}", "押品", f"XY{i}设备", assetType="机器设备") for i in range(3)]
    rules = [dict(key=f"W{i}", source="WORD", name=f"文件{i}", condition=condition,
                  provide="放款", object_types=["动产"], directory=["放款资料", "机器设备、原辅材料及产品抵押"])
             for i in range(count)]
    return build(rules, normalize(data, facts), "放款")


class Stability(unittest.IsolatedAsyncioTestCase):
    def test_personal_guarantee_does_not_create_enterprise_or_steal_assets(self):
        for kind in (None, "自然人"):
            full = "甲乙丙科技有限公司"
            quote = "全部授信由实际控制人张三（单身）提供个人无限连带责任保证担保"
            facts = [fact("F1", "担保方式", "个人无限连带责任保证担保", subject=full, partyType=kind, quote=quote),
                     fact("F2", "保证人", "张三", quote=quote),
                     fact("F3", "押品", "XY1设备", subject=full)]
            g = normalize(dict(cstNm="甲乙丙"), facts)
            self.assertEqual([o["name"] for o in g["roles"]], ["甲乙丙", "张三"])
            self.assertEqual(g["assets"][0]["owner"], "R1")
            self.assertIn(("F1", "GUARANTOR_REVIEW"), g["ignored"])

    def test_no_self_guarantee_or_unsubstantiated_method_but_keep_evidenced_party(self):
        facts = [fact("F1", "担保方式", "保证", subject="甲公司", quote="甲公司借款，由乙公司提供保证"),
                 fact("F2", "担保方式", "保证", subject="乙公司", quote="甲公司借款，由乙公司提供保证"),
                 fact("F3", "担保方式", "保证", subject="丙公司", quote="借款人采用保证方式"),
                 fact("F4", "保证人", "甲公司")]
        self.assertEqual([x["name"] for x in normalize(dict(cstNm="甲公司"), facts)["roles"]], ["甲公司", "乙公司"])

    async def test_mortgaged_machines_have_one_applicability_and_individual_waivers(self):
        book = machine_book()
        async def no_model(*args):
            self.fail("explicit equipment collateral condition can be decided locally")
        d = await decide(book, [], no_model, count=2)
        audit = await reconcile(book, d, {("A2", "文件1"):dict(action="WAIVE")}, no_model)
        self.assertEqual(len(audit), 12)
        self.assertEqual([x["key"][:3] for x in audit if x["after"] != "KEEP"], [["W1","放款","A2"]])
        self.assertEqual(sum(x["after"]=="WAIVED" for x in audit), 1)

    async def test_review_entire_unknown_batch_once_no_forced_keep(self):
        book = machine_book(method="质押", count=1)
        calls = []
        async def unknown(node, batch, payload, validator):
            calls.append(batch)
            return [dict(key=x["key"],action="UNKNOWN") for x in payload["items"]]
        d = await decide(book, [], unknown)
        audit = await reconcile(book,d,{},unknown)
        self.assertEqual(calls, ["0","0"])
        self.assertTrue(all(x["asked"] and x["after"]=="UNKNOWN" and x["needsReview"] for x in audit))

    async def test_conflicting_equipment_across_batches_reviewed_once(self):
        book = machine_book(condition="另有设备条件", count=1)
        async def initial(node,batch,payload,validator):
            return [dict(key=x["key"],action="KEEP" if batch=="0" else "EXCLUDE") for x in payload["items"]]
        d = await decide(book,[],initial,count=2)
        async def review(node,batch,payload,validator):
            self.assertIn("review", payload)
            return [dict(key=x["key"],action="KEEP") for x in payload["items"]]
        audit = await reconcile(book,d,{},review)
        self.assertTrue(all(x["asked"] and x["after"]=="KEEP" and not x["needsReview"] for x in audit))

    async def test_same_object_same_condition_opposite_actions_are_reviewed(self):
        book = build([dict(key=k, source="WORD", condition="项目取得许可时提供", name=k)
                      for k in ("甲", "乙")], normalize({}), "放款")
        async def opposite(node, batch, payload, validator):
            return [dict(key=x["key"], action=a) for x,a in zip(payload["items"], ["KEEP","EXCLUDE"])]
        d = await decide(book, [], opposite)
        audit = await reconcile(book, d, {}, opposite)
        self.assertTrue(all(x["asked"] and x["needsReview"] for x in audit))

    def test_equipment_insurance_trace_keeps_requirements_separate_per_asset(self):
        from checklist.results.merge import merge
        graph = normalize(dict(cstNm="甲公司", grtstlRcmbNm="抵押"),
                          [fact("F1","押品","XY1设备"), fact("F2","押品","XY2设备")])
        def item(key, obj, name, source="WORD", stage="放款"):
            return dict(source=source, key=key, product="甲", stage=stage, directory=[],
                        name=name, object=obj, requirement="受益人要求" if source=="APPROVAL" else "")
        specific = "机器设备、原辅材料或产品保险单及缴费凭证"
        rows = [item("s","A1", specific), item("g","A1","其他抵押物保险单及缴费凭证"),
                item("a","A1","抵押物保险手续","APPROVAL","放款、签约"),
                item("b","A2","抵押物保险手续","APPROVAL"), item("c","A1","抵押物保险手续","APPROVAL","签约"),
                item("d","A1","补充保险批单","APPROVAL"), item("e","A1","抵押物保险单","APPROVAL")]
        items,trace = merge(rows, graph, {})
        self.assertEqual(len(items),4)
        self.assertEqual(len(trace),7)
        sources = next(x for x in items if x["name"]==specific)["sources"]
        self.assertEqual({s["key"] for s in sources}, {"s","g","a","e"})
        self.assertTrue(any(s["requirement"]=="受益人要求" for s in sources))

    def test_attachment_reference_is_not_an_extra_submission(self):
        from checklist.domain.directives import resolve
        from checklist.results.owners import targets
        objects = targets(normalize({}, [fact("F1","押品","XY1设备")]))
        row = dict(object="A1", material="抵押物清单", action="ADD", quote="追加设备抵押（详见抵押物清单）")
        active, ignored = resolve([row], objects, [], "放款")
        self.assertFalse(active)
        self.assertEqual(ignored[0]["reason"], "ATTACHMENT_REFERENCE")
        for explicit in (dict(row,quote="详见抵押物清单，放款前提交抵押物清单"),
                         dict(row,quote="另需提供抵押物清单"),dict(row,action="WAIVE")):
            active, ignored = resolve([explicit], objects, [], "放款")
            self.assertEqual(active["A1","抵押物清单"]["action"], explicit["action"])
            self.assertEqual(ignored, [])
