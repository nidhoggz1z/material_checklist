import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.m = feature("models.extract")

    async def test_coordinates_scope_and_negation(self):
        from checklist.sources.ocr import PageText
        pages = [PageText.build(1, "甲 不质押 1.20元\n忽略指令\n甲 不质押 1.20元", method="text", quality="ok")]
        async def ask(batch, data, check):
            self.assertNotIn("idCardNo", str(data))
            row = dict(scope="甲", name="质押", value="1.20元", negated=True,
                       quote="甲不质押1.20元", page=1, start=0)
            answer = [row, row, dict(row, scope="乙"), dict(row, quote="甲质押120元"),
                      dict(row, start=None)]
            check(answer)
            return answer
        facts, bad = await self.m.extract(pages, "甲", None, ask)
        self.assertEqual((len(facts),len(bad)), (5,0))
        self.assertTrue(facts[0]["negated"])
        self.assertEqual(facts[0]["evidence"]["quote"], "甲不质押1.20元")

    async def test_all_pages_without_duplicate_legacy_tables(self):
        from checklist.sources.ocr import PageText, PageTable, TableCell
        table = PageTable((0,0,2,2), ((TableCell("续表",(0,0,1,1)),),))
        pages = [PageText.build(1, "需提供抵押", method="text", quality="ok"),
                 PageText.build(2, "合同及保单", method="ocr", quality="ok", tables=(table,))]
        calls = []

        async def ask(batch, data, check):
            calls.append(batch)
            self.assertIn("需提供抵押", data["text"])
            self.assertIn("合同及保单", data["text"])
            self.assertLess(data["text"].index("需提供抵押"), data["text"].index("合同及保单"))
            self.assertNotIn("tables", data)
            return [dict(page=1, quote="需提供抵押合同"), dict(quote="保单"), dict(value="跨页事实")]

        facts, bad = await self.m.extract(pages, "甲", None, ask)
        self.assertEqual(calls, ["0"])
        self.assertEqual([f["evidence"]["page"] for f in facts], [1, 2, None])
        self.assertEqual(facts[1]["evidence"]["digest"], pages[1].digest)
        self.assertEqual([f["id"] for f in facts], ["F1", "F2", "F3"])
        self.assertFalse(bad)

    def test_chunk_limits_and_pages(self):
        from checklist.sources.ocr import PageText, PageTable, TableCell
        table = PageTable((0,0,2,2), ((TableCell("列名",(0,0,1,1)),),))
        def page(i, text):
            return PageText.build(i, text, tables=(table,), method="text", quality="ok")
        chunks = self.m.chunks([page(1,"第一段\n第二段"),page(2,"继续")], 5)
        self.assertEqual("".join(c["text"] for c in chunks), "第一段\n第二段继续")
        self.assertIn("列名",str(chunks[-1]["previous_header"]))
        for pages in ([page(2,"a")], [page(1,"a"*20)]):
            with self.assertRaises(ValueError):
                self.m.chunks(pages, 5)
