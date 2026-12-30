"""Offline office-chair scenario. Only the chat and embedding providers are simulated."""

import asyncio
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

from backend.domain.procurement_rules import Knowledge
from backend.domain.supplier_risk import PAYMENT_POLICY_ID
from backend.infrastructure.database import Store, now
from backend.infrastructure.model_services import ModelIssue
from backend.services.business import Procurement
from backend.services.workflow import BUSINESS_TZ

DEMO_REQUEST = (
    "采购 100 把办公椅，承重 ≥ 120 kg，带可调腰靠，送到上海仓，含税到货预算 3.6 万元。"
)
DEMO_ORG = "offline-demo"
DEMO_ACCOUNTS = {
    "demo-buyer": ("requester", "林知夏"),
    "demo-leader": ("leader", "周远"),
    "demo-finance": ("finance", "宋宁"),
    "demo-proc": ("procurement", "许言"),
    "demo-admin": ("admin", "演示管理员"),
}
_COLLECTION = "demo-office-chairs"
_SPEC = "承重 ≥ 120 kg，带可调腰靠"
_REQUEST = re.compile(
    r"(?:我(?:需要|想要|要)?)?(?:采购|购买)?\s*(?P<qty>[1-9]\d{0,8}\s*把)?\s*办公椅"
    r"(?:[，,]\s*(?P<spec>承重\s*(?:≥|>=)\s*120\s*kg[，,]\s*带可调腰靠))?"
    r"(?:[，,]\s*送到(?P<location>上海仓))?"
    r"(?:[，,]\s*(?P<budget>(?:含税到货)?预算\s*\d{1,9}(?:\.\d{1,2})?\s*万?元))?[。.]?",
    re.IGNORECASE,
)


def _extract(raw):
    # Keep the mock intentionally narrow. The normal validator checks all quoted
    # fields and applies any structured clarification provided through the form.
    match = _REQUEST.fullmatch(raw.partition("\n申请人补充：")[0].strip())
    if not match:
        raise ModelIssue(
            "DEMO_SCENARIO",
            "离线演示仅支持办公椅示例。请新建需求，点击「填入示例」后提交。",
        )
    sources = {"name": "办公椅"}
    line = {"name": "办公椅", "category": "办公用品", "sources": sources}
    for field in ("spec", "location"):
        if match[field]:
            line[field] = sources[field] = match[field]
    if match["qty"]:
        line.update(quantity=int(match["qty"][:-1]), unit="把")
        sources.update(quantity=match["qty"], unit="把")
    result = {"lines": [line]}
    if match["budget"]:
        result["budget"] = {"quote": match["budget"], "scope": "total"}
    return result


_CHECKS = {
    "BACKGROUND-AGENT/1.0": ("inspect_evidence_gaps", "供货交付", "确认交付约束"),
    "PRICE-AGENT/1.0": ("compare_quotes", "报价比较", "核对税运费"),
    "RISK-AGENT/1.0": ("inspect_risk_gaps", "财务付款", "核对付款条款"),
}


def _next_call(request, feedback):
    agent = request["agent"]
    if feedback is None:
        if agent == "DEMAND-AGENT/1.0":
            return "validate_demand", _extract(request["context"]["purchase_request"])
        if agent == "ADVICE-AGENT/1.0":
            return "check_plan_consistency", {}
        return _CHECKS[agent][0], {"line_id": "1"}
    if feedback["status"] == "rejected":
        raise ModelIssue("DEMO_TOOL", "离线演示的工具校验未通过，请检查示例数据。")

    finish = {"outcome": "complete"}
    if agent == "DEMAND-AGENT/1.0":
        finish["validation_id"] = feedback["validation_id"]
        if feedback["confirmed"]["needs_clarification"]:
            finish["outcome"] = "evidence_limited"
    elif agent == "ADVICE-AGENT/1.0":
        finish["suggestions"] = list(
            dict.fromkeys(feedback["required_suggestions"] + feedback["options"])
        )
    else:
        _, topic, question = _CHECKS[agent]
        finish["questions"] = [question]
        records = feedback.get("records", [])
        if not records:
            finish["outcome"] = "evidence_limited"
        finish["findings"] = [
            {
                "topic": topic,
                "document_id": doc["document_id"],
                "quote": doc["excerpt"][:240],
            }
            for doc in (row["document"] for row in records)
            if len(doc["excerpt"]) >= 4
        ]
    return "finish_review", finish


class DemoModels:
    """Local model adapter without HTTP clients, credentials or external indexes."""

    key = None
    model = "offline-demo"
    embed_name = "offline-keywords-v1"

    async def close(self):
        pass

    async def embedding_id(self):
        return self.embed_name

    async def embed(self, texts):
        terms = (
            "办公椅",
            "腰靠",
            "承重",
            "报价",
            "交付",
            "资质",
            "风险",
            "付款",
            "制度",
        )
        return [[int(term in text) for term in terms] for text in texts], 1

    async def complete(self, instruction, inputs):
        return {"questions": ["办公椅需要多大承重，是否需要可调腰靠？"]}, {
            "model": self.model,
            "attempts": 1,
        }

    async def agent_turn(self, messages, tools):
        request = json.loads(messages[1]["content"])
        feedback = (
            json.loads(messages[-1]["content"])
            if messages[-1]["role"] == "tool"
            else None
        )
        name, arguments = _next_call(request, feedback)
        if not any(tool["function"]["name"] == name for tool in tools):
            raise ModelIssue("DEMO_TOOL", "当前工作流不支持该演示工具。")
        call = {
            "id": f"demo-{len(messages)}",
            "type": "function",
            "function": {
                "name": name,
                "arguments": json.dumps(arguments, ensure_ascii=False),
            },
        }
        return {"role": "assistant", "content": None, "tool_calls": [call]}, {
            "model": self.model,
            "attempts": 1,
        }


