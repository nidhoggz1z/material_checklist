
"""Collect versioned evidence and render a Chinese execution report."""
from dataclasses import dataclass, field
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import tempfile
from threading import RLock

from checklist.jobs.artifacts import ArtifactCorrupt

from .steps import REQUEST_INPUT, step_files


_ID = re.compile(r"[0-9a-f]{32}")
_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}")
_LOGGER = logging.getLogger("checklist.diagnostics")


def local_path(root: Path, *parts: str) -> Path:
    path = root
    for part in ("", *parts):
        if part:
            if Path(part).name != part or part in {".", ".."}:
                raise ValueError("Unsafe diagnostic name")
            path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError("Linked diagnostic entry")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Diagnostic path outside root")
    return path


@dataclass
class Snapshot:
    manifest: dict
    documents: dict
    report: str
    raw_request: bytes | None = field(default=None, repr=False)


def _line(value):
    return str(value if value is not None else "—").replace("\n", " ").replace("\r", " ").replace("|", "｜")


def _render(task, outbox, calls, deliveries, rounds, errors, missing, config, now):
    result = rounds[-1][1] if rounds else {}
    material_count = len(result.get("projection", {}).get("rows", []))
    gaps = sum(row.get("after") in {"MISSING", "UNKNOWN", "CONFLICT"} for row in result.get("audit", []))
    ended = rounds[-1][2] if rounds else (deliveries[0]["started_at"] if deliveries else now)
    elapsed = max(0, ended - (task["started_at"] or task["created_at"]))
    lines = [
        "# 任务执行报告", "",
        f"- 代次 {_line(task['generation_id'])} · 任务 {_line(task['task_id'])}",
        f"- 业务状态 {_line(task['state'])} · 当前阶段 {_line(task['stage'])} · 轮次 {task['round']}",
        f"- 生成用时 {elapsed} 毫秒 · 材料 {material_count} 项 · 判断缺口 {gaps} 项",
        f"- 终态原因 {_line(task['reason'])} · 投递状态 {_line(outbox.get('state'))}",
        f"- 规则版本 {_line(task['version'])} · 提示词版本 {_line(config.get('promptVersion'))}",
    ]

    for number, record, _ in rounds:
        lines.extend(["", f"## 第 {number} 轮", "",
                      f"- 产品 {_line(record.get('product'))} · Word {_line(record.get('word'))} · GRC {_line(record.get('grc'))}"])
        for row in record.get("audit", []):
            rule, stage, obj, scope = row["key"]
            lines.append(f"- {_line(rule)} · {_line(stage)} · {_line(obj)} · {_line(scope)} "
                         f"｜{_line(row.get('before'))} → {_line(row.get('after'))} "
                         f"｜补问 {'是' if row.get('asked') else '否'} ｜依据 {_line(row.get('evidence'))}")
        for key, reason in record.get("excluded", {}).items():
            lines.append(f"- {_line(key)} · 排除原因 {_line(reason)}")
        for row in record.get("trace", []):
            lines.append(f"- {_line(row.get('key'))} · {_line(row.get('object'))} · "
                         f"{_line(row.get('status'))} · 材料序号 {_line(row.get('displayIndex'))}")

    lines.extend(["", "## 模型与投递", ""])
    for row in calls:
        lines.append(f"- 第 {row['round']} 轮 {_line(row['stage'])} · 批次 {_line(row['batch'])} · "
                     f"尝试 {row['call_no']} · {_line(row['purpose'])} · {_line(row['state'])} "
                     f"· {_line(row['elapsed_ms'])} 毫秒")
    for row in deliveries:
        lines.append(f"- 投递 {row['send_no']} · {_line(row['status'])} · HTTP {_line(row['http_code'])} "
                     f"· {_line(row['error'])}")
    for error in errors:
        lines.append(f"- 错误 {_line(error.get('code'))} · {_line(error.get('direct_cause'))} "
                     f"· 可能原因 {_line(error.get('possible_cause'))} · 建议 {_line(error.get('suggestion'))}")
    if missing:
        lines.extend(["", "## 缺失证据", ""])
        lines.extend(f"- {path} · {reason}" for path, reason in missing.items())
    return "\n".join(lines) + "\n"


