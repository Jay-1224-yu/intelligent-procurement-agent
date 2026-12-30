import logging
import re
import unicodedata
from datetime import datetime
from hashlib import sha256
from time import monotonic
from uuid import uuid4
from pydantic import ValidationError

from backend.infrastructure.database import Issue, now, required
from backend.infrastructure.model_services import index_documents
from backend.logging_setup import event
from backend.domain.procurement_rules import Knowledge, supplier_risk_fields
from backend.domain.supplier_terms import supplier_terms
from backend.services.workflow import BUSINESS_TZ

log = logging.getLogger("procurement.knowledge")
MAX_MARKDOWN_BYTES = 100 * 1024 * 1024
MAX_SECTIONS = 100
HEADER = re.compile(r"^##\s+([A-Za-z0-9_-]+)\s+(.+?)\s*$")
CATEGORY = re.compile(r"DEMO百家(.+?)；推荐型号：([A-Za-z0-9_-]+)。?")
PRICE = re.compile(r"单价：(\d+(?:\.\d+)?)(?:元（人民币CNY，含(\d+(?:\.\d+)?)%增值税）| (USD)（税运口径待核验）)")
SUPPLY = re.compile(r"(?:(\d+(?:\.\d+)?)(台|套)|未注明)。交货期：(?:(\d+)个工作日|交期待确认)。质保：.+")


def _field(section, label):
    value = next((line for line in section if line.startswith(label+"：")), None)
    if not value:
        raise Issue(400, f"Markdown 供应商段落缺少「{label}」字段。", "INVALID_MARKDOWN")
    return value.split("：",1)[1].strip()


def _operating_status(background):
    match = re.search(r"经营状态[：:]\s*([^；;\n]+)", background)
    value = match[1].strip() if match else ""
    return value if value in ("存续","注销","吊销","不存续","待核验") else "待核验"


def _qualification_state(excerpt):
    if "待核验" in excerpt or "待确认" in excerpt:
        return "pending", "unknown"
    if "已核验" in excerpt or "有效" in excerpt:
        return "verified", "valid"
    return "pending", "unknown"


def parse_markdown(raw, *, source_file, collection, category_name):
    try:
        return _parse_markdown(raw, source_file=source_file, collection=collection, category_name=category_name)
    except ValidationError as error:
        raise Issue(400, "供应商模板字段不符合要求，请检查字段长度与内容；单条资料正文最多 18000 字符。", "INVALID_MARKDOWN") from error


