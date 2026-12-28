
"""Export task logs and the original request for an authorized generation."""
from hashlib import sha256
import json
from zipfile import ZIP_DEFLATED, ZipFile

from .steps import REQUEST_INPUT, safe_log, step_files


class _Chunks:
    def __init__(self):
        self.pending = []

    def write(self, data):
        if data:
            self.pending.append(bytes(data))
        return len(data)

    def flush(self):
        pass

    def drain(self):
        while self.pending:
            yield self.pending.pop(0)


def _zip(snapshot):
    sink = _Chunks()
    entries = []
    documents = dict(snapshot.documents, **{"execution_report.md": snapshot.report})
    documents.update(step_files(snapshot))
    with ZipFile(sink, "w", compression=ZIP_DEFLATED) as archive:
        for path, document in documents.items():
            if snapshot.raw_request is not None and path in (REQUEST_INPUT, "request/received.json"):
                contents = snapshot.raw_request
            elif path.endswith(".md") and isinstance(document, str):
                contents = document.encode("utf-8")
            else:
                # Backward compatibility for legacy diagnostic bundles without a raw task log.
                data = document if snapshot.raw_request is not None else safe_log(document)
                contents = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
            entries.append({"path": path, "sha256": sha256(contents).hexdigest(), "bytes": len(contents)})
            archive.writestr(path, contents)
            yield from sink.drain()
        manifest = dict(snapshot.manifest, artifacts=entries)
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    yield from sink.drain()


def export(diagnostics, generation):
    return _zip(diagnostics.snapshot(generation))
