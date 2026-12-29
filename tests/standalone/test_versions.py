from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Event
from unittest.mock import patch

from checklist.jobs.artifacts import FileArtifacts
from checklist.jobs.db import Database
if __package__:
    from .docx_samples import grc_document, rule_document
    from .fakes import FakeClock, OfflineTestCase
    from .xlsx_samples import workbook
else:
    from docx_samples import grc_document, rule_document
    from fakes import FakeClock, OfflineTestCase
    from xlsx_samples import workbook


class VersionTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        try:
            from checklist.catalog.publish import MARKER, PublicationError, Publisher, manifest_for
            from checklist.catalog.versions import RuleVersions
        except ModuleNotFoundError as exc:
            if exc.name not in {"checklist.catalog.publish", "checklist.catalog.versions"}:
                raise
            self.fail("Rules cannot be atomically published yet")
        self.marker, self.error, self.manifest_for = MARKER, PublicationError, manifest_for
        self.clock = FakeClock()
        self.db = Database(self.root / "test.db")
        self.enterContext(self.db.open())
        self.artifacts = FileArtifacts(self.root / "artifacts", self.db, self.clock)
        self.rules = RuleVersions(self.root / "versions", self.db, self.artifacts, self.clock)
        self.publisher = Publisher(self.rules)
        self.source = self.root / "published"
        self.source.mkdir()
        self.name = "示例材料清单.docx"

    def populate(self):
        (self.source / self.name).write_bytes(rule_document())
        (self.source / "示例GRC材料清单.docx").write_bytes(grc_document())
        (self.source / "话术库对应材料.xlsx").write_bytes(workbook())

    def set_marker(self, document=None):
        marker = self.manifest_for(self.source) if document is None else document
        (self.source / self.marker).write_text(json.dumps(marker, ensure_ascii=False), encoding="utf-8")

    def mapping(self, *rows):
        from openpyxl import Workbook
        book = Workbook()
        book.active.append(["产品名称", "中间态产品模板"])
        for row in rows:
            book.active.append(row)
        book.save(self.source / "产品模板映射表.xlsx")
        book.close()

    def test_mapping_edit_without_marker_preserves_bound_versions(self):
        self.populate()
        self.mapping((" 甲 ", "示例"))
        self.set_marker()
        first = self.publisher.detect(self.source)
        for rows in [[], [("甲", "未知")], [("甲", "")], [("甲", "示例"), ("甲 ", "示例")],
                     [("=1", "示例")], [("乙", "示例", "多余")]]:
            self.mapping(*rows)
            with self.assertLogs("checklist.catalog", level="WARNING"), self.assertRaises(self.error):
                self.publisher.detect(self.source)
            self.assertEqual(self.rules.active_version(), first)
        self.mapping(("乙", "示例"))
        second = self.publisher.detect(self.source)
        self.assertNotEqual(first, second)
        self.assertEqual(self.rules.load(first).indexes["product_templates"], {"甲": "示例"})
        self.assertEqual(self.rules.load(second).indexes["product_templates"], {"乙": "示例"})

    def test_upgrade_adds_only_supplements_and_preserves_site_edits(self):
        from checklist.catalog.upgrade import upgrade
        from deploy.build_offline import rule_archive
        self.populate()
        self.set_marker()
        site = self.source
        original = (site / self.name).read_bytes()
        self.source = self.root / "packaged"
        self.source.mkdir()
        self.populate()
        (self.source / self.name).write_bytes(rule_document("不应覆盖"))
        self.mapping(("旧名称", "示例"))
        (self.source / "补充GRC").mkdir()
        extra = "补充GRC/甲GRC材料清单.docx"
        (self.source / extra).write_bytes(grc_document())
        self.set_marker()
        archive = self.root / "rules.tar"
        self.mapping(("甲", "示例"))
        rule_archive(self.source, archive)
        upgrade(site, archive)
        self.assertEqual(self.rules.load(self.publisher.detect(site)).indexes["product_templates"], {"甲": "示例"})
        self.assertTrue((site / extra).exists())
        self.assertEqual((site / self.name).read_bytes(), original)
        self.source = site
        self.mapping(("乙", "示例"))
        upgrade(site, archive)
        version = self.publisher.detect(site)
        self.assertEqual(self.rules.load(version).indexes["product_templates"], {"乙": "示例"})

    def test_partial_update_keeps_active_and_valid_manifest_switches_once(self):
        self.assertIsNone(self.publisher.detect(self.source))
        self.assertIsNone(self.rules.active_version())
        self.populate()
        self.set_marker()
        first = self.publisher.detect(self.source)
        self.assertEqual(self.publisher.detect(self.source), first)
        self.assertEqual(self.rules.load(first).indexes["word"][0]["rules"][0]["cells"][1], "示例材料")
        (self.source / self.name).write_bytes(rule_document("新版材料"))
        with self.assertLogs("checklist.catalog", level="WARNING"), self.assertRaises(self.error):
            self.publisher.detect(self.source)
        self.assertEqual(self.rules.active_version(), first)
        new_marker = self.manifest_for(self.source)
        self.set_marker({"schema": 1, "files": [row for row in new_marker["files"] if row["path"] == self.name]})
        with self.assertLogs("checklist.catalog", level="WARNING"), self.assertRaises(self.error):
            self.publisher.detect(self.source)
        self.assertEqual(self.rules.active_version(), first)
        self.set_marker(new_marker)
        second = self.publisher.detect(self.source)
        self.assertNotEqual(first, second)
        self.assertEqual(self.rules.active_version(), second)
        self.assertEqual(self.rules.load(first).indexes["word"][0]["rules"][0]["cells"][1], "示例材料")
        self.assertEqual(self.rules.load(second).indexes["word"][0]["rules"][0]["cells"][1], "新版材料")
        self.assertEqual(len(list((self.rules.root / "blobs").iterdir())), 4)

    def test_duplicate_products_symbolic_links_and_mid_read_changes_fail(self):
        self.populate()
        self.set_marker()
        first = self.publisher.detect(self.source)
        duplicate = self.source / "示例_材料清单.docx"
        duplicate.write_bytes(rule_document())
        self.set_marker()
        with self.assertLogs("checklist.catalog", level="WARNING"), self.assertRaises(self.error):
            self.publisher.detect(self.source)
        duplicate.unlink()
        self.set_marker()
        with patch("checklist.catalog.publish._fingerprint", side_effect=RuntimeError("changed")):
            with self.assertLogs("checklist.catalog", level="WARNING"), self.assertRaises(self.error):
                self.publisher.detect(self.source)
        try:
            duplicate.symlink_to(self.source / self.name)
        except OSError:
            # Platforms that disallow symlink creation still exercise rejection
            # through the path inspection that protects the source tree.
            with patch.object(Path, "is_symlink", return_value=True), self.assertRaises(self.error):
                self.manifest_for(self.source)
        else:
            with self.assertRaises(self.error):
                self.manifest_for(self.source)
        self.assertEqual(self.rules.active_version(), first)

    def test_readers_see_only_complete_versions_and_collectors_respect_pins(self):
        self.populate()
        self.set_marker()
        first = self.publisher.detect(self.source)
        self.rules.pin(first, "replay-example")
        (self.source / self.name).write_bytes(rule_document("新版材料"))
        self.set_marker()
        reading, release = Event(), Event()
        publish = self.rules.publish

        def pause(*args, **kwargs):
            reading.set()
            if not release.wait(5):
                raise RuntimeError("permission to publish did not arrive")
            return publish(*args, **kwargs)

        with patch.object(self.rules, "publish", side_effect=pause), ThreadPoolExecutor() as pool:
            future = pool.submit(self.publisher.detect, self.source)
            try:
                self.assertTrue(reading.wait(5))
                self.assertEqual(self.rules.active_version(), first)
                self.assertEqual(len(self.rules.load(first).indexes["grc"]), 1)
            finally:
                release.set()
            second = future.result(5)
        self.assertEqual(self.rules.active_version(), second)
        self.assertEqual(self.rules.collect(self.clock.utc_ms() + 1), ())
        self.rules.unpin(first, "replay-example")
        self.assertEqual(self.rules.collect(self.clock.utc_ms() + 1), (first,))
        self.assertIsNotNone(self.rules.load(second))
        manifest = self.rules.load(second).manifest
        blob = self.rules.root / "blobs" / manifest["files"][0]["sha256"]
        blob.write_bytes(b"bad")
        with self.assertRaisesRegex(self.error, "digest"):
            self.rules.load(second)
