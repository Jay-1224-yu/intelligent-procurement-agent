import re
import unicodedata
from datetime import date, datetime
from zoneinfo import ZoneInfo
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from backend.infrastructure.model_services import model_code, normalize, product_match, spec_key, specification_match

KINDS = ("policy", "supplier", "price", "risk")
RISK_TRIGGERS = ("invalid_qualification", "inactive_supplier", "single_source", "delivery_unverified",
                 "price_gap", "budget_over", "policy_conflict")
TYPE_NAMES = {"deal": "成交价", "offer": "报价", "list": "公开标价"}
SUPPLIER_RISK_FIELDS = {"company_background":"公司背景", "financial_status":"财务状况",
                        "payment_terms":"付款", "risk_indicators":"风险指标"}


class StrictRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class BackgroundField(StrictRecord):
    reference: str = Field(min_length=1, max_length=100)
    excerpt: str = Field(min_length=1, max_length=2000)


class BackgroundRegistration(BackgroundField):
    operating_status: Literal["存续", "注销", "吊销", "不存续", "待核验"]


class BackgroundQualification(BackgroundField):
    valid_until: date | None = None


class BackgroundFields(StrictRecord):
    registration: BackgroundRegistration
    qualifications: BackgroundQualification | None = None
    performance: BackgroundField | None = None
    legal_risks: BackgroundField | None = None


class SupplierBackground(StrictRecord):
    source_file: str = Field(min_length=1, max_length=240)
    observed_at: AwareDatetime
    fields: BackgroundFields


class SourcingFields(StrictRecord):
    model_name: str = Field(default="", max_length=100)
    available_qty: float | None = Field(default=None, ge=0, le=1e9)
    availability_unit: str = Field(default="", max_length=24)
    lead_time_days: int | None = Field(default=None, ge=0, le=3650)


class ScoringCheck(StrictRecord):
    reference: str = Field(min_length=1, max_length=240)
    verified_on: date


class ScoringEvidence(StrictRecord):
    issued_on: date | None = None
    finance_period: date | None = None
    identity: ScoringCheck | None = None
    supply_service: ScoringCheck | None = None
    finance_payment: ScoringCheck | None = None

    @model_validator(mode="after")
    def check_dates(self):
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        dates = [self.issued_on,self.finance_period,*(item.verified_on for item in
                 (self.identity,self.supply_service,self.finance_payment) if item)]
        if any(value and value>today for value in dates):
            raise ValueError("评分依据及核验日期不能晚于今天")
        return self


class Supplier(SourcingFields):
    entity_id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=120)
    products: str = Field(min_length=1, max_length=400)
    capability: str = Field(default="", max_length=500)
    region: str = Field(default="", max_length=160)
    registry: Literal["verified", "pending", "unknown"] = "unknown"
    operation: Literal["active", "inactive", "unknown"] = "unknown"
    qualification: Literal["valid", "invalid", "unknown"] = "unknown"
    qualification_until: date | None = None
    delivery: Literal["verified", "pending", "unknown"] = "unknown"
    performance: str = Field(default="", max_length=500)
    market: str = Field(default="", max_length=500)
    company_background: str = Field(default="", max_length=500)
    financial_status: str = Field(default="", max_length=500)
    payment_terms: str = Field(default="", max_length=500)
    risk_indicators: str = Field(default="", max_length=500)
    warranty_months: int | None = Field(default=None, ge=0, le=1200)
    service_terms: str = Field(default="", max_length=1000)
    consumable_cost: str = Field(default="", max_length=500)
    background_snapshot: SupplierBackground | None = None
    scoring_evidence: ScoringEvidence = Field(default_factory=ScoringEvidence)


