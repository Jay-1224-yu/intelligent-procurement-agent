from io import BytesIO
from xml.etree.ElementTree import Element, SubElement, tostring
from zipfile import ZipFile, ZIP_DEFLATED

from backend.infrastructure.model_services import SHORTLIST_LIMIT, match_group, normalize
from backend.domain.procurement_rules import TYPE_NAMES
from backend.domain.supplier_risk import registration_label, sourcing_gap
from backend.domain.supplier_scoring import LABELS as SCORE_LABELS, STATES as SCORE_STATES

STATES = {"pending":"待人工复核","approved":"已通过","withdrawn":"已撤回","returned":"已退回","void":"已作废","canceled":"已取消"}
SUPPLIER_STATES = {"verified":"已核验","pending":"待核验","active":"正常","inactive":"非正常","valid":"有效","invalid":"无效","unknown":"无可用数据"}
DEMAND_FIELDS = {"name":"品名","quantity":"数量","unit":"单位","spec":"关键规格","brand":"品牌","model_name":"型号","delivery":"交期",
                 "location":"交付地点","quality":"质量及认证","alternatives":"可接受替代"}
FINISH = {"补齐来源":"取得并核验缺失的来源和原始凭证，再确定采购方案。",
          "确认采购口径":"先确认采购数量、用途和关键规格，再统一口径询价。",
          "核对交付":"核对候选供应商交付能力、承诺及书面凭证。",
          "核对资质":"核对候选主体登记及采购所需资质的有效性。",
          "核对参考价":"以同口径样本中位数作为参考，并在采购决策前核对报价有效期、税费和运输条件。",
          "处置阻断风险":"先按风险预警要求补齐凭证并完成人工复核，不能由 Agent 自动解除阻断或批准采购。"}


def amount(value):
    return "—" if value is None else f"{value:,.2f}"


def block(heading, *, text=None, columns=None, rows=None):
    return {"heading":heading,"text":text or [],"columns":columns or [],"rows":rows or []}


def without_agent_records(report):
    """Omit process records from report output without changing stored snapshots."""
    prefixes = tuple(role + ' Agent ' for role in ('需求概况', '背景', '价格', '风险', '采购建议'))
    process_notes = {
        'Agent 根据工具反馈选择后续核查；仅处理获准提供给模型的资料。金额、评分、准入与审批状态由本地代码及人工复核流程决定。',
        'Agent 自主选择只读工具并根据反馈继续核查。其摘录及建议不代表工商、财务或资质真实性核验；评分和准入仍由代码执行。'}
    sections = []
    for section in report['sections']:
        cleaned = {key:value for key,value in section.items() if key != 'agent_activity'}
        cleaned['text'] = [text for text in section['text'] if text not in process_notes
                           and not (text.startswith(prefixes) and ' · 模型调用 ' in text and '工具调用 ' in text)]
        if cleaned.get('details', {}).get('heading') == 'Agent 工具调查记录':
            cleaned.pop('details')
        sections.append(cleaned)
    return {**report, 'sections':sections}


