import json

if __package__:
    from .cp_samples import sample
    from .fakes import OfflineTestCase
else:
    from cp_samples import sample
    from fakes import OfflineTestCase


class ContractTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        try:
            from checklist.api.validation import validate_input
        except ModuleNotFoundError as exc:
            if exc.name != "checklist.api":
                raise
            self.fail("CP input normalization is missing")
        self.validate_input = validate_input

    def request(self, body, content_type="application/json; charset=utf-8"):
        return self.validate_input(content_type, json.dumps(body, ensure_ascii=False).encode())

    def test_root_wrapper_legacy_and_four_cp_flows(self):
        examples = (
            sample(prcsStage="签约", contractInfo={"cstNm": "示例"}, subcontractInfoList=[]),
            sample(payoutInfoList=[{"expdtrTamt": "999.99", "fndsPymdNm": "自主支付"}]),
            sample(payoutPreAcceptInfo={"dsbrAmt": "10000000", "ccy": ""}),
            sample(prcsStage="签约、放款", payoutInfoList=[]),
            sample(cstNm="示例", ctrTamt="", subcontracts=[{"jntGnrInfs": []}]),
        )
        for body in examples:
            with self.subTest(body=body):
                body["extension"] = {"future": None}
                root = self.request(body)
                wrapped = self.request({"metadata": "retained", "businessData": body})
                self.assertEqual(type(root).__name__, "AcceptedInput")
                self.assertEqual(root.normalized, wrapped.normalized)
                self.assertEqual(root.normalized["taskId"], "T-1")
                self.assertEqual(root.normalized["aspdNm"], "示例产品")
                self.assertEqual(root.normalized["extension"], {"future": None})
                self.assertEqual(wrapped.original["metadata"], "retained")

    def test_optional_short_lists_preserve_presence_and_source(self):
        from checklist.domain.draws import draws
        from checklist.domain.normalize import normalize
        body = sample(payoutList=[{"fndsPymdNm": "受托支付"}],
                      subcontractList=[{"gnrNm": "乙公司", "subcontractNum": "S1"}])
        accepted = self.request(body)
        self.assertEqual(accepted.original, body)
        draw, = draws(accepted.normalized)
        self.assertEqual((draw["payment"], draw["basis"]), ("受托", "payoutList[0].fndsPymdNm"))
        contract, = normalize(accepted.normalized)["contracts"]
        self.assertEqual((contract["number"], contract["path"]), ("S1", "subcontractList[0]"))
        missing = self.request(sample()).normalized
        self.assertNotIn("payoutList", missing)
        self.assertNotIn("subcontractList", missing)
        empty = self.request(sample(payoutList=[], subcontractList=[])).normalized
        self.assertEqual(draws(empty), [])
        self.assertEqual(normalize(empty)["contracts"], [])
        both = self.request(dict(body, payoutInfoList=[], subcontractInfoList=[])).normalized
        self.assertEqual(draws(both), [])
        self.assertEqual(normalize(both)["contracts"], [])

    def test_mixed_wrapper_never_supplies_missing_root_fields(self):
        result = self.request({"taskId": " TOP ", "businessData": sample()})
        self.assertEqual(type(result).__name__, "RejectedInput")
        self.assertEqual(result.identity, {"taskId": "TOP", "bsnEvtId": None, "userNo": None})
        self.assertEqual(set(result.missing), {"aspdNm", "prcsStage", "replyImageUrl", "bsnEvtId", "userNo"})

    def test_only_missing_required_fields_with_valid_task_id_are_rejected_asynchronously(self):
        for empty in (None, "", "   "):
            result = self.request(sample(aspdNm=empty))
            self.assertEqual(type(result).__name__, "RejectedInput")
            self.assertEqual(result.missing, ("aspdNm",))
        for bad in (None, False, "   "):
            self.assertEqual(self.request(sample(taskId=bad)).status, 422)
        self.assertEqual(self.request(sample(aspdNm=False)).status, 422)
        self.assertEqual(self.request(sample(aspdNm=None, contractInfo=[])).status, 422)

    def test_scope_amount_types_and_array_distinctions(self):
        for key, field in (("contractInfo", "ctrTamt"), ("payoutPreAcceptInfo", "dsbrAmt"),
                           ("payoutInfoList", "expdtrTamt")):
            for invalid in (-1, 1, "1e9", "-1.00", "1.", "sensitive-invalid-value"):
                value = {field: invalid}
                result = self.request(sample(**{key: [value] if key == "payoutInfoList" else value}))
                self.assertEqual(result.status, 422)
                if isinstance(invalid, str):
                    self.assertNotIn(invalid, result.reply)
        accepted = self.request(sample(subcontractInfoList=None, payoutInfoList=[]))
        self.assertNotIn("subcontractInfoList", accepted.normalized)
        self.assertEqual(accepted.normalized["payoutInfoList"], [])
        self.assertEqual(self.request(sample(payoutInfoList=[None])).status, 422)
        self.assertEqual(self.request(sample(subcontractInfoList=[{"jntGnrInfInfoList": "bad"}])).status, 422)

    def test_media_syntax_and_shape_errors_are_distinct(self):
        self.assertEqual(self.request(sample(), "text/plain").status, 400)
        for raw in (b"{", b'{"x": NaN}', b'{"x": Infinity}', b'{"x": 1e9999}', b"\xff"):
            self.assertEqual(self.validate_input("application/json", raw).status, 400)
        self.assertEqual(self.request([]).status, 422)
