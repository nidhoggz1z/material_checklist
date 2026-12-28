import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(EngineCase):
    def setUp(self):
        super().setUp()
        self.m = feature("jobs.recover")

    async def test_second_empty_before_and_after_terminal(self):
        if __package__:
            from .crash_points import reboot_scenario
        else:
            from crash_points import reboot_scenario
        await reboot_scenario(self)
        self.assertEqual(self.rows("SELECT state,round FROM submissions"),[("DONE",3)])
        self.assertEqual(self.rows("SELECT status FROM checkpoints WHERE stage='round' ORDER BY round"),
                         [("EMPTY",),("EMPTY",),("DONE",)])
        self.assertEqual(self.queue.recover(),0)
        self.assertIsNone(self.queue.claim())
        self.assertEqual(len(self.rows("SELECT id FROM outbox")),1)

    async def test_call_checkpoint_and_frozen_config(self):
        from checklist.models.gateway import Gateway, Profile, ModelError
        from checklist.diagnostics.events import EventLog
        import httpx
        requests = []
        def respond(req):
            requests.append(req)
            return httpx.Response(200,json=dict(choices=[dict(finish_reason="stop",message=dict(content="[]"))]))
        client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(respond)))
        profiles = {"word_decide":Profile("https://offline.invalid","test","abc","1","1")}
        gateway = Gateway(client,profiles,self.settings,self.cp,EventLog(self.root,self.root,self.clock,detailed=False))
        async def ask(batch):
            return await gateway.call(self.job,"word_decide",batch,{},list)
        await ask("a")
        with self.db.write() as conn:
            conn.execute("""INSERT INTO calls(generation_id,round,stage,batch,call_no,purpose,state)
                            VALUES (?,1,'word_decide','b',1,'TRANSPORT','RUNNING')""",
                         (self.job.claim.generation_id,))
        self.queue.recover()
        self.job = self.claim()
        await ask("a")
        self.assertEqual(len(requests),1)
        self.assertEqual(self.rows("SELECT state FROM calls WHERE batch='b'"),[("INTERRUPTED",)])
        with self.assertRaises(ModelError):
            await ask("b")
        self.assertEqual(len(requests),1)
        profiles["word_decide"]=Profile("https://offline.invalid","test","changed","2","1")
        with self.assertRaises(ModelError):
            await ask("a")

    async def test_source_then_pages(self):
        from checklist.sources.ocr import PageText
        from checklist.sources.pages import PageStage
        from dataclasses import asdict
        key = self.job.claim.generation_id
        self.cp.save(key,0,"download","source","source",dict(digest="a"*64),processing_round=1)
        self.queue.recover()
        self.job = self.claim()
        self.assertEqual(self.cp.load(key,0,"download","source")["digest"],"a"*64)
        page = PageText.build(1,"原文",method="text",quality="ok")
        self.cp.save(key,0,"approval","pages","pages",[asdict(page)],processing_round=1)
        self.queue.recover()
        self.job = self.claim()
        self.assertEqual(await PageStage(None,None,self.cp).run(self.job),(page,))

    def test_corrupt_and_expired(self):
        key = self.job.claim.generation_id
        file = self.cp.save(key,1,"word_decide","a","decisions",[])
        (self.files.root/file.relative_path).write_bytes(b"!")
        self.queue.recover()
        self.assertEqual(self.rows("SELECT reason FROM submissions"),[("SNAPSHOT_INVALID",)])
        self.submit()
        self.job = self.claim()
        self.clock.advance(1801)
        self.queue.recover()
        self.assertIsNone(self.queue.claim())
        self.assertEqual(self.rows("SELECT reason FROM submissions ORDER BY seq DESC LIMIT 1"),
                         [("GENERATION_TIMEOUT",)])