def _documents(today):
    suppliers = [
        ("DEMO-01", "松岚办公家具", 320, 7, "验收后 30 天内结清"),
        ("DEMO-02", "栖木工坊", 335, 5, "验收后 15 天内结清"),
        ("DEMO-03", "青禾座椅", 350, 10, "预付 40%，验收后结清余款"),
    ]
    valid_until = today + timedelta(days=365)
    for code, name, price, days, payment in suppliers:
        common = dict(
            entity_id=code,
            name=name,
            available_qty=500,
            availability_unit="把",
            lead_time_days=days,
            payment_terms=payment,
        )
        yield (
            code + "-SUP",
            "supplier",
            f"{name} · 供货资料",
            (
                f"{name}可供应 500 把办公椅，{_SPEC}。交付周期 {days} 个工作日，质保 24 个月。付款条件：{payment}。"
            ),
            dict(
                **common,
                products="办公椅",
                capability=_SPEC,
                region="上海",
                registry="verified",
                operation="active",
                qualification="valid",
                qualification_until=valid_until,
                delivery="pending" if code == "DEMO-03" else "verified",
                warranty_months=24,
                company_background="办公家具制造商",
                financial_status="演示信用评级 AA",
                risk_indicators="交付承诺待确认"
                if code == "DEMO-03"
                else "履约记录正常",
            ),
        )
        yield (
            code + "-PRICE",
            "price",
            f"{name} · 办公椅报价",
            (
                f"{name}办公椅单价 {price} 元，含税含运，适用 1 至 500 把，有效期至 {valid_until}。"
            ),
            dict(
                **common,
                sample_id=code + "-Q1",
                price_type="offer",
                product="办公椅",
                spec=_SPEC,
                unit="把",
                target_unit="把",
                units_per_quote=1,
                min_qty=1,
                max_qty=500,
                quote_date=today,
                valid_until=valid_until,
                amount=price,
                currency="CNY",
                tax_included=True,
                freight_mode="included",
            ),
        )
    yield (
        PAYMENT_POLICY_ID,
        "policy",
        "办公家具付款制度",
        "预付比例超过合同总额 30% 时，须确认担保和退款条款。",
        {},
    )
    action = "下单前向供应商索取书面交期承诺。"
    yield (
        "DEMO-DELIVERY",
        "risk",
        "交付承诺核查",
        action,
        {"trigger": "delivery_unverified", "action": action},
    )


async def _prepare(core, password):
    store = core.store
    for account, (role, name) in DEMO_ACCOUNTS.items():
        store.add_account(account, DEMO_ORG, role, name, password)
    admin = {"id": "demo-admin", "org": DEMO_ORG, "role": "admin"}
    buyer = {"id": "demo-buyer", "org": DEMO_ORG, "role": "requester"}
    editor = {"id": "demo-proc", "org": DEMO_ORG, "role": "procurement"}
    core.approvals.configure(admin, "leader", buyer["id"], "demo-leader")
    core.approvals.configure(admin, "finance", "*", "demo-finance")
    today = datetime.now(BUSINESS_TZ).date()
    with store.transaction():
        store.execute(
            "INSERT INTO knowledge_categories VALUES(?,?,?,?)",
            DEMO_ORG,
            _COLLECTION,
            "办公椅",
            "办公用品",
        )
        for code, kind, title, body, metadata in _documents(today):
            doc = Knowledge(
                kind=kind,
                collection=_COLLECTION,
                title=title,
                tags="办公椅",
                body=body,
                source="离线演示 · 虚构资料",
                date=today,
                model_allowed=True,
                metadata=metadata,
            )
            payload = {**doc.model_dump(mode="json"), "updated": now()}
            store.execute(
                "INSERT INTO knowledge VALUES(?,?,1,1,?)",
                DEMO_ORG,
                code,
                store.seal(payload),
            )
            store.audit(editor, "knowledge.saved", code, {"rev": 1})
    task = core.submit(buyer, DEMO_REQUEST, "offline-example", _COLLECTION)
    while await core.run_once():
        pass
    store.outbox()
    if core.task(buyer, task["id"])["state"] != "pending":
        raise RuntimeError("演示采购流程未能送审。")
    return task["id"]


def seed_demo(path, password):
    """Create the isolated sample in an empty directory. Never reset existing data."""
    directory = Path(path).resolve()
    if directory.exists() and any(directory.iterdir()):
        raise FileExistsError("演示目录非空，未覆盖原有数据。")
    if os.getenv("PROCUREMENT_STORAGE_KEY"):
        raise RuntimeError("演示环境必须使用独立生成的存储密钥。")
    store = Store(directory)
    try:
        return asyncio.run(_prepare(Procurement(store, DemoModels()), password))
    finally:
        store.db.close()
