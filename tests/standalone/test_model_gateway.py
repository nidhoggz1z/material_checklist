import asyncio
import json
import httpx
from checklist.diagnostics.events import EventLog
if __package__:
    from .engine_samples import EngineCase, feature
else:
    from engine_samples import EngineCase, feature


class GatewayTests(EngineCase):
    async def asyncSetUp(self):
        self.m = feature("models.gateway")
        self.requests = []
        self.script = []
        self.active = self.peak = 0

        async def respond(request):
            self.requests.append(request)
            self.active += 1
            self.peak = max(self.active, self.peak)
            try:
                await asyncio.sleep(.02)
                item = self.script.pop(0) if self.script else "[]"
                if isinstance(item, Exception):
                    raise item
                if isinstance(item, int):
                    return httpx.Response(item)
                return httpx.Response(200, json={"choices": [{
                    "finish_reason": "length" if item == "cut" else "stop",
                    "message": {"content": item}}]})
            finally:
                self.active -= 1

        client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(respond)))
        profiles = {n: self.m.Profile("https://offline.invalid", n, "prompt", "1", "2")
                    for n in self.m.NODES}
        self.gateway = self.m.Gateway(client, profiles, self.settings, self.cp,
                                      EventLog(self.root/"logs", self.root/"traces", self.clock, detailed=True))

    async def test_large_input_and_output_budget(self):
        from checklist.domain.evidence import chunks
        from checklist.models.batches import partition
        from checklist.sources.ocr import PageText
        text = "批复正文" * 30000
        page = PageText.build(1, text, method="TEXT", quality="PROVIDED")
        self.assertEqual(chunks([page])[0]["text"], text)
        batch, = partition([dict(key=["a"] * 4, text=text)], {"facts": [text]}, 20)
        for node in self.m.NODES:
            await self.gateway.call(self.job, node, "large", batch, list)
            body = json.loads(self.requests[-1].content)
            self.assertEqual(body["max_tokens"], 102400)
            self.assertEqual(json.loads(body["messages"][1]["content"]), batch)

    async def test_six_routes_shared_peak_and_replay(self):
        self.clock.advance(1750)
        await asyncio.gather(*(self.gateway.call(self.job, node, "a", {}, list, purpose="REPLAY")
                               for node in self.m.NODES))
        self.assertEqual((len(self.requests), self.peak), (6, 6))
        for request in self.requests:
            self.assertEqual(json.loads(request.content)["thinking"], {"type": "disabled"})
            self.assertEqual(request.extensions["timeout"]["read"], 10)
        self.assertEqual(len(list((self.root/"traces").rglob("event.json"))), 6)

    async def test_repair_and_transport_shared_with_followup(self):
        self.script = [429, "cut", "[]", 503]
        call = self.gateway.call
        self.assertEqual(await call(self.job, "word_decide", "a", {}, list), [])
        with self.assertRaises(self.m.ModelError):
            await call(self.job, "word_decide", "a", {}, list, purpose="FOLLOWUP")
        self.assertEqual(self.rows("SELECT purpose FROM calls ORDER BY call_no"),
                         [("INITIAL",), ("TRANSPORT",), ("REPAIR",), ("FOLLOWUP",)])

    async def test_invalid_and_fatal(self):
        for i, bad in enumerate([401, 400, "", "xx", "{}", "```python\n[]\n```", "说明\n```json\n[]\n```", TimeoutError(), 500]):
            self.script = [bad, bad]
            start = len(self.requests)
            with self.assertRaises(self.m.ModelError):
                await self.gateway.call(self.job, "approval_facts", str(i), {}, list)
            self.assertEqual(len(self.requests)-start, 1 if bad in (401, 400) else 2)

    async def test_fenced_json_is_decoded(self):
        payload = [{"name": "银行承兑汇票", "value": "1000000.00人民币", "quote": "含 ```json 文本"}]
        raw = json.dumps(payload, ensure_ascii=False)
        for i, content in enumerate((f"```json\n{raw}\n```", f" \n```\n{raw}\n``` \n", f"```JSON\r\n{raw}\r\n```")):
            self.script = [content]
            start = len(self.requests)
            self.assertEqual(await self.gateway.call(self.job, "approval_facts", f"f{i}", {}, list), payload)
            self.assertEqual(len(self.requests) - start, 1)

    async def test_unescaped_inner_quotes_and_escapes_in_json_strings_are_recovered(self):
        rule_id = '["WORD","' + "a" * 64 + '",1,157]'
        cases = [
            (
                '```json\n[\n'
                '  {\n'
                f'    "key": {json.dumps(rule_id)},\n'
                '    "action": "EXCLUDE",\n'
                '    "reason": "该材料适用条件为"纸质银票贴现时提供"，当前产品为银行承兑汇票，非贴现业务。"\n'
                '  },\n'
                '  {\n'
                f'    "key": [{json.dumps(rule_id)},"签约、放款","BUSINESS","BUSINESS"],\n'
                '    "action": "UNKNOWN",\n'
                '    "reason": "条件为"A", "B"时提供，原文含{"注"}，且末尾为"纸质银票贴现时提供""\n'
                '  }\n'
                ']\n```',
                [
                    {
                        "key": rule_id,
                        "action": "EXCLUDE",
                        "reason": '该材料适用条件为"纸质银票贴现时提供"，当前产品为银行承兑汇票，非贴现业务。',
                    },
                    {
                        "key": [rule_id, "签约、放款", "BUSINESS", "BUSINESS"],
                        "action": "UNKNOWN",
                        "reason": '条件为"A", "B"时提供，原文含{"注"}，且末尾为"纸质银票贴现时提供"',
                    },
                ],
            ),
            (
                '[{"quote": "占比50\\%，路径C:\\\\dir\\\\"子目录"\n第二行\\u4e2d\\user", "reason": ""}]',
                [{"quote": '占比50\\%，路径C:\\dir\\"子目录"\n第二行中\\user', "reason": ""}],
            ),
        ]
        for i, (content, expected) in enumerate(cases):
            self.script = [content]
            start = len(self.requests)
            self.assertEqual(await self.gateway.call(self.job, "word_decide", f"q{i}", {}, list), expected)
            self.assertEqual(len(self.requests) - start, 1)

        for i, broken in enumerate(('[{"a": "unterminated}]', '[{"a": 1,}]', '[NaN]', '[\n{"bad":]')):
            self.script = [broken, broken]
            with self.assertRaises(self.m.ModelError):
                await self.gateway.call(self.job, "word_decide", f"b{i}", {}, list)

    async def test_model_envelopes_require_one_complete_answer(self):
        for i, content in enumerate(("\ufeff<think>analysis []</think>\n```json\n[]\n```",
                                     [{"type": "text", "text": "```json\n[]\n```"}])):
            self.script = [content, content]
            self.assertEqual(await self.gateway.call(self.job, "approval_facts", f"ok{i}", {}, list), [])
            self.assertEqual(len(self.script), 1)
        for i, content in enumerate(("<think>[]", "[] []", "<think>x</think>解释\n[]", "cut",
                                     [{"type": "image", "text": "[]"}])):
            self.script = [content, content]
            with self.assertRaises(self.m.ModelError):
                await self.gateway.call(self.job, "approval_facts", f"bad{i}", {}, list)

    async def test_cancel_releases_slot(self):
        task = asyncio.create_task(self.gateway.call(self.job, "grc_decide", "a", {}, list))
        await asyncio.sleep(.005)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.active, 0)
        self.assertEqual(self.rows("SELECT state FROM calls"), [("CANCELLED",)])
