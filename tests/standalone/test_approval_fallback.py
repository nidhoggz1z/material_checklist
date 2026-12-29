import unittest

from checklist.domain.draws import draws
from checklist.domain.ledger import build
from checklist.domain.normalize import normalize
from checklist.domain.reconcile import reconcile
from checklist.models.decide import decide
from checklist.models.extract import extract
from checklist.results.owners import display, targets
from checklist.sources.ocr import PageText


PRODUCT = "经营性物业贷款"
HEADER = """上海银行审批通知书（单位：万元）
批复编号 PIFU001 客户名称 上海示例电机有限公
司
送审单位 上海银行某支行 批复机构 上海银行
业务基本信息
业务币种 人民币 业务总金额 7800.00
业务明细列表
授信品种 可售产品 金额 期限 主担保方式
经营性物业贷款 经营性物
业贷款 4850.00 人民币 7年 抵押
单户额度信息
审批决议
"""


async def read(text=HEADER, rows=()):
    async def ask(*args):
        return rows
    return (await extract([PageText.build(1, text, method="MINERU", quality="ok")],
                          PRODUCT, None, ask))[0]


def rule(name, condition, stage="放款", **kw):
    return dict(key=name, name=name, directory=[stage + "资料"], source="WORD",
                condition=condition, **kw)


async def local(graph, rules, stage="签约、放款", directives=None):
    async def unexpected(*args):
        raise AssertionError("不应把确定的材料交给模型")
    book = build(rules, graph, stage)
    decisions = await decide(book, [], unexpected)
    await reconcile(book, decisions, directives or {}, unexpected)
    book.check()
    return [(k[0], k[2]) for k, action in book.answers.items() if action == "KEEP"]


