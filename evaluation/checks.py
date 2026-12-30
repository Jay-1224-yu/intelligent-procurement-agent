"""Compare reproducible quality measures only, never machine-specific latencies."""

import hashlib
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASELINE = HERE / "baseline.json"


def dataset_id(suite):
    # Hash the parsed data so platform line endings cannot change the ID.
    parsed = json.loads(
        (HERE / "datasets" / f"{suite}.json").read_text(encoding="utf-8-sig")
    )
    normalized = json.dumps(
        parsed,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(normalized.encode()).hexdigest()


def quality(name, result):
    if name == "rag":
        metrics = {}
        for variant in result["variants"]:
            metrics.update(
                {
                    f"{variant['name']}/{key}": variant[key]
                    for key in (
                        "recall_at_1",
                        "recall_at_3",
                        "recall_at_5",
                        "precision_at_5",
                        "mrr_at_5",
                        "evidence_recall_at_5",
                        "no_hit_accuracy",
                        "semantic_no_hit_accuracy",
                        "hard_no_hit_accuracy",
                    )
                }
            )
        return metrics
    if name == "agents":
        return {
            k: result["metrics"][k]
            for k in (
                "passed",
                "task_completion_rate",
                "field_accuracy",
                "amount_accuracy",
                "risk_recall",
                "risk_precision",
                "tool_success_rate",
                "citation_accuracy",
                "unsupported_rate",
                "state_accuracy",
                "clarification_accuracy",
                "blocking_accuracy",
            )
        }
    if name == "pricing":
        return {
            "accuracy": result["rules"]["accuracy"],
            "count_accuracy": result["count_accuracy"],
            "sample_accuracy": result["sample_accuracy"],
            "abstention_accuracy": result["rules"]["abstention_accuracy"],
        }
    raise ValueError(name)


def compare(report, baseline):
    if (
        report["profile"] != "offline"
        or baseline["profile"] != "offline"
        or baseline["schema"] != report["schema"]
    ):
        raise ValueError("基准版本或评测模式不一致。")
    issues = []
    for name, result in report["suites"].items():
        if report["dataset_ids"][name] != baseline["dataset_ids"][name]:
            issues.append(f"{name} 数据集已更改，请先复核标注和基准。")
            continue
        expected = baseline["quality"][name]
        actual = quality(name, result)
        if actual.keys() != expected.keys():
            issues.append(f"{name} 对照组或指标集合有变化。")
            continue
        for key, reference in expected.items():
            value = actual[key]
            if value is None or not math.isfinite(value):
                issues.append(f"{name}/{key} 缺少有效数值。")
                continue
            loss = value - reference if key == "unsupported_rate" else reference - value
            if loss > 1e-9:
                issues.append(f"{name}/{key} 基准 {reference:.5g}，本次 {value:.5g}。")
        if name == "rag":
            for variant in result["variants"]:
                if (
                    variant["forbidden_hits"]
                    or not variant["access_checks"]
                    or variant["access_checks_passed"] != variant["access_checks"]
                ):
                    issues.append(f"{variant['name']} 的资料权限检查未通过。")
        elif name == "pricing" and not result["passed"]:
            issues.append("金额、拒报或独立可比样本数与标注不一致。")
    return issues
