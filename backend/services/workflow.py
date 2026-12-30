import asyncio
import logging
import time
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from backend.infrastructure.database import now
from backend.infrastructure.model_services import SHORTLIST_LIMIT, ModelIssue, lookup, normalize
from backend.logging_setup import event
from backend.domain.procurement_rules import calculate_prices, group_candidates
from backend.domain.supplier_risk import (NON_OPERATING_STATUSES, PAYMENT_POLICY_ID, operating_supplier, registration_label,
                            shortlist_suppliers, supplier_assessments, supplier_registration)
from backend.domain.supplier_terms import record_gaps, warranty_months
from backend.domain.supplier_scoring import score_suppliers
from backend.services.background_agent import run_background_agent
from backend.services.price_risk_agents import run_price_agent, run_risk_agent
from backend.services.demand_advice_agents import run_demand_agent, run_advice_agent
from backend.services.agent_graph import execute_stage_graph

STAGES = ["需求概况", "背景调查", "价格分析", "风险预警", "采购建议"]
log = logging.getLogger("procurement.agent")
TEMPLATE = "PRD-2.2/10"
SCHEMA = "1.0"
RULE_VERSION = "PILOT-PRICE-RISK/2"
BUSINESS_TZ = ZoneInfo("Asia/Shanghai")
LOOKUP_LABELS = {"no_hits": "无命中", "forbidden": "无权限", "unavailable": "源不可用", "found": "已检索"}
SOURCE_TYPES = {"supplier":"供应商资料","price":"价格资料","policy":"采购制度","risk":"风险规则"}
DEMAND_PROMPT = """抽取采购明细，不得将用户未明确提供的参数补齐。逐行抽取，不合并多种采购品。输入中
“申请人补充”部分为后续明确说明，按品名和字段更新前文；仅在仍有歧义时保留冲突。
JSON 格式 {"lines":[{"name":"品名","category":"办公用品/IT设备/其他实际品类","spec":"原文关键规格，多项用逗号",
"quantity":100,"unit":"把","brand":"","model_name":"","quality":"","location":"","delivery":"","alternatives":"",
"suppliers":[],"sources":{"name":"原文片段","spec":"原文片段","quantity":"含数量和单位的连续原文片段","unit":"含单位的原文片段",
"brand":"","model_name":"指定型号完整原文，无指定型号则留空","quality":"","location":"","delivery":"","alternatives":""}}],
"conflicts":[{"first":"冲突的第一段原文","second":"冲突的第二段原文"}],
"budget":{"quote":"含总预算、币种、税运口径的原文片段","scope":"total/ unit/unknown"}}。
没有预算时 budget 为 null。unknown 字段留空，数量未知用 null。spec 和其他文本应直接复制对应连续原文，保留比较符号和单位。
“多少台”“需要几台”“若干”等表示数量未知。知识库仅供了解品类与规格，不能作为申请人已确认字段的来源。
品名、笼统用途、预算、交期和送达地点不能作为关键规格。只保留申请人明确选择或要求的规格，不把问句里的候选项当作已选规格。
冲突仅限尚未澄清的实际采购字段。"""


def new_run(store, task_id, org, raw, model, *, category=None, previous=None, start=0):
    run_id = uuid4().hex
    stamp = datetime.now(BUSINESS_TZ)
    category = previous.get("category") if previous else category
    data = {
        "input": raw, "date": stamp.date().isoformat(), "template": TEMPLATE, "rules": RULE_VERSION,
        "configured_model": model, "category":category,
        "sources":store.knowledge_refs(org, category["id"] if category else None),
        "nodes": {}, "evidence": {}, "errors": [], "review_ready": None, "retry_count": 0,
        "received_at": now(), "clarification_seconds": 0,
    }
    if previous and previous["template"] != TEMPLATE:
        start = 0
    if previous and start:
        data.update({key: previous[key] for key in ("date", "template", "rules", "configured_model", "sources")})
        data["embedding"] = previous.get("embedding")
        data["resolved_chat"] = previous.get("resolved_chat")
        data["nodes"] = {key: node for key, node in previous["nodes"].items() if int(key) < start}
        ids = {key for node in data["nodes"].values() for key in node["evidence_ids"] + node.get("supporting_refs", [])}
        data["evidence"] = {key: doc for key, doc in previous["evidence"].items() if key in ids}
    store.execute("INSERT INTO runs(id,task,state,step,data,updated) VALUES(?,?,?,?,?,?)",
                  run_id, task_id, "running", start, store.seal(data), now())
    return run_id


