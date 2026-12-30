"""把办公设备采购制度与风险规则写入 printer-demo 组织知识库。

制度正文与风险规则均依据《打印机.md》收录的供应商与报价资料制定，
使用固定标识写入，可重复执行且不会产生重复资料。
"""

import argparse
import asyncio
from datetime import date

from backend.infrastructure.database import Store, now
from backend.infrastructure.model_services import Models, index_documents
from backend.domain.procurement_rules import Knowledge

ORGANIZATION = "printer-demo"
EFFECTIVE = date(2026, 12, 9)
SOURCE_PREFIX = "办公设备采购制度汇编"
COMMON = {"tags": "通用", "date": EFFECTIVE, "visibility": "shared", "model_allowed": True}

POLICIES = [
    (
        "POL-SUPPLIER-QUALIFICATION",
        "供应商准入与资格核验制度",
        "PROC-POL-001",
        """第一条 目的
为确保打印机、扫描仪、标签打印机、碎纸机及打印耗材等办公设备供应商具备合法经营资格与持续供货能力，制定本制度。

第二条 准入条件
供应商进入候选名单前，采购部门应核验并留存下列材料：
（一）营业执照或主体登记证明，经营范围覆盖所供品类；
（二）经营状态为正常，无吊销、注销、停业或经营异常名录记录；
（三）质量管理体系认证或等效证明；
（四）所供品牌或型号的经销授权书，授权期限覆盖预计交付日；
（五）专职技术服务人员配置与售后响应方式；
（六）近三年无重大质量事故、串通报价及商业贿赂记录。

第三条 核验状态管理
登记、经营状态、资质、交付四项应分别记录核验状态，取值为已核验、待核验或未知。任一项为待核验或未知的，不得作为最终成交推荐，仅可列为待核实候选。

第四条 资质有效期
资质有效期须覆盖合同约定交付日。有效期在交付日前届满的视为资质无效，供应商重新提交有效证明后方可恢复候选资格。

第五条 补证与解除
供应商在复核期限内提交有效证明并经采购部门核验的，可按授权编号解除相应阻断，并记录补证日期、证明文件名称与核验人。

第六条 资料更新
供应商主体信息、资质、授权及售后方式发生变更的，应在五个工作日内重新提交；未提交的，原核验结论失效。""",
    ),
    (
        "POL-SOURCING-COMPARISON",
        "办公设备询价与比价管理制度",
        "PROC-POL-002",
        """第一条 适用范围
本制度适用于打印机、扫描仪、标签打印机、碎纸机及打印耗材的询价、比价与参考价确定。

第二条 比价基本要求
同一采购明细应取得不少于三家独立供应商的有效报价。独立供应商指不同法人主体，同一主体的多家门店、关联方或重复报价只计一家。有效候选不足三家的，应说明单一来源或候选不足的依据并提交审批。

第三条 可比性要求
纳入比价的报价须同时满足：
（一）品名与关键规格一致；
（二）报价单位与标准单位一致，换算关系明确；
（三）适用数量档覆盖本次采购数量；
（四）报价在有效期内；
（五）币种、含税状态与税率口径完整；
（六）运费口径明确，注明已含运费或另计运费；
（七）质保期限与售后方式已注明。

第四条 口径不一致的处理
规格、单位、数量档、有效期、币种、税率或运费口径任一项不一致或缺失的报价，不得纳入参考价计算，仅可作为市场信息参考。同一主体存在多条报价的，只取最新有效样本。

第五条 参考价确定
满足可比性要求的独立主体样本不少于三家时，以可比样本中位数作为参考价，同时记录最低价、最高价与样本数量。样本不足三家的，不形成参考价。

第六条 价格离散
最高价与最低价之差占最低价比例达到百分之三十的，应逐项核对规格、税费、运费、质保、数量档及交付条件，并在采购记录中说明价差原因；无法说明的，不得直接以最低价作为定价依据。

第七条 档案留存
每条报价应留存供应商名称、型号、单价、币种、税率、运费、可供数量、交货期、质保、付款方式、售后方式及报价日期。""",
    ),
    (
        "POL-QUOTE-VERIFICATION",
        "报价核验与外币折算制度",
        "PROC-POL-003",
        """第一条 核验状态
报价分为已核验与待核验两种状态。待核验报价不得纳入参考价计算，不得作为定价依据，也不得作为预算比较基础。

第二条 核验内容
报价核验应确认下列要素完整且相互一致：
（一）报价单位、标准单位及换算数量；
（二）适用数量下限与上限；
（三）报价有效期；
（四）报价原值与币种；
（五）含税状态与税率；
（六）运费口径与金额；
（七）可供数量、交货期与质保期限。

第三条 外币报价
外币报价须同时记录原币金额、折人民币汇率、汇率日期与汇率来源。汇率采用报价日或采购决策日中国人民银行公布的中间价，并在记录中注明来源。缺少汇率、汇率日期或汇率来源的外币报价一律按待核验处理。

第四条 税运口径待核验
标注为税运口径待核验的报价，在税费与运费口径确认前不得与人民币含税报价直接比价。

第五条 核验责任
采购部门对报价核验结论负责，核验人应记录核验日期与依据文件。核验结论变更的，应保留变更记录。""",
    ),
    (
        "POL-BUDGET-COST",
        "采购预算与成本口径制度",
        "PROC-POL-004",
        """第一条 预算比较口径
预算比较统一采用人民币、整单、含税到货总成本口径。含税到货总成本包括设备价款、税费、运费及其他到货前必要费用。

第二条 估算基础
含税到货估算须基于已核验且口径完整的可比报价。报价未核验、单位或数量档缺失、币种未折算、税费或运费口径不明的，不得用于预算比较。

第三条 超预算处理
含税到货估算高于同口径总预算的，采购不得自行推进，应按下列方式之一处理并留存审批记录：
（一）重新询价或扩大候选范围；
（二）调整数量、规格或交付要求；
（三）申请追加预算；
（四）经批准后终止或变更采购需求。

第四条 明细覆盖
采购需求存在多条明细时，应逐条核对可比报价覆盖情况。明细未全部覆盖的，不得仅凭已覆盖部分认定整单不超预算，应标记为缺少足量同口径价格样本。

第五条 预算调整
预算调整须经财务部门复核并取得授权编号，调整前后的金额、原因与批准人应一并记录。""",
    ),
    (
        "POL-CONTRACT-PAYMENT",
        "采购合同与付款管理制度",
        "PROC-POL-005",
        """第一条 合同签订
成交供应商确定后应签订书面合同或订单，明确型号、规格、数量、单价、币种、税率、运费、交付地点、交付期限、质保期限、付款方式、违约责任与争议解决方式。

第二条 付款方式
付款方式应在合同中明确，并符合下列要求：
（一）到货验收后结清：验收合格并取得合规发票后付款；
（二）验收合格后三十日付清：自验收合格之日起计算账期；
（三）月结四十五日：按约定对账周期结算，须有对账确认记录；
（四）预付款：须经审批，预付比例与支付节点应在合同中列明。

第三条 预付款控制
采用预付款方式的，应要求供应商提供等额履约保证或银行保函，或在合同中约定预付款抵扣与退款条款。预付比例超过合同总额百分之三十的，须经财务部门与分管领导共同审批。

第四条 付款前提
付款前应确认验收合格、发票合规、交付数量与合同一致。存在质量异议、数量短缺或交付逾期的，应暂停相应款项支付并记录处理结论。

第五条 账户与主体
收款账户名称须与合同签订主体及开票主体一致。账户变更须由供应商书面申请并经复核确认。""",
    ),
    (
        "POL-DELIVERY-ACCEPTANCE",
        "交付与验收管理制度",
        "PROC-POL-006",
        """第一条 交付承诺
供应商应在报价与合同中明确可供数量、交货期、交付批次、交付地点与运输责任。可供数量为零、数量未注明或交期待确认的，不得作为有效供货承诺。

第二条 交付核验
交付承诺须经采购部门书面确认后方可标记为已核验。确认内容应包括数量、交期、批次、运输方式、卸货与安装责任。

第三条 到货验收
到货后应组织验收，核对型号、规格、数量、外观、随附资料与合格证明。验收结论分为合格、不合格与待整改，并记录验收日期与验收人。

第四条 质保与售后
设备类采购应约定质保期限与售后方式。质保期自验收合格之日起计算。售后方式应明确为上门维修或返厂检修，并约定响应时限。质保未注明的报价不得作为最终成交依据。

第五条 交付偏差
实际交付数量少于合同数量、交付逾期或批次不符的，应书面记录偏差并按合同约定处理；影响使用的，应暂停验收与付款。

第六条 标准交付指导
供应商应提供标准交付指导或使用说明，纳入验收检查项。""",
    ),
    (
        "POL-RISK-HANDLING",
        "采购风险分级与异常处理制度",
        "PROC-POL-007",
        """第一条 风险分级
供应商供货风险分为低、中、高三级。风险分级应综合经营状态、资质有效性、准时交付率、资产负债率、司法与合规记录及交付承诺完整性确定。

第二条 风险指标运用
风险指标用于排序与复核优先级，不得单独作为成交或否决依据。风险等级为高的供应商，应在采购记录中说明选用理由并经审批。

第三条 阻断事项
下列事项为阻断事项，未经解除不得进入成交推荐：
（一）资质无效或有效期不覆盖交付日；
（二）经营状态非正常；
（三）含税到货估算高于同口径总预算；
（四）需求触发已配置的禁用品类或专项审批品类限制。

第四条 补证解除
资质与经营状态类阻断事项，供应商提交有效证明并经核验后可按授权编号解除。预算超支与制度品类限制不得以补证方式解除，须重新询价、追加审批或调整需求。

第五条 待核实事项
下列事项列为待核实，须补充资料后复核：
（一）候选不足三家或单一来源；
（二）交付承诺未核验；
（三）可比样本价格离散达到百分之三十；
（四）缺少足量同口径价格样本；
（五）登记、资质或经营状态未核验。

第六条 异常记录
发现库存有限、交付逾期、质量异议、资料冲突或数据源不可用等异常时，应记录异常类型、涉及主体、发现日期、处理措施与结论。""",
    ),
    (
        "POL-CATEGORY-APPROVAL",
        "办公设备采购品类范围与专项审批制度",
        "PROC-POL-008",
        """第一条 品类范围
办公设备采购品类包括黑白激光打印机、彩色激光打印机、喷墨打印机、文档扫描仪、标签打印机、办公碎纸机及打印耗材。

第二条 型号与替代
需求指定完整型号的，报价型号须与需求型号一致；需求允许替代的，替代型号须在关键规格上等同或更优，并记录替代理由。关键规格包括打印幅面、色彩类型、双面方式、网络连接方式、扫描送稿方式、碎纸方式与耗材兼容范围。

第三条 耗材专项要求
打印耗材采购须核对兼容型号与适用范围。兼容范围未核对的，不得作为成交依据。

第四条 专项审批
下列情形须提交专项审批：
（一）单一来源采购或候选不足三家；
（二）选用供货风险等级为高的供应商；
（三）预付比例超过合同总额百分之三十；
（四）采购数量或金额超出已批准预算；
（五）需求涉及禁用品类或需专项审批的品类。

第五条 品类限制
经批准列为禁止采购或须专项审批的品类，应在采购系统中配置品类限制规则；需求明细触发该品类限制时，采购流程自动阻断并转人工审批。""",
    ),
]

