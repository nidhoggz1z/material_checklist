import asyncio
from datetime import datetime, timezone, timedelta
import json
import logging
import sqlite3
from uuid import uuid4

import httpx

from checklist.jobs.artifacts import ArtifactCorrupt
from checklist.jobs.worker import database_call


class Sender:
    def __init__(self,box,files,client,url,headers,*,on_result=None):
        self.box, self.files, self.client, self.url = box, files, client, url
        required = ("c-version","g-svc-cd","g-cnsm-side-sys-ind","g-chnl-id","g-chnl-trans-cd")
        if not all(headers.get(k) for k in required):
            raise ValueError("Missing CP transport headers")
        self.routes = {"default": url}
        self.headers = dict(headers)
        self.on_result = on_result

    def _record(self, lease, body, response):
        if self.on_result is not None:
            try:
                self.on_result(lease, body, response)
            except (KeyError, OSError, ValueError, sqlite3.Error) as exc:
                logging.getLogger(__name__).warning("Delivery diagnostics unavailable (%s)", type(exc).__name__)


    async def once(self):
        lease = self.box.claim()
        return await self.send(lease) if lease else False

    async def send(self,lease):
        try:
            destination = self.routes[lease.preset]
            body = self.files.read(lease.payload_ref)
            content = json.dumps(body,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()
        except (ArtifactCorrupt,KeyError,ValueError):
            self.box.finish(lease,None,"PAYLOAD_INVALID")
            await database_call(self._record, lease, None, None)
            return False
        now = datetime.fromtimestamp(self.box.clock.utc_ms()/1000,timezone(timedelta(hours=8)))
        headers = {**self.headers,"content-type":"application/json",
                   "g-cnsm-side-srl-id":"C"+uuid4().hex,"g-fullchnl-srl-id":"F"+uuid4().hex,
                   "g-cnsm-side-trans-tm":now.strftime("%Y%m%d %H%M%S%f")[:-4]}
        timeout = self.box.begin_send(lease)
        if not timeout:
            return False
        try:
            async with asyncio.timeout(timeout):
                response = await self.client.post(destination,content=content,headers=headers,
                                                  timeout=timeout,follow_redirects=False)
        except asyncio.CancelledError:
            self.box.finish(lease,None,"DELIVERY_UNKNOWN")
            await database_call(self._record, lease, body, None)
            raise
        except (httpx.HTTPError,TimeoutError):
            self.box.finish(lease,None,"DELIVERY_UNKNOWN")
            await database_call(self._record, lease, body, None)
        else:
            self.box.finish(lease,response.status_code)
            if self.on_result is not None:
                try:
                    response.json()
                    body_kind = "JSON"
                except ValueError:
                    body_kind = "INVALID_JSON" if response.content else "EMPTY"
                await database_call(self._record, lease, body, {"status": response.status_code, "kind": body_kind,
                                           "body": response.text if response.content else None})
        return True