def _parse_markdown(raw, *, source_file, collection, category_name):
    lines = raw.replace("\r\n","\n").replace("\r","\n").splitlines()
    headings = [(index, match) for index,line in enumerate(lines) if (match:=HEADER.fullmatch(line))]
    if not headings:
        raise Issue(400, "没有识别到供应商段落。请使用「## 供应商编号 供应商名称」标题格式。", "INVALID_MARKDOWN")
    if len(headings) > MAX_SECTIONS:
        raise Issue(400, f"单个文件最多导入 {MAX_SECTIONS} 家供应商。", "TOO_MANY_SECTIONS")
    entities = [match[1] for _,match in headings]
    if len(entities) != len(set(entities)):
        raise Issue(400, "Markdown 中存在重复的供应商编号。", "DUPLICATE_SUPPLIER")

    stamped = datetime.now(BUSINESS_TZ)
    date = stamped.date().isoformat()
    observed_at = stamped.isoformat(timespec="seconds")
    documents, suppliers = [], []
    for position,(start,heading) in enumerate(headings):
        stop = headings[position+1][0] if position+1 < len(headings) else len(lines)
        section = [line.strip() for line in lines[start+1:stop] if line.strip()]
        entity, supplier = heading.groups()
        _field(section,"供应商名称")
        category_line = _field(section,"供货品类")
        category_match = CATEGORY.fullmatch(category_line)
        if not category_match:
            raise Issue(400, f"{entity} 的供货品类或推荐型号格式无法识别。", "INVALID_MARKDOWN")
        product_raw, model = category_match.groups()
        product = product_raw.removesuffix("笔记本电脑").removesuffix("打印机") or product_raw
        if "笔记本" in product_raw:
            product = "笔记本电脑"
        elif "打印机" in product_raw:
            product = product_raw.replace("黑白激光","黑白激光")
        spec = _field(section,"产品规格").rstrip("。")
        background = _field(section,"公司背景")
        qualifications = _field(section,"资质与技术")
        finances = _field(section,"财务状况")
        price_text = _field(section,"报价详情").rstrip("。")
        delivery = _field(section,"可供数量")
        payment = _field(section,"付款")
        indicators = _field(section,"风险指标")
        price_match = PRICE.fullmatch(price_text)
        supply_match = SUPPLY.fullmatch(delivery)
        if not price_match and price_text != "单价：待核验":
            raise Issue(400, f"{entity} 的报价字段格式无法识别。", "INVALID_MARKDOWN")
        if not supply_match:
            raise Issue(400, f"{entity} 的可供数量或交期格式无法识别。", "INVALID_MARKDOWN")
        quantity, unit, lead = supply_match.groups()
        status = _operating_status(background)
        registry, qualification = _qualification_state(qualifications)
        payment_terms = re.split(r"[；;]\s*售后[：:]", payment, maxsplit=1)[0].strip("。")
        risk = supplier_risk_fields("\n".join(section), {})
        metadata = {
            "entity_id":entity, "name":supplier, "model_name":model,
            "available_qty":float(quantity) if quantity else None,
            "availability_unit":unit or "", "lead_time_days":int(lead) if lead else None,
            "products":product, "capability":spec, "registry":registry,
            "operation":"active" if status=="存续" else "inactive" if status in ("注销","吊销","不存续") else "unknown",
            "qualification":qualification, "delivery":"pending",
            "company_background":background, "financial_status":finances,
            "payment_terms":payment_terms, "risk_indicators":indicators,
            "background_snapshot":{
                "source_file":source_file, "observed_at":observed_at,
                "fields":{
                    "registration":{"reference":f"{entity}-REG","excerpt":background,"operating_status":status},
                    "qualifications":{"reference":f"{entity}-CERT","excerpt":qualifications},
                    "performance":{"reference":f"{entity}-RISK","excerpt":indicators},
                    "legal_risks":{"reference":f"{entity}-LEGAL","excerpt":indicators},
                },
            },
            **risk,
            **supplier_terms("\n".join(section), {}),
        }
        prefix = "MD-"+re.sub(r"[^A-Za-z0-9_-]","",collection)[:28].upper()
        supplier_body = "\n".join(line for line in section if not line.startswith("报价详情："))
        supplier_doc = Knowledge.model_validate({
            "kind":"supplier","collection":collection,"title":f"{entity} {supplier}",
            "tags":f"Markdown，{category_name}，{product}，{model}，{entity}",
            "body":supplier_body,"source":f"{source_file} · {entity}",
            "date":date,"visibility":"shared","model_allowed":False,"metadata":metadata,
        }).model_dump(mode="json")
        amount = float(price_match[1]) if price_match else None
        currency = (price_match[3] or "CNY") if price_match else None
        quote_doc = Knowledge.model_validate({
            "kind":"price","collection":collection,"title":f"{entity} {model} · 报价",
            "tags":f"Markdown，{category_name}，{product}，{model}，{entity}",
            "body":"\n".join([f"供应商名称：{entity} {supplier}",category_line,
                              f"产品规格：{spec}。",f"报价详情：{price_text}。",delivery,f"付款：{payment}"]),
            "source":f"{source_file} · {entity} 报价","date":date,"visibility":"shared","model_allowed":False,
            "metadata":{
                "entity_id":entity,"name":supplier,"model_name":model,
                "available_qty":float(quantity) if quantity else None,
                "availability_unit":unit or "","lead_time_days":int(lead) if lead else None,
                "sample_id":f"{entity}-{model}","price_type":"offer","product":product,"spec":spec,
                "verification":"pending","amount":amount,"currency":currency,
                "tax_included":True if price_match and price_match[2] else None,
                "stated_tax_rate":float(price_match[2])/100 if price_match and price_match[2] else None,
                "freight_mode":"unknown","payment_terms":payment_terms,
            },
        }).model_dump(mode="json")
        documents.extend(((f"{prefix}-{entity}-SUP",supplier_doc),(f"{prefix}-{entity}-PRICE",quote_doc)))
        suppliers.append({"entity_id":entity,"name":supplier,"product":product,"model":model})
    return documents, suppliers


