import argparse
import asyncio
import re
from datetime import datetime
from pathlib import Path

from backend.infrastructure.database import Store, digest, now
from backend.infrastructure.model_services import Models, index_documents
from backend.domain.procurement_rules import Knowledge, supplier_risk_fields
from backend.services.workflow import BUSINESS_TZ

ORGANIZATION = "printer-demo"
HEADER = re.compile(r"^##\s+(DEMO\d{3})\s+(.+?)\s*$")
PRICE = re.compile(r"单价：(\d+(?:\.\d+)?)(?:元（人民币CNY，含(\d+(?:\.\d+)?)%增值税）| (USD)（税运口径待核验）)")


def field(lines, label):
    value = next(((position, line) for position, line in lines if line.startswith(label + "：")), None)
    if not value:
        raise ValueError(f"缺少 {label} 字段")
    return value


def import_entries(path):
    raw = path.read_text(encoding="utf-8-sig")
    lines = raw.splitlines()
    headings = [(i, match) for i, line in enumerate(lines) if (match := HEADER.fullmatch(line))]
    if "本资料全部为虚构测试数据。" not in lines or len(headings) != 100 or len({m[1] for _, m in headings}) != 100:
        raise ValueError("源文件须包含虚构数据声明和 100 个不同的 DEMO 供应商标题")
    recorded = datetime.now(BUSINESS_TZ).date().isoformat()
    for j, (start, heading) in enumerate(headings):
        stop = headings[j+1][0] if j+1 < len(headings) else len(lines)
        section = [(i+1, lines[i].rstrip()) for i in range(start+1, stop) if lines[i].strip()]
        entity, supplier = heading.groups()
        _, category_line = field(section, "供货品类")
        category_match = re.fullmatch(r"供货品类：DEMO百家(.+?)；推荐型号：([A-Za-z0-9-]+)。", category_line)
        if not category_match:
            raise ValueError(f"{entity} 品类或型号格式无法识别")
        category, model = category_match.groups()
        _, spec_line = field(section, "产品规格")
        spec = spec_line.split("：", 1)[1].rstrip("。")
        price_pos, price_line = field(section, "报价详情")
        price_text = price_line.removeprefix("报价详情：").rstrip("。")
        price_match = PRICE.fullmatch(price_text)
        if not price_match and price_text != "单价：待核验":
            raise ValueError(f"{entity} 报价格式无法识别")
        qty_pos, delivery = field(section, "可供数量")
        supply_match = re.fullmatch(r"可供数量：(?:(\d+)(台|套)|未注明)。交货期：(?:(\d+)个工作日|交期待确认)。质保：.+", delivery)
        if not supply_match:
            raise ValueError(f"{entity} 可供数量或交期格式无法识别")
        qty, unit, lead = supply_match.groups()
        common = {
            "entity_id":entity, "name":supplier, "model_name":model,
            "available_qty":float(qty) if qty else None, "availability_unit":unit or "",
            "lead_time_days":int(lead) if lead else None,
        }
        base = {"tags":f"演练，{category}，{model}，{entity}", "date":recorded, "collection":"office-printers",
                "visibility":"shared", "model_allowed":False}
        evidence_title = f"{path.name} · {entity}"
        supplier_body = "\n".join(line for i,line in section if i != price_pos)
        risk_details = supplier_risk_fields(supplier_body, {})
        supplier_doc = Knowledge.model_validate({**base,"kind":"supplier","title":f"{entity} {supplier}",
            "source":f"{evidence_title} · 第 {start+1}–{section[-1][0]} 行",
            "body":supplier_body,"metadata":{
                **common,"products":category,"capability":spec,"registry":"unknown","qualification":"unknown",
                "delivery":"pending", **risk_details,
            }})
        amount = float(price_match[1]) if price_match else None
        currency = (price_match[3] or "CNY") if price_match else None
        quote_doc = Knowledge.model_validate({**base,"kind":"price","title":f"{entity} {model} · 演练报价",
            "source":f"{evidence_title} · 报价第 {price_pos} 行，供货第 {qty_pos} 行",
            "body":"\n".join([f"供应商名称：{entity} {supplier}",category_line,spec_line,price_line,delivery]),
            "metadata":{**common,"sample_id":f"{entity}-{model}","price_type":"offer","product":category,"spec":spec,
                        "amount":amount,"currency":currency,"tax_included":True if price_match and price_match[2] else None,
                        "stated_tax_rate":float(price_match[2])/100 if price_match and price_match[2] else None,
                        "freight_mode":"unknown","verification":"pending", "payment_terms":risk_details["payment_terms"]}})
        yield f"PRINTER-{entity}-SUP", supplier_doc.model_dump(mode="json")
        yield f"PRINTER-{entity}-PRICE", quote_doc.model_dump(mode="json")


def import_documents(store, path):
    entries = list(import_entries(path))
    fingerprint = digest(path.read_text(encoding="utf-8-sig"))
    changed = 0
    with store.transaction():
        previous_imports = store.many("SELECT data FROM audit WHERE org=? AND action=?", ORGANIZATION, "knowledge.printer_demo_imported")
        if any(store.read(row["data"])["sha256"] == fingerprint for row in previous_imports):
            return len(entries), 0
        for identifier, payload in entries:
            current = store.one("SELECT rev,active,data FROM knowledge WHERE org=? AND id=? ORDER BY rev DESC LIMIT 1",
                                ORGANIZATION,identifier)
            if current:
                previous = store.read(current["data"])
                if payload["kind"] == "supplier" and previous["metadata"]["name"] == payload["metadata"]["name"]:
                    payload["metadata"]["background_snapshot"] = previous["metadata"].get("background_snapshot")
                old = {k:v for k,v in previous.items() if k!="updated"}
                old.setdefault("collection", "office-printers")
                payload["collection"] = old["collection"]
                payload["date"] = old["date"]
                if payload == old:
                    continue
                rev = current["rev"] + 1
            else:
                rev = 1
            active = current["active"] if current else 1
            store.execute("INSERT INTO knowledge VALUES(?,?,?,?,?)",ORGANIZATION,identifier,rev,active,
                          store.seal({**payload,"updated":now()}))
            changed += 1
        if changed:
            store.audit(None,"knowledge.printer_demo_imported",path.name,
                        {"changed":changed,"documents":len(entries),"sha256":fingerprint},org=ORGANIZATION)
    return len(entries), changed


async def build_index(store):
    models = Models()
    try:
        version = await models.embedding_id()
        refs = store.docs(ORGANIZATION, True)
        docs = [store.doc(ORGANIZATION,r) for r in refs if r["id"].startswith("PRINTER-DEMO")]
        index, _ = await index_documents(store,models,ORGANIZATION,docs,version)
        return version.split("@",1)[0], len(index)
    finally:
        await models.close()


def main():
    parser = argparse.ArgumentParser(description="导入打印机 Markdown 演练资料到 printer-demo 组织")
    parser.add_argument("source", type=Path)
    parser.add_argument("--index", action="store_true", help="用本机 Ollama 构建当前版本向量索引")
    args = parser.parse_args()
    store = Store()
    try:
        documents, changed = import_documents(store,args.source)
        print(f"组织 {ORGANIZATION}，共 {documents} 条，新增或更新 {changed} 条。", flush=True)
        if args.index:
            model, indexed = asyncio.run(build_index(store))
            print(f"{model} 索引就绪，共 {indexed} 条。")
    finally:
        store.db.close()


if __name__=="__main__":
    main()
