"""User constraints and supplier service terms, including legacy Markdown records."""

import re

SERVICE_ALIASES = {"上门售后":("上门售后", "上门维修", "上门服务"),
                   "上门安装":("上门安装",), "驱动配置":("驱动配置", "驱动安装")}
DENIED_SERVICE = re.compile(r"不(?:提供|支持|包含|含|负责|承诺|保证|具备|上门)|无法|不能|不予|拒绝|无此|未提供|不接受|无需|无须|无上门|[：:]\s*否(?:\s|$)")
UNCONFIRMED_SERVICE = re.compile(r"待(?:确认|核实|核验)|另议|未确认|尚未明确|需(?:另行)?确认")


def supports_service(text, need):
    """A denial or unresolved promise wins over another positive mention."""
    mentioned = False
    for clause in re.split(r"[，,；;。\n]", text):
        if any(alias in clause for alias in SERVICE_ALIASES[need]):
            if DENIED_SERVICE.search(clause) or UNCONFIRMED_SERVICE.search(clause):
                return False
            mentioned = True
    return mentioned


def warranty_months(text):
    match = re.search(r"(\d+)\s*(年|个月|月)\s*(?:质保|保修)", text)
    return int(match[1]) * (12 if match[2] == "年" else 1) if match else None


def supplier_terms(body, metadata):
    service = re.search(r"售后[：:]([^\n]+)", body)
    cost = re.search(r"(?:耗材成本|单页成本)[：:]([^\n]+)", body)
    return {
        "warranty_months": metadata.get("warranty_months") if metadata.get("warranty_months") is not None else warranty_months(body),
        "service_terms": metadata.get("service_terms") or (service[1].strip() if service else ""),
        "consumable_cost": metadata.get("consumable_cost") or (cost[1].strip() if cost else ""),
    }


def record_gaps(record, query):
    gaps = []
    qty, lead = query.get("quantity"), query.get("max_lead_days")
    available = record.get("available_qty")
    if qty is not None and (available is None or available < qty or record.get("availability_unit") != query.get("unit")):
        gaps.append("数量或供货单位未满足")
    if lead is not None and (record.get("lead_time_days") is None or record["lead_time_days"] > lead):
        gaps.append("交期未满足")
    warranty = query.get("warranty_months")
    if warranty and (record.get("warranty_months") is None or record["warranty_months"] < warranty):
        gaps.append("质保期限未满足")
    service = record.get("service_terms", "")
    for need in query.get("services", []):
        if not supports_service(service, need):
            gaps.append(need + "未确认")
    return gaps
