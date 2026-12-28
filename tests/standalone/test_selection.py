import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.m = feature("catalog.select")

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