class ApprovalFallback(unittest.IsolatedAsyncioTestCase):
    async def test_header_before_unreliable_model_name_but_after_cp(self):
        facts = await read(rows=[dict(name="借款人", value="错误公司")])
        graph = normalize(dict(replyCstNm="  ", cstNm=PRODUCT, aspdNm=PRODUCT), facts)
        self.assertEqual(graph["business"]["name"], "上海示例电机有限公司")
        self.assertEqual(graph["business"]["type"], "机构")
        self.assertEqual(normalize(dict(contractInfo=dict(cstNm="甲公司")), facts)["business"]["name"], "甲公司")
        self.assertEqual(display(graph["business"], targets(graph), [], "凭证")["materialOwner"],
                         "上海示例电机有限公司（借款人）")

    async def test_markdown_and_html_customer_default_company_and_empty_cell(self):
        for text in ("| 客 户 名 称 | 示例工场 |\n| 送审单位 | 甲支行 |",
                     "<tr><td>客户名称</td><td>示例<br/>工场</td></tr>"):
            main = normalize({}, await read(text))["roles"][0]
            self.assertEqual((main["name"], main["type"]), ("示例工场", "机构"))
        for text in ("客户名称\n送审单位\n甲银行", "审批决议\n担保客户名称：乙公司", "客户名称 | | 送审单位 甲银行"):
            self.assertEqual(normalize({}, await read(text))["business"]["name"], "借款人")

    async def test_header_ocr_out_of_order(self):
        text = ("上海银行审批通知书 （单位：万元）\n示例电机（上\n批复编号 PIFU001 客户名称\n"
                "海）有限公司\n上海银行股份有限公司嘉定支行\n送审单位批复机构\n")
        self.assertEqual(normalize({}, await read(text))["business"]["name"], "示例电机（上海）有限公司")
        self.assertEqual(normalize({}, await read("共同客户名称：乙公司\n送审单位"))["business"]["name"], "借款人")

    async def test_do_not_match_suffix_of_different_product_or_use_header_as_a_draw(self):
        text = HEADER.replace("经营性物\n业贷款", "专项经营性物业贷款")
        self.assertIsNone(draws(dict(aspdNm=PRODUCT), await read(text))[0]["payment"])
        cp = dict(aspdNm=PRODUCT, payoutInfoList=[{}, {}])
        self.assertEqual([d["payment"] for d in draws(cp, await read())], [None, None])
        facts = [dict(name="贷款金额", value="4850万元", scope=PRODUCT, id="F1", negated=False)]
        self.assertEqual(draws(dict(aspdNm=PRODUCT), facts)[0]["payment"], "受托")

    async def test_direct_general_by_stage_and_waiver_even_without_name(self):
        rules = [rule("企业章程", "借款人为公司时提供", "签约", provide="通用", object_types=["机构"]),
                 rule("借款人全国企业信用信息公示系统查询件", "借款人为企业时提供", provide="通用", object_types=["机构"])]
        graph = normalize(dict(subcontracts=[dict(gnrNm="乙公司")]))
        self.assertEqual(await local(graph, rules, "签约"), [("企业章程", "R1")])
        self.assertEqual(await local(graph, rules, "放款"), [(rules[1]["name"], "R1")])
        self.assertEqual(await local(graph, rules, directives={("R1", "企业章程"): dict(action="WAIVE")}),
                         [(rules[1]["name"], "R1")])

    async def test_header_detail_with_empty_draw_list_and_cp_override(self):
        facts = await read()
        cp = dict(aspdNm=PRODUCT, payoutInfoList=[], payoutList=[dict(fndsPymdNm="自主支付")])
        payments = draws(cp, facts)
        self.assertEqual([d["payment"] for d in payments], ["受托"])
        self.assertEqual(float(payments[0]["amount"][2]), 48500000)
        cp["payoutInfoList"] = [dict(fndsPymdNm="自主支付", expdtrTamt="48500000")]
        self.assertEqual(draws(cp, facts)[0]["payment"], "自主")

    async def test_only_unambiguous_target_product_amount_in_rmb(self):
        for value, expected in (("人民币1,000万元", "受托"), ("0.1亿元", "受托"),
                                ("999.99万元", "自主"), ("2000万美元", None)):
            facts = [dict(name="指定产品金额", value=value, scope=PRODUCT, id="F1", negated=False)]
            self.assertEqual(draws(dict(aspdNm=PRODUCT), facts)[0]["payment"], expected)
        for text in (HEADER.replace(PRODUCT, "其他产品").replace("经营性物\n业贷款", "其他产品"),
                     HEADER.replace("单户额度信息", PRODUCT + " 500人民币\n单户额度信息"),
                     HEADER.replace("人民币", "美元")):
            self.assertIsNone(draws(dict(aspdNm=PRODUCT), await read(text))[0]["payment"])

    async def test_same_payment_condition_for_all_four_documents_per_draw(self):
        names = ["提款申请/受托支付委托书", "业务凭证", "销售、采购合同或协议等交易资料", "授权委托书及代理人身份证件"]
        rules = [rule(n, "受托支付时提供") for n in names] + [rule("提款申请/自主支付计划书", "自主支付时提供")]
        graph = normalize({})
        graph["draws"] = draws(dict(payoutInfoList=[dict(expdtrTamt="10000000"),
                                                   dict(expdtrTamt="20000000", fndsPymdNm="自主支付")]))
        self.assertEqual(await local(graph, rules), [(n, "D1") for n in names] + [(rules[-1]["name"], "D2")])
        self.assertEqual(await local(graph, rules, "签约"), [])

    async def test_approval_collateral_by_owner_and_method_without_contract_numbers(self):
        facts = await read(rows=[
            dict(name="押品", value="示例路1号房产", subject="授信人", quote="以授信人所有的示例路1号房产作抵押担保"),
            dict(name="押品", value="本项目全部租金收入", subject="借款人", quote="以本项目全部租金收入作质押担保")])
        graph = normalize(dict(aspdNm=PRODUCT, subcontractInfoList=[]), facts)
        self.assertEqual([a["methods"] for a in graph["assets"]], [["抵押"], ["质押"]])
        self.assertEqual([(c["assets"], c["owner"], c.get("number")) for c in graph["contracts"]],
                         [(["示例路1号房产"], "R1", None), (["本项目全部租金收入"], "R1", None)])
        rules = [rule("抵押合同及抵押物清单", "采用抵押担保时提供", "签约"),
                 rule("质押合同及质物清单", "采用质押担保时提供", "签约"),
                 rule("抵押物业保单及缴费凭证", "房产为押品时提供", object_types=["不动产"]),
                 rule("押品保管清单及入库信息", "有抵押品时提供")]
        self.assertEqual(await local(graph, rules, "签约"), [(rules[0]["name"], "C1"), (rules[1]["name"], "C2")])
        self.assertEqual(await local(graph, rules, "放款"), [(rules[2]["name"], "A1"), (rules[3]["name"], "BUSINESS")])

    def test_group_inferred_contracts_by_owner_and_method_and_preserve_cp(self):
        facts = [dict(id=f"F{i}", name="押品", value=v, negated=False)
                 for i, v in enumerate(("一号房产", "二号房产", "本项目全部租金收入", "应收账款"))]
        graph = normalize({}, facts)
        self.assertEqual([c["assets"] for c in graph["contracts"]],
                         [["一号房产", "二号房产"], ["本项目全部租金收入", "应收账款"]])
        cp = dict(grtstlRcmbNm="质押")
        graph = normalize(cp, [dict(facts[0], value="加工设备")])
        self.assertEqual(graph["assets"][0]["methods"], ["质押"])

    def test_do_not_duplicate_cp_or_create_unsubstantiated_contracts(self):
        cp = dict(aspdNm=PRODUCT, cstNm="甲公司", subcontractInfoList=[
            dict(gnrNm="甲公司", frmCtrTpNm="抵押合同", subcontractNum="M1")])
        facts = [dict(id="F1", name="押品", value="房产", negated=False, subject="甲公司", method="抵押"),
                 dict(id="F2", name="押品", value="租金", negated=False, quote="租金无需质押"),
                 dict(id="F3", name="押品", value="存单", negated=False, scope="其他产品", method="质押")]
        self.assertEqual([c["number"] for c in normalize(cp, facts)["contracts"]], ["M1"])
        self.assertFalse(normalize({}, [facts[1]])["contracts"])
