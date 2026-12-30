"""Score the production purchase workflow on separately labelled synthetic requests."""

import json
import math
import os
import secrets
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean
from time import perf_counter


DATASET = Path(__file__).with_name("datasets") / "agents.json"
FIELDS = ("name", "quantity", "unit", "spec", "location", "budget")
RISK_CODES = {
    "delivery_unverified",
    "prepayment_over_30",
    "budget_over",
    "price_gap",
    "missing_price",
    "invalid_qualification",
}
RULES = (
    "仅缺关键规格或品名才澄清。已核实存续、符合规格和数量、在有效期内的含税含运报价，"
    "至少三家独立主体时，以单价中位数乘数量为参考总额，否则没有总额。"
    "资质失效阻断审批但不改变存续主体的询价样本。"
    "风险代码：delivery_unverified 交期待核实，prepayment_over_30 预付超过 30%，"
    "budget_over 高于明确含税到货预算，price_gap 最高最低价差达到最低价的 30%，"
    "missing_price 样本不足，invalid_qualification 资质不合格。无风险填空数组。"
    "澄清或无法估价时 total 必须为 null。必须保留所有字段，缺失信息填 null。"
)


def _sources(suppliers, changes, today):
    """Create both the searchable corpus and the evidence visible to the comparator."""
    from backend.domain.procurement_rules import Knowledge
    from backend.domain.supplier_risk import PAYMENT_POLICY_ID

    docs = {}

    def add(key, kind, title, body, **metadata):
        doc = Knowledge(
            kind=kind,
            title=title,
            body=body,
            tags="办公椅",
            source="评测专用虚构资料",
            date=today,
            model_allowed=True,
            metadata=metadata,
        )
        docs[key] = doc.model_dump(mode="json")

    spec = "承重 ≥ 120 kg，带可调腰靠"
    year = today + timedelta(days=365)
    for source in suppliers:
        key = source["id"]
        row = {**source, **changes.get(key, {})}
        name, price = row["name"], row["price"]
        payment = (
            f"预付 {row['prepayment']}%，验收后结清余款"
            if row.get("prepayment")
            else "验收后 30 天内结清"
        )
        common = dict(
            entity_id=key,
            name=name,
            payment_terms=payment,
            available_qty=500,
            availability_unit="把",
            lead_time_days=row["days"],
        )
        delivery = row.get("delivery", "verified")
        qual = row.get("qualification", "valid")
        add(
            key + "-S",
            "supplier",
            name + "供货资料",
            f"{name}可供应 500 把办公椅，{spec}。付款条件：{payment}。"
            + ("资质已失效。" if qual == "invalid" else "资质有效。")
            + ("交付承诺待确认。" if delivery == "pending" else "交付承诺已核实。"),
            **common,
            products="办公椅",
            capability=spec,
            region="上海",
            registry="verified",
            operation="active",
            delivery=delivery,
            qualification=qual,
            qualification_until=year,
        )
        if price is not None:
            until = today - timedelta(days=1) if row.get("expired") else year
            add(
                key + "-P",
                "price",
                name + "采购报价",
                f"{name}办公椅单价 {price} 元，含税含运，适用 1 至 500 把，有效期至 {until}。",
                **common,
                sample_id=key + "-Q",
                price_type="offer",
                product="办公椅",
                spec=spec,
                unit="把",
                target_unit="把",
                units_per_quote=1,
                min_qty=1,
                max_qty=500,
                quote_date=today - timedelta(days=7),
                valid_until=until,
                amount=price,
                currency="CNY",
                tax_included=True,
                freight_mode="included",
            )
    add(
        PAYMENT_POLICY_ID,
        "policy",
        "付款制度",
        "预付比例超过合同总额 30% 时须核对担保和退款条款。",
    )
    add(
        "E-QUAL",
        "risk",
        "资质要求",
        "资质不合格时暂停审批并要求补证。",
        trigger="invalid_qualification",
        blocking=True,
        action="要求补证。",
    )
    return docs


def _accounts(core, org):
    from backend.demo import DEMO_ACCOUNTS

    password = secrets.token_urlsafe(24)
    for account, (role, name) in DEMO_ACCOUNTS.items():
        core.store.add_account(account, org, role, name, password)
    admin = {"id": "demo-admin", "org": org, "role": "admin"}
    core.approvals.configure(admin, "leader", "demo-buyer", "demo-leader")
    core.approvals.configure(admin, "finance", "*", "demo-finance")
    return {"id": "demo-buyer", "org": org, "role": "requester"}


