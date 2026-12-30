import hashlib
import json
import math
import os
from uuid import NAMESPACE_URL, uuid5

import httpx


class QdrantIssue(Exception):
    pass


def index_key(org, identifier, revision, model, parts):
    raw = json.dumps([org, identifier, revision, model, parts], ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


class QdrantVectors:
    def __init__(self):
        self.prefix = os.getenv("QDRANT_COLLECTION_PREFIX", "procurement")
        self.collections = set()
        self.synced = set()
        self.client = httpx.AsyncClient(
            base_url=os.getenv("QDRANT_URL", "http://127.0.0.1:6333"), trust_env=False,
            headers={"api-key": os.environ["QDRANT_API_KEY"]} if os.getenv("QDRANT_API_KEY") else {}, timeout=60)

    async def close(self):
        await self.client.aclose()

    def collection(self, model, dimension):
        return f"{self.prefix}_{hashlib.sha256(model.encode()).hexdigest()[:16]}_{dimension}"

    async def request(self, method, path, body=None, *, missing=False):
        try:
            response = await self.client.request(method, path, json=body)
            if missing and response.status_code == 404:
                return None
            response.raise_for_status()
            return response.json()["result"]
        except (httpx.HTTPError, ValueError, KeyError) as error:
            raise QdrantIssue("本地 Qdrant 请求失败，请检查服务后重试。") from error

    async def ensure_collection(self, model, dimension):
        collection = self.collection(model, dimension)
        if collection in self.collections:
            return collection
        path = f"/collections/{collection}"
        info = await self.request("GET", path, missing=True)
        if info is None:
            try:
                await self.request("PUT", path, {"vectors": {"size": dimension, "distance": "Cosine"}})
            except QdrantIssue:
                if await self.request("GET", path, missing=True) is None:
                    raise
            for field in ("org", "index_key"):
                await self.request("PUT", path+"/index?wait=true", {"field_name": field, "field_schema": "keyword"})
        else:
            config = info["config"]["params"]["vectors"]
            if config.get("size") != dimension or config.get("distance") != "Cosine":
                raise QdrantIssue("Qdrant 集合的维度或距离配置不匹配。")
        self.collections.add(collection)
        return collection

    def scope(self, org, key):
        return {"must": [{"key": "org", "match": {"value": org}},
                         {"key": "index_key", "match": {"value": key}}]}

    async def ensure_document(self, org, doc, model, parts):
        if not parts or not parts[0][2]:
            raise QdrantIssue("向量切片为空，不能建立索引。")
        dimension = len(parts[0][2])
        if any(len(part[2]) != dimension or not all(math.isfinite(value) for value in part[2]) for part in parts):
            raise QdrantIssue("向量维度或数值无效。")
        collection = await self.ensure_collection(model, dimension)
        key = index_key(org, doc["id"], doc["rev"], model, parts)
        identity = (collection, org, key)
        if identity in self.synced:
            return collection, key
        path = f"/collections/{collection}/points"
        count = await self.request("POST", path+"/count", {"filter": self.scope(org, key), "exact": True})
        if count["count"] != len(parts):
            for start in range(0, len(parts), 128):
                points = [{"id": str(uuid5(NAMESPACE_URL, key+":"+str(position))), "vector": part[2],
                           "payload": {"org": org, "index_key": key, "document_id": doc["id"],
                                       "revision": doc["rev"], "model": model, "position": position, "offset": part[0]}}
                          for position, part in enumerate(parts[start:start+128], start)]
                await self.request("PUT", path+"?wait=true", {"points": points})
            count = await self.request("POST", path+"/count", {"filter": self.scope(org, key), "exact": True})
            if count["count"] != len(parts):
                raise QdrantIssue("本地 Qdrant 索引不完整，请重试。")
        if len(self.synced) >= 8192:
            self.synced.clear()
        self.synced.add(identity)
        return collection, key

    async def best_chunks(self, org, docs, model, index, vector, cosine):
        collection = self.collection(model, len(vector))
        best = {}
        for start in range(0, len(docs), 24):
            batch = docs[start:start+24]
            searches = [{"query": vector, "filter": self.scope(org, index_key(org, doc["id"], doc["rev"], model, index[doc["id"]])),
                         "params": {"exact": True}, "limit": len(index[doc["id"]]), "with_payload": True}
                        for doc in batch]
            results = await self.request("POST", f"/collections/{collection}/points/query/batch", {"searches": searches})
            if len(results) != len(batch):
                raise QdrantIssue("本地 Qdrant 返回了不完整的检索结果。")
            for doc, result in zip(batch, results):
                parts = index[doc["id"]]
                points = result["points"]
                if len(points) != len(parts):
                    raise QdrantIssue("本地 Qdrant 切片缺失，请重新同步索引。")
                highest = max(point["score"] for point in points)
                candidates = [parts[point["payload"]["position"]] for point in points if point["score"] >= highest-0.00001]
                best[doc["id"]] = max((cosine(vector, part[2]), part[0], part[1]) for part in candidates)
        return best
