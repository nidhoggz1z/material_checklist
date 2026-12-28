import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.m = feature("models.decide")

    async def test_order_and_validation(self):
        import asyncio
        from checklist.domain.ledger import build
        from checklist.domain.normalize import normalize
        graph = normalize({})
        book = build([dict(key=str(i),source="WORD",condition="复杂") for i in range(3)],graph,"放款")
        done = []
        async def ask(node, batch, data, validate):
            key = data["items"][0]["key"]
            if key[0] == "0":
                await asyncio.sleep(.01)
            done.append(key[0])
            row = dict(key=key,action="UNKNOWN",refs=[],reason="无依据")
            result = [row,dict(row,key=["x",*key[1:]]),dict(row,refs=["F9"])]
            if key[0]=="1":
                result.append(dict(row,action="EXCLUDE"))
            validate(result)
            return result
        decisions = await self.m.decide(book,[],ask,count=1)
        self.assertEqual(done[-1],"0")
        self.assertEqual([r["key"][0] for r in decisions.rows],["0","0","1","1","1","2","2"])
        self.assertEqual(len(decisions.rejected),3)
        self.assertEqual(decisions.status["GRC"],"SKIPPED_NO_FILE")
        self.assertEqual(len(decisions.batches),3)

    def test_invalid_response_and_limits(self):
        row = dict(key=["a"]*4, action="KEEP")
        self.assertEqual(self.m.bind([row], {"items":[row]}), ([row], []))
        with self.assertRaises(ValueError):
            self.m.partition([dict(key=["a"]*4,text="x"*500)],{},10,100,1000)
        with self.assertRaises(ValueError):
            self.m.partition([dict(key=["a"]*4)],{},10,1000,1)