class Price(SourcingFields):
    entity_id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=120)
    sample_id: str = Field(min_length=1, max_length=100)
    price_type: Literal["deal", "offer", "list"]
    product: str = Field(min_length=1, max_length=120)
    spec: str = Field(min_length=1, max_length=400)
    verification: Literal["verified", "pending"] = "verified"
    unit: str | None = Field(default=None, min_length=1, max_length=24)
    target_unit: str | None = Field(default=None, min_length=1, max_length=24)
    units_per_quote: float | None = Field(default=None, gt=0, le=1e6)
    min_qty: float | None = Field(default=None, gt=0, le=1e9)
    max_qty: float | None = Field(default=None, gt=0, le=1e9)
    quote_date: date | None = None
    valid_until: date | None = None
    amount: float | None = Field(default=None, gt=0, le=1e9)
    currency: Literal["CNY", "USD", "EUR", "JPY", "HKD", "GBP", "KRW"] | None = None
    tax_included: bool | None = None
    tax_rate: float | None = Field(default=None, ge=0, le=1)
    stated_tax_rate: float | None = Field(default=None, ge=0, le=1)
    freight_mode: Literal["included", "separate", "unknown"]
    freight: float | None = Field(default=None, ge=0, le=1e9)
    fx: float | None = Field(default=None, gt=0, le=1000)
    fx_date: date | None = None
    fx_source: str = Field(default="", max_length=240)
    payment_terms: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def verify_terms(self):
        if self.min_qty is not None and self.max_qty is not None and self.max_qty < self.min_qty:
            raise ValueError("数量档上限须高于或等于下限")
        if self.quote_date and self.valid_until and self.valid_until < self.quote_date:
            raise ValueError("有效期须在报价日期当天或之后")
        if self.verification == "verified" and any(value is None for value in (
            self.unit, self.target_unit, self.units_per_quote, self.min_qty, self.max_qty, self.valid_until,
            self.amount, self.currency, self.tax_included,
        )):
            raise ValueError("已核验报价需填写原价、币种、单位及换算、数量档、报价有效期和含税状态")
        if self.verification == "verified" and self.currency != "CNY" and (self.fx is None or not self.fx_date or not self.fx_source):
            raise ValueError("外币样本需要汇率、汇率日期及来源")
        if self.tax_included:
            self.tax_rate = 0
        if self.freight_mode != "separate":
            self.freight = 0
        if self.currency == "CNY":
            self.fx, self.fx_date, self.fx_source = 1, None, ""
        return self


class Rule(StrictRecord):
    trigger: Literal["invalid_qualification", "inactive_supplier", "single_source", "delivery_unverified",
                     "price_gap", "budget_over", "policy_conflict"]
    blocking: bool = False
    clearance: bool = False
    threshold: float = Field(default=.3, ge=0, le=1000)
    match: str = Field(default="", max_length=120)
    action: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def verify_blocking(self):
        if self.blocking and self.trigger not in ("invalid_qualification", "inactive_supplier", "budget_over", "policy_conflict"):
            raise ValueError("未核实线索无法配置为阻断")
        if self.clearance and (not self.blocking or self.trigger not in ("invalid_qualification", "inactive_supplier")):
            raise ValueError("仅允许为资质或经营状态的阻断配置复核解除")
        if self.trigger == "policy_conflict" and not self.match:
            raise ValueError("请指定制度禁止的完整品类")
        return self


class Knowledge(StrictRecord):
    split_method: Literal["current", "paragraph", "heading"] = "current"
    kind: Literal["policy", "supplier", "price", "risk"]
    collection: str | None = Field(default=None, max_length=64)
    title: str = Field(min_length=1, max_length=100)
    tags: str = Field(min_length=1, max_length=100)
    body: str = Field(min_length=1, max_length=18000)
    source: str = Field(min_length=1, max_length=240)
    date: date
    visibility: Literal["shared", "admin"] = "shared"
    model_allowed: bool = False
    metadata: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def verify_metadata(self):
        schema = {"supplier": Supplier, "price": Price, "risk": Rule}.get(self.kind)
        self.metadata = schema.model_validate(self.metadata).model_dump(mode="json") if schema else {}
        return self


class InputLine(BaseModel):
    name: str = ""
    category: str = ""
    spec: str = ""
    quantity: float | None = Field(default=None, gt=0, le=1e9, allow_inf_nan=False)
    unit: str = ""
    brand: str = ""
    model_name: str = ""
    quality: str = ""
    delivery: str = ""
    location: str = ""
    alternatives: str = ""
    suppliers: list[str] = Field(default_factory=list, max_length=10)
    sources: dict[str, str] = Field(default_factory=dict)


class Conflict(BaseModel):
    first: str
    second: str


