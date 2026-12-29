import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.m = feature("models.decide")

    async def test_grc_and_word_use_their_own_checklist_names(self):
        from checklist.domain.ledger import build
        from checklist.domain.normalize import normalize
        graph = normalize({})
        book = build([dict(key=source, source=source, condition="复杂") for source in ("WORD", "GRC")],
                     graph, "放款")
        seen = {}
        async def ask(node, batch, data, validate):
            seen[node] = data["product"], data["checklistProduct"]
            return [dict(key=data["items"][0]["key"], action="KEEP", reason="适用")]
        await self.m.decide(book, [], ask, context={"product": "甲", "checklistProduct": "乙"}, grc_product="甲")
        self.assertEqual(seen, {"word_decide": ("甲", "乙"), "grc_decide": ("甲", "甲")})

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

    def test_bind_normalizes_unambiguous_rule_keys_and_rejects_ambiguous_or_invalid_rows(self):
        rule1 = '["WORD","' + "a" * 64 + '",1,147]'
        rule2 = '["WORD","' + "a" * 64 + '",1,148]'
        full1 = [rule1, "签约、放款", "BUSINESS", "BUSINESS"]
        full2_a = [rule2, "签约、放款", "R2", "C1"]
        full2_b = [rule2, "签约、放款", "R3", "C2"]
        payload = {"items": [{"key": full1}, {"key": full2_a}, {"key": full2_b}]}

        rows = [
            {"key": rule1, "action": "UNKNOWN", "reason": "仅返回规则键字符串"},
            {"key": ["WORD", "a" * 64, 1, 147], "action": "exclude", "reason": "解析后的规则键数组"},
            {"key": [["WORD", "a" * 64, 1, 148], "签约、放款", "R2", "C1"], "action": "KEEP", "reason": "首元素展开"},
            {"key": ['["WORD", "' + "a" * 64 + '", 1, 148]', "签约、放款", "R3", "C2"], "action": "KEEP", "reason": "带空格"},
            {"key": rule2, "action": "KEEP", "reason": "多对象规则仅给规则键有歧义"},
            {"key": [rule1, "签约、放款", "OTHER_OWNER", "BUSINESS"], "action": "KEEP", "reason": "对象错误"},
            {"key": full1, "action": "INVALID_ACTION", "reason": "非法枚举"},
            "not-a-dict",
        ]
        bound, unmapped = self.m.bind(rows, payload)
        self.assertEqual([r["key"] for r in bound], [full1, full1, full2_a, full2_b])
        self.assertEqual([r["action"] for r in bound], ["UNKNOWN", "EXCLUDE", "KEEP", "KEEP"])
        self.assertEqual(len(unmapped), 4)