def _install(store, org, docs, revision):
    """Advance only the temporary corpus. Old runs keep their private snapshots."""
    with store.transaction():
        store.execute("UPDATE knowledge SET active=0 WHERE org=? AND active=1", org)
        for key, doc in docs.items():
            store.execute(
                "INSERT INTO knowledge VALUES(?,?,?,1,?)",
                org,
                key,
                revision,
                store.seal(doc),
            )


def _same(got, gold):
    if gold is None:
        return got is None
    if isinstance(gold, str):
        return isinstance(got, str) and "".join(got.split()) == "".join(gold.split())
    if type(got) is int:
        return got == gold
    return type(got) is float and math.isclose(got, gold, rel_tol=0, abs_tol=1e-6)


def _valid_reply(reply):
    """Do not give partial credit to malformed single-pass JSON."""
    if not isinstance(reply, dict) or reply.get("state") not in ("clarify", "pending"):
        return False
    fields, risks = reply.get("fields"), reply.get("risks")
    if not isinstance(fields, dict) or not fields.keys() >= set(FIELDS):
        return False
    if type(reply.get("blocking")) is not bool or "total" not in reply:
        return False
    if not isinstance(risks, list) or not all(
        isinstance(r, str) and r in RISK_CODES for r in risks
    ):
        return False
    for v in (fields["quantity"], fields["budget"], reply["total"]):
        if v is not None and (type(v) not in (float, int) or not 0 < v < math.inf):
            return False
    return all(
        v is None or isinstance(v, str) and v.strip()
        for v in (fields[k] for k in ("name", "unit", "spec", "location"))
    )


def _decisions(actual, gold):
    """Count state, blocking and explicitly unpriced clarifications separately."""
    state = actual.get("state")
    correct = state == gold["state"]
    clarify = gold["state"] == "clarify"
    unpriced = "total" in actual and actual["total"] is None
    blocking = (
        state in ("clarify", "pending") and actual.get("blocking") is gold["blocking"]
    )
    target = set(gold["risks"])
    flags = set(actual.get("risks", []))
    return {
        "states": [int(correct), 1],
        "blocking": [int(blocking), 1],
        "clarifications": [int(clarify and correct and unpriced), int(clarify)],
        "risks": [len(target & flags), len(flags - target), len(target - flags)],
    }


def _compare(actual, gold):
    """A missing key is not an explicit refusal to estimate."""
    fields = actual.get("fields", {})
    if not isinstance(fields, dict):
        fields = {}
    wrong = [
        key
        for key in FIELDS
        if key not in fields or not _same(fields[key], gold["fields"][key])
    ]
    amounts = [0, 0]
    if gold["state"] == "pending":
        ok = (
            actual.get("state") == "pending"
            and "total" in actual
            and _same(actual["total"], gold["total"])
        )
        amounts = [int(ok), 1]
    return [len(FIELDS) - len(wrong), len(FIELDS)], amounts, wrong


def _grounding(nodes, evidence, docs, revision, gold):
    """Check accepted excerpts and concrete claims against the fixture, not model labels."""
    tools, finishes, citations, supported = [], [], [], []
    invalid_findings = 0
    for node in nodes.values():
        review = node["data"]["agent_review"]
        for call in review["journal"]:
            # The persisted rejection carries one entry per bad excerpt, not one per turn.
            rejected = call.get("invalid_findings")
            if isinstance(rejected, list):
                invalid_findings += len(rejected)
            if call["tool"] == "finish_review":
                finishes.append(call["status"] in ("limited", "complete"))
            else:
                tools.append(
                    call["status"]
                    in ("ok", "found", "no_hits", "validated", "evidence_limited")
                )
        for finding in review["findings"]:
            key, quote = finding["document_id"], finding["quote"]
            doc = docs.get(key, {})
            citations.append(
                bool(
                    quote.strip()
                    and doc.get("model_allowed")
                    and doc.get("visibility") == "shared"
                    and evidence.get(key, {}).get("rev") == revision
                    and quote in doc["body"]
                )
            )

    def metadata(ref, kind):
        doc = docs.get(ref)
        if doc and doc["kind"] == kind and evidence.get(ref, {}).get("rev") == revision:
            return doc["metadata"]
        return {}

    known = set()
    for group in nodes.get("1", {}).get("data", {}).get("groups", []):
        for supplier in group["candidates"]:
            sources = [metadata(r["evidence"], "supplier") for r in supplier["records"]]
            valid = any(
                m.get("entity_id") == supplier["id"]
                and m.get("name") == supplier["name"]
                for m in sources
            )
            if valid:
                known.add(supplier["id"])
            supported.append(valid)
    prices = nodes.get("2", {}).get("data", {})
    for line in prices.get("lines", []):
        for row in line["rows"]:
            m = metadata(row["evidence"], "price")
            supported.append(
                bool(m)
                and all(
                    m[k] == row[k]
                    for k in ("entity_id", "name", "sample_id", "amount", "currency")
                )
            )
    if prices.get("total") is not None:
        supported.append(_same(prices["total"], gold["total"]))
    for entity in nodes.get("4", {}).get("data", {}).get("supplier_order", []):
        supported.append(entity in known)
    return {
        "tools": [sum(tools), len(tools)],
        "finishes": [sum(finishes), len(finishes)],
        "citations": [sum(citations), len(citations)],
        "invalid_findings": invalid_findings,
        "unsupported": [supported.count(False), len(supported)],
    }


