import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.m = feature("results.merge")

    def test_order_and_equivalence(self):
        import random
        from checklist.domain.normalize import normalize
        g = normalize(dict(replyCstNm="甲",subcontracts=[dict(gnrNm="甲",gnrId="1"),
                                                        dict(gnrNm="甲",gnrId="1")]))
        a = dict(name="资 料",directory=["放款","主体"],product="贷",stage="放款",
                 object="R2",requirement="原件",order=1)
        rows = [dict(a,key=s,source=s,basis=s) for s in ["WORD","GRC","PHRASE","APPROVAL"]]
        rows.extend([dict(rows[0],key="b",object="R3"),dict(rows[0],key="c",requirement="复印件"),
                     dict(rows[0],key="d",directory=["放款","合同"]),dict(rows[0],key="e",object="R1")])
        merged,trace = self.m.merge(rows,g,{})
        self.assertEqual(len(merged),4)
        self.assertEqual(len(trace),8)
        main = max(merged,key=lambda r:len(r["sources"]))
        self.assertEqual(len(main["sources"]),5)
        self.assertEqual(main["basis"],"APPROVAL")
        self.assertEqual(main["materialOwner"],"甲（担保人）")
        random.Random(7).shuffle(rows)
        self.assertEqual(merged,self.m.merge(rows,g,{})[0])

    def test_distinct_scope_and_suppression(self):
        from checklist.domain.normalize import normalize
        g = normalize(dict(subcontracts=[{},{}]))
        rows = [dict(name="合同",key=o,object=o,source="WORD",stage="签约",product="贷") for o in ("C1","C2")]
        items,_ = self.m.merge(rows,g,{})
        self.assertEqual(len(items),2)
        self.assertEqual(items[0]["materialName"],items[1]["materialName"])
        self.assertEqual(items[0]["materialOwner"],"担保人")
        self.assertTrue(items[0]["unmapped"])
        self.assertEqual(len(self.m.merge(rows,g,{("C2","合同"):{"action":"WAIVE"}})[0]),1)
