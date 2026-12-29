import json
from datetime import datetime
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

import httpx
from fastapi.testclient import TestClient

from checklist.diagnostics.folders import BEIJING
from checklist.diagnostics.retention import clean

if __package__:
    from .fakes import OfflineTestCase
    from .http_fixture import Site, wait_for
    from .cp_samples import sample
else:
    from fakes import OfflineTestCase
    from http_fixture import Site, wait_for
    from cp_samples import sample


ROOT = "/internal/v1"
CONFIG = ROOT + "/config"
LOGS = ROOT + "/logs"


class OperationsTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.site = Site(self.root)
        self.site.publish_rules()

    def test_mapping_refresh_and_template_grc_logged_on_model_failure(self):
        from openpyxl import Workbook
        site = self.site
        mapping = site.settings.rules_dir / "产品模板映射表.xlsx"
        def write(template):
            book = Workbook()
            book.active.append(["产品名称", "中间态产品模板"])
            book.active.append(["测试产品", template])
            book.save(mapping)
            book.close()
        write("示例产品")
        site.publish_rules()
        site.wait_images.set()
        site.transports["model"] = httpx.MockTransport(lambda request: httpx.Response(503))
        with TestClient(site.app()) as api:
            version = api.get("/health").json()["ruleVersion"]
            self.assertTrue(version)
            write("不存在")
            wait_for(lambda: api.get("/health").json()["ruleError"] == "RULE_LAYOUT_INVALID")
            self.assertEqual(api.get("/health").json()["ruleVersion"], version)
            write(" 示例产品 ")
            wait_for(lambda: api.get("/health").json()["ruleVersion"] != version)
            self.assertIsNone(api.get("/health").json()["ruleError"])
            api.post("/api/v1/tasks", json=sample(taskId="mapping", aspdNm="测试产品"))
            wait_for(lambda: site.callbacks)
            folder = site.settings.logs_dir / api.get(LOGS+"/mapping").json()["folder"]
            path = folder / "06_产品匹配_输出.json"
            wait_for(path.exists)
            record = json.loads(path.read_bytes())[0]
            self.assertEqual((record["product"], record["matchMethod"], record["template"]),
                             ("测试产品", "mapping", "示例产品"))
            self.assertEqual((record["grcMethod"], record["grc"]), ("template", "示例产品GRC材料清单.docx"))

    def test_anonymous_operations_access_and_no_arbitrary_config(self):
        with TestClient(self.site.app()) as api:
            self.assertEqual(api.get(LOGS).status_code, 200)
            self.assertEqual(api.get(LOGS).json(), {"items": [], "nextCursor": None})
            cfg = api.get(CONFIG)
            self.assertEqual(cfg.status_code, 200)
            self.assertNotIn("offline-model-key", cfg.text)
            self.assertEqual(cfg.json()["version"], 0)
            for changes in ({"key":"hidden"}, {"model_concurrency":0}, {"model_concurrency":True},
                            {"cp_url":"http://invalid.invalid"}, {"preset":"unknown"}, {"total_budget_seconds":1}):
                r = api.patch(CONFIG, json=dict(version=0, changes=changes, reason="test"))
                self.assertEqual(r.status_code, 422, r.text)
            self.assertEqual(api.get(ROOT+"/tasks").status_code, 404)

    def test_startup_and_rejected_request_visible_without_failed_task(self):
        root = self.site.settings.logs_dir
        with TestClient(self.site.app()) as api:
            health = api.get("/health").json()
            self.assertEqual(json.loads((root/"service.json").read_bytes())["instanceId"], health["instanceId"])
            self.assertEqual(api.post("/api/v1/tasks", json=[]).status_code, 422)
            self.assertEqual(api.get(LOGS, params={"status": "FAILED"}).json()["items"], [])
            self.assertIn("HTTP_422", next(root.rglob("error.txt")).read_text("utf8"))
            self.assertEqual(api.get("/health").json()["receivedSinceStart"], 1)
            self.assertEqual(api.post("/wrong-path").headers["X-Checklist-Instance"], health["instanceId"])
            self.assertIn("HTTP_404", next(root.rglob("error.txt")).read_text("utf8"))

    def test_failed_model_cause_survives_disabled_details(self):
        site = self.site
        site.wait_images.set()
        site.transports["model"] = httpx.MockTransport(lambda request: httpx.Response(503))
        with TestClient(site.app()) as api:
            api.patch(CONFIG, json=dict(version=0, reason="test", changes={"detailed_logs": False}))
            api.post("/api/v1/tasks", json=sample(taskId="broken"))
            wait_for(lambda: site.callbacks)
            row = api.get(LOGS+"/broken").json()
            folder = site.settings.logs_dir / row["folder"]
            wait_for((folder/"manifest.json").exists)
            self.assertFalse((folder/"01_请求报文_输入.json").exists())
            errors = api.get(LOGS+"/broken/errors").json()
            self.assertIn("MODEL_HTTP_503", str(errors))
            self.assertEqual(errors[0]["stage"], "approval_facts")
            self.assertEqual(errors[0]["batch"], "0")
            self.assertEqual(json.loads((folder/"生成异常.json").read_bytes()), errors)
            self.assertNotIn("offline-model-key", str(errors))

    def test_stale_version_and_config_history_masking(self):
        with TestClient(self.site.app()) as api:
            change = dict(version=0, changes={"word_batch_size": 9}, reason="api_key=untrusted-secret")
            self.assertEqual(api.patch(CONFIG, json=change).status_code, 200)
            self.assertEqual(api.patch(CONFIG, json=change).status_code, 409)
            history = api.get(CONFIG+"/history")
            self.assertNotIn("untrusted-secret", history.text)
            self.assertNotIn("untrusted-secret", (self.site.settings.data_dir/"runtime.json").read_text("utf8"))
            self.assertEqual(history.json()["items"][0]["version"], 1)
            self.assertEqual(history.json()["items"][0]["actor"], "anonymous")

    def test_failure_filter_safe_name_and_retention(self):
        site = self.site
        site.attachment = b"not a pdf"
        site.wait_images.set()
        app = site.app()
        with TestClient(app) as api:
            task = "CP/007"
            self.assertEqual(api.post("/api/v1/tasks", json=sample(taskId=task)).status_code, 200)
            wait_for(lambda: site.callbacks)
            query = dict(taskId=task, status="FAILED", date=datetime.now(BEIJING).date().isoformat())
            row, = api.get(LOGS, params=query).json()["items"]
            self.assertRegex(row["folder"], r"^\d{8}/CP_007_\d{12}$")
            folder = site.settings.logs_dir / row["folder"]
            wait_for((folder / "生成异常.json").exists)
            self.assertEqual(json.loads((folder / "01_请求报文_输入.json").read_bytes()), sample(taskId=task))
            self.assertTrue(api.get(LOGS+"/CP%2F007/errors").json())
            self.assertEqual(api.get(LOGS+"/another?seq="+str(row["seq"])).status_code, 404)
            rt = app.state.runtime
            with rt.db.write() as conn:
                conn.execute("UPDATE submissions SET created_at=created_at-? WHERE seq=?", (31*86400000,row["seq"]))
            clean(rt.diagnostics, 30)
            self.assertFalse(folder.exists())
            self.assertEqual(api.get(LOGS).json()["items"], [])
            self.assertEqual(api.get(LOGS+"/CP%2F007/download").status_code, 404)

    def test_atomic_update_approved_preset_and_retry_policy(self):
        site = self.site
        site.env["CHECKLIST_RUNTIME_PRESETS"] = json.dumps({"backup": {
            "CHECKLIST_MODEL_NAME": "alternate", "CHECKLIST_CP_URL": "https://alternate.invalid/cp"}})
        seen = []
        async def callback(request):
            seen.append(str(request.url))
            return httpx.Response(503)
        site.transports["cp"] = httpx.MockTransport(callback)
        site.wait_images.set()
        with TestClient(site.app()) as api:
            changes = dict(preset="backup", callback_attempts=1, detailed_logs=False)
            payload = dict(version=0, changes=changes, reason="switch")
            with patch("checklist.tuning._atomic_text", side_effect=OSError("disk full")):
                self.assertEqual(api.patch(CONFIG,json=payload).status_code,503)
            self.assertEqual(api.get(CONFIG).json()["version"],0)
            self.assertEqual(api.patch(CONFIG,json=payload).status_code,200)
            self.assertEqual(api.post("/api/v1/tasks", json=sample(taskId="alternate")).status_code,200)
            wait_for(lambda: seen)
            self.assertEqual(seen, ["https://alternate.invalid/cp"])
            row = api.get(LOGS+"/alternate").json()
            self.assertEqual(row["deliveryState"],"EXHAUSTED")
            self.assertFalse((site.settings.logs_dir / row["folder"] / "01_请求报文_输入.json").exists())
            self.assertEqual(api.get(LOGS+"/alternate/steps/04").status_code,404)
            self.assertEqual(api.get(LOGS+"/alternate/download").status_code,404)
            self.assertTrue(api.get(LOGS+"/alternate/materials").json())
            incomplete = sample(taskId="missing")
            del incomplete["aspdNm"]
            rejected = api.post("/api/v1/tasks", json=incomplete)
            self.assertEqual(rejected.status_code, 200)
            self.assertIn("aspdNm", rejected.json()["autoReply"])
            wait_for(lambda: len(seen) >= 2)
            self.assertEqual(seen[1], "https://alternate.invalid/cp")

    def test_original_request_preserved_before_download_and_after_reporting(self):
        site = self.site
        endpoint = "http://image.invalid:32300/api/proxy/down"
        query = ("Action=Download&Version=2022-01-01&IsAnonymous=true"
                 "&Path=upload%2Ffull%2Fd2%2F71%2Fexample&Key=download_key%3Atest%2B01")
        site.env.update(CHECKLIST_IMAGE_URL=endpoint, CHECKLIST_IMAGE_AU="not-for-absolute-urls")
        sent = []

        async def download(request):
            sent.append(request.url.raw_path)
            return await site.image(request)

        site.transports["image"] = httpx.MockTransport(download)
        fields = sample(taskId="CP-raw", replyId="PIFU3201000012026007154",
                        replyImageUrl=endpoint + "?" + query)
        original = {"userNo": fields.pop("userNo"), **fields, "payoutList": [], "subcontractList": []}
        body = (json.dumps(original, ensure_ascii=False, indent=3).replace("\n", "\r\n") + "\r\n").encode()
        app = site.app()
        with TestClient(app) as client:
            try:
                answer = client.post("/api/v1/tasks", content=body, headers={"content-type": "application/json"})
                self.assertEqual(answer.json()["autoReply"], "task created")
                row = client.get(LOGS+"/CP-raw").json()
                folder = site.settings.logs_dir / row["folder"]
                file = folder / "01_请求报文_输入.json"
                self.assertEqual(file.read_bytes(), body)
                wait_for(lambda: site.downloads)
                self.assertEqual(sent, [("/api/proxy/down?" + query).encode()])
            finally:
                site.wait_images.set()
            wait_for(lambda: site.callbacks)
            self.assertEqual(site.callbacks[0]["taskStCd"], 1)
            rt = app.state.runtime
            rt.diagnostics.record(row["generationId"])
            self.assertEqual(file.read_bytes(), body)
            result = client.get(LOGS+"/CP-raw/steps/01")
            self.assertEqual(result.json()[file.name], original)
            self.assertEqual(result.json()["01_请求报文_输出.json"][0]["replyImageUrl"], original["replyImageUrl"])
            source = json.loads((folder / "03_读取或下载批复_输入.json").read_bytes())
            self.assertEqual(source[0]["locator"], original["replyImageUrl"])
            self.assertEqual(source[0]["mode"], "absolute")
            with ZipFile(BytesIO(client.get(LOGS+"/CP-raw/download").content)) as bundle:
                self.assertEqual(bundle.read(file.name), body)
                self.assertEqual(bundle.read("request/received.json"), body)
            self.assertEqual(len(site.callbacks), 1)
        self.assertEqual(file.read_bytes(), body)

    def test_relative_image_step03_logs_concatenated_target_on_success_and_failure(self):
        rel = "/NCPC/NCPCFILE/20261014/2026101437800099000002200481/MV7E7NX457UW/2110171217417539584.pdf"
        base = "http://image.invalid:8080/smartDocument/API/File/"
        au = "secret-au+value"
        expected_url = "http://image.invalid:8080/smartDocument/API/File" + rel

        site = self.site
        site.env.update(CHECKLIST_IMAGE_URL=base, CHECKLIST_IMAGE_AU=au)
        sent = []
        fail_next = [True]

        async def image(request):
            sent.append(str(request.url))
            if fail_next[0]:
                return httpx.Response(404)
            return await site.image(request)

        site.transports["image"] = httpx.MockTransport(image)
        site.wait_images.set()
        with TestClient(site.app()) as api:
            self.assertEqual(api.post("/api/v1/tasks", json=sample(taskId="CP-rel-fail", bsnEvtId="B-fail",
                                                                   replyImageUrl=rel)).status_code, 200)
            wait_for(lambda: len(site.callbacks) == 1)
            row = api.get(LOGS + "/CP-rel-fail").json()
            folder = site.settings.logs_dir / row["folder"]
            wait_for((folder / "生成异常.json").exists)
            step03 = api.get(LOGS + "/CP-rel-fail/steps/03").json()
            self.assertEqual(step03["03_读取或下载批复_输入.json"][0]["locator"], rel)
            self.assertEqual(step03["03_读取或下载批复_输入.json"][0]["mode"], "relative")
            target = step03["03_读取或下载批复_输入.json"][0]["targets"][0]
            self.assertEqual(target["url"], expected_url)
            self.assertEqual(target["queryParams"], ["au"])
            self.assertEqual(target["requestUrl"], expected_url + "?au=[redacted]")
            out = step03["03_读取或下载批复_输出.json"][0]
            self.assertEqual(out["outcome"], "SOURCE_HTTP_ERROR")
            self.assertEqual(out["httpStatus"], 404)
            self.assertEqual(out["attempts"][0]["locator"], expected_url)
            self.assertEqual(out["attempts"][0]["query_params"], ["au"])
            self.assertEqual(api.get(LOGS + "/CP-rel-fail/steps/04").json()["04_OCR识别及正文_输入.json"], [])
            self.assertIn("HTTP 404", api.get(LOGS + "/CP-rel-fail/errors").text)
            self.assertNotIn(au, json.dumps(step03, ensure_ascii=False))

            fail_next[0] = False
            self.assertEqual(api.post("/api/v1/tasks", json=sample(taskId="CP-rel-ok", bsnEvtId="B-ok",
                                                                   replyImageUrl=rel)).status_code, 200)
            wait_for(lambda: len(site.callbacks) == 2)
            self.assertEqual(site.callbacks[1]["taskStCd"], 1)
            ok_step03 = api.get(LOGS + "/CP-rel-ok/steps/03").json()
            self.assertEqual(ok_step03["03_读取或下载批复_输入.json"][0]["targets"][0]["requestUrl"],
                             expected_url + "?au=[redacted]")
            self.assertEqual(ok_step03["03_读取或下载批复_输出.json"][0]["locator"], expected_url)
            self.assertEqual(ok_step03["03_读取或下载批复_输出.json"][0]["attempts"][0]["http_status"], 200)
            self.assertNotIn(au, json.dumps(ok_step03, ensure_ascii=False))
        self.assertEqual(sent, [expected_url + "?au=secret-au%2Bvalue"] * 2)

    def test_hot_change_restart_rollback_and_logs(self):
        site = self.site
        app = site.app()
        with TestClient(app) as api:
            def submit(business):
                r = api.post("/api/v1/tasks", json=sample(taskId="CP-007", bsnEvtId=business,
                                                           idCardNo="110101200001011234"))
                self.assertEqual(r.status_code, 200, r.text)
            submit("B1")
            wait_for(lambda: site.downloads == 1)
            changes = dict(total_budget_seconds=900, model_output_limit=3072, model_concurrency=3,
                           task_concurrency=2, word_batch_size=4, model_temperature=0.1)
            patch = dict(version=0, changes=changes, reason="test")
            result = api.patch(CONFIG, json=patch)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(api.patch(CONFIG, json=patch).status_code, 409)
            self.assertEqual(api.get("/health").json()["concurrency"], {"tasks":2, "models":3})
            submit("B2")
            self.assertEqual(api.get(LOGS+"?taskId=CP-007").status_code, 200)
            site.wait_images.set()
            wait_for(lambda: len(site.callbacks) == 2, seconds=15)
            rows = api.get(LOGS+"?taskId=CP-007&status=DONE").json()["items"]
            self.assertEqual(len(rows), 2)
            self.assertNotEqual(rows[0]["folder"], rows[1]["folder"])
            for row, limit in zip(rows, (3072,102400)):
                folder = site.settings.logs_dir/row["folder"]
                self.assertRegex(folder.name, r"^CP-007_\d{12}(_02)?$")
                wait_for((folder/"04_OCR识别及正文_输出.json").exists)
                query = "?seq="+str(row["seq"])
                step = api.get(LOGS+"/CP-007/steps/07"+query)
                self.assertEqual(step.status_code, 200, step.text)
                self.assertIn(str(limit), step.text)
                self.assertIn("Do not exceed", api.get(LOGS+"/CP-007/steps/04"+query).text)
                self.assertTrue(api.get(LOGS+"/CP-007/materials"+query).json())
                self.assertEqual(api.get(LOGS+"/CP-007/errors"+query).json(), [])
                zipped = api.get(LOGS+"/CP-007/download"+query)
                with ZipFile(BytesIO(zipped.content)) as bundle:
                    self.assertIn("04_OCR识别及正文_输出.json", bundle.namelist())
                    contents = b"".join(bundle.read(f) for f in bundle.namelist())
                    original = json.loads(bundle.read("01_请求报文_输入.json"))
                    self.assertEqual(original["idCardNo"], "110101200001011234")
                    self.assertNotIn(b"offline-model-key", contents)
            self.assertEqual(api.get(LOGS+"/CP-007").json()["seq"], rows[0]["seq"])
            self.assertEqual(len(site.callbacks), 2)
        with TestClient(site.app()) as api:
            self.assertEqual(api.get(CONFIG).json()["values"]["total_budget_seconds"], 900)
            self.assertEqual(len(api.get(CONFIG+"/history").json()["items"]),1)
            result = api.post(CONFIG+"/rollback",json=dict(version=1,target=0,reason="restore"))
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(result.json()["values"]["total_budget_seconds"],1800)
            self.assertEqual(result.json()["version"],2)
