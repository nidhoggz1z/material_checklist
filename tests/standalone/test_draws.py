import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.m = feature("domain.draws")

    def test_amount_and_conflict(self):
        rows = [dict(expdtrTamt="9999999.99"),dict(expdtrTamt="10000000"),
                {},dict(expdtrTamt=1,ccy="USD"),dict(fndsPymdNm="受托支付",expdtrTamt=10)]
        result = self.m.draws(dict(payoutInfoList=rows,payoutPreAcceptInfo=dict(dsbrAmt=4)),
                              [dict(name="支付方式",parent="D5",value="自主",id="F1",negated=False)])
        self.assertEqual([r["payment"] for r in result],["自主","受托",None,None,"受托"])
        self.assertEqual(len(result[-1]["conflicts"]),2)
        self.assertEqual(result[-1]["basis"],"payoutInfoList[4].fndsPymdNm")

    def test_scoped_sources(self):
        data = dict(payoutInfoList=[{}],payoutPreAcceptInfo=dict(dsbrAmt=10000000))
        self.assertEqual(self.m.draws(data)[0]["payment"],"受托")
        fact = dict(name="支付方式",parent="D1",value="自主支付",id="F1",negated=False)
        self.assertEqual(self.m.draws(data,[fact])[0]["basis"],"F1")
        data["payoutPreAcceptInfo"]["ccy"]="USD"
        self.assertIsNone(self.m.draws(data)[0]["payment"])
        self.assertFalse(self.m.draws(dict(payoutInfoList=[])))

    def test_pool_requires_actual_membership(self):
        facts = feature("domain.facts")
        self.assertFalse(facts.business({}, [dict(name="含产品池", value=True)]))
        self.assertTrue(facts.business(dict(cprsvPdPoolIndNm="是"), [])[0]["value"])