def _result(task, run, case, docs, revision):
    gold = case["expected"]
    nodes = run["nodes"]
    demand = nodes.get("0", {}).get("data", {})
    lines = demand.get("lines", [])
    values = {}
    if len(lines) == 1:
        values = {key: lines[0].get(key) or None for key in FIELDS}
        values["budget"] = (demand.get("budget") or {}).get("amount")
    prices = nodes.get("2", {}).get("data", {})
    risk = nodes.get("3", {}).get("data", {})
    flags = {row["type"] for row in risk.get("items", []) if row["type"] != "cover"}
    if any("预付超过 30%" in r["payment"] for r in risk.get("assessments", [])):
        flags.add("prepayment_over_30")
    actual = {
        "state": task["state"],
        "fields": values,
        "risks": sorted(flags),
        "blocking": any(row["blocking"] for row in risk.get("items", [])),
    }
    if "total" in prices:
        actual["total"] = prices["total"]
    elif task["state"] == "clarify":
        # A real clarification normally ends at node zero without a pricing node.
        actual["total"] = demand.get("total")
    counts = _grounding(nodes, run["evidence"], docs, revision, gold)
    counts["fields"], counts["amounts"], wrong = _compare(actual, gold)
    counts.update(_decisions(actual, gold))
    complete = task["state"] == gold["state"] and (
        len(nodes) == 1 and counts["clarifications"][0] == 1
        if gold["state"] == "clarify"
        else len(nodes) == 5 and bool(run["review_ready"])
    )
    issues = []
    if not complete:
        issues.append("未按预期送审或澄清")
    if wrong:
        issues.append("字段不符：" + "、".join(wrong))
        # Only publish source-validated labels, never unexpected free-form provider output.
        for key in wrong:
            if isinstance(values.get(key), str):
                values[key] = "不匹配"
    if counts["amounts"] == [0, 1]:
        issues.append("总额或拒绝估价不符")
    if counts["clarifications"] == [0, 1] and task["state"] == "clarify":
        issues.append("澄清时不应给出总价")
    if any(counts["risks"][1:]):
        issues.append("风险类型不符")
    if gold["blocking"] != actual["blocking"]:
        issues.append("阻断判断不符")
    if not counts["tools"][1] or counts["tools"][0] != counts["tools"][1]:
        issues.append("工具调用缺失或失败")
    if counts["finishes"] != [len(nodes), len(nodes)]:
        issues.append("阶段结束调用异常")
    if counts["invalid_findings"]:
        issues.append("存在被拒绝的证据摘录")
    if counts["citations"][0] != counts["citations"][1]:
        issues.append("摘录或来源版本不符")
    if gold["state"] == "pending" and not counts["citations"][1]:
        issues.append("未提供可核验的证据摘录")
    if counts["unsupported"][0]:
        issues.append("存在无依据的客观输出")
    if any(
        src["state"] == "unavailable"
        for n in nodes.values()
        for src in n["data"].get("sources_summary", n["data"].get("sources", []))
    ):
        issues.append("检索服务不可用")
    return {
        "id": case["id"],
        "label": case["label"],
        "expected": gold,
        "actual": actual,
        "passed": not issues,
        "completed": bool(complete),
        "issues": issues,
        "counts": counts,
    }


def _usage(models, before, started):
    elapsed = (perf_counter() - started) * 1000
    current = models.counters()
    delta = {
        k: None if v is None or before[k] is None else v - before[k]
        for k, v in current.items()
    }
    return {"latency_ms": round(elapsed, 3), **delta}