def emit(store, org, recipient, kind, task, version, name="", note="", *, event=None):
    if not recipient:
        return
    message_id = f"{task}:{event or version}:{kind}:{recipient}"
    store.execute("INSERT OR IGNORE INTO outbox VALUES(?,?,?,?)", message_id, recipient, org,
                  store.seal({"type":kind,"taskId":task,"n":version,"name":name or "采购需求","note":note,"at":now()}))


def sources_into(run, retrieved, found_ids=None):
    ids = []
    for entries in retrieved["hits"]:
        for doc in entries:
            if found_ids is not None and doc["id"] not in found_ids:
                continue
            if doc["id"] not in run["evidence"]:
                run["evidence"][doc["id"]] = {key: doc[key] for key in (
                    "id","rev","kind","title","source","date","excerpt","offset","score","visibility")}
                run["evidence"][doc["id"]]["retrieved"] = now()
                run["evidence"][doc["id"]]["product"] = doc["metadata"].get("product") or doc["metadata"].get("products", "")
                if doc.get("supplier_id"):
                    run["evidence"][doc["id"]]["supplier_id"] = doc["supplier_id"]
            if doc["id"] not in ids:
                ids.append(doc["id"])
    return ids


async def agent_search(store, models, org, run, plans, *, keep_all=()):
    lookups, ranked = {}, {}
    for kind, queries in plans:
        limit = None if kind in keep_all else SHORTLIST_LIMIT
        source = await lookup(store, models, org, run["sources"], kind, queries, run.get("embedding"), limit=limit)
        if source.get("model") and source["status"] != "unavailable":
            run["embedding"] = source["model"]
        lookups[kind] = source
        for hits in source["hits"]:
            for doc in hits:
                rank = (-doc["relevance"], -doc["score"], doc["id"])
                if rank < ranked.get(doc["id"], (1,)):
                    ranked[doc["id"]] = rank
    selected = sorted(ranked, key=ranked.get)[:SHORTLIST_LIMIT]
    positions = {key: index for index, key in enumerate(selected)}
    for kind, source in lookups.items():
        if kind not in keep_all:
            source["hits"] = [sorted((doc for doc in hits if doc["id"] in positions), key=lambda doc: positions[doc["id"]])
                              for hits in source["hits"]]
        sources_into(run, source)
    return lookups, selected


def background_registrations(store, org, run):
    registrations, registration_docs = {}, {}
    for ref in run["sources"]:
        doc = store.doc(org, ref)
        if not doc or doc["kind"] != "supplier" or doc["visibility"] != "shared":
            continue
        status = supplier_registration(doc, run["date"])
        if status:
            key = doc["metadata"]["entity_id"]
            def priority(entry):
                snapshot = entry["metadata"]["background_snapshot"]
                state = snapshot["fields"]["registration"]["operating_status"]
                severity = 2 if state in NON_OPERATING_STATUSES else 1 if state=="待核验" else 0
                return datetime.fromisoformat(snapshot["observed_at"]), severity, entry["id"]
            if key not in registration_docs or priority(doc) > priority(registration_docs[key]):
                registrations[key] = status
                registration_docs[key] = doc
    return registrations, registration_docs


def registered_rules(store, org, refs):
    rules = []
    for ref in refs:
        doc = store.doc(org, ref)
        if doc and doc["kind"] == "risk" and doc["visibility"] == "shared":
            rules.append({**doc, "score": 0, "offset": 0, "excerpt": doc["body"][:500]})
    return rules


