import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.m = feature("domain.ledger")

    def test_object_coverage_and_conflicts(self):
        from checklist.domain.normalize import normalize
        from checklist.domain.draws import draws
        from checklist.sources.ocr import PageText
        from checklist.domain.evidence import locate
        page = PageText.build(1,"甲抵押房产，乙质押应收账款",method="text",quality="ok")
        facts = [dict(id=f"F{i}",parent=str(i),name="押品",value=v,negated=False,evidence=locate(page,v))
                 for i,v in enumerate(["房产","应收账款"])]
        graph = normalize(dict(subcontracts=[dict(gnrNm=n,subcontractNum=str(i))
                                             for i,n in enumerate("甲乙")]), facts)
        graph["draws"] = draws(dict(payoutInfoList=[dict(expdtrTamt=i) for i in (1,10000000)]))
        rules = [dict(key="G",roles=["担保人"]),dict(key="A",target="asset"),
                 dict(key="D",target="draw")]
        result = self.m.build(rules,graph,"放贷")
        self.assertEqual([k[2] for k in result.expected], ["R2","R3","A1","A2","D1","D2"])
        self.assertEqual([a["path"] for a in graph["assets"]],["F0","F1"])
        self.assertEqual([f["evidence"]["page"] for f in facts],[1,1])
        self.assertEqual([d["payment"] for d in graph["draws"]],["自主","受托"])
        first = next(iter(result.expected))
        result.answer(first,"KEEP")
        self.assertEqual(len(result.missing()),5)
        result.answer(first,"EXCLUDE")
        self.assertEqual(result.answers[first],"CONFLICT")
        with self.assertRaises(ValueError):
            result.check()

    def test_filter_reasons(self):
        from checklist.domain.normalize import normalize
        rules = [dict(key="1",roles=["担保人"]),dict(key="2",directory=["签约"],provide="放贷"),
                 dict(key="3",kind="CHECK"),dict(key="4",object_types=["通用"],provide="放贷"),
                 dict(key="5",directory=["保证"],provide="签约")]
        book = self.m.build(rules,normalize({}),"放款")
        self.assertEqual(list(book.expected), [(k,"放款","BUSINESS","BUSINESS") for k in ("3","4")])
        self.assertEqual(book.excluded,{"1":"NO_OBJECT","2":"DIRECTORY","5":"STAGE"})
        for key in book.expected:
            book.answer(key, "UNKNOWN")
        book.check()
