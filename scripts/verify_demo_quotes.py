import argparse
from collections import Counter
from datetime import date, timedelta

from backend.infrastructure.database import Store, now
from backend.domain.procurement_rules import Knowledge

ORGANIZATION = "printer-demo"
COLLECTIONS = ("office-printers", "office-notebooks")
VALID_DAYS = 30
FREIGHT_MODE = "included"


def set_exchange_rate(store, rate, effective, *, dry_run=False):
    changed = 0
    with store.transaction():
        for collection in COLLECTIONS:
            for ref in store.knowledge_refs(ORGANIZATION, collection):
                document = store.doc(ORGANIZATION, ref)
                meta = document["metadata"]
                if (document["kind"] != "price" or document["collection"] != collection
                        or meta.get("currency") != "USD"):
                    continue
                updates = {"fx":rate, "fx_date":effective.isoformat(),
                           "fx_source":f"用户确认：1 USD = {rate:g} CNY"}
                if all(meta.get(key) == value for key, value in updates.items()):
                    continue
                changed += 1
                if dry_run:
                    continue
                payload = {key: value for key, value in document.items()
                           if key not in ("id", "rev", "active", "updated")}
                payload["metadata"] = {**meta, **updates}
                validated = Knowledge.model_validate(payload).model_dump(mode="json")
                revision = ref["rev"] + 1
                store.execute("INSERT INTO knowledge VALUES(?,?,?,?,?)",
                              ORGANIZATION, ref["id"], revision, int(document["active"]),
                              store.seal({**validated, "updated": now()}))
                store.execute("""INSERT OR IGNORE INTO vectors(org,id,rev,model,data)
                    SELECT org,id,?,model,data FROM vectors WHERE org=? AND id=? AND rev=?""",
                              revision, ORGANIZATION, ref["id"], ref["rev"])
                store.audit(None, "knowledge.quote_fx_updated", ref["id"],
                            {"collection":collection, "rate":rate, "date":effective.isoformat()},
                            org=ORGANIZATION)
        if changed and not dry_run:
            store.audit(None, "knowledge.quote_fx_batch_updated", "demo-quotes",
                        {"changed":changed, "rate":rate, "date":effective.isoformat()},
                        org=ORGANIZATION)
    return changed


def verified_payload(document):
    meta = document["metadata"]
    amount = meta.get("amount")
    currency = meta.get("currency")
    available = meta.get("available_qty")
    unit = meta.get("availability_unit")
    if meta.get("verification") == "verified":
        return None, "already_verified"
    if amount is None or amount <= 0:
        return None, "missing_amount"
    if currency != "CNY" and any(meta.get(key) in (None, "") for key in ("fx","fx_date","fx_source")):
        return None, "foreign_currency_needs_exchange_rate"
    if meta.get("tax_included") is None:
        return None, "unknown_tax_scope"
    if available is None or available <= 0:
        return None, "missing_available_quantity"
    if not unit:
        return None, "missing_quantity_unit"

    quote_date = date.fromisoformat(document["date"])
    updates = {
        "unit": unit,
        "target_unit": unit,
        "units_per_quote": 1,
        "min_qty": 1,
        "max_qty": float(available),
        "quote_date": quote_date.isoformat(),
        "valid_until": (quote_date + timedelta(days=VALID_DAYS)).isoformat(),
        "freight_mode": FREIGHT_MODE,
        "freight": 0,
        "verification": "verified",
    }
    payload = {key: value for key, value in document.items() if key not in ("id", "rev", "active", "updated")}
    payload["metadata"] = {**meta, **updates}
    return Knowledge.model_validate(payload).model_dump(mode="json"), ""


def verify(store, *, dry_run=False):
    changed, skipped = 0, Counter()
    with store.transaction():
        for collection in COLLECTIONS:
            for ref in store.knowledge_refs(ORGANIZATION, collection):
                document = store.doc(ORGANIZATION, ref)
                if document["kind"] != "price" or document["collection"] != collection:
                    continue
                payload, reason = verified_payload(document)
                if payload is None:
                    if reason != "already_verified":
                        skipped[reason] += 1
                    continue
                changed += 1
                if dry_run:
                    continue
                revision = ref["rev"] + 1
                store.execute("INSERT INTO knowledge VALUES(?,?,?,?,?)",
                              ORGANIZATION, ref["id"], revision, int(document["active"]),
                              store.seal({**payload, "updated": now()}))
                store.execute("""INSERT OR IGNORE INTO vectors(org,id,rev,model,data)
                    SELECT org,id,?,model,data FROM vectors WHERE org=? AND id=? AND rev=?""",
                              revision, ORGANIZATION, ref["id"], ref["rev"])
                store.audit(None, "knowledge.quote_verified", ref["id"],
                            {"collection": collection, "from":ref["rev"], "to":revision}, org=ORGANIZATION)
        if changed and not dry_run:
            store.audit(None, "knowledge.quotes_batch_verified", "demo-quotes",
                        {"changed": changed, "skipped": dict(skipped)}, org=ORGANIZATION)
    return changed, dict(skipped)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="批量核验打印机和笔记本电脑演练报价")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--usd-cny", type=float)
    parser.add_argument("--fx-date", default="2026-12-09")
    args = parser.parse_args()
    store = Store()
    try:
        if args.usd_cny is not None:
            if args.usd_cny <= 0:
                raise SystemExit("USD/CNY 汇率必须大于 0")
            fx_changed = set_exchange_rate(store, args.usd_cny, date.fromisoformat(args.fx_date),
                                           dry_run=args.dry_run)
            action = "可更新" if args.dry_run else "已更新"
            print(f"{action} {fx_changed} 条美元报价汇率为 1 USD = {args.usd_cny:g} CNY")
        changed, skipped = verify(store, dry_run=args.dry_run)
        action = "可核验" if args.dry_run else "已核验"
        print(f"{action} {changed} 条报价。保留待核验：{skipped}")
    finally:
        store.db.close()