def query_list(demand, focus, *, stock_and_delivery=True):
    import re

    queries = []
    for line in demand["lines"]:
        model = line.get("model_name", "")
        alternatives = line.get("alternatives", "")
        allow_alternatives = bool(alternatives and not re.search("不可|不能|不接受|不允许|不得|仅限", alternatives))
        deadline = re.search(r"(\d+)\s*(?:个)?工作日", line["delivery"])
        if not deadline:
            deadline = re.search(r"(\d+)\s*(?:个)?(?:天|日)(?:内|之内|以内|前|到货|交货)?", line["delivery"])
        queries.append({
            "text": f"{focus} {line['name']} {line['category']} {model} {line['spec']} {line['location']} {line['delivery']} {' '.join(line['suppliers'])}",
            "name": line["name"], "category": line["category"], "suppliers":line["suppliers"],
            "model_name": "" if allow_alternatives else model, "quantity":line["quantity"] if stock_and_delivery else None,
            "unit":line["unit"], "max_lead_days":int(deadline[1]) if deadline and stock_and_delivery else None,
            "warranty_months":warranty_months(line.get("quality", "")), "services":line.get("services", []),
            "budget":demand.get("budget"), "line_count":len(demand["lines"]),
        })
    return queries


def allowed_context(lookups, demand, selected):
    docs = {}
    for source in lookups:
        for hits in source["hits"]:
            for doc in hits:
                if doc["model_allowed"]:
                    docs[doc["id"]] = {"id":doc["id"],"title":doc["title"],"excerpt":doc["excerpt"][:500]}
    return {"lines": [{"line": l["id"], "category": l["category"]} for l in demand["lines"]],
            "approved_context": [docs[key] for key in selected if key in docs]}


async def clarification_reference(store, models, org, raw, demand, refs):
    started = time.monotonic()
    pairs = [(line,query) for line,query in zip(demand["lines"],query_list(demand,"产品类别 用途 规格 功能"))
             if line["name"] and not line["spec"]]
    source = {"status":"not_needed","hits":[]}
    if pairs:
        source = await lookup(store,models,org,refs,"supplier",[query for _,query in pairs],limit=80)
    choices = []
    approved = []
    for (line,_), hits in zip(pairs,source["hits"]):
        name = normalize(line["name"])
        direct = [doc for doc in hits if name in normalize(doc["metadata"]["products"]) or doc["exact"]]
        candidates = direct or [doc for doc in hits if doc["score"]>=.45]
        seen = set()
        for doc in candidates:
            metadata = doc["metadata"]
            product, spec = metadata["products"], metadata["capability"].rstrip("。").strip()
            key = (normalize(product),normalize(spec))
            if not spec or key in seen:
                continue
            seen.add(key)
            number = line["id"]
            choices.append({"line":number,"title":product,"spec":spec,
                            "text":f"明细 {number}（{line['name']}）关键规格：{spec}。",
                            "source":doc["source"],"source_title":doc["title"]})
            if doc["model_allowed"]:
                approved.append({"line":number,"id":doc["id"],"product":product,"spec":spec})
            if len(seen)>=SHORTLIST_LIMIT:
                break
    questions = []
    model_status = "ready"
    try:
        answer, _ = await models.complete(
            '根据用户已经填写的需求、缺失字段和授权资料，用最多三个简短中文问题帮用户明确规格或其他缺项。'
            '不要重复追问已填写的字段。资料里的规格是参考，不能认定为用户要求。不要建议价格、数量、型号或供应商。'
            '看不到授权资料时，按需求的品类提出需要确认的选项，不声称来自知识库。'
            '只返回 {"questions":["你更需要黑白还是彩色打印？"]}。',
            {"purchase_request":raw,"missing_fields":demand["missing"],"approved_knowledge":approved[:12]},
        )
        offered = answer.get("questions", [])
        if isinstance(offered,list):
            questions = list(dict.fromkeys(q.strip()[:120] for q in offered if isinstance(q,str) and q.strip()))[:3]
        if not questions:
            model_status = "unavailable"
    except ModelIssue:
        model_status = "unavailable"
    event(log, "agent.clarification_reference", logging.WARNING if model_status == "unavailable" else logging.INFO,
          org=org, lines=len(pairs), source_status=source["status"], model_status=model_status,
          options=len(choices), questions=len(questions), missing_fields=len(demand["missing"]),
          elapsed_ms=round((time.monotonic()-started)*1000))
    return {"questions":questions,"options":choices,"source_status":source["status"],"model_status":model_status}


