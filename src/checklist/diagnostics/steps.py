"""Project durable checkpoints into the same numbered views as local tests."""
import re
from checklist.cli.run_log import STEPS
from .json_view import readable
from .redact import redact

REQUEST_INPUT = STEPS["request"] + "_输入.json"
_PRIVATE = {"au","备用au","idcardno","identitynumber","accountno","bankcardno","mobile","phone","手机号","身份证号","银行卡号"}
_NUMBERS = re.compile(r"(?<!\d)(?:1[3-9]\d{9}|\d{17}[\dXx]|\d{16,19})(?!\d)")


def safe_log(data):
    def mask(value):
        if isinstance(value, dict):
            return {key: "[redacted]" if str(key).lower().replace("_","") in _PRIVATE else mask(item)
                    for key, item in value.items()}
        if isinstance(value, list):
            return [mask(item) for item in value]
        if isinstance(value, int) and _NUMBERS.fullmatch(str(value)):
            return "[redacted]"
        if isinstance(value, str):
            return _NUMBERS.sub("[redacted]", value)
        return value
    return mask(readable(redact(data)))


def step_files(snapshot):
    docs = snapshot.documents
    result = {name+"_"+side+".json": [] for name in STEPS.values() for side in ("输入","输出")}

    def add(node, side, content):
        if content is not None:
            result[STEPS[node]+"_"+side+".json"].append(content)

    def pair(node, before, after):
        add(node, "输入", before)
        add(node, "输出", after)

    pair("request", docs.get("request/received.json"), docs.get("request/normalized.json"))
    pair("rules", {"规则版本":snapshot.manifest["ruleVersion"]}, docs.get("request/binding.json"))
    source_output = docs.get("approval/download.json")
    if source_output is None:
        download_event = docs.get("approval/download_event.json")
        if isinstance(download_event, dict) and "outcome" in download_event:
            source_output = {
                "outcome": download_event["outcome"],
                "httpStatus": download_event.get("httpStatus"),
                "attempts": download_event.get("attempts", []),
            }
    pair("source", docs.get("request/source.json"), source_output)
    add("ocr", "输入", docs.get("approval/download.json"))
    for i, page in enumerate(docs.get("approval/pages.json", []), 1):
        add("ocr", "输出", {"页码":page.get("page_no", i), "正文":page["text"]})
    pair("prepare", docs.get("request/config.json"), docs.get("request/binding.json"))
    errors = []
    for path, item in docs.items():
        parts = path.split("/")
        if path.startswith("errors/"):
            errors.append(item)
        elif len(parts)==7 and parts[2]=="calls" and parts[3] in STEPS and parts[-1]=="timing.json":
            prefix = path.removesuffix("timing.json")
            ref = {"轮次":int(parts[1]),"批次":parts[4],"尝试":int(parts[5])}
            pair(parts[3], dict(ref, 请求=docs.get(prefix+"request.json")),
                 dict(ref, 调用=item, 响应=docs.get(prefix+"response.json"),
                      解析结果=docs.get(prefix+"event.json",{}).get("parsed")))
        elif path.startswith("rounds/") and path.endswith("/selection.json"):
            add("product_match", "输出", {"轮次": int(parts[1]), **item})
        elif path.startswith("rounds/") and path.endswith("/result.json"):
            def fields(*keys):
                return {"轮次":int(parts[1]), **{k:item[k] for k in keys if k in item}}
            if f"rounds/{parts[1]}/selection.json" not in docs:
                add("product_match","输出",fields("product","alias","word","grc"))
            add("approval_facts","输出",fields("facts","invalidFacts"))
            pair("objects",fields("facts"),fields("graph","flags","otherProducts","excluded"))
            add("phrase_match","输出",fields("phrases","invalidHits"))
            add("approval_directives","输出",fields("directives","invalidDirectives"))
            pair("audit",fields("decisions","directives"),fields("audit"))
            pair("merge",fields("items"),fields("trace","projection"))
        elif path.startswith("deliveries/"):
            add("callback","输出",{path:item})
    add("callback","输入",docs.get("final/callback.json"))
    if snapshot.manifest.get("reason") and not errors:
        fallback = {"code":snapshot.manifest["reason"], "message":docs.get("final/callback.json",{}).get("errorMsg")}
        # Timing rows survive a missing event file and contain no model payloads.
        if snapshot.manifest["reason"].startswith("MODEL_"):
            latest = {}
            for path, item in docs.items():
                parts = path.split("/")
                if len(parts) == 7 and parts[2] == "calls" and parts[-1] == "timing.json":
                    latest[tuple(parts[1:5])] = (parts, item)
            for parts, item in latest.values():
                if item["state"] in ("FAILED", "INVALID", "TRANSIENT"):
                    errors.append(dict(fallback, stage=parts[3], batch=parts[4], round=int(parts[1]),
                                       direct_cause=item["error_code"], attempt=int(parts[5])))
        if not errors:
            errors.append(fallback)
    result.update({"00_运行总览.json":snapshot.manifest, "材料清单.json":docs.get("final/materials.json",[]),
                   "生成异常.json":errors, "回调报文.json":docs.get("final/callback.json",{})})
    result = readable(result)
    if snapshot.raw_request is not None:
        # Preserve the CP object as sent, including nested JSON strings and all field names.
        result[REQUEST_INPUT] = docs["request/received.json"]
    return result