RULES = [
    (
        "RISK-INVALID-QUALIFICATION",
        "资质无效或过期阻断",
        {
            "trigger": "invalid_qualification",
            "blocking": True,
            "clearance": True,
            "threshold": 0.30,
            "match": "",
            "action": "资质无效或已过期，不得进入候选。核验营业执照、经销授权及质量体系证书原件，确认有效期覆盖计划交付日；补证齐全后由采购合规岗按授权编号复核解除，未解除前不得下单。",
        },
    ),
    (
        "RISK-INACTIVE-SUPPLIER",
        "经营异常阻断",
        {
            "trigger": "inactive_supplier",
            "blocking": True,
            "clearance": True,
            "threshold": 0.30,
            "match": "",
            "action": "经营状态异常，不得进入候选。核验工商登记状态及经营异常名录记录；恢复正常经营并取得书面证明后，由采购合规岗按授权编号复核解除，未解除前不得下单。",
        },
    ),
    (
        "RISK-SINGLE-SOURCE",
        "候选不足三家",
        {
            "trigger": "single_source",
            "blocking": False,
            "clearance": False,
            "threshold": 0.30,
            "match": "",
            "action": "候选主体不足三家，视为竞争不充分。补充询价至至少三家独立主体，或提交单一来源说明（技术独占、兼容性限制、紧急需求）并经采购负责人书面批准；未说明不得直接定标。",
        },
    ),
    (
        "RISK-DELIVERY-UNVERIFIED",
        "交付承诺待核验",
        {
            "trigger": "delivery_unverified",
            "blocking": False,
            "clearance": False,
            "threshold": 0.30,
            "match": "",
            "action": "交付承诺未核实。要求供应商书面确认交货期、可供数量、批次安排及交付责任；对交期待确认、质保未注明、数量未注明或可供数量为零的记录，须在定标前取得书面澄清。",
        },
    ),
    (
        "RISK-PRICE-GAP",
        "同口径价格离散",
        {
            "trigger": "price_gap",
            "blocking": False,
            "clearance": False,
            "threshold": 0.30,
            "match": "",
            "action": "可比样本价差达到百分之三十，须逐项核对规格、数量档、质保年限、税率与运费口径，并书面说明价差原因；无法说明的异常报价不得作为参考价依据，必要时重新询价。",
        },
    ),
    (
        "RISK-BUDGET-OVER",
        "估算超预算阻断",
        {
            "trigger": "budget_over",
            "blocking": True,
            "clearance": False,
            "threshold": 0.30,
            "match": "",
            "action": "含税到货估算超出预算，不得直接下单。重新询价、缩减采购范围或提交追加预算审批；预算口径须为人民币、整单、含税到货总成本，明细未全覆盖时不得认定超预算。",
        },
    ),
    (
        "RISK-POLICY-TONER",
        "打印耗材专项审批",
        {
            "trigger": "policy_conflict",
            "blocking": True,
            "clearance": False,
            "threshold": 0.30,
            "match": "打印耗材",
            "action": "打印耗材属专项审批品类，须核对兼容型号与适用范围并取得专项审批文件；未取得专项审批不得下单。",
        },
    ),
    (
        "RISK-POLICY-SHREDDER",
        "办公碎纸机专项审批",
        {
            "trigger": "policy_conflict",
            "blocking": True,
            "clearance": False,
            "threshold": 0.30,
            "match": "办公碎纸机",
            "action": "办公碎纸机属专项审批品类，须取得专项审批文件；未取得专项审批不得下单。",
        },
    ),
]


