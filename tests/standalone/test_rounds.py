import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(EngineCase):
    def setUp(self):
        super().setUp()
        self.m = feature("pipeline.run")

    async def test_round_counts_and_one_terminal(self):
        import json
        from checklist.results.projection import project
        if __package__:
            from .callback_samples import materials
        else:
            from callback_samples import materials
        for i,sizes in enumerate(([1],[0,2],[0,0,1],[0,0,0])):
            if i:
                self.submit(bsnEvtId=str(i))
                self.job = self.claim()
            calls = []
            async def prepare(job):
                calls.append(0)
            async def generate(job,ctx,day):
                n = job.claim.round_number
                calls.append(n)
                self.assertEqual(self.rows("SELECT count(*) FROM outbox")[0][0],i)
                return dict(projection=project(materials()[:sizes[n-1]],day))
            await self.m.run(self.job,prepare,generate)
            self.assertEqual(calls,list(range(len(sizes)+1)))
            refs = self.rows("SELECT payload_ref FROM outbox ORDER BY id")
            self.assertEqual(len(refs),i+1)
            body = self.files.read(refs[-1][0])
            self.assertEqual(body["taskStCd"],1 if sizes[-1] else 2)
            self.assertEqual(len(json.loads(body["paramsJson"])),sizes[-1])
        self.assertEqual(self.rows("SELECT reason FROM submissions ORDER BY seq DESC LIMIT 1"),
                         [("EMPTY_AFTER_THREE",)])

    async def test_error_timeout_and_replacement(self):
        async def prepare(job):
            return {}
        for i,reason in enumerate(("GENERATION_ERROR","GENERATION_TIMEOUT","REPLACED")):
            if i:
                self.submit()
                self.job = self.claim()
            async def fail(job,ctx,day):
                if i==1:
                    self.clock.advance(1761)
                if i==2:
                    self.submit()
                raise ValueError("internal")
            await self.m.run(self.job,prepare,fail)
            self.assertEqual(self.rows(f"SELECT reason,round FROM submissions WHERE seq={i+1}"),[(reason,1)])
        self.assertEqual(len(self.rows("SELECT id FROM outbox")),2)

    async def test_real_chain_with_partial_gap(self):
        from checklist.sources.ocr import PageText
        from types import SimpleNamespace
        from checklist.pipeline.round import Round
        calls = []
        class Mock:
            async def call(_,job,node,batch,data,validate,purpose="INITIAL"):
                calls.append((node,purpose))
                if node=="word_decide" and purpose=="INITIAL":
                    return [dict(key=data["items"][0]["key"],refs=["BUSINESS"],reason="适用",action="KEEP")]
                return []
        rules = [dict(key=str(i),source="WORD",name=f"证明{i}",directory=["放款"],condition="复杂")
                 for i in range(2)]
        indexes = dict(word=[dict(file="示例产品材料清单.docx",product="示例产品",rules=rules)],
                       grc=[],phrases=dict(rows=[]))
        class Pages:
            async def run(_,job):
                return [PageText.build(1,"审批通过",method="text",quality="ok")]
        repo = SimpleNamespace(load=lambda version: SimpleNamespace(indexes=indexes))
        engine = Round(repo,Pages(),Mock())
        await self.m.run(self.job,engine.prepare,engine.generate)
        self.assertEqual(self.rows("SELECT state,round FROM submissions"),[("DONE",1)])
        self.assertEqual(calls.count(("word_decide","FOLLOWUP")),1)
        report = self.cp.load(self.job.claim.generation_id,1,"round","result")
        self.assertEqual([r["after"] for r in report["audit"]],["KEEP","MISSING"])
        self.assertEqual(len(report["projection"]["rows"]),1)

    async def test_hiagent_branches_overlap_without_fact_or_reference_gates(self):
        import asyncio
        from collections import Counter
        from checklist.pipeline.round import Round
        from checklist.sources.ocr import PageText

        text = "标题\\n审批决议：补交购销合同。"
        page = PageText.build(1, text, method="text", quality="ok")
        cp = dict(aspdNm="示例产品", prcsStage="放款", cstNm="甲公司")

        def catalog(source, count):
            rules = [dict(key=f"{source}{i}", name=f"{source}材料{i}", directory=["放款"],
                          source=source, condition="适用") for i in range(count)]
            return [dict(product="示例产品", file=source, rules=rules)]

        indexes = dict(word=catalog("WORD", 81), grc=catalog("GRC", 41),
                       phrases=dict(rows=[dict(key="P", phrase="购销合同",
                                               materials=[dict(key="M",name="话术材料",role="借款人")])]))
        active, peak, sizes = Counter(), Counter(), {}
        ready = asyncio.Event()

        class Model:
            async def call(_, job, node, batch, data, validator, purpose):
                if node == "approval_facts":
                    return []
                active[node] += 1
                peak[node] = max(peak[node],active[node])
                if sum(active.values()) == 12:
                    ready.set()
                await asyncio.wait_for(ready.wait(), 3)
                active[node] -= 1
                if node == "approval_directives":
                    self.assertEqual(data["text"], text)
                    return [dict(action="ADD", material="购销合同", object="BUSINESS")]
                if node == "phrase_match":
                    self.assertEqual(data["approvalDecision"], "审批决议：补交购销合同。")
                    self.assertEqual(data["phraseLibrary"][0]["rowKey"], "P")
                    return [dict(rowKey="P")]
                sizes.setdefault(node, []).append(len(data["items"]))
                return [dict(key=i["key"],action="KEEP") for i in data["items"]]

        report = await Round(None, None, Model()).generate(self.job, (cp, {"parameters": {}}, indexes, [page]), "2026-12-23")
        self.assertEqual(peak, dict(word_decide=8, grc_decide=2, approval_directives=1, phrase_match=1))
        self.assertEqual(sorted(sizes["word_decide"]), [1]+[10]*8)
        self.assertEqual(sorted(sizes["grc_decide"]), [1,20,20])
        self.assertEqual(Counter(i["source"] for i in report["items"]),
                         dict(WORD=81,GRC=41,PHRASE=1,APPROVAL=1))
