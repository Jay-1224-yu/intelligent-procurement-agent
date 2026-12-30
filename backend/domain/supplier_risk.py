import re
import unicodedata

from backend.infrastructure.model_services import SHORTLIST_LIMIT
from backend.domain.procurement_rules import chinese_number
from backend.domain.supplier_terms import record_gaps


ASSESSMENT_LEVELS = ("常规", "待核实", "关注", "重点复核")
PAYMENT_POLICY_ID = "POL-CONTRACT-PAYMENT"
NON_OPERATING_STATUSES = frozenset({"注销", "吊销", "不存续"})


def order_candidates(groups):
    """The current order model requires one supplier for every demand line."""
    if not groups:
        return []
    common = set.intersection(*(set(c["id"] for c in group["candidates"]) for group in groups))
    return [candidate for candidate in groups[0]["candidates"] if candidate["id"] in common]


def sourcing_gap(summary):
    if not summary.get("constraints_checked"):
        return ""
    groups = summary.get("groups", [])
    if not groups or any(not group["candidates"] for group in groups):
        return "存在没有合格供应商的采购明细，请补齐资料或退回修订后重新分析。"
    if not order_candidates(groups):
        return "当前整单采购没有能覆盖全部明细的共同供应商。请按明细拆分申请，或补充可整单供货的供应商后重新分析。"
    return ""


def supplier_registration(document, as_of):
    snapshot = document["metadata"].get("background_snapshot")
    if not snapshot or snapshot["observed_at"][:10] > as_of:
        return None
    return {"status":snapshot["fields"]["registration"]["operating_status"],
            "observed_on":snapshot["observed_at"][:10], "name":document["metadata"]["name"], "evidence":document["id"]}


def registration_label(registration):
    return f"登记状态：{registration['status']}（演练，{registration['observed_on']}）"


def operating_supplier(candidate):
    if candidate.get("registration"):
        return candidate["registration"]["status"] == "存续"
    states = {record["operation"] for record in candidate["records"] if record["registry"] == "verified"}
    return states == {"active"}


def shortlist_suppliers(groups, prices, risks, queries):
    blocked = {item["entity"] for item in risks["items"] if item["blocking"] and item["entity"]}
    risk_rank = {item["entity"]:ASSESSMENT_LEVELS.index(item["level"]) for item in risks["assessments"]}
    candidates, filtered_groups = {}, []
    for group, price, query in zip(groups, prices["lines"], queries):
        wanted, deadline = query["quantity"], query["max_lead_days"]
        filtered, rejected = [], []
        normalized = {row["entity_id"]:row["normalized"] for row in price["rows"] if row["normalized"] is not None}
        for candidate in group["candidates"]:
            entity = candidate["id"]
            if entity in blocked or not operating_supplier(candidate):
                continue
            eligible = [record for record in candidate["records"] if not record_gaps(record, query)]
            if not eligible:
                rejected.append({"name":candidate["name"], "reasons":list(dict.fromkeys(
                    reason for record in candidate["records"] for reason in record_gaps(record, query)))})
                continue
            budget = query.get("budget")
            if budget and budget["comparable"] and (entity not in normalized or
                    query.get("line_count", 1) == 1 and wanted and normalized[entity] * wanted > budget["amount"]):
                rejected.append({"name":candidate["name"], "reasons":["整单超预算或报价口径未确认"]})
                continue
            filtered.append({**candidate,"records":eligible})
            tally = candidates.setdefault(entity, {"coverage":0,"prices":[],"scores":[],"total":0})
            tally["coverage"] += 1
            tally["scores"].append(candidate.get("match_score", 0))
            if entity in normalized:
                tally["total"] += normalized[entity] * (wanted or 0)
                reference = price["reference"] or price["range"][0]
                tally["prices"].append(normalized[entity] / reference)
        filtered_groups.append({**group,"candidates":filtered,"rejected":rejected})

    budget = queries[0].get("budget") if queries else None
    if budget and budget["comparable"]:
        candidates = {key:value for key,value in candidates.items() if value["total"] <= budget["amount"]}

    def rank(entity):
        tally = candidates[entity]
        ratios = tally["prices"]
        return (-tally["coverage"], risk_rank.get(entity, len(ASSESSMENT_LEVELS)), -len(ratios),
                sum(ratios) / len(ratios) if ratios else 0, -sum(tally["scores"]) / tally["coverage"], entity)

    order = sorted(candidates, key=rank)[:SHORTLIST_LIMIT]
    for group in filtered_groups:
        group["candidates"] = [candidate for candidate in group["candidates"] if candidate["id"] in order]
    return order, filtered_groups


def stated_values(records, field):
    return list(dict.fromkeys(record[field] for record in records if record.get(field)))


def payment_threshold(policy):
    if not policy:
        return None
    text = unicodedata.normalize("NFKC", policy["body"])
    rule = re.search(r"预付比例超过合同总额\s*(?:(\d+(?:\.\d+)?)\s*%|百分之([零一二两三四五六七八九十百点]+))", text)
    if rule:
        return float(rule[1]) if rule[1] else chinese_number(rule[2])
    return None


