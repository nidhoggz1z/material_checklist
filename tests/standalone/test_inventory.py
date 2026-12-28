import json

if __package__:
    from .docx_samples import HEADERS, document, grc_document, rule_document
    from .fakes import OfflineTestCase
else:
    from docx_samples import HEADERS, document, grc_document, rule_document
    from fakes import OfflineTestCase


class InventoryTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        try:
            from checklist.catalog.inventory import RuleLayoutError, index_word
        except ModuleNotFoundError as exc:
            if exc.name != "checklist.catalog":
                raise
            self.fail("Word and GRC rule inventory is missing")
        self.index = index_word
        self.layout_error = RuleLayoutError

    def test_word_rows_groups_and_automatic_numbering(self):
        data = document([HEADERS, (None, ("签约", 4)), ("1.1", "材料甲", "必需", "条件", "第1条"),
                         ("1.1", "审核事项", "核查项", "", "第2条")])
        indexed = self.index("示例材料清单.docx", data)
        self.assertEqual(indexed.product, "示例")
        self.assertEqual([row.row for row in indexed.rules], [3, 4])
        self.assertEqual([row.number for row in indexed.rules], ["1.1", "1.1"])
        self.assertEqual(indexed.groups[0].row, 2)
        self.assertEqual(indexed.groups[0].number, "1")
        self.assertEqual(indexed.rules[0].groups[0].title, "签约")
        self.assertEqual(indexed.rules[1].kind, "CHECK")
        self.assertIn("条件", indexed.text)
        self.assertNotEqual(indexed.rules[0].key, indexed.rules[1].key)

    def test_word_scope_and_grc_role_column_are_independent(self):
        word = self.index("示例_材料清单.docx", document([
            (*HEADERS, "适用对象类型"), ("1.1", "姓名证明", "有条件", "", "第1条", "自然人、机构"),
        ]))
        grc = self.index("示例GRC材料清单.docx", grc_document())
        self.assertEqual(word.product, grc.product)
        self.assertEqual(word.rules[0].object_types, ("自然人", "机构"))
        self.assertEqual(grc.rules[0].roles, ("借款人", "经办行"))
        self.assertIn("示例规则依据", grc.rules[0].policy_basis)
        self.assertEqual(json.loads(grc.rules[0].key), ["GRC", grc.digest, 1, 3])
        self.assertEqual(self.index("示例材料清单.docx", rule_document()).rules[0].roles, ())

    def test_damaged_header_missing_detail_and_invalid_scope_have_locations(self):
        for data, row in (
            (document([("编号", "错误"), ("1", "题头")]), 1),
            (document([HEADERS, ("1.1", "不完整", "必需")]), 2),
            (document([(*HEADERS, "适用对象类型"), ("1", "材料", "需提供", "", "", "拼写错误")]), 2),
            (document([HEADERS]), 1),
        ):
            with self.subTest(row=row), self.assertRaises(self.layout_error) as error:
                self.index("示例材料清单.docx", data)
            self.assertEqual((error.exception.table, error.exception.row), (1, row))
        with self.assertRaises(self.layout_error):
            self.index("示例材料清单.docx", b"invalid zip")