def resolve_category(store, org, *, category_id=None, category_name=None, group_name=None):
    if category_id:
        category = store.knowledge_category(org,category_id)
        if not category:
            raise Issue(400, "找不到所选知识库分类。", "CATEGORY_NOT_FOUND")
        return category, False
    name = required(unicodedata.normalize("NFKC",category_name or ""),"分类名称",40)
    existing = next((category for category in store.knowledge_categories(org) if category["name"].casefold()==name.casefold()),None)
    if existing:
        return existing, False
    return {"id":"category-"+uuid4().hex[:16],"name":name,"group":(group_name or "办公用品").strip()[:40]}, True


async def import_markdown(store, models, org, *, filename, raw, category_id=None, category_name=None, group_name=None, split_method="current"):
    """Parse, embed and persist one Markdown file, recording every outcome in the runtime log."""
    started = monotonic()
    try:
        result = await _import_markdown(store, models, org, filename=filename, raw=raw,
                                        category_id=category_id, category_name=category_name,
                                        group_name=group_name, split_method=split_method)
    except Issue as error:
        event(log, "kb.import", logging.WARNING, org=org, filename=filename, bytes=len(raw),
              category=category_id or category_name, status="rejected", code=error.code,
              elapsed_ms=round((monotonic()-started)*1000))
        raise
    except BaseException as error:
        event(log, "kb.import", logging.ERROR, org=org, filename=filename, bytes=len(raw),
              category=category_id or category_name, status="failed", code=type(error).__name__,
              elapsed_ms=round((monotonic()-started)*1000))
        raise
    event(log, "kb.import", logging.INFO, org=org, filename=filename, bytes=len(raw),
          category=result["category"]["id"], category_name=result["category"]["name"],
          status=result["status"], suppliers=result["suppliers"],
          documents_inserted=result["documents_inserted"], vectors=result["vectors"],
          elapsed_ms=round((monotonic()-started)*1000))
    return result


async def _import_markdown(store, models, org, *, filename, raw, category_id=None, category_name=None, group_name=None, split_method="current"):
    suffix = filename.rsplit(".",1)[-1].lower() if "." in filename else ""
    if suffix != "md":
        raise Issue(400, "仅支持 .md 文件。", "INVALID_FILE_TYPE")
    if not raw.strip():
        raise Issue(400, "Markdown 文件为空。", "EMPTY_FILE")
    category, create_category = resolve_category(store,org,category_id=category_id,category_name=category_name,group_name=group_name)
    digest_value = sha256(raw.encode()).hexdigest()
    parsed, suppliers = parse_markdown(raw,source_file=filename,collection=category["id"],category_name=category["name"])
    return await commit_import(store, models, org, filename=filename, parsed=parsed, suppliers=suppliers,
                               category=category, create_category=create_category, digest_value=digest_value,
                               split_method=split_method)


