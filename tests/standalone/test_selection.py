import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.m = feature("catalog.select")

    async def test_mapping_wins_once_and_grc_prefers_original_product(self):
        def index(name):
            return dict(product=name, file=name+"材料清单.docx", rules=[{}])
        data = dict(word=list(map(index, ("甲", "乙", "通用"))), grc=[index("乙"), index("甲")],
                    product_templates={"甲": "乙", "乙": "通用", "丙": "乙"})
        direct = await self.m.select(" 甲 ", data, None)
        self.assertEqual((direct.product, direct.alias, direct.word["product"], direct.grc["product"]),
                         ("甲", None, "乙", "甲"))
        self.assertEqual((await self.m.select("丙", data, None)).grc["product"], "乙")
        self.assertEqual((await self.m.select("乙", data, None)).word["product"], "通用")
        data["grc"].clear()
        self.assertEqual((await self.m.select("甲", data, None)).grc_status, "SKIPPED_NO_FILE")

    async def test_selection(self):
        def index(name):
            return dict(product=name, file=name+"材料清单.docx", rules=[{}])
        data = dict(word=[index("通用"), index("甲")], grc=[index("甲")])
        async def match(payload, validate):
            self.assertEqual(payload["candidates"], [{"key":"W1","name":"甲"}])
            validate(answer)
            return answer
        exact = await self.m.select("甲", data, None)
        self.assertEqual(exact.grc["product"], "甲")
        answer = dict(status="MATCH", key="W1")
        self.assertEqual((await self.m.select("甲贷", data, match)).alias, "甲")
        answer = dict(status="NO_MATCH")
        fallback = await self.m.select("乙", data, match)
        self.assertEqual((fallback.product, fallback.alias, fallback.grc_status),
                         ("乙", None, "SKIPPED_NO_FILE"))
        for answer in (dict(status="MATCH", key="假.docx"), dict(status="NO_MATCH", key="W1")):
            with self.assertRaises(ValueError):
                await self.m.select("乙", data, match)
        data["grc"][0]["rules"] = []
        with self.assertRaises(ValueError):
            await self.m.select("甲", data, None)
        data["word"][1]["rules"] = []
        with self.assertRaises(ValueError):
            await self.m.select("甲", data, None)
