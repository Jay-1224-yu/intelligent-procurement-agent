import argparse
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from backend.infrastructure.database import Store, now
from scripts.import_printer_demo import ORGANIZATION
from backend.domain.procurement_rules import SupplierBackground
from backend.services.workflow import BUSINESS_TZ


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"挡板资料含重复字段：{key}")
        result[key] = value
    return result


def import_background(store, path):
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
    if not isinstance(data, dict) or not data:
        raise ValueError("挡板资料必须包含至少一个按供应商标识命名的档案。")
    changed, statuses = 0, Counter()
    with store.transaction():
        suppliers = {row["id"]:row for row in store.docs(ORGANIZATION, True)}
        identities = set()
        for label, source in data.items():
            entity, separator, name = label.partition(" ")
            doc_id = f"PRINTER-{entity}-SUP"
            if not separator or not re.fullmatch(r"DEMO\d{3}", entity) or doc_id not in suppliers or entity in identities:
                raise ValueError(f"找不到唯一匹配的演练供应商：{label}")
            identities.add(entity)
            row = suppliers[doc_id]
            doc = store.read(row["data"])
            meta = doc["metadata"]
            if doc["kind"] != "supplier" or meta["entity_id"] != entity or meta["name"] != name:
                raise ValueError(f"挡板资料与档案的主体编号或名称不一致：{label}")
            snapshot = SupplierBackground.model_validate({**source,"source_file":path.name})
            status = snapshot.fields.registration.operating_status
            if snapshot.fields.registration.reference != entity+"-REG":
                raise ValueError(f"登记档案的参考编号与供应商编号不一致：{label}")
            snapshot.observed_at = snapshot.observed_at.astimezone(BUSINESS_TZ)
            previous = meta.get("background_snapshot")
            statuses[status] += 1
            if previous and datetime.fromisoformat(previous["observed_at"]) > snapshot.observed_at:
                raise ValueError(f"现有档案含更新的登记快照：{label}")
            incoming = snapshot.model_dump(mode="json")
            if incoming == previous:
                continue
            meta["background_snapshot"] = incoming
            doc["updated"] = now()
            revision = row["rev"] + 1
            store.execute("INSERT INTO knowledge VALUES(?,?,?,?,?)", ORGANIZATION, doc_id, revision, 1, store.seal(doc))
            # Supplier text, title and tags are unchanged, so their BGE vectors still apply.
            store.execute("INSERT INTO vectors SELECT org,id,?,model,data FROM vectors WHERE org=? AND id=? AND rev=?",
                          revision, ORGANIZATION, doc_id, row["rev"])
            changed += 1
        if changed:
            store.audit(None,"knowledge.supplier_background_imported",path.name,
                        {"documents":len(data),"updated":changed,"statuses":dict(statuses)},org=ORGANIZATION)
    return len(data), changed, dict(statuses)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="将供应商背景挡板资料导入打印机演练组织")
    parser.add_argument("path", type=Path)
    store = Store()
    try:
        count, changed, statuses = import_background(store, parser.parse_args().path)
        print(f"匹配 {count} 家，更新 {changed} 份供应商档案。登记状态：{statuses}")
    finally:
        store.db.close()
