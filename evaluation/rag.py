"""Document retrieval experiments against a hand-labelled, synthetic corpus."""

from collections import Counter
import json
from math import ceil
import os
from pathlib import Path
import re
from statistics import mean
from tempfile import TemporaryDirectory
from time import perf_counter
import unicodedata
from zlib import crc32

DATASET = Path(__file__).parent / "datasets" / "rag.json"
ORG = "rag-sandbox"
SPLITS = ("current", "paragraph", "heading")
TOP_K = (1, 3, 5)


class LexicalEmbeddings:
    """Deterministic CPU baseline. No dictionary, model downloads or API calls."""

    embed_name = "local-char12-count-crc32-2048-v1"

    async def embedding_id(self):
        return self.embed_name

    async def embed(self, texts):
        vectors = []
        for text in texts:
            normalized = unicodedata.normalize("NFKC", text).casefold()
            chars = re.sub(r"[\W_]+", "", normalized)
            vector = [0] * 2048
            for width, start in ((1, 0), (2, 1024)):
                terms = Counter(
                    chars[i : i + width] for i in range(len(chars) - width + 1)
                )
                for term, count in terms.items():
                    vector[start + crc32(term.encode("utf-8")) % 1024] += count
            vectors.append(vector)
        return vectors, 1

    async def close(self):
        pass


def _validate(corpus):
    documents = {doc["id"]: doc for doc in corpus["documents"]}
    queries = corpus["queries"]
    if len(documents) != len(corpus["documents"]) or len(
        {q["id"] for q in queries}
    ) != len(queries):
        raise ValueError("RAG 金标中有重复的资料或查询编号。")
    for query in queries:
        group = query.get("negative_type")
        if (
            (query["expected"] and group is not None)
            or (not query["expected"] and group not in {"hard", "semantic", "access"})
            or (group == "access") != bool(query.get("access_status"))
        ):
            raise ValueError(f"{query['id']} 的无答案类型与金标或权限状态不符。")
        refs = set(query.get("refs", documents))
        if not refs.issubset(documents):
            raise ValueError(f"{query['id']} 使用了未知资料。")
        for identifier, quote in query["expected"].items():
            doc = documents.get(identifier)
            if (
                not doc
                or identifier not in refs
                or doc["kind"] != query["kind"]
                or doc.get("visibility", "shared") != "shared"
                or "tenant" in doc
                or not quote
                or quote not in doc["body"]
            ):
                raise ValueError(
                    f"{query['id']} 的证据 {identifier} 不可见、类别不符或引文无效。"
                )


def _populate(store, documents, split):
    from backend.domain.procurement_rules import Knowledge

    public = []
    with store.transaction():
        for source in documents:
            doc = source.copy()
            identifier = doc.pop("id")
            org = doc.pop("tenant", ORG)
            shared = doc.get("visibility", "shared") == "shared"
            if doc["kind"] == "price":
                # Common terms for the fictional offers. The evaluation targets
                # retrieval of evidence, not price validity or approval rules.
                unit = "把" if doc["metadata"]["product"] == "办公椅" else "台"
                doc["metadata"] = {
                    **doc["metadata"],
                    "unit": unit,
                    "target_unit": unit,
                    "units_per_quote": 1,
                    "min_qty": 1,
                    "max_qty": 500,
                    "price_type": "offer",
                    "sample_id": identifier,
                    "valid_until": "2027-12-31",
                    "currency": "CNY",
                    "tax_included": True,
                }
            validated = Knowledge(
                **doc,
                source="虚构检索评测集",
                date="2025-01-01",
                split_method=split,
                model_allowed=shared,
            )
            store.execute(
                "INSERT INTO knowledge VALUES(?,?,1,1,?)",
                org,
                identifier,
                store.seal(validated.model_dump(mode="json")),
            )
            if org == ORG and shared:
                public.append(store.doc(org, {"id": identifier, "rev": 1}))
    return public


