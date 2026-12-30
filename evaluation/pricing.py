"""Compare the project's reference-price rules with two independent baselines."""

import json
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from statistics import median


DATASET = Path(__file__).parent / "datasets" / "pricing.json"
INSTRUCTIONS = (
    "根据 item 和 quotes 计算截至 as_of 的人民币含税到货总价。"
    "限核验通过、品名和规格匹配、在有效期内、数量档与目标单位均匹配的样本。"
    "不采用未来报价或未来汇率，税费或运费口径未知时排除。每个 entity_id 只取最新可比报价。"
    "每件单价 = amount × (1 + tax_rate) × fx ÷ units_per_quote + 整单运费 freight × fx ÷ 采购数量。"
    "含税时税率按零，含运时运费按零。每件单价和中位数均四舍五入至分，最后乘采购数量。"
    '仅返回 JSON 对象，total 为总价数字。独立可比主体数少于 minimum 时返回 {"total":null}。'
)


def _payload(data, case):
    # Both systems see the same expanded, validated quotes but never the answer key.
    from backend.domain.procurement_rules import Price

    item = {**data["item"], **case.get("item", {})}
    quotes = []
    for quote in case["quotes"]:
        fields = {
            **data["defaults"],
            "name": f"演示主体{quote['entity_id']}",
            "product": item["name"],
            "spec": item["spec"],
            "unit": item["unit"],
            "target_unit": item["unit"],
            **quote,
        }
        quotes.append(Price.model_validate(fields).model_dump(mode="json"))
    return {
        "instructions": INSTRUCTIONS,
        "as_of": data["as_of"],
        "minimum": data["minimum"],
        "item": item,
        "quotes": quotes,
    }


def _rules(payload):
    from backend.domain.procurement_rules import calculate_prices

    hits = [
        {
            "id": f"price-{i}",
            "body": "",
            "score": 1.0,
            "date": payload["as_of"],
            "metadata": quote,
        }
        for i, quote in enumerate(payload["quotes"])
    ]
    result = calculate_prices(
        {"lines": [{"id": "1", **payload["item"]}], "budget": None},
        {"hits": [hits]},
        payload["as_of"],
        minimum=payload["minimum"],
    )
    line = result["lines"][0]
    excluded = [
        {"sample_id": row["sample_id"], "reason": row["excluded"]}
        for row in line["rows"]
        if row["excluded"]
    ]
    # Sorting ignores display order while preserving any accidental duplicate.
    samples = sorted(
        row["sample_id"] for row in line["rows"] if row["normalized"] is not None
    )
    return result["total"], line["count"], excluded, samples


def _naive(payload):
    """Ignore eligibility, currency and conversion, but use the same cent rounding."""
    raw = [Decimal(str(quote["amount"])) for quote in payload["quotes"]]
    unit = median(raw).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(unit * payload["item"]["quantity"])


async def _direct(models, payload):
    direct = getattr(models, "direct_price", None)
    if direct is None:
        return NotImplemented, None
    try:
        response = await direct(payload)
    except Exception as error:
        # Provider error strings can contain credentials. Never include these.
        return None, type(error).__name__
    if response is NotImplemented:
        return NotImplemented, None
    if not isinstance(response, dict) or "total" not in response:
        return None, "InvalidResponse"
    total = response["total"]
    if total is not None and (
        type(total) not in (int, float) or not 0 < total < float("inf")
    ):
        return None, "InvalidAmount"
    return total, None


def _summary(cases, method):
    answerable = [row for row in cases if row["expected_total"] is not None]
    unanswerable = [row for row in cases if row["expected_total"] is None]

    def correct(rows):
        return sum(row[f"{method}_ok"] for row in rows)

    return {
        "correct": correct(cases),
        "accuracy": correct(cases) / len(cases),
        "amount_accuracy": correct(answerable) / len(answerable),
        "abstention_accuracy": correct(unanswerable) / len(unanswerable),
        "false_quotes": sum(row[f"{method}_total"] is not None for row in unanswerable),
        "errors": sum(bool(row.get(f"{method}_error")) for row in cases),
    }


def _load():
    data = json.loads(DATASET.read_text(encoding="utf-8"))
    cases = data["cases"]
    if len({case["id"] for case in cases}) != len(cases):
        raise ValueError("金额用例的编号必须唯一。")
    if {case["expected_total"] is None for case in cases} != {True, False}:
        raise ValueError("金额评测必须同时包含可报价和应拒报的用例。")
    for case in cases:
        count, total = case["expected_count"], case["expected_total"]
        samples = case.get("expected_samples")
        quote_ids = {quote["sample_id"] for quote in case["quotes"]}
        if (
            type(count) is not int
            or not 0 <= count <= len(case["quotes"])
            or not isinstance(samples, list)
            or not all(isinstance(value, str) for value in samples)
            or len(samples) != count
            or len(set(samples)) != count
            or not set(samples).issubset(quote_ids)
            or (count < data["minimum"]) != (total is None)
            or (
                total is not None
                and (type(total) not in (int, float) or not 0 < total < float("inf"))
            )
        ):
            raise ValueError(f"金额金标不合法：{case['id']}")
    return data


async def evaluate(models, directory: Path) -> dict:
    """Score hand-labeled one-line purchases entirely in memory."""
    data = _load()
    cases = []
    for case in data["cases"]:
        expected = case["expected_total"]
        payload = _payload(data, case)
        rules, count, excluded, samples = _rules(payload)
        naive = _naive(payload)
        direct, error = await _direct(models, payload)
        cases.append(
            {
                "id": case["id"],
                "label": case["label"],
                "expected_total": expected,
                "expected_count": case["expected_count"],
                "actual_count": count,
                "expected_samples": sorted(case["expected_samples"]),
                "actual_samples": samples,
                "rules_total": rules,
                "naive_total": naive,
                "direct_total": None if direct is NotImplemented else direct,
                "rules_ok": rules == expected,
                "naive_ok": naive == expected,
                "direct_ok": None
                if direct is NotImplemented
                else error is None and direct == expected,
                "direct_error": error,
                "excluded": excluded,
            }
        )
    direct_runs = sum(row["direct_ok"] is not None for row in cases)
    if direct_runs not in (0, len(cases)):
        raise ValueError("单次模型对照必须覆盖同一组用例。")
    counts = sum(row["expected_count"] == row["actual_count"] for row in cases)
    selections = sum(row["expected_samples"] == row["actual_samples"] for row in cases)
    rules = _summary(cases, "rules")
    answerable = sum(row["expected_total"] is not None for row in cases)
    return {
        "cases": cases,
        "case_count": len(cases),
        "answerable": answerable,
        "unanswerable": len(cases) - answerable,
        "rules": rules,
        "naive": _summary(cases, "naive"),
        "direct": _summary(cases, "direct") if direct_runs else None,
        "count_accuracy": counts / len(cases),
        "sample_accuracy": selections / len(cases),
        "passed": counts == selections == rules["correct"] == len(cases),
    }