def advice_section(demand, suppliers, prices, risks, summary, review, headings):
    text, candidate_rows = [], {}
    if gap := sourcing_gap(summary):
        text.append(gap)
    unresolved = [risk for risk in risks["items"] if risk["blocking"] and risk["id"] not in review["clearances"]]
    if unresolved:
        text.append(f"有 {len(unresolved)} 项阻断待处置。请先按风险预警中的要求完成复核，再确认采购方案。")
    by_line = {item["line"]:item for item in prices["lines"]}
    supplier_groups = {group["line"]:group["candidates"] for group in summary.get("groups", suppliers["groups"])}
    supplier_order = summary.get("supplier_order", suppliers.get("supplier_order"))
    if supplier_order is None:
        supplier_order = list(dict.fromkeys(candidate["id"] for group in supplier_groups.values() for candidate in group))[:SHORTLIST_LIMIT]
    supplier_ranks = {key:match_group(index) for index,key in enumerate(supplier_order)}
    for line in demand["lines"]:
        heading, item = headings[line["id"]], by_line[line["id"]]
        candidates = [candidate for candidate in supplier_groups.get(line["id"],[]) if candidate["id"] in supplier_ranks]
        filtered_group = next((group for group in summary.get("groups", []) if group["line"] == line["id"]), {})
        rejected = filtered_group.get("rejected", [])
        if rejected:
            reasons = list(dict.fromkeys(reason for entry in rejected for reason in entry["reasons"]))
            text.append(f"{heading} · {len(rejected)} 家因{'、'.join(reasons)}退出入围。")
        if len(candidates) < SHORTLIST_LIMIT:
            text.append(f"{heading} · 满足已确认条件的供应商 {len(candidates)} 家，目标 6 家，缺口 {SHORTLIST_LIMIT-len(candidates)} 家。请补充供应商资料或修订需求后重新分析。")
        pendings = sum(r.get("verification")=="pending" for r in item["rows"])
        if item["reference"] is None:
            message = f"{heading} · 可比报价 {item['count']} 份，参考价至少需要 {prices['minimum']} 家独立可比样本。"
            if pendings:
                message += f"已检索到 {pendings} 条待核验报价，可先向入围供应商确认正式报价。"
            text.append(message)
        elif "核对参考价" in summary["suggestions"]:
            text.append(f"{heading} · 按人民币含税到货参考单价 ¥{amount(item['reference'])} 核对正式报价和预算。")
        if not line["quantity"] or not line["unit"]:
            quantity_guidance = "按使用地点和峰值任务量核算所需配置，再扣除可继续使用的存量。"
            if "打印机" in line["name"]:
                quantity_guidance = "按办公地点统计需要共享打印的区域和峰值打印量，结合设备建议月印量与现有可用设备核算新增台数。"
            text.append(f"{heading} · 数量待确认。{quantity_guidance}")
        if not line["spec"]:
            spec_guidance = "核对实际用途和必须满足的技术条件，再对照候选资料选型。"
            if "打印机" in line["name"]:
                spec_guidance = "先确认黑白或彩色、纸张幅面、双面打印和联网方式，再向候选供应商按统一规格询价。"
            text.append(f"{heading} · 规格待确认。{spec_guidance}")
        if not candidates:
            text.append(f"{heading} · 暂无符合推荐条件的供应商。请确认登记状态、供货能力和交付要求。")
        for candidate in candidates:
            info = candidate["records"][0]
            quotes = [p for p in item["rows"] if p["entity_id"]==candidate["id"] and (
                p["model_name"]==info["model_name"] if p.get("model_name") and info.get("model_name")
                else normalize(p["product"]) in normalize(info["products"])
            )]
            quote = next((p for p in quotes if p["normalized"] is not None),quotes[0] if quotes else None)
            quote_text = "暂无对应报价"
            checks = ["取得正式报价"]
            if quote:
                quote_text = ("待核验" if quote["amount"] is None else f"{amount(quote['amount'])} {quote['currency'] or ''}".strip())
                if quote["amount"] is not None and quote["unit"]:
                    quote_text += f"／{quote['unit']}"
                if quote["amount"] is not None and quote["tax_included"] is True:
                    quote_text += "（含税）"
                if quote["excluded"] and quote["amount"] is not None:
                    quote_text += " · 待核验" if quote.get("verification")=="pending" else " · 不可比"
                checks = []
                if quote["amount"] is None:
                    checks.append("补齐单价")
                if not quote["date"] or not quote["valid_until"]:
                    checks.append("核对报价日期及有效期")
                if quote["freight_mode"]=="unknown" or quote["tax_included"] is None:
                    checks.append("确认含税到货口径")
                if quote["min_qty"] is None or quote["max_qty"] is None:
                    checks.append(f"确认 {line['quantity']:g}{line['unit']} 适用价格" if line["quantity"] and line["unit"]
                                  else "确认需求数量与适用价格")
                if quote["excluded"] and not checks:
                    checks.append("补充可比报价")
            if info["registry"]!="verified" or info["qualification"]!="valid":
                checks.append("核验资质")
            if info["operation"] == "inactive" or info["qualification"] == "invalid":
                checks.insert(0,"暂停向该候选发起询价，核实经营及资质状态")
            if info["delivery"]!="verified" or info.get("lead_time_days") is None:
                checks.append("确认书面交期")
            warranty = info.get("warranty_months")
            terms = [f"质保 {warranty} 个月" if warranty is not None else "质保未提供",
                     info.get("service_terms") or "售后条款未提供"]
            if line.get("consumable_cost_requested"):
                terms.append("耗材成本 " + (info.get("consumable_cost") or "未提供，需询价补齐"))
            checks.append("；".join(terms))
            if candidate["conflict"]:
                checks.append("核对冲突记录")
            blocked = [r for r in unresolved if r["line"] in ("",line["id"]) and r["entity"] in (None,candidate["id"])]
            if blocked:
                checks.insert(0,"先处置"+"、".join(r["id"] for r in blocked))
            delivery = f"{info['lead_time_days']} 个工作日" if info.get("lead_time_days") is not None else "待确认"
            row = candidate_rows.setdefault(candidate["id"], {"name":candidate["name"], "details":[]})
            row["details"].append((heading, quote_text, delivery, "、".join(checks) or "核对正式报价"))
    rows = []
    for identifier in supplier_order:
        if identifier not in candidate_rows:
            continue
        candidate = candidate_rows[identifier]
        details = candidate["details"]
        headings_text = "\n".join(detail[0] for detail in details)
        values = details[0][1:] if len(details) == 1 else [
            "\n".join(f"{detail[0]} · {detail[index]}" for detail in details) for index in range(1, 4)]
        rows.append([headings_text, supplier_ranks[identifier], candidate["name"], *values])
    if rows:
        recommended = sum(row[1]=="推荐" for row in rows)
        text.insert(1 if unresolved else 0, f"推荐供应商 {recommended} 家 · 备选供应商 {len(rows)-recommended} 家。")
    if not rows and not text:
        text.extend(FINISH[code] for code in summary["suggestions"])
    result = block("采购建议",text=text,columns=["明细","供应商分组","供应商","原始报价","记录交期","下一步"],rows=rows)
    scoring = summary.get("scoring",{})
    if scoring.get("applies"):
        keys = list(SCORE_LABELS)
        result["scoring"] = block("供应商评分与入围结果",text=[
            f"评分规则 {scoring['version']} · 基准时间 {scoring['as_of']} · 满分 100。前 3 名推荐，后 3 名备选，不足 6 家不补位。",
            f"可排名 {scoring['ready_count']} 家 · 待补充或待核验 {scoring['waiting_count']} 家 · 不符合条件 {scoring['excluded_count']} 家。",
            "非关键待核验指标按记录值计算参考分；缺失子项为 0，不重新分配权重。演练资料不等于真实核验。",
            "明细权重："+"；".join(f"{headings[key]} {float(value)*100:.2f}%" for key,value in scoring['line_weights'].items())],
            columns=["供应商","排名","结果","总分",*(f"{SCORE_LABELS[key]} / {scoring['weights'][key]}" for key in keys),"待补充及核验事项"],
            rows=[[row['name'],str(row['rank'] or '—'),row['group'] or SCORE_STATES[row['state']],
                f"{row['total']:.2f}" if row['total'] is not None else '不参与排名',
                *(str(row['points'].get(key,'—')) if row['state']=='ready' else '—' for key in keys),
                '；'.join(row['reasons']+row['warnings']) or '无'] for row in scoring['candidates']])
        result["score_candidates"] = {**result["scoring"], "heading":"全部候选的评分与准入检查", "text":[]}
        result["scoring"]["columns"] = result["scoring"]["columns"][:-1]
        result["scoring"]["rows"] = [row[:-1] for row in result["scoring"]["rows"][:min(6,scoring["ready_count"])]]
        result["score_details"] = block("入围供应商评分依据",columns=["供应商","明细","评分项","得分／上限","依据及缺失处理"],
            rows=[[row['name'],headings.get(item['line'],'整单'),item['item'],f"{item['points']} / {item['maximum']}",item['basis']]
                  for row in scoring['candidates'] if row.get('rank') and row['rank']<=6 for item in row['breakdown']])
    elif scoring:
        result['text'].append(scoring['reason'])
    if summary.get("constraints_checked"):
        comparisons = []
        for group in suppliers["groups"]:
            line = next(line for line in demand["lines"] if line["id"]==group["line"])
            filtered = next((g for g in summary["groups"] if g["line"]==group["line"]),{})
            rejected = {entry["name"]:"、".join(entry["reasons"]) for entry in filtered.get("rejected",[])}
            for candidate in group["candidates"]:
                info = candidate["records"][0]
                quote = next((row for row in by_line[group["line"]]["rows"] if row["entity_id"]==candidate["id"] and row["normalized"] is not None),None)
                total = quote["normalized"] * line["quantity"] if quote and line["quantity"] else None
                comparisons.append([headings[line["id"]],candidate["name"],rejected.get(candidate["name"],
                    "已入围" if candidate["id"] in supplier_ranks else "综合排序未入围或登记状态不符"),
                    f"{info['warranty_months']}个月" if info.get("warranty_months") is not None else "未提供",
                    info.get("service_terms") or "未提供", info.get("consumable_cost") or "未提供",
                    f"¥{amount(total)}" if total is not None else "报价待确认"])
        result["details"] = block("需求条件与供应商比较",columns=["明细","供应商","条件检查","质保","售后与安装","耗材成本","含税到货总价"],rows=comparisons)
    return result