async def commit_import(store, models, org, *, filename, parsed, suppliers, category, create_category,
                        digest_value, split_method="current", source_prefix=None):
    if split_method not in ("current", "paragraph", "heading"):
        raise Issue(400, "请选择有效的切分方式。", "INVALID_SPLIT_METHOD")
    for _, payload in parsed:
        payload["split_method"] = split_method
    source_snapshot = [(row["id"], row["rev"], row["active"]) for row in store.many(
        "SELECT id,rev,active FROM knowledge WHERE org=? AND id LIKE ? ORDER BY id,rev", org, source_prefix+"%")
        ] if source_prefix else None
    known_names = store.supplier_names(org)
    for _, payload in parsed:
        if payload["kind"] in ("supplier", "price"):
            store.validate_supplier_name(payload["metadata"], known_names)
    changed, expected_revisions = [], {}
    for identifier,payload in parsed:
        current = store.one("SELECT rev,data,active FROM knowledge WHERE org=? AND id=? ORDER BY rev DESC LIMIT 1",org,identifier)
        expected_revisions[identifier] = current["rev"] if current else 0
        if current:
            old = store.read(current["data"])
            old.setdefault("split_method", "current")
            payload["date"] = old["date"]
            previous_snapshot = old["metadata"].get("background_snapshot")
            snapshot = payload["metadata"].get("background_snapshot")
            if previous_snapshot and snapshot and all(snapshot[key]==previous_snapshot[key] for key in ("source_file","fields")):
                snapshot["observed_at"] = previous_snapshot["observed_at"]
            old_payload = {key:value for key,value in old.items() if key not in ("updated","rev")}
            removed = store.one("SELECT 1 FROM knowledge_removals WHERE org=? AND id=?",org,identifier)
            if payload == old_payload and current["active"] and not removed:
                continue
            payload["rev"] = current["rev"]+1
        else:
            payload["rev"] = 1
        changed.append((identifier,payload))

    index, version = {}, None
    if changed:
        version = await models.embedding_id()
        staged = [{**payload,"id":identifier} for identifier,payload in changed]
        # Hold staged vectors in memory until the matching document revisions
        # commit, so a concurrent import cannot borrow or delete another body’s index.
        index, _ = await index_documents(store,models,org,staged,version,persist=False)
    inserted = 0
    archived = 0
    with store.transaction():
        # Parsing/indexing awaits external services. Recheck optimistic versions
        # and company identities under the same lock as the final writes.
        known_names = store.supplier_names(org)
        if source_prefix:
            current_snapshot = [(row["id"], row["rev"], row["active"]) for row in store.many(
                "SELECT id,rev,active FROM knowledge WHERE org=? AND id LIKE ? ORDER BY id,rev", org, source_prefix+"%")]
            if current_snapshot != source_snapshot:
                raise Issue(409,"资料在导入期间已更新，请刷新后重新上传。","VERSION_CONFLICT")
            retained = {identifier for identifier, _ in parsed}
            for record in store.many("SELECT id,rev FROM knowledge WHERE org=? AND id LIKE ? AND active=1", org, source_prefix+"%"):
                if record["id"] not in retained:
                    store.execute("UPDATE knowledge SET active=0 WHERE org=? AND id=?", org, record["id"])
                    archived += 1
        for identifier,payload in changed:
            current = store.one("SELECT max(rev) AS rev FROM knowledge WHERE org=? AND id=?",org,identifier)
            if (current["rev"] or 0) != expected_revisions[identifier]:
                raise Issue(409,"资料在导入期间已更新，请刷新后重新上传。","VERSION_CONFLICT")
            if payload["kind"] in ("supplier", "price"):
                store.validate_supplier_name(payload["metadata"],known_names)
        if create_category:
            if any(item["name"].casefold()==category["name"].casefold() for item in store.knowledge_categories(org)):
                raise Issue(409,"分类在上传期间已创建，请选择已有分类后重新上传。","CATEGORY_CONFLICT")
            store.execute("INSERT INTO knowledge_categories VALUES(?,?,?,?)",org,category["id"],category["name"],category["group"])
        elif not store.knowledge_category(org,category['id']):
            raise Issue(409,'分类在上传期间已删除，请选择其他分类重新上传。','CATEGORY_CONFLICT')
        for identifier,payload in changed:
            store.execute("INSERT INTO knowledge VALUES(?,?,?,?,?)",org,identifier,payload["rev"],1,
                          store.seal({**payload,"updated":now()}))
            store.execute("DELETE FROM knowledge_removals WHERE org=? AND id=?",org,identifier)
            store.execute("""INSERT INTO vectors VALUES(?,?,?,?,?)
                ON CONFLICT(org,id,rev,model) DO UPDATE SET data=excluded.data""",
                org,identifier,payload["rev"],version,store.seal(index[identifier]))
            inserted += 1
        if changed or archived:
            store.audit(None,"knowledge.file_imported" if source_prefix else "knowledge.markdown_imported",filename,
                        {"sha256":digest_value,"collection":category["id"],"suppliers":len(suppliers),
                         "documents":inserted,"vectors":sum(len(parts) for parts in index.values()),
                         "split_method":split_method,"archived":archived},org=org)
    return {"status":"imported" if changed or archived else "unchanged","category":category,"suppliers":len(suppliers),
            "documents_inserted":inserted,"vectors":sum(len(parts) for parts in index.values()),"split_method":split_method}
