import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(EngineCase):
    def setUp(self):
        super().setUp()
        self.m = feature("delivery.sender")

    async def asyncSetUp(self):
        import httpx
        from checklist.delivery.outbox import Outbox
        self.box = Outbox(self.db,self.clock,self.settings)
        self.requests = []
        self.responses = []
        async def send(request):
            self.requests.append(request)
            reply = self.responses.pop(0)
            if isinstance(reply,BaseException):
                raise reply
            return httpx.Response(reply,json={"businessCode":"FAIL"})
        client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(send)))
        headers = {k:"test" for k in ("c-version","g-svc-cd","g-cnsm-side-sys-ind","g-chnl-id","g-chnl-trans-cd")}
        self.sender = self.m.Sender(self.box,self.files,client,"https://offline.invalid",headers)
        self.key = self.job.claim.generation_id

    async def test_restart_and_retry(self):
        import json
        if __package__:
            from .crash_points import reboot_scenario
        else:
            from crash_points import reboot_scenario
        await reboot_scenario(self)
        self.responses = [503,204]
        await self.sender.once()
        self.clock.advance(1.999)
        self.assertFalse(await self.sender.once())
        self.clock.advance(.001)
        await self.sender.once()
        a,b = self.requests
        self.assertEqual(a.content,b.content)
        self.assertEqual(a.extensions["timeout"]["read"],10)
        self.assertNotEqual(a.headers["g-cnsm-side-srl-id"],b.headers["g-cnsm-side-srl-id"])
        self.assertRegex(a.headers["g-cnsm-side-trans-tm"],r"^\d{8} \d{8}$")
        payload = json.loads(a.content)
        self.assertEqual(len(json.loads(payload["paramsJson"])),1)
        self.assertEqual(payload["taskStCd"],1)
        self.assertEqual(self.rows("SELECT state,attempts FROM outbox"),[("SENT",2)])
        self.assertEqual(self.rows("SELECT state,round FROM submissions"),[("DONE",3)])
        self.queue.recover()
        self.assertFalse(await self.sender.once())

    async def test_manual_only_once_after_exhausted(self):
        from checklist.delivery.redeliver import redeliver
        self.queue.timeout(self.job.claim)
        self.responses = [TimeoutError(),503,500,200]
        for delay in (0,2,5):
            self.clock.advance(delay)
            self.assertTrue(await self.sender.once())
        self.assertEqual(self.rows("SELECT state,attempts FROM outbox"),[("EXHAUSTED",3)])
        self.assertEqual(self.rows("SELECT status FROM deliveries WHERE send_no=1"),[("UNKNOWN",)])
        self.clock.advance(2000)
        self.assertFalse(await self.sender.once())
        async def manual(request):
            return await redeliver(self.sender,self.key,request,"ops","test",authorized=True)
        self.assertTrue(await manual("x"))
        self.assertFalse(await manual("x"))
        self.assertFalse(await manual("y"))
        self.assertEqual(self.rows("SELECT state,attempts FROM outbox"),[("SENT",3)])
        self.assertEqual(len({r.content for r in self.requests}),1)
        self.assertEqual(len(self.requests),4)

    async def test_power_loss_and_stale_lease(self):
        self.queue.timeout(self.job.claim)
        self.responses = [KeyboardInterrupt(),204]
        with self.assertRaises(KeyboardInterrupt):
            await self.sender.once()
        self.assertIsNone(self.box.claim())
        self.clock.advance(11)
        self.assertFalse(await self.sender.once())
        self.assertEqual(self.rows("SELECT status FROM deliveries"),[("UNKNOWN",)])
        self.clock.advance(2)
        await self.sender.once()
        self.assertEqual(self.rows("SELECT state FROM outbox"),[("SENT",)])

    async def test_latest_rejection_and_redelivery_guard(self):
        from checklist.api.contracts import RejectedInput
        from checklist.delivery.redeliver import redeliver
        self.queue.timeout(self.job.claim)
        lease = self.box.claim()
        self.assertFalse(await redeliver(self.sender,self.key,"a","ops","why",authorized=True))
        self.submit()
        self.assertFalse(await self.sender.send(lease))
        self.assertFalse(await redeliver(self.sender,self.key,"b","ops","why",authorized=True))
        with self.assertRaises(PermissionError):
            await redeliver(self.sender,self.key,"c","ops","why",authorized=False)
        self.service.reject(RejectedInput(dict(taskId="t"),("aspdNm",)))
        self.responses = [200]
        await self.sender.once()
        self.assertFalse(await self.sender.once())
        self.assertEqual(self.rows("SELECT state FROM outbox ORDER BY id"),[("SUPPRESSED",),("SENT",)])

    async def test_duplicate_manual_failure_and_late_write(self):
        from checklist.delivery.redeliver import redeliver
        self.queue.timeout(self.job.claim)
        first = self.box.claim()
        self.clock.advance(11)
        self.box.claim()
        self.clock.advance(2)
        second = self.box.claim()
        self.assertFalse(self.box.finish(first,204))
        self.assertTrue(self.box.finish(second,500))
        self.clock.advance(2000)
        self.responses = [503]
        for expected in (True,False):
            self.assertEqual(await redeliver(self.sender,self.key,"one","ops","why",authorized=True),expected)
        self.assertEqual(len(self.requests),1)


    async def test_short_deadline_and_corrupt_payload_never_reported_as_sent(self):
        self.queue.timeout(self.job.claim)
        self.clock.advance(1799)
        self.responses = [503]
        await self.sender.once()
        self.assertEqual(self.requests[0].extensions["timeout"]["read"],1)
        self.assertEqual(self.rows("SELECT state FROM outbox"),[("EXHAUSTED",)])
        self.submit()
        job = self.claim()
        self.queue.timeout(job.claim)
        ref = self.rows("SELECT payload_ref FROM outbox ORDER BY id DESC LIMIT 1")[0][0]
        (self.files.root/(ref+".json")).write_bytes(b"corrupt")
        self.assertFalse(await self.sender.once())
        self.assertEqual(len(self.requests),1)
        self.assertEqual(self.rows("SELECT status,error FROM deliveries ORDER BY outbox_id DESC LIMIT 1"),
                         [("NOT_SENT","PAYLOAD_INVALID")])
        self.assertEqual(self.rows("SELECT state FROM outbox ORDER BY id DESC LIMIT 1"),[("EXHAUSTED",)])

    async def test_lease_cannot_be_used_twice(self):
        import asyncio
        self.queue.timeout(self.job.claim)
        lease = self.box.claim()
        self.responses = [204,204]
        started = asyncio.Event()
        release = asyncio.Event()
        original = self.sender.client.post
        async def delayed(*args,**kwargs):
            started.set()
            await release.wait()
            return await original(*args,**kwargs)
        self.sender.client.post = delayed
        a = asyncio.create_task(self.sender.send(lease))
        await asyncio.wait_for(started.wait(),2)
        b = asyncio.create_task(self.sender.send(lease))
        await asyncio.sleep(.01)
        release.set()
        await asyncio.gather(a,b)
        self.assertEqual(len(self.requests),1)
