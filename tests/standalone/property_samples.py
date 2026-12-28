from checklist.domain.normalize import normalize


def sample(houses, rent, negative):
    props = [dict(cltlNm="房产") for _ in range(houses)]
    if rent:
        props.append(dict(cltlNm="租金应收账款"))
    graph = normalize(dict(subcontracts=[dict(frmCtrTpNm="抵押及质押",
                                               subcontractCollateralRelInfoList=props)]))
    facts = [dict(name="租金收入质押",subject=f"A{houses+1}",negated=negative,value=True,id="F1")]
    def rule(key,name,target,condition):
        return dict(key=key,name=name,directory=["放款"],target=target,provide="按条件",
                    condition=condition,product="经营性物业贷款")
    rules = [rule(n,n,"asset","房产抵押") for n in ("房产登记","房产评估","出账前查询","保单及缴费")]
    rules.append(rule("入库","抵押入库","business","存在房产抵押"))
    rules.extend(rule(n,n,"asset","租金收入质押") for n in ("应收账款登记","应收账款质押凭证"))
    rules.append(rule("告知","出租告知","asset","抵押房产已出租"))
    return rules,graph,facts
