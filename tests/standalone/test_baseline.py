import asyncio
import json
from pathlib import Path

from checklist.catalog.publish import _build_indexes
from phrase_rules import FILENAME

if __package__:
    from .docx_samples import document, HEADERS, grc_document, rule_document
    from .fakes import OfflineTestCase
    from .xlsx_samples import workbook
else:
    from docx_samples import document, HEADERS, grc_document, rule_document
    from fakes import OfflineTestCase
    from xlsx_samples import workbook


class BaselineTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.raw = {"甲材料清单.docx": rule_document(), "乙GRC材料清单.docx": grc_document(),
                    FILENAME: workbook()}

    def tool(self):
        self.assertTrue((Path(__file__).parents[2] / "tools/verify_private_baseline.py").is_file(),
                        "Missing private baseline verifier")
        from tools import verify_private_baseline
        return verify_private_baseline

    def test_independent_grc_inventory_is_preserved_and_validated(self):
        self.assertEqual(_build_indexes(self.raw)["grc"][0]["product"], "乙")
        with self.assertRaises(ValueError):
            _build_indexes(dict(self.raw, **{"乙GRC材料清单.docx": b"corrupt"}))

    def test_absent_resources_never_pass(self):
        self.assertEqual(asyncio.run(self.tool().inspect(self.root))["status"], "NOT_RUN")

    def test_missing_product_and_changed_expected_row_are_located(self):
        for name, data in self.raw.items():
            (self.root / name).write_bytes(data)
        result = asyncio.run(self.tool().inspect(self.root, products=["甲", "保密产品"]))
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("保密产品", result["missing"])
        self.assertNotIn("保密产品", json.dumps(self.tool().public(result), ensure_ascii=False))
        self.assertEqual(self.tool().differences([{"owner": "甲"}, {"owner": "甲"}],
                                                 [{"owner": "乙"}]), [1, 2])

    def test_full_counts_routes_and_fixed_responses(self):
        rows = [HEADERS]
        for i, (stage, size) in enumerate([("签约", 26), ("放款", 74)], 1):
            rows.append((str(i), (stage, 4)))
            rows.extend((f"{i}.{n}", "材料", "通用", "", "") for n in range(size))
        raw = {FILENAME: workbook(), "通用材料清单.docx": document(rows)}
        raw.update({f"示例{i}材料清单.docx": rule_document() for i in range(75)})
        raw.update({f"示例{i}GRC材料清单.docx": grc_document() for i in range(26)})
        for name, data in raw.items():
            (self.root / name).write_bytes(data)
        result = asyncio.run(self.tool().inspect(self.root))
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["counts"], [75, 1, 26, 1, 26, 74])
        self.assertEqual((result["exact"], result["paired"]), (75, 26))
        self.assertEqual(result["cases"], "NOT_RUN")
        self.assertEqual(result["fixed"], 3)
        (self.root / "示例0材料清单.docx").unlink()
        self.assertEqual(asyncio.run(self.tool().inspect(self.root))["status"], "FAIL")