class InputBudget(BaseModel):
    quote: str
    scope: Literal["total", "unit", "unknown"]


class Extraction(BaseModel):
    lines: list[InputLine] = Field(max_length=20)
    conflicts: list[Conflict] = Field(default_factory=list, max_length=20)
    budget: InputBudget | None = None


def chinese_number(value):
    digits = "零一二三四五六七八九"
    whole, _, decimal = value.replace("两", "二").replace("〇", "零").partition("点")
    if all(c in digits for c in whole):
        integer = int("".join(str(digits.index(c)) for c in whole) or "0")
    else:
        integer = section = pending = 0
        for c in whole:
            if c in digits:
                pending = digits.index(c)
            elif c in "万亿":
                integer += (section + pending or 1) * {"万": 10000, "亿": 100000000}[c]
                section = pending = 0
            else:
                section += (pending or 1) * {"十": 10, "百": 100, "千": 1000}[c]
                pending = 0
        integer += section + pending
    return float(f"{integer}." + "".join(str(digits.index(c)) for c in decimal if c in digits))


def demand_from(raw, model_output, previous=None):
    extraction = Extraction.model_validate(model_output)
    lines, missing, source_index, validation_warnings = [], [], {}, []
    supplement_offset = raw.rfind("\n申请人补充：")
    confirmed = {}
    entered_budget = None
    if supplement_offset != -1:
        start = supplement_offset + len("\n申请人补充：")
        supplement = raw[start:]
        entered_budget = re.search(r"^总预算：[^\r\n]+\Z", supplement, re.M)
        for match in re.finditer(r"^明细 (\d+)（(.+?)） · (关键规格|采购数量|交付时间)：([^\r\n]+)$", supplement, re.M):
            number, name, label, value = match.groups()
            confirmed.setdefault(normalize(name), {}).setdefault(number, {})[label] = (value, start + match.start(4))
    for i, row in enumerate(extraction.lines, 1):
        line = {"id": str(i), "category": row.category[:70].strip() or "其他"}
        for field in ("name", "spec", "unit", "brand", "model_name", "location", "delivery", "quality", "alternatives"):
            value = getattr(row, field).strip()[:400]
            quote = row.sources.get(field, row.sources.get("quantity", "") if field == "unit" else "").strip()
            if field == "spec":
                grounded = specification_match(value, quote)
            else:
                grounded = bool(normalize(value) and normalize(value) in normalize(quote))
            if value and quote and quote in raw and grounded:
                line[field] = value
                source_index[f"{i}.{field}"] = {"quote": quote, "offset": raw.index(quote), "state": "用户提供"}
            else:
                line[field] = ""
                if value:
                    validation_warnings.append(f"明细 {i} 的{field}抽取结果未通过原文校验，已重新检查原文。")
        prior = next((item for item in (previous or {}).get("lines", [])
                      if normalize(item["name"]) == normalize(line["name"]) and line["name"]), None)
        if prior:
            for field in ("spec", "brand", "model_name", "location", "delivery", "quality", "alternatives"):
                ref = previous.get("sources", {}).get(f"{prior['id']}.{field}")
                if not line[field] and not getattr(row,field).strip() and ref and ref["quote"] in raw:
                    line[field] = prior[field]
                    source_index[f"{i}.{field}"] = ref
        if len(extraction.lines) == 1:
            # Only explicitly labelled, contiguous user text can repair a failed extraction.
            patterns = {
                "spec": r"(?:关键规格|产品规格|配置要求|明确配置为|明确规格为|规格要求)[：:为\s]*([^。\n]+)",
                "delivery": r"\d+\s*(?:个)?(?:工作日|天|日)(?:之内|以内|内)(?:交付|交货|到货)?",
                "quality": r"(?:要求|需要|售后要求为)?(\d+年(?:质保|保修)(?:和上门售后)?)",
            }
            for field, pattern in patterns.items():
                found = list(re.finditer(pattern, raw))
                if found:
                    match = found[-1]
                    quote = match[1] if match.lastindex else match[0]
                    line[field] = quote.strip()
                    source_index[f"{i}.{field}"] = {"quote":quote, "offset":raw.rfind(quote), "state":"用户提供"}
        number_quote = row.sources.get("quantity", "")
        quantity_text = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", unicodedata.normalize("NFKC", number_quote))
        numerals = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", quantity_text)]
        numerals += [chinese_number(n) for n in re.findall(r"[零〇一二两三四五六七八九十百千万亿点]+", quantity_text) if n != "点"]
        line["quantity"] = row.quantity if number_quote and number_quote in raw and row.quantity in numerals else None
        if line["quantity"] is None and prior and row.quantity is None:
            ref = previous.get("sources",{}).get(f"{prior['id']}.quantity")
            if ref and ref["quote"] in raw:
                line["quantity"] = prior["quantity"]
                line["unit"] = line["unit"] or prior["unit"]
                source_index[f"{i}.quantity"] = ref
        if line["quantity"]:
            if number_quote and number_quote in raw:
                source_index[f"{i}.quantity"] = {"quote": number_quote, "offset": raw.index(number_quote), "state": "用户提供"}
        # The reference form writes the applicant's confirmed values as labelled lines.
        selections = confirmed.get(normalize(line["name"]), {})
        selected = selections.get(prior["id"] if prior else str(i), {})
        if prior and sum(normalize(item["name"]) == normalize(line["name"]) for item in previous["lines"]) > 1:
            selected = selections.get(str(i), {})
        for label, field in (("关键规格", "spec"), ("交付时间", "delivery")):
            if label in selected:
                quote, offset = selected[label]
                line[field] = quote.strip()[:400]
                source_index[f"{i}.{field}"] = {"quote": quote, "offset": offset, "state": "用户提供"}
        if "采购数量" in selected:
            quote, offset = selected["采购数量"]
            quantity = re.fullmatch(r"(\d+(?:\.\d*)?|\.\d+)([eE][+-]?\d+)? +([^\r\n]+)", quote)
            if quantity:
                amount = float(quantity[1] + (quantity[2] or ""))
                unit = quantity[3].strip()
                if 0 < amount <= 1e9 and unit:
                    line.update(quantity=amount, unit=unit[:30])
                    source_index[f"{i}.quantity"] = {"quote": quote, "offset": offset, "state": "用户提供"}
                    source_index[f"{i}.unit"] = {"quote": unit, "offset": offset + quote.rfind(unit), "state": "用户提供"}
        line["suppliers"] = [n for n in row.suppliers if n.strip() and n in raw]
        service_text = raw if len(extraction.lines) == 1 else line["quality"]
        line["services"] = [need for need in ("上门安装", "驱动配置", "上门售后") if need in service_text
                            and not re.search(r"(?:不需要|不要求|无需)"+need,service_text)]
        line["consumable_cost_requested"] = "耗材成本" in service_text or "单页成本" in service_text
        lines.append(line)
        for needed, exists in (("品名", line["name"]), ("有效数量与单位", line["quantity"] and line["unit"]), ("关键规格", line["spec"])):
            if not exists:
                missing.append(f"明细 {i}（{line['name'] or '品名待确认'}）：{needed}")
    if not lines:
        missing.append("请补充品名、有效数量及单位，以及用于寻源的关键规格。")
    needs_clarification = not lines or any(not line["name"] or not line["spec"] for line in lines)
    for c in extraction.conflicts:
        if c.first and c.second and c.first != c.second and c.first in raw and c.second in raw:
            missing.append(f"请确认冲突信息「{c.first[:120]}」和「{c.second[:120]}」。")
            needs_clarification = True
    budget = None
    quote, scope, offset = "", "", None
    no_budget_change = not re.search("预算|总额|总价|上限", raw.rsplit("申请人补充：", 1)[-1])
    prior_budget = previous.get("budget") if previous else None
    if entered_budget:
        quote, scope, offset = entered_budget[0], "total", start + entered_budget.start()
    elif prior_budget and no_budget_change and prior_budget["quote"].startswith("总预算："):
        budget = prior_budget
    elif extraction.budget and extraction.budget.quote in raw and re.search("预算|总额|总价|上限", extraction.budget.quote):
        quote = extraction.budget.quote
        scope, offset = extraction.budget.scope, raw.index(quote)
    if quote:
        text = unicodedata.normalize("NFKC", quote).replace(",", "")
        text = re.split("含税到货预算|预算|总额|总价|上限",text,maxsplit=1)[-1]
        match = re.search(r"(\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万亿点]+)\s*(亿|万|千|[wWkK])?\s*(美元|欧元|港元|日元|元|人民币|CNY|USD|EUR|HKD|JPY)?", text, re.I)
        if match:
            amount, multiplier, currency = match.groups()
            if not currency:
                prefix = re.search(r"(美元|欧元|港元|日元|人民币|CNY|USD|EUR|HKD|JPY)\s*$",text[:match.start()],re.I)
                currency = prefix[1] if prefix else ""
            ccy = {"美元":"USD","欧元":"EUR","港元":"HKD","日元":"JPY","元":"CNY","人民币":"CNY"}.get(currency, currency.upper())
            if not ccy and "¥" in text:
                ccy = "CNY"
            comparable = ccy == "CNY" and scope == "total" and bool(re.search(
                "含税到货|含税含运|含税[、，, 和且及]*含运", quote)) and not re.search("不含|未含|单价", quote)
            numeric = float(amount) if amount[0].isdigit() else chinese_number(amount)
            scale = {None:1, "千":1000,"万":10000,"亿":1e8, "w":10000,"W":10000,"k":1000,"K":1000}[multiplier]
            budget = {"amount": numeric * scale,
                      "currency": ccy, "comparable": comparable, "quote": quote, "offset": offset}
    if budget is None and no_budget_change:
        budget = prior_budget
    return {"lines": lines, "missing": list(dict.fromkeys(missing)), "sources": source_index, "budget": budget,
            "validation_warnings":validation_warnings, "needs_clarification": needs_clarification}


