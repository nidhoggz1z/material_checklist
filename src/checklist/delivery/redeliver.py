"""Operational requests are authorized separately from automatic retries."""


async def redeliver(sender,generation,request,principal,reason,*,authorized):
    if authorized is not True:
        raise PermissionError("Manual delivery permission required")
    if not all(isinstance(x,str) and x.strip() for x in (generation,request,principal,reason)):
        raise ValueError("Missing redelivery audit data")
    lease = sender.box.manual(generation,request,principal,reason)
    return await sender.send(lease) if lease else False
