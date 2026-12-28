from datetime import datetime, timezone, timedelta
import json

from checklist.results.projection import verify


def timestamp(ms):
    return datetime.fromtimestamp(ms/1000,timezone(timedelta(hours=8))).isoformat(timespec="seconds")[:19]


def validate(body, task, result):
    if result is not None:
        verify(result)
    rows = result["rows"] if result is not None else []
    if (set(body) != {"taskId","taskStCd","generatedAt","errorMsg","paramsJson"}
            or body["taskId"] != task or type(body["taskStCd"]) is not int
            or body["taskStCd"] != (1 if rows else 2) or bool(body["errorMsg"]) == bool(rows)
            or (result is not None and not rows) or json.loads(body["paramsJson"]) != rows):
        raise ValueError("Invalid terminal callback")
    datetime.strptime(body["generatedAt"],"%Y-%m-%dT%H:%M:%S")


def build(task, now, result, error=""):
    rows = result["rows"] if result is not None else []
    body = dict(taskId=task,taskStCd=1 if result is not None else 2,generatedAt=timestamp(now),
                errorMsg=error,paramsJson=json.dumps(rows,ensure_ascii=False,separators=(",",":")))
    validate(body,task,result)
    return body
