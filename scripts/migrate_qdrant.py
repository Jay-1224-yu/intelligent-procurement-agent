import argparse
import asyncio
import json
from pathlib import Path

from backend.infrastructure.database import Store
from backend.infrastructure.qdrant_vectors import QdrantVectors, index_key


async def migrate(store, vectors, *, verify_only=False):
    summary = {"records": 0, "chunks": 0, "collections": []}
    collections = set()
    cursor = None
    while True:
        if cursor is None:
            rows = store.many("SELECT org,id,rev,model,data FROM vectors ORDER BY org,id,rev,model LIMIT 100")
        else:
            rows = store.many("SELECT org,id,rev,model,data FROM vectors WHERE (org,id,rev,model)>(?,?,?,?) ORDER BY org,id,rev,model LIMIT 100", *cursor)
        if not rows:
            break
        for row in rows:
            parts = store.read(row["data"])
            doc = {"id": row["id"], "rev": row["rev"]}
            collection = vectors.collection(row["model"], len(parts[0][2]))
            if not verify_only:
                await vectors.ensure_document(row["org"], doc, row["model"], parts)
            key = index_key(row["org"], row["id"], row["rev"], row["model"], parts)
            points = []
            offset = None
            while True:
                body = {"filter": vectors.scope(row["org"], key), "limit": 128, "with_vector": True, "with_payload": True}
                if offset is not None:
                    body["offset"] = offset
                result = await vectors.request("POST", f"/collections/{collection}/points/scroll", body)
                points.extend(result["points"])
                offset = result["next_page_offset"]
                if offset is None:
                    break
            if len(points) != len(parts):
                raise ValueError("Qdrant 切片数量不一致")
            for point in points:
                position = point["payload"]["position"]
                expected = parts[position][2]
                norm = sum(value*value for value in expected)**.5 or 1
                if point["payload"]["offset"] != parts[position][0] or len(point["vector"]) != len(expected) or any(
                    abs(actual-value/norm) > 0.00001 for actual, value in zip(point["vector"], expected)
                ):
                    raise ValueError("Qdrant 向量内容校验失败")
            summary["records"] += 1
            summary["chunks"] += len(parts)
            collections.add(collection)
        last = rows[-1]
        cursor = tuple(last[field] for field in ("org", "id", "rev", "model"))
    summary["collections"] = sorted(collections)
    return summary


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    store, vectors = Store(), QdrantVectors()
    try:
        result = await migrate(store, vectors, verify_only=args.verify_only)
        report = json.dumps(result, ensure_ascii=False, indent=2)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(report, encoding="utf-8")
        print(report)
    finally:
        store.db.close()
        await vectors.close()


if __name__ == "__main__":
    asyncio.run(main())