def specification_questions(lines):
    questions = []
    for line in lines:
        if not line["name"] or line["spec"]:
            continue
        if "打印机" in line["name"]:
            detail = "需要黑白还是彩色打印？用 A4、A3 还是其他纸张？是否要求自动双面或联网打印？"
        else:
            detail = "你需要什么规格？请说明必须满足的尺寸、性能、材质或功能要求。"
        questions.append(f"明细 {line['id']}（{line['name']}） · {detail}")
    return questions


def supplier_risk_fields(body, metadata):
    labels = {label:key for key,label in SUPPLIER_RISK_FIELDS.items()}
    values = {key:metadata.get(key, "") for key in SUPPLIER_RISK_FIELDS}
    for line in body.splitlines():
        parts = re.split(r"[：:]", line, maxsplit=1)
        if len(parts) != 2:
            continue
        label, detail = parts
        key = labels.get(label.strip().strip("*"))
        if key and not values[key]:
            if key == "payment_terms":
                detail = re.split(r"[；;]\s*售后[：:]", detail, maxsplit=1)[0]
            values[key] = detail.strip()[:500]
    return values


def group_candidates(demand, lookup):
    groups = []
    for line, hits, query in zip(demand["lines"], lookup["hits"], lookup["queries"]):
        entities = {}
        for hit in hits:
            m = hit["metadata"]
            named = m["name"] in line["suppliers"] or m["entity_id"] in line["suppliers"]
            same_model = bool(line.get("model_name") and model_code(line["model_name"]) == model_code(m.get("model_name")))
            same_product = product_match(m["products"], line["name"], m["capability"])
            if not (named or same_model or same_product):
                continue
            entity = entities.setdefault(m["entity_id"], {"id": m["entity_id"], "name": m["name"], "named": named,
                                                          "match_score":hit["score"], "records": []})
            from backend.domain.supplier_terms import supplier_terms
            entity["records"].append({**m, **supplier_risk_fields(hit["body"], m), **supplier_terms(hit["body"], m),
                                       "evidence": hit["id"], "date": hit["date"], "rev":hit["rev"], "source":hit["source"],
                                       "qualification_terms":next((text.split("：",1)[1] for text in hit["body"].splitlines()
                                           if text.startswith("资质与技术：")), "")})
        for entity in entities.values():
            entity["conflict"] = candidate_conflict(entity["records"])
        unconfirmed = [n for n in line["suppliers"] if all(n not in (c["name"], c["id"]) for c in entities.values())]
        groups.append({"line": line["id"], "query": query, "candidates": list(entities.values()), "unconfirmed": unconfirmed})
    return groups


