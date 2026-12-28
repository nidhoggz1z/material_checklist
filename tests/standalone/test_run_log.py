import asyncio
import json

import httpx

from checklist.api.validation import validate_input
from checklist.cli.replay import ReplayUnavailable, execute
from checklist.cli.run_log import RunLog, STEPS
from checklist.models.profiles import NODES, Profile
from checklist.sources.ocr import PageText

if __package__:
    from .cp_samples import sample
    from .fakes import OfflineTestCase
    from .http_fixture import Site
else:
    from cp_samples import sample
    from fakes import OfflineTestCase
    from http_fixture import Site


class RunLogTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.site = Site(self.root)
        self.site.publish_rules()
        self.log = RunLog(self.root / "runs", ("offline-model-key", "hidden-au"))
        self.path = self.log.folder

    def read(self, name):
        return json.loads((self.path / name).read_text(encoding="utf8"))

    def generate(self, handler):
        request = sample(aspdNm="示例产品", prcsStage="签约、放款", cstNm="甲公司")
        cp = validate_input("application/json", json.dumps(request).encode())
        pages = [PageText.build(1, "审批决议：按约提供证明", method="OCR", quality="OK")]
        profiles = {n: Profile.bundled(n, "https://model.invalid/"+n, "test") for n in NODES}
        self.log.begin("prepare", {})
        return asyncio.run(execute(self.site.settings, cp, pages, output=self.path.parent, model="live",
                                   profiles=profiles, records=[], live_nodes=set(NODES), journal=self.log,
                                   key="offline-model-key", rules_dir=self.site.settings.rules_dir,
                                   transport=httpx.MockTransport(handler)))

    def test_partial_ocr_and_empty_later_steps(self):
        self.log.begin("request", {"au": "hidden-au", "api_key": "offline-model-key"})
        self.log.begin("ocr", {"总页数": 2})
        self.log.add("ocr", "输出", {"正文": "第一页"})
        self.log.failure(ValueError("OCR_INVALID"))
        self.log.close("失败")
        for title in STEPS.values():
            for side in ("输入", "输出"):
                self.assertIsInstance(self.read(title+"_"+side+".json"), list)
        self.assertEqual(self.read("04_OCR识别及正文_输出.json"), [{"正文": "第一页"}])
        self.assertEqual(self.read("07_批复事实提取_输出.json"), [])
        self.assertEqual(self.read("材料清单.json"), [])
        self.assertEqual(self.read("00_运行总览.json")["步骤"][3]["状态"], "失败")
        self.assertNotIn("hidden-au", str(self.read("01_请求报文_输入.json")))

    def test_retry_exhaustion_retains_attempts_and_pinpoints_batch(self):
        async def model(request):
            if request.url.path.endswith("/word_decide"):
                self.assertIn("请求", self.read("11_中间态清单匹配_输入.json")[-1])
                return httpx.Response(200, json={"choices": [{"finish_reason":"stop",
                                                "message":{"content": '[\n{"bad":]'}}]})
            return await self.site.model(request)

        with self.assertRaisesRegex(ReplayUnavailable, "MODEL_RETRY_EXHAUSTED"):
            self.generate(model)
        self.log.close("失败")
        failures = self.read("00_运行总览.json")["失败详情"]
        self.assertEqual(failures[0]["步骤"], STEPS["word_decide"])
        self.assertEqual(failures[0]["最后异常尝试"]["错误"]["行"], 2)
        records = self.read("responses.json")["records"]
        invalid = [i for i in records if i["state"] == "INVALID"]
        self.assertEqual([i["purpose"] for i in invalid], ["INITIAL","REPAIR"])
        self.assertEqual(self.read("生成异常.json")[0]["code"], "MODEL_RETRY_EXHAUSTED")
        self.assertTrue(self.read("07_批复事实提取_输出.json"))
        self.assertEqual(self.read("14_材料合并_输出.json"), [])
        self.assertEqual(len(list(self.path.parent.iterdir())), 1)
        self.assertFalse(any("offline-model-key" in p.read_text(encoding="utf8") for p in self.path.glob("*.json")))

    def test_connection_failure(self):
        async def offline(request):
            raise httpx.ConnectTimeout("no connection")
        with self.assertRaisesRegex(ReplayUnavailable, "MODEL_RETRY_EXHAUSTED"):
            self.generate(offline)
        failure = self.read("00_运行总览.json")["失败详情"][0]
        self.assertEqual(failure["最后异常尝试"]["错误"]["异常"], "ConnectTimeout")
        self.assertEqual(failure["步骤"], STEPS["approval_facts"])
        self.assertEqual(len(self.read("responses.json")["records"]), 2)

    def test_success_preserves_projections(self):
        summary = self.generate(self.site.model)
        self.assertEqual(summary["state"], "DONE")
        rows = json.loads(summary["simulatedCallback"]["paramsJson"])
        self.assertEqual(self.read("14_材料合并_输出.json")[-1]["清单"], rows)
        self.assertTrue(self.read("13_规则汇总及补问_输出.json"))
        self.assertEqual(self.read("00_运行总览.json")["失败详情"], [])
