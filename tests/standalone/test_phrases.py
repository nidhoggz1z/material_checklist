if __package__:
    from .fakes import OfflineTestCase
    from .xlsx_samples import SHEET, workbook
else:
    from fakes import OfflineTestCase
    from xlsx_samples import SHEET, workbook


class PhraseTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        try:
            from checklist.catalog.phrases import PhraseLayoutError, index_phrases
        except ModuleNotFoundError as exc:
            if exc.name != "checklist.catalog.phrases":
                raise
            self.fail("The phrase workbook index is missing")
        self.index = index_phrases
        self.layout_error = PhraseLayoutError

    def test_duplicate_display_id_and_group_members_have_physical_keys(self):
        indexed = self.index(workbook())
        self.assertEqual([r.row for r in indexed.rows], [2, 4])
        self.assertEqual([r.display_id for r in indexed.rows], ["P-1", "P-1"])
        self.assertNotEqual(indexed.rows[0].key, indexed.rows[1].key)
        materials = indexed.rows[0].materials
        self.assertEqual([m.name for m in materials], ["同意函", "授权书", "身份证明"])
        self.assertEqual([m.item for m in materials], [1, 2, 1])
        self.assertEqual([m.role for m in materials], ["借款人"] * 3)
        self.assertEqual([m.group for m in materials], ["合同文件", "合同文件", None])
        self.assertTrue(all(m.key.startswith(f"{SHEET}/2/") for m in materials))
        self.assertEqual(indexed.find(()), ())

    def test_formula_ambiguous_merge_and_bad_sheet_fail(self):
        for data, message in (
            (workbook(rows={2: ("P-1", "=SOMEFUNCTION()", "1.1 资料")}), "B2"),
            (workbook(merge="B2:B3"), "B2:B3"),
            (workbook(sheet="其他表"), SHEET),
            (workbook(rows={2: ("P-1", "x", "无法确定的分行")}), "C2"),
            (workbook(rows={2: ("P-1", True, "1.1 资料")}), "B2"),
            (b"invalid", SHEET),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(self.layout_error, message):
                self.index(data)