def candidate_conflict(records):
    state_keys = ("registry", "operation", "qualification", "qualification_until", "delivery")
    return len({tuple(record[key] for key in state_keys) for record in records}) > 1


def dec(value):
    return Decimal(str(value))


def rounded(value):
    return value.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)


def sample_exclusion(line, meta, collected, date, seen):
    if meta.get("verification") == "pending":
        return "报价待核验，未纳入参考价"
    if not product_match(meta["product"], line["name"], meta["spec"]):
        return "品名不一致"
    if not line["quantity"] or not line["unit"] or not line["spec"]:
        return "需求数量、单位或规格待确认"
    if not specification_match(line["spec"], meta["spec"]):
        return "规格不一致"
    if meta["target_unit"] != line["unit"]:
        return "标准单位不一致"
    if meta["min_qty"] is None or meta["max_qty"] is None:
        return "数量档未注明"
    if not meta["min_qty"] <= line["quantity"] <= meta["max_qty"]:
        return "数量档不匹配"
    if collected > date or meta["valid_until"] < date:
        return "样本超出有效期"
    if meta["fx_date"] and meta["fx_date"] > date:
        return "汇率日期晚于检索日期"
    if meta["tax_rate"] is None or meta["freight_mode"] == "unknown" or meta["freight"] is None:
        return "税或运费口径不完整"
    if meta["entity_id"] in seen:
        return "重复样本" if meta["sample_id"] == seen[meta["entity_id"]] else "同一主体已有较新的可比样本"
    return ""