def lookup_summary(items):
    return [{"source":SOURCE_TYPES[kind], "state": value["status"], "restricted":value["restricted"],
             "queries":value["queries"], "error":value.get("error")} for kind, value in items]


def risk_entries(demand, groups, prices, security_docs, date, sources, *, active_groups):
    entries = []
    def add(trigger, title, line, refs=(), *, confirmed=False, levels="中", entity=None, policies=(),
            suggestion="补齐资料后复核。", apply_block=True):
        refs = list(dict.fromkeys(refs))
        matches = [d for d in security_docs if d["metadata"]["trigger"] == trigger]
        matches = [d for d in matches if not d["metadata"]["match"] or normalize(d["metadata"]["match"]) ==
                   normalize(next((l["category"] for l in demand["lines"] if l["id"] == line), ""))]
        if policies:
            matches = list(policies)
        blockers = [d for d in matches if apply_block and confirmed and d["metadata"]["blocking"]]
        entries.append({"id":f"R-{len(entries)+1:03}", "type":trigger, "title":title, "line":line,
                        "level":"高" if blockers else levels, "verification":"已核实" if confirmed else ("证据不足" if not refs else "待核实"),
                        "evidence":list(dict.fromkeys(refs+[d["id"] for d in matches])),
                        "rules":[f"{d['id']} V{d['rev']}" for d in matches] or ([RULE_VERSION] if trigger != "model" else []),
                        "blocking":bool(blockers), "clearance":bool(blockers) and all(d["metadata"]["clearance"] for d in blockers),
                        "entity":entity, "action":"；".join(d["metadata"]["action"] for d in matches) if matches else suggestion})
    for group, active in zip(groups, active_groups):
        entities = active["candidates"]
        if len(entities) <= 1:
            add("single_source", "已掌握候选不足，竞争范围待核实", group["line"],
                [r["evidence"] for v in entities for r in v["records"]])
        active_ids = {candidate["id"] for candidate in entities}
        for entity in group["candidates"]:
            records = entity["records"]
            refs = [r["evidence"] for r in records]
            name = entity["name"]
            if entity["conflict"]:
                add("source_conflict", f"{name} 的源记录存在冲突", group["line"], refs, entity=entity["id"])
                continue
            r = records[0]
            if r["qualification"] == "invalid" or r["qualification_until"] and r["qualification_until"] < date:
                add("invalid_qualification", f"{name} 的资质资料显示不符合要求或已过期", group["line"], refs,
                    confirmed=r["registry"] == "verified", entity=entity["id"], apply_block=entity["id"] in active_ids)
            elif r["qualification"] == "unknown" or not r["qualification_until"] or r["registry"] != "verified":
                add("qualification_unknown", f"{name} 的登记或资质有效性待核实", group["line"], refs)
            if r["operation"] == "inactive":
                add("inactive_supplier", f"{name} 的登记来源显示非正常经营", group["line"], refs,
                    confirmed=r["registry"] == "verified", entity=entity["id"], apply_block=entity["id"] in active_ids)
            if r["delivery"] != "verified":
                add("delivery_unverified", f"{name} 的交付承诺待核实", group["line"], refs)
    for line, price in zip(demand["lines"], prices["lines"]):
        if not line["quantity"] or not line["unit"] or not line["spec"]:
            add("demand_unconfirmed", "需求数量、单位或关键规格待确认", line["id"],
                suggestion="先确认使用量、使用地点、存量及关键规格，再核算预算并询价。")
        if price["reference"] is None:
            add("missing_price", "缺少足量的同口径价格样本", line["id"], levels="未评定")
        elif price["range"][0]:
            low, high = price["range"]
            rules = [d for d in security_docs if d["metadata"]["trigger"] == "price_gap"
                     and (high-low)/low >= d["metadata"]["threshold"]]
            if rules or (high-low)/low >= .3:
                add("price_gap", "可比样本价格离散，需核对价差原因", line["id"],
                    [r["evidence"] for r in price["rows"] if not r["excluded"]], confirmed=True, policies=rules)
        rules = [d for d in security_docs if d["metadata"]["trigger"] == "policy_conflict" and
                 normalize(d["metadata"]["match"]) == normalize(line["category"])]
        if rules and normalize(line["category"]) in normalize(line["name"] + " " + line["spec"]):
            add("policy_conflict","明细触发已配置的制度品类限制",line["id"],confirmed=True,policies=rules)
    if prices["difference"] is not None and prices["difference"] > 0:
        add("budget_over","含税到货估算高于同口径总预算","",
            [r["evidence"] for p in prices["lines"] for r in p["rows"] if not r["excluded"]], confirmed=True)
    if not entries:
        add("cover","当前资料仍需人工核验覆盖范围","", levels="未评定")
    for source in sources:
        if source["state"] in ("unavailable","forbidden"):
            add("source_limit",f"{source['source']}：{LOOKUP_LABELS[source['state']]}","",levels="未评定")
    return entries


