import unittest
if __package__:
    from .engine_samples import feature, EngineCase
else:
    from engine_samples import feature, EngineCase


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.m = feature("results.projection")

    def test_rows_and_duplicates(self):
        import copy
        if __package__:
            from .callback_samples import materials
        else:
            from callback_samples import materials
        result = self.m.project(materials(),"2026-12-21")
        self.assertEqual([r["publishDate"] for r in result["rows"]],
                         ["2026-01-01","2026-01-01","2025-03-01","2026-12-21"])
        self.assertEqual(result["rows"][0]["sourceSystem"],"示例来源")
        self.assertEqual(result["rows"][0]["publishDepartment"],"示例部门")
        self.assertEqual(result["fallback"],[4])
        for change in ("delete","date","order"):
            bad = copy.deepcopy(result)
            if change=="delete":
                bad["tree"]["children"][0]["leaves"].pop(0)
            elif change=="date":
                bad["rows"][1]["publishDate"]="2026-01-02"
            else:
                bad["rows"].reverse()
            with self.assertRaises(ValueError):
                self.m.verify(bad)

    def test_terminal(self):
        from checklist.delivery.payload import build,validate
        from datetime import datetime, timezone
        if __package__:
            from .callback_samples import materials
        else:
            from callback_samples import materials
        now = int(datetime(2026,12,21,2,tzinfo=timezone.utc).timestamp()*1000)
        result = self.m.project(materials()[:1],"2026-12-21")
        body = build("demo-1",now,result)
        self.assertEqual(body["generatedAt"],"2026-12-21T10:00:00")
        self.assertIs(type(body["taskStCd"]),int)
        self.assertEqual(__import__("json").loads(body["paramsJson"]),result["rows"])
        with self.assertRaises(ValueError):
            validate(body,"wrong",result)
        empty = self.m.project([],"2026-12-21")
        with self.assertRaises(ValueError):
            build("demo-2",now,empty)
        self.assertEqual(build("demo-2",now,None,"失败")["paramsJson"],"[]")
