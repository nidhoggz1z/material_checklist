import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.m = feature("domain.reconcile")

    async def test_only_missing_once(self):
        from checklist.domain.normalize import normalize
        from checklist.domain.ledger import build
        from checklist.models.decide import decide
        graph = normalize(dict(subcontracts=[dict(gnrNm="甲公司"),dict(gnrNm="乙公司")]))
        rules = [dict(key=str(i),source="WORD",roles=["担保人"],name="证明"+str(i),
                      condition="额外条件") for i in range(10)]
        book = build(rules,graph,"放款")
        async def initial(node,batch,data,validate):
            return [dict(key=i["key"],refs=[i["key"][2]],action="UNKNOWN" if j==0 else "KEEP",reason="判断")
                    for j,i in enumerate(data["items"][:-1])]
        decisions = await decide(book,[],initial)
        calls = []
        async def follow(node,batch,data,check):
            calls.append([i["key"] for i in data["items"]])
            return []
        audit = await self.m.reconcile(book,decisions,{},follow)
        self.assertEqual(calls,[[["4","放款","R3","C2"]], [["9","放款","R3","C2"]]])
        self.assertEqual(list(book.answers.values()).count("KEEP"),16)
        self.assertEqual(audit[-1]["after"],"MISSING")
        self.assertEqual(audit[0]["after"],"UNKNOWN")

    async def test_proven_and_waived(self):
        from checklist.domain.normalize import normalize
        from checklist.domain.ledger import build
        from checklist.models.decide import Decisions
        g = normalize(dict(subcontracts=[dict(gnrNm=n,frmCtrTpNm="保证") for n in ("甲公司","乙公司")]))
        book = build([dict(key="W",name="证明",roles=["担保人"],provide="必须",object_types=["机构"]),
                      dict(key="C",name="保证合同",provide="必须"),
                      dict(key="X",name="补件",provide="必须",condition="另有条件")],g,"签约")
        first = next(iter(book.expected))
        d = Decisions(rows=[dict(key=list(first),action="EXCLUDE")])
        audit = await self.m.reconcile(book,d,{("R3","证明"):{"action":"WAIVE"}},None)
        self.assertEqual([r["after"] for r in audit],["EXCLUDE","WAIVED","KEEP","KEEP","MISSING"])
        self.assertEqual(audit[0]["before"],"EXCLUDE")
