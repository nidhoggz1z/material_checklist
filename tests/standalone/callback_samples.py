def materials():
    return [dict(displayIndex=i,materialName="甲公司-合同签约资料-示例材料",
                 materialOwner="甲公司（借款人）",directory=["合同签约资料"],
                 sourceSystem="示例来源。",basis="示例条款",publishDate=d,publishDepartment="示例部门.")
            for i,d in enumerate(["2026年","2026","2025-03","错误"],1)]