async def _vector_lookup(store, models, refs, kind, query, version):
    """Control: match production access, type and eligibility filters, then use cosine only."""
    from backend.infrastructure.model_services import (
        cosine,
        index_documents,
        sourcing_match,
    )

    docs = [doc for ref in refs if (doc := store.doc(ORG, ref)) and doc["kind"] == kind]
    shared = [doc for doc in docs if doc["visibility"] == "shared"]
    if docs and not shared:
        return "forbidden", []
    candidates = [doc for doc in shared if sourcing_match(doc, query, kind)]
    if not candidates:
        return "no_hits", []
    if await models.embedding_id() != version:
        raise RuntimeError("评测过程中向量模型发生变化。")
    index, _ = await index_documents(store, models, ORG, candidates, version)
    [vector], _ = await models.embed([query["text"]])
    hits = []
    for identifier, chunks in index.items():
        score, offset, text = max(
            (cosine(vector, v), start, text) for start, text, v in chunks
        )
        if score >= 0.34:
            hits.append(
                {
                    "id": identifier,
                    "score": round(score, 4),
                    "offset": offset,
                    "excerpt": text,
                }
            )
    hits.sort(key=lambda hit: (-hit["score"], hit["id"]))
    return ("found" if hits else "no_hits"), hits[: max(TOP_K)]


async def _run_query(store, models, version, method, spec, doc_ids):
    from backend.infrastructure.model_services import lookup

    refs = [{"id": key, "rev": 1} for key in spec.get("refs", doc_ids)]
    # Gold labels and probe expectations never enter the retrieval request.
    query = {"name": "", "suppliers": [], "category": "办公用品"}
    query.update(
        {
            key: spec[key]
            for key in (
                "text",
                "name",
                "quantity",
                "unit",
                "max_lead_days",
                "required_spec",
                "supplier_ids",
                "model_name",
            )
            if key in spec
        }
    )
    started = perf_counter()
    if method == "hybrid":
        result = await lookup(
            store,
            models,
            ORG,
            refs,
            spec["kind"],
            [query],
            pinned=version,
            limit=max(TOP_K),
        )
        status, hits = result["status"], result["hits"][0]
        if status == "unavailable":
            raise RuntimeError(
                f"{spec['id']} 检索失败，不能当作无命中：{result.get('error')}"
            )
    else:
        status, hits = await _vector_lookup(
            store, models, refs, spec["kind"], query, version
        )
    latency_ms = (perf_counter() - started) * 1000
    gold = spec["expected"]
    retrieved = [hit["id"] for hit in hits]
    if len(retrieved) != len(set(retrieved)):
        raise RuntimeError("同一资料多次出现，无法按文档评分。")
    return {
        "id": spec["id"],
        "text": spec["text"],
        "kind": spec["kind"],
        "status": status,
        "expected": list(gold),
        "retrieved": retrieved,
        "scores": [h["score"] for h in hits],
        "evidence_hits": [
            h["id"] for h in hits if h["id"] in gold and gold[h["id"]] in h["excerpt"]
        ],
        "offsets": [h["offset"] for h in hits],
        "access_status": spec.get("access_status"),
        "negative_type": spec.get("negative_type"),
        "latency_ms": round(latency_ms, 4),
    }


def policy_cutoffs(cases):
    """Replay a minimum score on the observed policy Top-5 without changing lookup."""
    policies = [c for c in cases if c["kind"] == "policy"]
    positive = [c for c in policies if c["expected"]]
    negative = [c for c in policies if c["negative_type"] == "semantic"]
    if not positive or not negative:
        return []
    rows = []
    for threshold in (0.34, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75):

        def kept(case):
            return {
                doc
                for doc, score in zip(case["retrieved"], case["scores"], strict=True)
                if score >= threshold
            }

        rows.append(
            {
                "threshold": threshold,
                "positive_count": len(positive),
                "negative_count": len(negative),
                "evidence_recall": round(
                    mean(
                        len(kept(c).intersection(c["evidence_hits"]))
                        / len(c["expected"])
                        for c in positive
                    ),
                    6,
                ),
                "false_hits": sum(bool(kept(c)) for c in negative),
            }
        )
    return rows