def calculate_prices(demand, lookup, date, minimum=3, supplier_gaps=None):
    lines = []
    for line, hits in zip(demand["lines"], lookup["hits"]):
        accepted, rows = {}, []
        for hit in sorted(hits, key=lambda d: (d["metadata"].get("quote_date") or d["date"], d["score"]), reverse=True):
            m = hit["metadata"]
            collected = m.get("quote_date") or (hit["date"] if m.get("verification") != "pending" else None)
            excluded = sample_exclusion(line, m, collected, date, accepted)
            gaps = (supplier_gaps or {}).get(line["id"], {}).get(m["entity_id"], [])
            if gaps:
                excluded = "、".join(gaps)
            price = None
            if not excluded:
                accepted[m["entity_id"]] = m["sample_id"]
                price = rounded(dec(m["amount"]) * (1 + dec(m["tax_rate"])) * dec(m["fx"]) / dec(m["units_per_quote"])
                                + dec(m["freight"]) * dec(m["fx"]) / dec(line["quantity"]))
            terms = supplier_risk_fields(hit["body"], m)["payment_terms"]
            rows.append({**m, "payment_terms":terms, "excluded": excluded, "normalized": float(price) if price is not None else None,
                         "date": collected, "evidence": hit["id"]})
        rows.sort(key=lambda row: (
            row["normalized"] is None,
            row["normalized"] if row["normalized"] is not None else float("inf"),
            row["name"],
            row["sample_id"],
        ))
        comparable = sorted(dec(r["normalized"]) for r in rows if r["normalized"] is not None)
        mid = len(comparable) // 2
        reference = None
        if len(comparable) >= minimum:
            reference = comparable[mid] if len(comparable) % 2 else rounded((comparable[mid - 1] + comparable[mid]) / 2)
        lines.append({"line": line["id"], "rows": rows, "count": len(comparable),
                      "range": [float(comparable[0]), float(comparable[-1])] if comparable else None,
                      "reference": float(reference) if reference is not None else None,
                      "estimate": float(rounded(reference * dec(line["quantity"]))) if reference is not None else None})
    covered = [dec(l["estimate"]) for l in lines if l["estimate"] is not None]
    total = sum(covered, Decimal(0)) if covered else None
    complete = bool(covered) and len(covered) == len(lines)
    budget = demand["budget"]
    compare = complete and budget and budget["comparable"]
    difference = (total - dec(budget["amount"])) if compare else None
    percent = rounded(difference / dec(budget["amount"]) * 100) if compare and budget["amount"] > 0 else None
    return {"lines": lines, "minimum": minimum, "complete": complete, "total": float(total) if total is not None else None,
            "difference": float(difference) if difference is not None else None, "percent": float(percent) if percent is not None else None}
