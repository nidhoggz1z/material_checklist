import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.m = feature("domain.property_rules")

    async def test_groups_and_scope(self):
        from checklist.domain.ledger import build
        from checklist.domain.reconcile import reconcile
        from checklist.domain.predicates import evaluate
        from checklist.models.decide import Decisions
        if __package__:
            from .property_samples import sample
        else:
            from property_samples import sample
        for houses,rent,negative,stage,waive,total in [
                (1,False,False,"放款",False,5),(0,True,False,"放款",False,2),
                (1,True,False,"放款",False,7),(2,True,True,"放款",False,9),
                (1,True,False,"签约",False,0),(1,False,False,"放款",True,4)]:
            rules,graph,facts = sample(houses,rent,negative)
            book = build(rules,graph,stage)
            active = {("A1","房产评估"):dict(action="WAIVE")} if waive else {}
            def decide(r,o):
                return evaluate(r,o,graph=graph,facts=facts,product="经营性物业贷款",stage=stage)
            audit = await reconcile(book,Decisions(),active,None,decide)
            keys = [a["key"] for a in audit if a["after"]=="KEEP"]
            self.assertEqual(len(keys),total)
            self.assertEqual(sum(k[0]=="入库" for k in keys),int(bool(houses) and stage=="放款"))
            self.assertFalse(any(k[0]=="告知" for k in keys))
            for k in keys:
                self.assertEqual(k[1],"放款")
                self.assertIsNone(evaluate(*book.expected[tuple(k)],graph=graph,facts=facts,
                                           product="其他",stage=stage))