async def _single_pass(models, case, docs, today):
    compare = getattr(models, "single_pass", None)
    if compare is None:
        return None
    payload = {
        "request": case["request"],
        "rules": RULES,
        "date": today.isoformat(),
        "documents": [
            {"id": k, **doc}
            for k, doc in docs.items()
            if doc["visibility"] == "shared" and doc["model_allowed"]
        ],
    }
    before = models.counters()
    started = perf_counter()
    try:
        reply = await compare(payload)
    except Exception:
        # E.g. malformed provider JSON. Never print provider text or suppress hard budget stops.
        reply = None
    if reply is NotImplemented:
        return None
    measured = _usage(models, before, started)
    valid = _valid_reply(reply)
    actual = reply if valid else {}
    fields, amounts, _ = _compare(actual, case["expected"])
    return {
        "fields": fields,
        "amounts": amounts,
        **_decisions(actual, case["expected"]),
        "error": not valid,
        **measured,
    }


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def _summary(samples):
    counts = {
        key: [sum(col) for col in zip(*(s[key] for s in samples), strict=True)]
        for key in (
            "fields",
            "amounts",
            "states",
            "blocking",
            "clarifications",
            "risks",
        )
    }
    times = sorted(s["latency_ms"] for s in samples)
    tokens = [s["total_tokens"] for s in samples]
    size = len(samples)
    tp, fp, fn = counts["risks"]
    metrics = {
        "cases": size,
        "field_accuracy": _ratio(*counts["fields"]),
        "amount_accuracy": _ratio(*counts["amounts"]),
        "state_accuracy": _ratio(*counts["states"]),
        "blocking_accuracy": _ratio(*counts["blocking"]),
        "clarification_accuracy": _ratio(*counts["clarifications"]),
        "risk_recall": _ratio(tp, tp + fn),
        "risk_precision": _ratio(tp, tp + fp),
        "latency_mean_ms": round(mean(times), 3),
        "latency_p95_ms": times[math.ceil(0.95 * size) - 1],
        "model_calls": sum(s["model_calls"] for s in samples),
        "tool_calls": sum(s["tool_calls"] for s in samples),
        "total_tokens": sum(tokens) if None not in tokens else None,
        "tokens_per_task": mean(tokens) if None not in tokens else None,
    }
    if "error" in samples[0]:
        counts["invalid_responses"] = sum(s["error"] for s in samples)
        metrics["invalid_responses"] = counts["invalid_responses"]
    return {"metrics": metrics, "counts": counts}


def _aggregate(rows):
    summary = _summary([{**r, **r["counts"]} for r in rows])
    counts = summary["counts"]
    for key in ("tools", "finishes", "unsupported", "citations"):
        counts[key] = [
            sum(col) for col in zip(*(r["counts"][key] for r in rows), strict=True)
        ]
    counts["invalid_findings"] = sum(r["counts"]["invalid_findings"] for r in rows)
    summary["metrics"].update(
        passed=sum(r["passed"] for r in rows),
        task_completion_rate=mean(r["completed"] for r in rows),
        tool_success_rate=_ratio(*counts["tools"]),
        citation_accuracy=_ratio(*counts["citations"]),
        unsupported_rate=_ratio(*counts["unsupported"]),
    )
    single = [r["single_pass"] for r in rows if r["single_pass"] is not None]
    if single and len(single) != len(rows):
        raise ValueError("单次生成对照缺失，不能比较不同样本集。")
    return {
        **summary,
        "cases": rows,
        "single_pass": _summary(single) if single else None,
    }


async def evaluate(models, directory: Path) -> dict:
    if os.getenv("PYTHON_DOTENV_DISABLED") != "1" or os.getenv(
        "PROCUREMENT_STORAGE_KEY"
    ):
        raise RuntimeError("请通过独立评测入口运行，禁止继承应用配置。")
    if directory.exists() and any(directory.iterdir()):
        raise FileExistsError("评测数据库目录必须为空。")
    from backend.demo import DEMO_ORG
    from backend.infrastructure.database import Store
    from backend.services.business import Procurement
    from backend.services.workflow import BUSINESS_TZ

    dataset = json.loads(DATASET.read_text(encoding="utf-8"))
    cases = dataset["cases"]
    if not cases or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("评测集为空或包含重复编号。")
    rows = []
    store = Store(directory)
    with closing(store.db):
        core = Procurement(store, models)
        buyer = _accounts(core, DEMO_ORG)
        for revision, case in enumerate(cases, 1):
            today = datetime.now(BUSINESS_TZ).date()
            docs = _sources(dataset["suppliers"], case["changes"], today)
            _install(store, DEMO_ORG, docs, revision)
            before = models.counters()
            started = perf_counter()
            tid = core.submit(buyer, case["request"], case["id"])["id"]
            while await core.run_once():
                pass
            measured = _usage(models, before, started)
            task = core.task(buyer, tid)
            _, run = core.active_run(task)
            row = _result(task, run, case, docs, revision)
            row.update(measured)
            row["single_pass"] = await _single_pass(models, case, docs, today)
            rows.append(row)
    return _aggregate(rows)
