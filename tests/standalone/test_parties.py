import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.m = feature("domain.normalize")

    def test_identity_contracts_and_roles(self):
        data = dict(replyCstNm="甲", contractInfo=dict(cstNm="甲",cstId="1"),
                    subcontractInfoList=[dict(gnrNm="甲",gnrId="1",frmCtrTpNm="保证金质押",
                        jntGnrInfInfoList=[dict(cstNm="甲",cstId="2")],
                        subcontractCollateralRelInfoList=[dict(cltlNm="房产",cltlTp="动产"),dict(cltlNm="应收账款")]),
                        dict(gnrNm="甲",frmCtrTpNm="保证抵押"), {}])
        graph = self.m.normalize(data)
        roles = graph["roles"]
        self.assertEqual([r["party"] for r in roles], ["P1","P1","P2","P3","P4"])
        self.assertEqual([r["name"] for r in roles][-1],"担保人")
        self.assertEqual(roles[1]["methods"], ["质押"])
        self.assertEqual(roles[3]["methods"], ["保证","抵押"])
        self.assertEqual([a["type"] for a in graph["assets"]], ["不动产","权利"])
        self.assertEqual(graph["assets"][0]["owner"], roles[1]["key"])
        self.assertEqual(graph["business"]["owner"], roles[0]["key"])

    def test_scope_blocking_and_supplement(self):
        fact = dict(id="F1",name="押品",parent="C",value="房产",negated=False)
        for rows, count in [(None,1),([],0),([dict(cltlId="车",cltlTp="车")],1)]:
            sub = dict(subcontractNum="C",subcontractCollateralRelInfoList=rows)
            graph = self.m.normalize(dict(subcontractInfoList=None,subcontracts=[sub]), [fact])
            self.assertEqual(len(graph["assets"]),count)
            if count:
                self.assertEqual(graph["assets"][0]["path"],"F1")
        self.assertFalse(self.m.normalize(dict(subcontractInfoList=[],subcontracts=[sub]),[fact])["assets"])

    def test_joint_and_relatives(self):
        sub = dict(gnrNm="乙",jntGnrInfInfoList=[],jntGnrInfs=[dict(cstNm="甲")])
        g = self.m.normalize(dict(subcontracts=[sub]), [dict(id="F1",name="配偶",subject="乙",
                                                             value="丙",negated=False)])
        self.assertEqual([r["role"] for r in g["roles"]],["借款人","担保人","配偶"])
        self.assertEqual(g["roles"][-1]["owner"],g["roles"][1]["key"])