def assess_payment(records, quotes, policy):
    values = stated_values(quotes, "payment_terms") + stated_values(records, "payment_terms")
    terms = list(dict.fromkeys(text.rstrip("。") for text in values))
    if not terms:
        return 1, "待核实 · 未记录付款条件", "确认预付款、账期及验收节点。"
    terms_text = " / ".join(terms)
    text = unicodedata.normalize("NFKC", terms_text)
    ratios = [float(value) for value in re.findall(r"预付(?:款|比例|金)?\s*(?:为|[:：])?\s*(\d+(?:\.\d+)?)\s*%", text)]
    threshold = payment_threshold(policy)
    if ratios and threshold is not None and max(ratios) > threshold:
        return 3, f"{terms_text} · 预付超过 {threshold:g}%", "核对财务与分管领导审批，并落实担保或抵扣、退款条款。"
    if len(terms) > 1:
        return 2, f"{terms_text} · 付款记录存在差异", "确认有效报价版本及合同付款条款。"
    if "预付" in text and not re.search(r"无预付|不预付|不收预付|无需预付|预付\s*0\s*%", text):
        return 2, terms_text, "确认预付比例、支付节点与担保安排。"
    return 0, terms_text, "确认验收、开票与结算条件。"


def supplier_assessments(groups, supplier_order, prices, items, date, policy, registrations=None):
    suppliers = {}
    for group in groups:
        for candidate in group["candidates"]:
            supplier = suppliers.setdefault(candidate["id"], {"name":candidate["name"], "records":{}, "lines":set()})
            supplier["lines"].add(group["line"])
            supplier["records"].update({record["evidence"]:record for record in candidate["records"]})

    findings = []
    for entity in supplier_order:
        supplier = suppliers.get(entity)
        if not supplier:
            continue
        records = list(supplier["records"].values())
        quotes = [quote for price in prices["lines"] if price["line"] in supplier["lines"]
                  for quote in price["rows"] if quote["entity_id"] == entity and quote.get("payment_terms")]
        issues = [item for item in items if item["entity"] == entity]
        decisive = [item for item in issues if item["type"] in ("source_conflict", "invalid_qualification", "inactive_supplier")]
        verified = all(r["registry"] == "verified" and r["operation"] == "active" and r["qualification"] == "valid"
                       and r["qualification_until"] and r["qualification_until"] >= date for r in records)
        background = " / ".join(stated_values(records, "company_background"))
        background_level = 3 if any(i["verification"] == "已核实" for i in decisive) else 2 if decisive else 0 if verified else 1
        background_status = "；".join(dict.fromkeys(i["title"] for i in decisive)) if decisive else (
            "登记、经营与资质已核验" if verified else "登记、经营状态或资质待核实")
        registration = (registrations or {}).get(entity)
        if registration:
            background_status = f"{registration_label(registration)} · {background_status}"
            if registration["status"] in NON_OPERATING_STATUSES:
                background_level = 3
            elif registration["status"] == "待核验":
                background_level = max(background_level, 1)

        finances = " / ".join(stated_values(records, "financial_status"))
        debt = re.findall(r"资产负债率\s*[为：:]?\s*(\d+(?:\.\d+)?)\s*%", unicodedata.normalize("NFKC", finances))
        ratings = re.findall(r"信用评级\s*[为：:]?\s*([A-Z]+[+-]?)", finances.upper())
        debt_ratio = max((float(ratio) for ratio in debt), default=None)
        finance_level = 1
        finance_reasons = ["财务资料待核验" if finances else "未提供财务资料"]
        if debt_ratio is not None and debt_ratio >= 80:
            finance_level = 3
            finance_reasons.append("资产负债率达到80%，重点复核偿债能力")
        elif debt_ratio is not None and debt_ratio >= 65:
            finance_level = 2
            finance_reasons.append("资产负债率达到65%，关注偿债能力")
        if any(rating.startswith(("CCC", "CC", "C", "D")) for rating in ratings):
            finance_level = 3
            finance_reasons.append("信用评级偏低，重点复核信用及付款保障")
        elif any(rating.startswith(("BB", "B")) and not rating.startswith("BBB") for rating in ratings):
            finance_level = max(finance_level, 2)
            finance_reasons.append("信用评级偏弱，关注履约能力")
        finance_status = "；".join(finance_reasons)

        payment_level, payment, payment_action = assess_payment(records, quotes, policy)
        indicator_values = stated_values(records, "risk_indicators")
        indicators = " / ".join(indicator_values)
        grades = re.findall(r"(?:供货风险|风险等级)\s*[为：:]?\s*([高中低])", indicators)
        indicator_level = 3 if "高" in grades else 2 if "中" in grades else 1
        if len(indicator_values) > 1:
            indicator_level = max(indicator_level, 2)
        actions = []
        if background_level:
            actions.append("核验登记、经营状态及资质。")
        actions.extend(["复核财报与信用记录。", payment_action])
        actions.append("核查交付及司法合规。" if indicators else "补齐交付率及合规资料。")
        levels = (background_level, finance_level, payment_level, indicator_level)
        refs = list(dict.fromkeys([*supplier["records"], *(q["evidence"] for q in quotes)]))
        if registration and registration["evidence"] not in refs:
            refs.append(registration["evidence"])
        if policy and payment_level == 3:
            refs.append(policy["id"])
        findings.append({"entity":entity, "name":supplier["name"], "level":ASSESSMENT_LEVELS[max(levels)],
                         "background":" · ".join((background or "未提供公司概况",background_status)),
                         "finance":" · ".join(filter(None,(finances,finance_status))), "payment":payment,
                         "indicators":indicators or "待核实 · 未提供交付、司法与合规指标",
                         "actions":"\n".join(actions), "evidence":refs})
    return findings
