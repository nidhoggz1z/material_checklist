import json
from pathlib import Path

import httpx

from checklist.diagnostics.events import EventLog
from checklist.models.gateway import Gateway
from checklist.models.profiles import NODES, Profile
from checklist.pipeline.round import Round
from checklist.runtime_config import model_configuration
from checklist.settings import Settings
from checklist.sources.ocr import PageText
from .engine_samples import EngineCase


MODEL = "qwen4-35b-a3b-nothink"


class ProductionModelTests(EngineCase):
    def test_deployment_profiles_and_overrides(self):
        for template in ("config.mineru.env.example",):
            lines = (Path(__file__).parents[2] / "deploy" / template).read_text("utf8").splitlines()
            env = dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))
            env.update(CHECKLIST_MODEL_URL="https://model.invalid/v1", CHECKLIST_MODEL_API_KEY="offline")
            env.update(CHECKLIST_ENV="production", CHECKLIST_MODEL_NAME=MODEL,
                       CHECKLIST_MODEL_GRC_DECIDE_OUTPUT_LIMIT="1750")
            cfg = Settings.from_env(env, root=self.root)
            cfg.credentials_dir.mkdir(parents=True, exist_ok=True)
            profiles, _ = model_configuration(cfg, env)
            self.assertEqual(cfg.model_concurrency, 12)
            for node in NODES:
                limit = 1750 if node == "grc_decide" else 102400
                self.assertEqual(profiles[node].prompt, Profile.bundled(node, "local", "test").prompt)
                body = profiles[node].body(cfg, {})
                self.assertEqual((body["model"], body["temperature"], body["max_tokens"]), (MODEL, 0, limit))
                self.assertNotIn("thinking", body)
        self.assertEqual(Profile.bundled("word_decide", "local", "deepseek").output_limit, 102400)

    async def test_shared_model_path_preserves_other_products_quotes_and_rule_keys(self):
        cfg = Settings.from_env(dict(CHECKLIST_MODEL_KIND="intranet", CHECKLIST_FIXED_NON_THINKING="true"))
        profiles = {n: Profile.bundled(n, "https://model.invalid", MODEL) for n in NODES}
        calls = []

        async def respond(key, no, request, profile, timeout):
            _, _, node, batch = key
            body = request["body"]
            payload = json.loads(body["messages"][1]["content"])
            purpose = request["purpose"]
            calls.append((node, batch, purpose))
            if node == "approval_facts":
                self.assertNotIn("tables", payload)
                answer = [dict(name="合同", value="购销合同", scope="公共", negated=False, page=1,
                               quote="补交购销合同"),
                          dict(name="保证人", value="张三", scope="其他贷款", negated=False, page=1,
                               quote="批复未写过的句子")]
            elif node == "approval_directives":
                answer = [dict(material="购销合同", action="ADD", object="BUSINESS", scope="公共",
                               quote="补交购销合同"),
                          dict(material="购销合同", action="WAIVE", object="BUSINESS", scope="其他贷款",
                               quote="免交购销合同")]
            elif node == "phrase_match":
                self.assertEqual(len(payload["phraseLibrary"]), 19)
                answer = [dict(rowKey=payload["phraseLibrary"][0]["rowKey"], quote="未提到的话术")]
            else:
                if purpose == "INITIAL" and batch == "0":
                    self.assertEqual(len(payload["items"]), 10 if node == "word_decide" else 20)
                if purpose == "FOLLOWUP":
                    self.assertEqual(len(payload["items"]), 1)
                self.assertEqual(payload["facts"][1]["scope"], "其他贷款")
                self.assertIn("四元数组", body["messages"][0]["content"])
                answer = []
                for item in reversed(payload["items"]):
                    self.assertEqual(len(item["key"]), 4)
                    self.assertTrue(item["key"][0].startswith(node.split("_")[0].upper()+"_long_rule_"))
                    answer.append(dict(key=item["key"], action="KEEP", reason="适用"))
                if batch == "0" and purpose == "INITIAL" and node == "grc_decide":
                    answer.pop()
                elif batch == "1" and purpose == "INITIAL":
                    answer[0]["key"][2] = "OTHER_OWNER"
            return httpx.Response(200, json={"choices": [dict(finish_reason="stop",
                                                               message=dict(content=json.dumps(answer)))]})

        gateway = Gateway(None, profiles, cfg, self.cp, EventLog(self.root/"logs", self.root/"traces",
                                                                 self.clock, detailed=True), respond=respond)
        def catalog(source):
            return [dict(product="产品", file=source, rules=[
                dict(key=source + "_long_rule_" + str(i), name=source + str(i), directory=["放款"],
                     source=source, condition="适用") for i in range(21)])]

        index = dict(word=catalog("WORD"), grc=catalog("GRC"),
                     phrases=dict(rows=[dict(key=str(i), phrase="测试", materials=[]) for i in range(19)]))
        pages = [PageText.build(1, "审批决议：补交购销合同", method="TEXT", quality="ok")]
        cp = dict(aspdNm="产品", prcsStage="放款", cstNm="甲公司")
        result = await Round(None, None, gateway).generate(self.job, (cp, {"parameters": {}}, index, pages), "2026-12-25")
        self.assertFalse(any(purpose == "REPAIR" for _, _, purpose in calls))
        self.assertEqual([r["value"] for r in result["facts"]], ["购销合同", "张三"])
        self.assertTrue(any(r["name"] == "张三" for r in result["graph"]["roles"]))
        self.assertEqual(result["invalidFacts"], [])
        self.assertEqual(result["invalidDirectives"], [])
        self.assertEqual(result["invalidHits"], [])
        self.assertEqual(result["phrases"]["0"], "HIT")
        self.assertEqual(result["directives"][0]["action"], "WAIVE")
        self.assertIn(("word_decide", "1", "FOLLOWUP"), calls)
        self.assertIn(("grc_decide", "1", "FOLLOWUP"), calls)
        self.assertIn(("grc_decide", "0", "FOLLOWUP"), calls)
        self.assertEqual(len([c for c in calls if c[0] == "phrase_match"]), 1)
        self.assertEqual({r["key"][0] for r in result["audit"] if r["after"] == "KEEP"},
                         {r["key"] for source in ("word", "grc") for r in index[source][0]["rules"]})
        self.assertEqual(result["directives"][0]["material"], "购销合同")
