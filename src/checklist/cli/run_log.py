"""Durable, local-only step logs, including steps never reached by a failed run."""
from collections import defaultdict
from datetime import datetime
import json
from checklist.diagnostics.folders import local_folder

from checklist.diagnostics.errors import error_chain
from checklist.diagnostics.events import NO_RESPONSE
from checklist.diagnostics.json_view import readable
from checklist.diagnostics.redact import redact

STEPS = {
    "request": "01_请求报文", "rules": "02_规则加载", "source": "03_读取或下载批复",
    "ocr": "04_OCR识别及正文", "prepare": "05_模型与运行准备",
    "product_match": "06_产品匹配", "approval_facts": "07_批复事实提取",
    "objects": "08_产品归属及主体押品", "phrase_match": "09_话术库匹配",
    "grc_decide": "10_GRC匹配", "word_decide": "11_中间态清单匹配",
    "approval_directives": "12_批复指定材料", "audit": "13_规则汇总及补问",
    "merge": "14_材料合并", "callback": "15_回调",
}


def now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def describe(exc):
    cause = exc.__cause__ or exc
    detail = {"异常": type(exc).__name__, "原因类型": type(cause).__name__}
    if isinstance(cause, json.JSONDecodeError):
        detail.update(原因=cause.msg, 行=cause.lineno, 列=cause.colno, 字符位置=cause.pos)
    elif isinstance(cause, (ValueError, KeyError, RuntimeError, OSError)):
        detail["原因"] = str(cause)[:500]
    if getattr(exc, "code", None):
        detail["错误码"] = exc.code
    if getattr(exc, "pages", None):
        detail["页码"] = list(exc.pages)
    return detail


class RunLog:
    def __init__(self, output, secrets=()):
        self.folder = local_folder(output, "未受理")
        self.secrets = tuple(s for s in secrets if s)
        self.steps = {k: {"步骤": v, "状态": "未执行", "输入": v+"_输入.json", "输出": v+"_输出.json"}
                      for k,v in STEPS.items()}
        self.current = "request"
        self.number = 1
        self.events = defaultdict(list)
        self.overview = {"运行编号": self.folder.name, "开始": now(), "状态": "运行中",
                         "失败详情": [], "步骤": list(self.steps.values())}
        self.write("manifest.json", {"replayId": self.folder.name, "state": "RUNNING"})
        for name, initial in (("responses.json", {"schemaVersion": 1, "records": []}),
                              ("result.json", {"rounds": {}, "result": {}}),
                              ("生成异常.json", []), ("材料清单.json", []), ("回调日志.json", {}), ("回调报文.json", {})):
            self.write(name, initial)
        (self.folder / "回调状态.txt").write_text("未执行", encoding="utf8")
        for step in self.steps.values():
            for side in ("输入", "输出"):
                self.write(step[side], [])
        self.update()

    def identify(self, task):
        self.folder = local_folder(self.folder.parent, task, self.folder)
        self.overview["运行编号"] = self.folder.name
        self.write("manifest.json", {"replayId": self.folder.name, "state": "RUNNING"})
        self.update()

    def mask(self, value):
        if isinstance(value, dict):
            return {k: "[redacted]" if str(k).lower() in ("au", "备用au") else self.mask(v)
                    for k,v in value.items()}
        if isinstance(value, list):
            return [self.mask(v) for v in value]
        if isinstance(value, str):
            for secret in self.secrets:
                if value == secret or len(secret) >= 6:
                    value = value.replace(secret, "[redacted]")
        return value

    def write(self, name, data):
        path = self.folder / name
        tmp = path.with_suffix(".tmp")
        text = json.dumps(self.mask(readable(data)), ensure_ascii=False, indent=2, allow_nan=False)
        tmp.write_text(text + "\n", encoding="utf8")
        tmp.replace(path)

    def update(self):
        self.write("00_运行总览.json", self.overview)

    def add(self, key, side, data):
        name = self.steps[key][side]
        entries = self.events[name]
        entry = redact(data)
        if (key, side) != ("ocr", "输出"):
            entry = {"时间": now(), "轮次": self.number, **entry}
        entries.append(entry)
        self.write(name, entries)

    def begin(self, key, data):
        self.current = key
        self.steps[key].update(状态="进行中", 开始=now())
        self.add(key, "输入", data)
        self.update()

    def end(self, key, data, status="已完成"):
        if data is not None:
            self.add(key, "输出", data)
        if self.steps[key]["状态"] != "失败":
            self.steps[key].update(状态=status, 结束=now())
        self.update()

    def skip(self, key, reason):
        self.steps[key].update(状态="跳过", 说明=reason)
        self.update()

    def failure(self, exc, key=None, **extra):
        key = key or self.current
        info = redact(dict(步骤=STEPS[key], 时间=now(), 轮次=self.number, **extra,
                           **describe(exc), 调用栈=error_chain(exc)))
        attempts = self.steps[key].get("异常尝试", [])
        relevant = [a for a in attempts if a["轮次"] == self.number and a["批次"] == extra.get("批次")]
        if relevant:
            info["最后异常尝试"] = relevant[-1]
        self.overview["失败详情"].append(info)
        self.steps[key].update(状态="失败", 结束=now())
        self.update()

    def close(self, status):
        for step in self.steps.values():
            if step["状态"] == "进行中":
                step["状态"] = "中断"
        self.overview.update(状态=status, 结束=now())
        self.update()

    def attempt(self, key, no, request):
        _, self.number, node, batch = key
        if self.steps[node]["状态"] != "失败":
            self.steps[node].update(状态="进行中")
        self.steps[node].setdefault("开始", now())
        self.add(node, "输入", dict(批次=batch, 尝试=no, 用途=request["purpose"], 请求=request))
        self.update()

    def response(self, key, no, purpose, raw, parsed, state, elapsed, error):
        _, _, node, batch = key
        data = dict(批次=batch, 尝试=no, 用途=purpose, 状态=state, 耗时毫秒=elapsed,
                    响应=None if raw is NO_RESPONSE else raw, 解析结果=parsed)
        if error:
            data["错误"] = describe(error)
        elif state == "TRANSIENT" and raw is not NO_RESPONSE:
            data["错误"] = {"原因": f"模型服务返回 HTTP {raw['status']}"}
        self.add(node, "输出", data)
        if state != "DONE":
            self.steps[node].setdefault("异常尝试", []).append(redact(dict(
                轮次=self.number, 批次=batch, 尝试=no, 状态=state, 用途=purpose, 错误=data.get("错误"),
                HTTP=None if raw is NO_RESPONSE else raw["status"])))
        self.update()