def archived_report(report):
    report = without_agent_records(report)
    sections = []
    for section in report["sections"]:
        indexes = [index for index, column in enumerate(section["columns"]) if column not in ("证据", "规则")]
        text = [text for text in section["text"] if not text.startswith(("检索条件：", "预算原文第 "))
                and " · 用户提供 · 原文第 " not in text]
        sections.append({**{key:value for key,value in section.items() if key != "retrieval"}, "text":text,
                         "columns":[section["columns"][index] for index in indexes],
                         "rows":[[row[index] for index in indexes] for row in section["rows"]]})
    return {**{key:value for key,value in report.items() if key != "sources"}, "sections":sections}


def report_view(entry, content, review, user):
    manager = user["role"] == "manager"
    if entry["state"] == "approved" and "locked_views" in content:
        return archived_report(content["locked_views"]["manager" if manager else "shared"])
    demand, suppliers, prices, risks, summary = [content["nodes"][str(i)]["data"] for i in range(5)]
    headings = {l["id"]:f"明细 {l['id']} · {l['name']}" for l in demand["lines"]}
    sources = content["evidence"]

    demand_rows = [[headings[l["id"]],l["category"],*(format(l[field],"g") if field=="quantity" and l.get(field) else str(l[field]) if l.get(field) else ("待确认" if field in ("name","quantity","spec","unit") else "未知")
                   for field in DEMAND_FIELDS)] for l in demand["lines"]]
    budget = demand["budget"]
    demand_text = ["预算未提供。"] if not budget else [
        f"预算 {amount(budget['amount'])} {budget['currency'] or '币种待确认'} · " + ("含税到货总额" if budget["comparable"] else "预算口径待确认")]
    if content.get("category"):
        demand_text.insert(0,"需求分类 · "+content["category"]["name"])
    if demand["missing"]:
        demand_text += [f"待确认 · {item}" for item in demand["missing"]]
    products = list(dict.fromkeys(sources[key].get("product", "") for key in content["nodes"]["0"].get("retrieval", [])))
    if demand["missing"] and not manager and any(products):
        demand_text.append("可参考的产品类别 · " + "、".join(filter(None, products)))
    if not manager:
        demand_text += ["采购需求原文", content["input"]]
    sections = [block("需求概况",text=demand_text,columns=["明细","品类",*DEMAND_FIELDS.values()],rows=demand_rows)]

    supplier_rows, supplier_notes = [], []
    if "matched_count" in suppliers:
        supplier_notes.append(f"符合规格的供应商共 {suppliers['matched_count']} 家，登记状态逐家列示。")
    if suppliers.get("questions"):
        supplier_notes.append("模型建议核查："+"、".join(suppliers["questions"]))
    for group in suppliers["groups"]:
        if not group["candidates"]:
            supplier_notes.append(headings[group["line"]] + " · 授权资料未确认可核验候选。")
        if group["unconfirmed"]:
            supplier_notes.append(headings[group["line"]] + " · 用户指定主体待核验：" + "、".join(group["unconfirmed"]))
        for c in group["candidates"]:
            for m in c["records"]:
                qualification = SUPPLIER_STATES[m["qualification"]] + ("至 " + m["qualification_until"] if m["qualification_until"] else "")
                notes = "；".join(text for text in [m["performance"],m["market"]] if text) or "无可用记录"
                stock = f"{m['available_qty']:g}{m['availability_unit']}" if m.get("available_qty") is not None else ""
                lead = f"{m['lead_time_days']} 个工作日" if m.get("lead_time_days") is not None else ""
                supply = " · ".join(text for text in (m["products"], m.get("model_name"), m["capability"], m["region"], stock, lead) if text)
                registry = registration_label(c["registration"]) if c.get("registration") else "／".join(SUPPLIER_STATES[m[k]] for k in ("registry","operation"))
                supplier_rows.append([headings[group["line"]],c["name"],c["id"],"用户指定" if c["named"] else "知识库匹配供货条件",
                                      supply,
                                      registry,
                                      qualification, SUPPLIER_STATES[m["delivery"]], "来源冲突" if c["conflict"] else notes])
    supplier_columns = ["明细","候选","主体标识","入围条件","供货记录","登记／经营","资质","交付","履约／市场"]
    background_section=block("背景调查",text=supplier_notes,columns=supplier_columns,rows=supplier_rows)
    sections.append(background_section)

    price_rows, price_notes = [], []
    if "eligible_count" in prices:
        price_notes.append(f"背景调查中登记为存续的供应商共 {prices['eligible_count']} 家。")
    price_retrieval = content["nodes"]["2"].get("retrieval")
    if prices.get("questions"):
        price_notes.append("模型建议核查："+"、".join(prices["questions"]))
    price_notes.append("参考价使用符合口径的独立报价计算。" if price_retrieval is not None
                       else "参考价使用全部可比样本计算。")
    price_notes.append("供应商按归一单价从低到高排列，不可比报价排列在末尾。")
    for p in prices["lines"]:
        line = next(l for l in demand["lines"] if l["id"]==p["line"])
        count = f"{headings[p['line']]} · {p['count']} 个独立可比样本"
        if p["range"]:
            count += f" · ¥{amount(p['range'][0])}–{amount(p['range'][1])}／{line['unit']}"
        if p["reference"] is not None:
            count += f" · 参考单价 ¥{amount(p['reference'])} × {line['quantity']:g}{line['unit']} = ¥{amount(p['estimate'])}"
        elif not line["quantity"] or not line["unit"] or not line["spec"]:
            count += " · 数量、单位或规格尚未确认，暂不计算参考价和总价"
        else:
            count += f" · 少于 {prices['minimum']} 个，参考价留空"
        price_notes.append(count)
        rows = p["rows"]
        if "shortlist" in p:
            by_evidence = {r["evidence"]:r for r in rows}
            rows = [by_evidence[identifier] for identifier in p["shortlist"] if identifier in by_evidence]
        for r in rows:
            rate = "含税" if r["tax_included"] else f"税率 {r['tax_rate'] if r['tax_rate'] is not None else '未知'}"
            if r["tax_included"] and r.get("stated_tax_rate") is not None:
                rate += f"（{r['stated_tax_rate']:.0%}）"
            ship = {"included":"含运","unknown":"未知","separate":f"原币含税运费 {amount(r['freight'])}"}[r["freight_mode"]]
            fx = f"汇率 {r['fx']}　{r['fx_date'] or ''}　{r['fx_source']}".strip() if r["fx"] else "汇率未注明"
            band = f"{r['min_qty']:g}–{r['max_qty']:g}{r['target_unit']}" if r["min_qty"] is not None and r["max_qty"] is not None else "未注明"
            value = " ".join(text for text in (amount(r["amount"]), r["currency"]) if text) if r["amount"] is not None else "待核验"
            if r["unit"] and r["amount"] is not None:
                value += f"／{r['unit']}"
            conversion = f"1{r['unit']} = {r['units_per_quote']:g}{r['target_unit']} · {fx}" if r["units_per_quote"] else fx
            specs = " · ".join(text for text in (r.get("model_name"), r["spec"]) if text)
            price_rows.append([headings[p["line"]],r["sample_id"],r["name"],TYPE_NAMES[r["price_type"]],specs,
                band,value,rate+"／"+ship,conversion,f"{r['date'] or '未注明'} 至 {r['valid_until'] or '未注明'}",
                r["excluded"] or "¥"+amount(r["normalized"])])
    if prices["total"] is not None:
        price_notes.append(("整单估算" if prices["complete"] else "已覆盖明细小计") + f" ¥{amount(prices['total'])}（人民币含税到货）。")
    if prices["difference"] is not None:
        price_notes.append(f"相较同口径总预算 ¥{prices['difference']:+,.2f}" + (f"（{prices['percent']:+g}%）" if prices["percent"] is not None else ""))
    price_notes.append("归一单价＝报价×（1＋适用税率）×汇率÷单位换算系数＋未包含的含税运费×汇率÷采购数量。")
    price_columns = ["明细","样本编号","来源主体","类型","规格","数量档","原值","税运","换算与汇率","采集／有效期","归一单价或排除原因"]
    price_section=block("价格分析",text=price_notes,columns=price_columns,rows=price_rows)
    sections.append(price_section)

    risk_notes = []
    if risks["questions"]:
        risk_notes.append("模型提出的人审核对项："+"、".join(risks["questions"]))
    risk_rows = []
    for item in risks["items"]:
        if risks.get("assessments") and not item["blocking"] and item["type"] in (
            "source_conflict", "invalid_qualification", "inactive_supplier", "qualification_unknown", "delivery_unverified"
        ):
            continue
        cleared = review["clearances"].get(item["id"])
        risk_rows.append([item["id"],headings.get(item["line"],"整单"),item["title"],item["level"],item["verification"],
                          ("已解除" if cleared else "阻断通过") if item["blocking"] else "人工核对",item["action"]])
    if summary.get("constraints_checked"):
        for group in summary["groups"]:
            if not group["candidates"]:
                risk_rows.append(["S-"+group["line"],headings[group["line"]],"没有满足已确认条件的入围供应商",
                                  "高","条件检查","阻断通过","补齐供货、交期、质保、服务或报价资料，或退回修订需求后重新分析。"])
    checks = block("流程风险与处置",columns=["编号","明细","风险","等级","核验状态","处置","建议"],rows=risk_rows)
    if "assessments" in risks:
        fields = ("name", "level", "background", "finance", "payment", "indicators", "actions")
        assessment_rows = [[row[field] for field in fields] for row in risks["assessments"]]
        if not assessment_rows:
            risk_notes.append("本单暂无符合规格的供应商，待补齐资料后评估。")
        risk_section = block("风险预警",text=risk_notes,columns=["供应商","复核优先级","公司背景","财务状况","付款条件","风险指标","跟进事项"],rows=assessment_rows)
        risk_section["details"] = checks
    else:
        risk_section = block("风险预警",text=risk_notes,columns=checks["columns"],rows=checks["rows"])
    sections.append(risk_section)
    advice=advice_section(demand,suppliers,prices,risks,summary,review,headings)
    if summary.get('agent_review'):
        advice['text'].append('工具核查后的建议顺序：'+'、'.join(summary['suggestions']))
        advice['text'].extend(FINISH[code] for code in summary['suggestions'])
    sections.append(advice)
    return {"task":entry["task"],"n":entry["version"],"run":entry["run"],"state":entry["state"],"sections":sections,
            "clearable":[{"id":r["id"],"title":r["title"]} for r in risks["items"] if r["clearance"] and r["id"] not in review["clearances"]]
            if review.get("can_clear") and entry["state"]=="pending" else [],
            "limits":any(r["state"]!="found" for r in prices["sources"]+suppliers["sources"]+risks["sources"]+
                         demand.get("sources_summary",[])+summary.get("sources_summary",[]))}


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def word_report(report):
    report = without_agent_records(report)
    root = Element(W+"document")
    body = SubElement(root,W+"body")

    def paragraph(parent,text,*,bold=False,size=20,outline=None):
        for line in str(text).split("\n"):
            p = SubElement(parent,W+"p")
            p_props = SubElement(p,W+"pPr")
            if bold:
                SubElement(p_props,W+"keepNext")
            SubElement(p_props,W+"spacing",{W+"before":"180" if outline is not None else "0",W+"after":"65"})
            if outline is not None:
                SubElement(p_props,W+"outlineLvl",{W+"val":str(outline)})
            run = SubElement(p,W+"r")
            props = SubElement(run,W+"rPr")
            SubElement(props,W+"rFonts",{W+"eastAsia":"Microsoft YaHei",W+"ascii":"Calibri"})
            if bold:
                SubElement(props,W+"b")
            if outline is not None or size == 36:
                SubElement(props,W+"color",{W+"val":"17243A"})
            SubElement(props,W+"sz",{W+"val":str(size)})
            SubElement(run,W+"t").text = "".join(c for c in line if (ord(c) >= 32 and ord(c) not in (0xFFFE,0xFFFF)) or c in "\t\r")

    def write_section(section, level=0):
        paragraph(body,section["heading"],bold=True,size=28 if not level else 22,outline=level)
        for text in section["text"]:
            paragraph(body,text)
        for values in section["rows"]:
            paragraph(body,values[0],bold=True)
            fields=[f"{column}　{value}" for column,value in zip(section["columns"][1:],values[1:])]
            for i in range(0,len(fields),3):
                paragraph(body,"　／　".join(fields[i:i+3]))

    heading = "正式采购报告" if report["state"]=="approved" else "采购报告草稿（未复核通过）"
    paragraph(body,heading,bold=True,size=36)
    paragraph(body,f"{report['task']}　V{report['n']}　{STATES[report['state']]}")
    for section in report["sections"]:
        write_section(section)
        for key in ("scoring","score_details","score_candidates","details"):
            if section.get(key, {}).get("rows") or section.get(key,{}).get("text"):
                write_section(section[key], 1)
    section_props = SubElement(body,W+"sectPr")
    SubElement(section_props,W+"pgSz",{W+"w":"11906",W+"h":"16838"})
    SubElement(section_props,W+"pgMar",{W+"top":"1100",W+"bottom":"1100",W+"left":"1120",W+"right":"1120"})
    output=BytesIO()
    with ZipFile(output,"w",ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",'''<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
          <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
          <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
          </Types>''')
        z.writestr("_rels/.rels",'''<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
          <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
          </Relationships>''')
        z.writestr("word/document.xml",tostring(root,encoding="utf-8",xml_declaration=True))
    return output.getvalue()