def seed_documents():
    for identifier, title, number, body in POLICIES:
        yield identifier, Knowledge.model_validate(
            {
                **COMMON,
                "kind": "policy",
                "title": title,
                "source": f"{SOURCE_PREFIX} {number}｜V1.0｜{EFFECTIVE.isoformat()} 生效",
                "body": body,
                "metadata": {},
            }
        ).model_dump(mode="json")
    for identifier, title, metadata in RULES:
        yield identifier, Knowledge.model_validate(
            {
                **COMMON,
                "kind": "risk",
                "title": title,
                "source": f"{SOURCE_PREFIX} 风险规则库｜V1.0｜{EFFECTIVE.isoformat()} 生效",
                "body": f"{title}：{metadata['action']}",
                "metadata": metadata,
            }
        ).model_dump(mode="json")


def seed(store):
    entries = list(seed_documents())
    changed = 0
    with store.transaction():
        for identifier, payload in entries:
            current = store.one(
                "SELECT rev,active,data FROM knowledge WHERE org=? AND id=? ORDER BY rev DESC LIMIT 1",
                ORGANIZATION,
                identifier,
            )
            if current:
                previous = store.read(current["data"])
                if {k: v for k, v in previous.items() if k != "updated"} == payload:
                    continue
                revision = current["rev"] + 1
                active = current["active"]
            else:
                revision, active = 1, 1
            store.execute(
                "INSERT INTO knowledge VALUES(?,?,?,?,?)",
                ORGANIZATION,
                identifier,
                revision,
                active,
                store.seal({**payload, "updated": now()}),
            )
            changed += 1
        if changed:
            store.audit(
                None,
                "knowledge.policy_risk_seeded",
                SOURCE_PREFIX,
                {"changed": changed, "documents": len(entries)},
                org=ORGANIZATION,
            )
    return len(entries), changed


async def build_index(store):
    models = Models()
    try:
        version = await models.embedding_id()
        refs = store.docs(ORGANIZATION, True)
        wanted = {identifier for identifier, _ in seed_documents()}
        docs = [store.doc(ORGANIZATION, ref) for ref in refs if ref["id"] in wanted]
        index, _ = await index_documents(store, models, ORGANIZATION, docs, version)
        return version.split("@", 1)[0], len(index)
    finally:
        await models.close()


def main():
    parser = argparse.ArgumentParser(description="写入办公设备采购制度与风险规则")
    parser.add_argument("--index", action="store_true", help="用本机 Ollama 构建新增资料向量索引")
    args = parser.parse_args()
    store = Store()
    try:
        documents, changed = seed(store)
        print(f"组织 {ORGANIZATION}，共 {documents} 条，新增或更新 {changed} 条。", flush=True)
        if args.index:
            model, indexed = asyncio.run(build_index(store))
            print(f"{model} 索引就绪，共 {indexed} 条。")
    finally:
        store.db.close()


if __name__ == "__main__":
    main()