class Diagnostics:
    def __init__(self, db, files, log):
        self.db, self.files, self.log = db, files, log
        self.lock = RLock()

    def record_request(self, generation, body):
        """Keep the original bytes in the expiring task log only, never in replay artifacts."""
        self.log.summary(generation, "admission", "ACCEPTED")
        with self.lock:
            folder, detailed = self.log.folder(generation)
            if detailed and body is not None:
                _atomic_bytes(local_path(folder, REQUEST_INPUT), body)
            _atomic_text(local_path(folder, "accepted.json"), json.dumps({
                "generationId": generation, "detailed": detailed, "timestamp": self.log.clock.utc_ms(),
            }))

    def delivery(self, lease, body, response):
        with self.db.read() as conn:
            row = conn.execute("""SELECT o.generation_id,d.status,d.error,d.started_at,d.finished_at
                                 FROM outbox o JOIN deliveries d ON d.outbox_id=o.id
                                 WHERE o.id=? AND d.send_no=?""", (lease.id, lease.send_no)).fetchone()
        if row is None or row["generation_id"] is None:
            return
        generation = row["generation_id"]
        if self.log.folder(generation)[1]:
            with self.lock:
                try:
                    path = local_path(self.log.path(generation), "deliveries", str(lease.send_no), "event.json")
                    if not path.exists():
                        self.log._optional_record(path, {"request": body, "response": response, "delivery": dict(row)})
                except ValueError:
                    _LOGGER.warning("Unsafe delivery diagnostic path for %s", generation)
        try:
            self.record(generation)
        except KeyError:
            pass

    def snapshot(self, generation):
        if not _ID.fullmatch(generation):
            raise KeyError(generation)
        with self.lock, self.db.read() as conn:
            conn.execute("BEGIN")
            task = conn.execute("""SELECT * FROM submissions WHERE generation_id=?
                AND NOT EXISTS(SELECT 1 FROM audit WHERE generation_id=? AND action='DIAGNOSTICS_EXPIRED')""",
                                (generation, generation)).fetchone()
            if task is None:
                raise KeyError(generation)
            points = conn.execute("""SELECT * FROM checkpoints WHERE generation_id=?
                                     ORDER BY round,updated_at,stage,unit""", (generation,)).fetchall()
            calls = conn.execute("""SELECT * FROM calls WHERE generation_id=?
                                    ORDER BY round,stage,batch,call_no""", (generation,)).fetchall()
            outbox = conn.execute("SELECT * FROM outbox WHERE generation_id=?", (generation,)).fetchone()
            deliveries = conn.execute("""SELECT * FROM deliveries WHERE outbox_id=?
                                         ORDER BY send_no""", (outbox["id"],)).fetchall() if outbox else []
            return self._collect(task, points, calls, outbox, deliveries)

    def _collect(self, task, points, calls, outbox, deliveries):
        generation = task["generation_id"]
        documents, missing, rounds = {}, {}, []
        folder, detailed = self.log.folder(generation)

        def get(path, reference):
            if not reference:
                missing[path] = "未记录或已清理"
                return None
            try:
                return self.files.read(reference)
            except (ArtifactCorrupt, KeyError):
                _LOGGER.warning("Diagnostic artifact unavailable for %s (%s)", generation, path)
                missing[path] = "制品缺失或校验失败"
                return None

        def add(path, reference):
            data = get(path, reference)
            if data is not None:
                documents[path] = data
            return data

        request = get("request", task["input_ref"]) or {}
        for name, field in (("received", "original"), ("normalized", "normalized"), ("source", "source")):
            if field in request:
                value = request[field]
                documents[f"request/{name}.json"] = dict(value) if isinstance(value, dict) else value
        documents["request/validation.json"] = {"outcome": "ACCEPTED"}
        config = add("request/config.json", task["config_ref"]) or {}
        download_event = self._trace(folder, "approval", "download_event.json") if detailed else None
        if download_event is not None:
            documents["approval/download_event.json"] = download_event
            if isinstance(documents.get("request/source.json"), dict):
                for key in ("mode", "targets", "error"):
                    if key in download_event:
                        documents["request/source.json"][key] = download_event[key]
        for point in points:
            number, stage, unit = point["round"], point["stage"], point["unit"]
            if not _PART.fullmatch(stage) or not _PART.fullmatch(unit):
                continue
            if stage == "download" and unit == "source":
                add("approval/download.json", point["artifact_ref"])
            elif stage == "approval" and unit == "pages":
                pages = add("approval/pages.json", point["artifact_ref"])
                if pages is not None:
                    documents["approval/text.md"] = "\n\n".join(
                        f"## 第 {page.get('page_no', i)} 页\n\n{page['text']}" for i, page in enumerate(pages, 1))
            elif stage == "selection" and unit == "product":
                add(f"rounds/{number:02d}/selection.json", point["artifact_ref"])
            elif stage == "round" and unit == "result":
                report = add(f"rounds/{number:02d}/result.json", point["artifact_ref"])
                if report is not None:
                    rounds.append((number, report, point["updated_at"]))
            elif stage == "runtime" and unit == "binding":
                add("request/binding.json", point["artifact_ref"])

        for row in calls:
            if not _PART.fullmatch(row["stage"]) or not _PART.fullmatch(row["batch"]):
                continue
            path = f"rounds/{row['round']:02d}/calls/{row['stage']}/{row['batch']}/{row['call_no']}"
            add(f"{path}/request.json", row["request_ref"])
            add(f"{path}/response.json", row["response_ref"])
            documents[f"{path}/timing.json"] = {key: row[key] for key in
                                                ("purpose", "state", "elapsed_ms", "error_code")}
            parsed = self._trace(folder, *path.split("/"), "event.json")
            if parsed is not None:
                documents[f"{path}/event.json"] = parsed
            elif detailed:
                missing[f"{path}/event.json"] = "调用明细未记录"
        if task["terminal_ref"]:
            add("final/callback.json", task["terminal_ref"])
        if rounds:
            projection = rounds[-1][1].get("projection", {})
            for key, name in (("tree", "tree"), ("rows", "materials")):
                if key in projection:
                    documents[f"final/{name}.json"] = projection[key]
        for row in deliveries:
            path = f"deliveries/{row['send_no']}"
            documents[f"{path}/timing.json"] = dict(row)
            event = self._trace(folder, "deliveries", str(row["send_no"]), "event.json")
            if event is not None:
                documents[f"{path}/event.json"] = event
        errors = []
        try:
            directory = local_path(folder, "errors")
            names = sorted(directory.iterdir()) if directory.is_dir() else ()
        except (ValueError, OSError):
            names = ()
        for file in names:
            if not _ID.fullmatch(file.stem) or file.suffix != ".json":
                continue
            event = self._trace(folder, "errors", file.name)
            if event is not None:
                documents[f"errors/{file.name}"] = event
                errors.append(event)
        if task["state"] == "FAILED" and not errors:
            missing["errors"] = "未找到详细错误事件"
        if "approval/pages.json" not in documents:
            missing["approval/pages.json"] = "未提交解析正文"
        if not detailed:
            missing["detailedLogs"] = "完整日志未开启"

        manifest = {"schemaVersion": 1, "generationId": generation, "taskId": task["task_id"],
                    "ruleVersion": task["version"], "promptVersion": config.get("promptVersion"),
                    "sensitivity": "restricted", "detailed": detailed, "missing": missing,
                    "state":task["state"], "reason":task["reason"], "stage":task["stage"],
                    "deliveryState":(dict(outbox) if outbox else {}).get("state"), "createdAt":task["created_at"]}
        if not detailed:
            documents = {k: v for k, v in documents.items() if k.startswith("final/") or k.endswith("/timing.json")}
            rounds, errors = [], []
        report = _render(task, dict(outbox) if outbox else {}, calls, deliveries, rounds, errors, missing,
                         config, self.log.clock.utc_ms())
        raw_request = None
        if detailed and self.log.db is not None:
            try:
                raw = local_path(folder, REQUEST_INPUT).read_bytes()
                original = json.loads(raw)
                # Older versions wrote a list reconstructed from a sanitized snapshot.
                if isinstance(original, dict):
                    raw_request = raw
                    documents["request/received.json"] = original
                    # Restore the submitted locator only in the log views. The downloader
                    # still uses the live link and never reads from a diagnostic file.
                    fields = original if "replyImageUrl" in original else original.get("businessData")
                    if isinstance(fields, dict) and "replyImageUrl" in fields:
                        if "request/source.json" in documents:
                            documents["request/source.json"]["locator"] = fields["replyImageUrl"]
                        if "request/normalized.json" in documents:
                            documents["request/normalized.json"]["replyImageUrl"] = fields["replyImageUrl"]
            except (OSError, ValueError, RecursionError):
                pass
        return Snapshot(manifest, documents, report, raw_request)

    @staticmethod
    def _trace(folder, *path):
        try:
            data = json.loads(local_path(folder, *path).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, UnicodeError, ValueError, RecursionError):
            return None

    def record(self, generation):
        with self.lock:
            snapshot = self.snapshot(generation)
            report = snapshot.report
            folder = self.log.path(generation)
            if self.log.db is not None:
                views = step_files(snapshot)
                if not snapshot.manifest["detailed"]:
                    views = {name: views[name] for name in ("00_运行总览.json", "生成异常.json")}
                for name, value in views.items():
                    if name == REQUEST_INPUT:
                        continue  # Never replace the received bytes with a reconstructed snapshot.
                    _atomic_text(local_path(folder, name), json.dumps(value, ensure_ascii=False, indent=2))
            target = local_path(folder, "reports")
            report_path = target / f"{sha256(report.encode()).hexdigest()}.md"
            _atomic_text(report_path, report)
            manifest = dict(snapshot.manifest, latestReport=f"reports/{report_path.name}",
                            artifacts=sorted(snapshot.documents))
            _atomic_text(local_path(folder, "manifest.json"),
                         json.dumps(manifest, ensure_ascii=False, indent=2))
            return report_path


def _share_log_file(stream, directory):
    # Docker marks only the log tree setgid. Temporary files default to owner-only.
    if os.name == "posix" and directory.stat().st_mode & 0o2000:
        os.fchmod(stream.fileno(), 0o640)


def _atomic_text(path, text, *, private=False):
    _atomic_bytes(path, text.encode("utf-8"), private=private)


def _atomic_bytes(path, data, *, private=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="wb") as stream:
            name = stream.name
            stream.write(data)
            if not private:
                _share_log_file(stream, path.parent)
        os.replace(name, path)
    finally:
        if name is not None:
            Path(name).unlink(missing_ok=True)