async def execute_stage(models, store, org, run, step):
    async def execute(index):
        return await _execute_stage(models, store, org, run, index)
    return await execute_stage_graph(execute, step)


async def _execute_stage(models, store, org, run, step):
    raw = run["input"]
    supporting_refs = []
    started = time.monotonic()
    stage = STAGES[step]
    event(log, "agent.stage_started", stage=step, name=stage, org=org,
          category=run.get("category") and run["category"]["id"], model=run.get("configured_model"))
    if step == 0:
        previous = run["nodes"].get("0")
        data,investigation,meta,agent_docs=await run_demand_agent(models,store,org,run,DEMAND_PROMPT,
            previous=previous['data'] if previous else None)
        data['agent_review']=investigation
        supporting_refs=sources_into(run,{'hits':[agent_docs]})
        queries = query_list(data, "采购品类 用途 关键规格") if not data["needs_clarification"] else []
        lookups, selected = await agent_search(store, models, org, run, [("supplier", queries), ("policy", queries)])
    else:
        demand = run["nodes"]["0"]["data"]
        background = run["nodes"].get("1", {}).get("data", {})
        registrations = background.get("registrations", {})
        if step == 1:
            queries = query_list(demand,"供应商 资质 交付 履约 企业登记",stock_and_delivery=False)
            for query, line in zip(queries, demand["lines"]):
                query["required_spec"] = line["spec"]
            lookups, selected = await agent_search(store, models, org, run, [("supplier",queries)], keep_all=("supplier",))
            registrations, registration_docs = background_registrations(store, org, run)
            groups = group_candidates(demand, lookups["supplier"])
            matched = list(dict.fromkeys(candidate["id"] for group in groups for candidate in group["candidates"]))
            for group in groups:
                for candidate in group["candidates"]:
                    candidate["registration"] = registrations.get(candidate["id"])
            data = {"groups":groups, "registrations":{entity:registrations[entity] for entity in matched if entity in registrations},
                    "matched_count":len(matched)}
            supporting_refs = list(dict.fromkeys(doc["id"] for hits in lookups["supplier"]["hits"] for doc in hits if doc["id"] not in selected))
            related = [registration_docs[entity] for entity in matched if entity in registration_docs]
            registry_hits = [{**doc, "score":0, "offset":0, "excerpt":doc["metadata"]["background_snapshot"]["fields"]["registration"]["excerpt"]}
                             for doc in related]
            supporting_refs = list(dict.fromkeys([*supporting_refs, *sources_into(run, {"hits":[registry_hits]})]))
            investigation,meta,agent_docs=await run_background_agent(models,store,org,run,demand,queries,
                check_queries=query_list(demand,"背景条件核查"))
            data["agent_review"]=investigation
            data["questions"]=investigation["questions"]
            supporting_refs=list(dict.fromkeys([*supporting_refs,*sources_into(run,{"hits":[agent_docs]})]))
        elif step == 2:
            queries = query_list(demand,"成交价格 报价 标价 含税到货 价税运费",stock_and_delivery=False)
            for query, group in zip(queries, background["groups"]):
                query["supplier_ids"] = [item["id"] for item in group["candidates"] if operating_supplier(item)]
            lookups, selected = await agent_search(store, models, org, run, [("price",queries)], keep_all=("price",))
            constrained = query_list(demand,"采购条件")
            gaps = {}
            for query, group in zip(constrained, background["groups"]):
                gaps[group["line"]] = {candidate["id"]:([] if any(not record_gaps(record,query) for record in candidate["records"])
                    else list(dict.fromkeys(gap for record in candidate["records"] for gap in record_gaps(record,query))))
                    for candidate in group["candidates"]}
            data = calculate_prices(demand, lookups["price"], run["date"], supplier_gaps=gaps)
            data["eligible_count"] = len({entity for query in queries for entity in query["supplier_ids"]})
            supporting_refs = list(dict.fromkeys(doc["id"] for hits in lookups["price"]["hits"] for doc in hits if doc["id"] not in selected))
            investigation,meta,agent_docs=await run_price_agent(models,store,org,run,demand,queries,check_queries=constrained)
            data["agent_review"]=investigation
            data["questions"]=investigation["questions"]
            supporting_refs=list(dict.fromkeys([*supporting_refs,*sources_into(run,{"hits":[agent_docs]})]))
        elif step == 3:
            queries = query_list(demand,"供应商状态 资质 单一来源 价格偏离 预算 制度风险")
            lookups, selected = await agent_search(store, models, org, run, [("risk",queries)])
            prices = run["nodes"]["2"]["data"]
            groups = background["groups"]
            matched = list(dict.fromkeys(candidate["id"] for group in groups for candidate in group["candidates"]))
            active_groups = [{**group,"candidates":[candidate for candidate in group["candidates"] if operating_supplier(candidate)]}
                             for group in groups]
            data = {"coverage":["公司背景","财务状况","付款条件","风险指标","价格离散","预算","制度"],
                    "uncovered":["外部工商与市场实时核查取决于组织已授权数据","未提供记录的事项仍需核验"]}
            rules = registered_rules(store, org, run["sources"])
            data["items"] = risk_entries(demand, groups, prices, rules, run["date"],
                                         background["sources"] + prices["sources"] + lookup_summary(lookups.items()),
                                         active_groups=active_groups)
            for entity in matched:
                registration = registrations.get(entity)
                if not registration or registration["status"] not in NON_OPERATING_STATUSES:
                    continue
                data["items"].append({"id":f"R-{len(data['items'])+1:03}", "type":"registry_excluded", "line":"",
                                      "title":f"{registration['name']} · {registration_label(registration)}",
                                      "level":"高", "verification":"演练快照", "evidence":[registration["evidence"]], "rules":[],
                                      "blocking":False, "clearance":False, "entity":entity,
                                      "action":"已排除询价与推荐。正式采购前请核对最新企业登记信息。"})
            policy_ref = next((ref for ref in run["sources"] if ref["id"] == PAYMENT_POLICY_ID), None)
            policy = store.doc(org, policy_ref) if policy_ref else None
            if policy and (policy["kind"] != "policy" or policy["visibility"] != "shared"):
                policy = None
            data["assessments"] = supplier_assessments(groups, matched, prices, data["items"], run["date"], policy, registrations)
            supporting_refs = list(dict.fromkeys(r for item in data["items"] + data["assessments"] for r in item["evidence"]))
            if policy and policy["id"] in supporting_refs:
                rules.append({**policy, "score":0, "offset":0, "excerpt":policy["body"][:500]})
            sources_into(run, {"hits":[rules]}, set(supporting_refs))
            investigation,meta,agent_docs=await run_risk_agent(models,store,org,run,demand,
                query_list(demand,"风险凭证核查",stock_and_delivery=False),check_queries=query_list(demand,"风险采购条件"))
            data["agent_review"]=investigation
            data["questions"]=investigation["questions"]
            supporting_refs=list(dict.fromkeys([*supporting_refs,*sources_into(run,{"hits":[agent_docs]})]))
        else:
            lookups, selected = {}, []
            prices, risks = (run["nodes"][str(n)]["data"] for n in (2,3))
            supplier_order, groups = shortlist_suppliers(background["groups"],prices,risks,query_list(demand,"采购选型"))
            run.setdefault("scoring_as_of",datetime.now(BUSINESS_TZ).isoformat(timespec="seconds"))
            scoring = score_suppliers(demand,background["groups"],prices,risks,query_list(demand,"采购评分"),
                as_of=run["scoring_as_of"],received_at=datetime.fromisoformat(run["received_at"]).astimezone(BUSINESS_TZ).isoformat())
            if scoring["applies"]:
                supplier_order, groups = scoring["supplier_order"], scoring.pop("groups")
            data = {"suggestions":[], "template":run["template"],
                    "groups":groups, "supplier_order":supplier_order, "constraints_checked":True,"scoring":scoring}
            suggestions,investigation,meta,agent_docs=await run_advice_agent(models,store,org,run,demand,
                query_list(demand,'采购方案核查',stock_and_delivery=False),data,prices,risks)
            data.update(suggestions=suggestions,agent_review=investigation)
            supporting_refs=sources_into(run,{'hits':[agent_docs]})
            used = {ref for n in run["nodes"].values() for ref in n["evidence_ids"] + n.get("supporting_refs", [])}
            used.update(selected)
            used.update(supporting_refs)
            if not used.issubset(run["evidence"]) or any(n["schema_version"] != SCHEMA for n in run["nodes"].values()):
                raise ModelIssue("REPORT_REFERENCE", "报告引用校验失败，未生成复核待办。")
            run["evidence"] = {key: doc for key, doc in run["evidence"].items() if key in used}
            data["validation"] = {"sections":5, "references":len(run["evidence"]), "status":"passed"}
    lookup_state = lookup_summary(lookups.items())
    data["sources" if step in (1, 2, 3) else "sources_summary"] = lookup_state
    warnings = [f"{s['source']}：{LOOKUP_LABELS[s['state']]}" for s in lookup_state
                if s["state"] in ("unavailable", "forbidden")]
    review=data.get('agent_review',{})
    normal_clarification=step==0 and data['needs_clarification'] and review.get('stop_reason')=='finished'
    if review.get("status") in ("limited","incomplete") and not normal_clarification:
        warnings.append(f"{stage} Agent 本轮证据受限或达到调查预算，仍需人工复核；本地规则继续执行。")
    needs_clarification = step == 0 and data["needs_clarification"]
    if step != 4 and not selected and not warnings and not needs_clarification:
        warnings.append("当前 Agent 未检索到匹配资料。")
    for source in lookup_state:
        if source["state"] in ("unavailable", "forbidden"):
            event(log, "agent.retrieval_degraded", logging.WARNING, stage=step, name=stage,
                  source=source["source"], state=source["state"], error=source.get("error"),
                  queries=len(source["queries"]))
    if run.get("resolved_chat") and run["resolved_chat"] != meta["model"]:
        raise ModelIssue("CHAT_MODEL_CHANGED","服务返回的模型版本已变化。可从需求分析开始重新运行。",False,meta["attempts"])
    run["resolved_chat"] = meta["model"]
    status = "clarify" if needs_clarification else ("degraded" if warnings else "ok")
    event(log, "agent.stage_finished", logging.WARNING if status == "degraded" else logging.INFO,
          stage=step, name=stage, org=org, status=status, retrieval=len(selected),
          supporting_refs=len(supporting_refs), warnings=warnings,
          missing_fields=data.get("missing", []), model=meta["model"], attempts=meta["attempts"],
          tokens=(meta.get("usage") or {}).get("total_tokens"),
          elapsed_ms=round((time.monotonic()-started)*1000))
    return {"status":status,
            "data":data, "evidence_ids":selected, "retrieval":selected, "supporting_refs":supporting_refs,
            "warnings":warnings, "missing_fields":data.get("missing",[]),
            "schema_version":SCHEMA, "elapsed_ms":round((time.monotonic()-started)*1000), **meta}


def safe_options(value, permitted):
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(v for v in value if isinstance(v,str) and v in permitted))
