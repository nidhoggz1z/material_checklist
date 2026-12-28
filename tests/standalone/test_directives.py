import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.m = feature("domain.directives")

        self.objects = {"a":dict(role="担保人",name="甲"),"b":dict(role="担保人",name="乙")}
        self.facts = [dict(id="F1",scope="贷",evidence=dict(quote="乙免交证明，另加交证明"))]
        self.row = dict(action="WAIVE",material="证明",stage="放款",object="b",ref="F1",conditions=[])

    def test_target_and_conflict(self):
        check = lambda rows: self.m.resolve(rows,self.objects,self.facts,"放款")
        active,rejected = check([self.row,dict(self.row,ref="其他产品"),dict(self.row,conditions=["F9"])])
        self.assertEqual(rejected, [])
        self.assertEqual(len(active["b","证明"]["history"]), 3)
        self.assertEqual(active[("b","证明")]["action"],"WAIVE")
        self.assertNotIn(("a","证明"),active)
        other = dict(self.row,action="ADD")
        self.assertEqual(check([self.row,other])[0]["b","证明"]["action"],"ADD")
        self.assertEqual(check([]),({},[]))

    def test_phrase_group_and_invalid(self):
        expand = feature("domain.phrase_match").expand
        rows = [dict(key="p1",materials=[dict(name=k,role="担保人",key=k,group="组") for k in "甲乙"])]
        hit = dict(row="p1",object="b",ref="F1")
        items,status,bad = expand(rows,[hit,dict(hit,row="p2"),dict(hit,object="c")],self.objects,self.facts)
        self.assertEqual((len(items),len(bad),status["p1"]),(4,1,"HIT"))
        self.assertEqual(expand(rows,[],self.objects,self.facts),([],{"p1":"NO_MATCH"},[]))
