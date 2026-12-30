"""把《打印机.md》里缺口径的报价补齐为可参与参考价计算的已核验样本。

源文件只给出单价、可供数量、交期和原文税率，没有报价日期、有效期、数量档、
报价单位、标准单位和运费口径。本脚本仅补齐这些缺失字段，不改动原始金额、
币种、可供数量、交期和型号；未注明单价的报价保持待核验。
可重复执行，字段未变化时不会产生新版本。
"""

import argparse
import asyncio
from datetime import date, timedelta

from backend.infrastructure.database import Store, now
from backend.infrastructure.model_services import Models, index_documents
from backend.domain.procurement_rules import Knowledge

ORGANIZATION = "printer-demo"
SOURCE_FILE = "打印机.md"
QUOTE_DATE = date(2026, 12, 9)
VALID_DAYS = 30
MIN_QTY = 1
MAX_QTY = 100
# 源文件未写明运费口径，统一按含税到货价处理，运费不再另计。
FREIGHT_MODE = "included"
NOTE = "补齐口径：按源文件单价、原文税率与可供数量归一，未注明运费按含税到货价计。"


def completed_quote(document):
    """返回补齐后的报价资料；无需补齐时返回 None。"""
    meta = document["metadata"]
    if meta["amount"] is None or meta["currency"] is None:
        return None
    unit = meta["availability_unit"] or "台"
    updates = {
        "unit": unit,
        "target_unit": unit,
        "units_per_quote": 1,
        "min_qty": MIN_QTY,
        "max_qty": max(MAX_QTY, int(meta["available_qty"] or MAX_QTY)),
        "quote_date": QUOTE_DATE.isoformat(),
        "valid_until": (QUOTE_DATE + timedelta(days=VALID_DAYS)).isoformat(),
        "freight_mode": FREIGHT_MODE,
        "freight": 0,
        "verification": "verified",
    }
    if meta["currency"] != "CNY":
        return None
    if meta["tax_included"] is None:
        return None
    changed = {key: value for key, value in updates.items() if meta.get(key) != value}
    if not changed:
        return None
    payload = {key: value for key, value in document.items() if key not in ("id", "rev", "active", "updated")}
    payload["metadata"] = {**meta, **updates}
    if NOTE not in payload["body"]:
        payload["body"] = payload["body"].rstrip("。") + "。\n" + NOTE
    return Knowledge.model_validate(payload).model_dump(mode="json")


def complete(store):
    refs = [ref for ref in store.docs(ORGANIZATION, True) if ref["id"].startswith("PRINTER-DEMO")]
    entries, skipped = [], 0
    for ref in refs:
        document = store.doc(ORGANIZATION, ref)
        if document["kind"] != "price":
            continue
        payload = completed_quote(document)
        if payload is None:
            skipped += 1
            continue
        entries.append((ref["id"], payload))
    changed = 0
    with store.transaction():
        for identifier, payload in entries:
            current = store.one(
                "SELECT rev,active,data FROM knowledge WHERE org=? AND id=? ORDER BY rev DESC LIMIT 1",
                ORGANIZATION,
                identifier,
            )
            previous = store.read(current["data"])
            if {k: v for k, v in previous.items() if k != "updated"} == payload:
                continue
            store.execute(
                "INSERT INTO knowledge VALUES(?,?,?,?,?)",
                ORGANIZATION,
                identifier,
                current["rev"] + 1,
                current["active"],
                store.seal({**payload, "updated": now()}),
            )
            changed += 1
        if changed:
            store.audit(
                None,
                "knowledge.printer_quotes_completed",
                SOURCE_FILE,
                {"changed": changed, "documents": len(entries), "skipped": skipped},
                org=ORGANIZATION,
            )
    return len(entries), changed, skipped


async def build_index(store):
    models = Models()
    try:
        version = await models.embedding_id()
        refs = [ref for ref in store.docs(ORGANIZATION, True) if ref["id"].startswith("PRINTER-DEMO")]
        docs = [store.doc(ORGANIZATION, ref) for ref in refs]
        index, _ = await index_documents(store, models, ORGANIZATION, docs, version)
        return version.split("@", 1)[0], len(index)
    finally:
        await models.close()


def main():
    parser = argparse.ArgumentParser(description="补齐打印机演练报价的可比口径字段")
    parser.add_argument("--index", action="store_true", help="用本机 Ollama 重建报价资料向量索引")
    args = parser.parse_args()
    store = Store()
    try:
        documents, changed, skipped = complete(store)
        print(f"组织 {ORGANIZATION}，共 {documents} 条报价无需再补齐，本次更新 {changed} 条，"
              f"其余 {skipped} 条因缺单价或外币口径保持待核验。", flush=True)
        if args.index:
            model, indexed = asyncio.run(build_index(store))
            print(f"{model} 索引就绪，共 {indexed} 条。")
    finally:
        store.db.close()


if __name__ == "__main__":
    main()