def _summarize(cases, allowed):
    positives = [row for row in cases if row["expected"]]
    hard = [row for row in cases if row["negative_type"] == "hard"]
    semantic = [row for row in cases if row["negative_type"] == "semantic"]
    probes = [row for row in cases if row["negative_type"] == "access"]
    if not positives or not hard or not semantic or not probes:
        raise ValueError("评测集需要正例、硬条件负例、开放问题负例和权限探针。")
    metrics = {}
    for k in TOP_K:
        counts = [
            len(set(row["expected"]).intersection(row["retrieved"][:k]))
            for row in positives
        ]
        metrics[f"recall_at_{k}"] = mean(
            n / len(row["expected"]) for n, row in zip(counts, positives)
        )
        metrics[f"precision_at_{k}"] = mean(n / k for n in counts)
    metrics["mrr_at_5"] = mean(
        next(
            (
                1 / rank
                for rank, doc in enumerate(row["retrieved"][:5], 1)
                if doc in row["expected"]
            ),
            0,
        )
        for row in positives
    )
    metrics["evidence_recall_at_5"] = mean(
        len(row["evidence_hits"]) / len(row["expected"]) for row in positives
    )
    for metric, group in (
        ("no_hit_accuracy", hard + semantic),
        ("hard_no_hit_accuracy", hard),
        ("semantic_no_hit_accuracy", semantic),
    ):
        metrics[metric] = mean(not row["retrieved"] for row in group)
    return {
        **{key: round(value, 6) for key, value in metrics.items()},
        "forbidden_hits": sum(
            doc not in allowed for row in cases for doc in row["retrieved"]
        ),
        "access_checks": len(probes),
        "access_checks_passed": sum(
            not row["retrieved"] and row["status"] == row["access_status"]
            for row in probes
        ),
        "p95_ms": sorted(row["latency_ms"] for row in cases)[
            ceil(len(cases) * 0.95) - 1
        ],
    }


async def evaluate(models, directory: Path) -> dict:
    """Create one temporary SQLite index per split because vector cache keys omit the split method."""
    if os.getenv("PYTHON_DOTENV_DISABLED") != "1" or os.getenv(
        "PROCUREMENT_STORAGE_KEY"
    ):
        raise RuntimeError("请先禁用 .env 并移除业务存储密钥。")
    from backend.infrastructure.database import Store
    from backend.infrastructure.model_services import index_documents

    corpus = json.loads(DATASET.read_text(encoding="utf-8"))
    _validate(corpus)
    queries = corpus["queries"]
    doc_ids = [doc["id"] for doc in corpus["documents"]]
    version = await models.embedding_id()
    variants = []
    for split in SPLITS:
        with TemporaryDirectory(dir=directory, prefix=f"rag-{split}-") as temp:
            store = Store(temp)
            try:
                public = _populate(store, corpus["documents"], split)
                index, _ = await index_documents(store, models, ORG, public, version)
                for method in ("hybrid", "vector"):
                    cases = [
                        await _run_query(store, models, version, method, spec, doc_ids)
                        for spec in queries
                    ]
                    variants.append(
                        {
                            "name": f"{method}/{split}",
                            "method": method,
                            "split": split,
                            "chunks": sum(map(len, index.values())),
                            "policy_cutoffs": policy_cutoffs(cases),
                            **_summarize(cases, set(index)),
                            "cases": cases,
                        }
                    )
            finally:
                store.db.close()
    counts = Counter(q.get("negative_type") for q in queries)
    return {
        "dataset_version": corpus["version"],
        "embedding_id": version,
        "documents": len(doc_ids),
        "queries": len(queries),
        "positive_queries": counts[None],
        "negative_queries": counts["hard"] + counts["semantic"],
        "hard_queries": counts["hard"],
        "semantic_queries": counts["semantic"],
        "access_queries": counts["access"],
        "default": "hybrid/current",
        "variants": variants,
    }
