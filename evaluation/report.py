"""Reader-facing Markdown, generated from exactly the same scores as results.json."""


def pct(n):
    return "—" if n is None else f"{n:.2%}"


def pair(counts):
    return f"{counts[0]}/{counts[1]}"


def money(value):
    return "拒报" if value is None else f"{value:,.2f}"


def default_variant(rag):
    return next(row for row in rag["variants"] if row["name"] == rag["default"])


def summary(report):
    suites = report["suites"]
    if "rag" in suites:
        row = default_variant(suites["rag"])
        yield (
            f"检索 · 默认混合检索的 Recall@5 为 {pct(row['recall_at_5'])}，"
            f"证据片段召回率为 {pct(row['evidence_recall_at_5'])}，"
            f"无答案时返回空结果的比例为 {pct(row['no_hit_accuracy'])}。"
        )
    if "agents" in suites:
        m = suites["agents"]["metrics"]
        yield (
            f"采购流程 · {m['passed']}/{m['cases']} 个案例通过全部检查，"
            f"字段正确率 {pct(m['field_accuracy'])}，风险召回率 {pct(m['risk_recall'])}。"
        )
    if "pricing" in suites:
        p = suites["pricing"]
        yield (
            f"金额 · 业务规则答对 {p['rules']['correct']}/{p['case_count']}，"
            f"未筛选中位数答对 {p['naive']['correct']}/{p['case_count']}。"
        )


def table(header, rows):
    def line(cells):
        return (
            "| "
            + " | ".join(str(c).replace("|", r"\|").replace("\n", " ") for c in cells)
            + " |"
        )

    yield line(header)
    yield line(["---"] * len(header))
    for row in rows:
        yield line(row)
    yield ""


def rag_section(data):
    yield "## 检索与证据定位\n"
    yield (
        f"共 {data['documents']} 份合成资料，{data['positive_queries']} 道有答案的查询、"
        f"{data['negative_queries']} 道业务无答案查询和 {data['access_queries']} 道权限检查。"
        f"嵌入版本为 {data['embedding_id']}。\n"
    )
    yield from table(
        [
            "检索 / 分块",
            "片段数",
            "Recall@5",
            "Precision@5",
            "MRR@5",
            "证据召回@5",
            "正确空返回",
            "越权命中",
            "P95 毫秒",
        ],
        (
            [
                v["name"],
                v["chunks"],
                pct(v["recall_at_5"]),
                pct(v["precision_at_5"]),
                f"{v['mrr_at_5']:.4f}",
                pct(v["evidence_recall_at_5"]),
                pct(v["no_hit_accuracy"]),
                v["forbidden_hits"],
                f"{v['p95_ms']:.2f}",
            ]
            for v in data["variants"]
        ),
    )
    yield (
        "hybrid 使用原有的混合排序，vector 仅按向量相似度排序。两者都保留权限和结构化约束。"
        "current、paragraph、heading 分别表示固定长度、按段落、按标题。计时不含索引预热。\n"
    )
    yield "### 取回多少份资料\n"
    yield from table(
        ["组别", "R@1", "R@3", "R@5", "P@1", "P@3", "P@5", "权限用例"],
        (
            [
                v["name"],
                *[
                    pct(v[f"{measure}_at_{k}"])
                    for measure in ("recall", "precision")
                    for k in (1, 3, 5)
                ],
                f"{v['access_checks_passed']}/{v['access_checks']}",
            ]
            for v in data["variants"]
        ),
    )
    ceiling = sum(
        min(5, len(c["expected"])) for c in default_variant(data)["cases"]
    ) / (5 * data["positive_queries"])
    yield (
        "R 表示按查询平均的文档召回率，P 以固定的 K 为分母。正例经常只有一份目标资料，"
        f"本组数据的 P@5 理论上限为 {pct(ceiling)}。无答案及权限检查另计。\n"
    )
    yield from table(
        [
            "组别",
            f"条件不满足时正确返回空（{data['hard_queries']} 例）",
            f"语料无答案时正确返回空（{data['semantic_queries']} 例）",
        ],
        (
            [
                v["name"],
                pct(v["hard_no_hit_accuracy"]),
                pct(v["semantic_no_hit_accuracy"]),
            ]
            for v in data["variants"]
        ),
    )
    cutoffs = default_variant(data)["policy_cutoffs"]
    if cutoffs:
        yield "### 制度类问题的相似度门槛实验\n"
        yield (
            "在默认配置返回的前五份资料中，移除相似度低于门槛的结果。此实验不改工作台，也不重新排序。"
            "正例核验原文片段，无答案问题只要仍有一份资料就计为误报。\n"
        )
        yield from table(
            [
                "保留分数下限",
                f"证据召回（{cutoffs[0]['positive_count']} 道）",
                f"无答案误报数（共 {cutoffs[0]['negative_count']} 道）",
            ],
            (
                [
                    f"{row['threshold']:.2f}",
                    pct(row["evidence_recall"]),
                    row["false_hits"],
                ]
                for row in cutoffs
            ),
        )
    yield "### 默认配置需要复核的查询\n"
    rows = []
    for case in default_variant(data)["cases"]:
        missing = set(case["expected"]) - set(case["retrieved"])
        fragment = set(case["expected"]).intersection(case["retrieved"]) - set(
            case["evidence_hits"]
        )
        notes = []
        if missing:
            notes.append("漏检 " + "、".join(sorted(missing)))
        if fragment:
            notes.append("片段缺少标注原文 " + "、".join(sorted(fragment)))
        if not case["expected"] and case["retrieved"]:
            notes.append("应返回空结果")
        if case["access_status"] and case["access_status"] != case["status"]:
            notes.append("权限状态不符")
        if notes:
            rows.append(
                [
                    case["id"],
                    case["text"],
                    "、".join(case["retrieved"]) or "空",
                    "，".join(notes),
                ]
            )
    if rows:
        yield from table(["查询", "问题", "实际文档", "复核原因"], rows)
    else:
        yield "本组未发现漏检、证据片段缺失、无答案误报或权限状态偏差。\n"


def agents_section(data):
    m, counts = data["metrics"], data["counts"]
    tp, fp, fn = counts["risks"]
    yield "## 五阶段采购流程\n"
    yield from table(
        ["指标", "结果", "核对明细"],
        [
            [
                "按预期送审或澄清",
                pct(m["task_completion_rate"]),
                f"{sum(row['completed'] for row in data['cases'])}/{m['cases']}",
            ],
            ["需求字段", pct(m["field_accuracy"]), pair(counts["fields"])],
            ["金额与拒报", pct(m["amount_accuracy"]), pair(counts["amounts"])],
            ["风险召回率", pct(m["risk_recall"]), f"识别 {tp}，漏报 {fn}"],
            ["风险精确率", pct(m["risk_precision"]), f"识别 {tp}，误报 {fp}"],
            [
                "有日志的业务工具成功率",
                pct(m["tool_success_rate"]),
                pair(counts["tools"]),
            ],
            ["阶段结束调用", pair(counts["finishes"]), "独立统计"],
            [
                "已采纳摘录可追溯率",
                pct(m["citation_accuracy"]),
                pair(counts["citations"]),
            ],
            [
                "澄清且未生成金额",
                pct(m["clarification_accuracy"]),
                pair(counts["clarifications"]),
            ],
            ["风险规则阻断判断", pct(m["blocking_accuracy"]), pair(counts["blocking"])],
            [
                "无依据客观输出占比",
                pct(m["unsupported_rate"]),
                pair(counts["unsupported"]),
            ],
        ],
    )
    yield (
        f"本次有 {m['tool_calls']} 次工具请求（含阶段结束），日志记录了 {counts['invalid_findings']} 条被拒摘录。"
        "核验范围覆盖已采纳的来源摘录、供应商、报价、推荐及总额。"
        "本指标不评判自由文本中的全部断言。没有可核验样本的指标显示为“—”。\n"
    )
    rows = [("五阶段流程", m)]
    if data["single_pass"]:
        rows.append(("同题单次生成", data["single_pass"]["metrics"]))
        yield f"单次生成有 {data['single_pass']['metrics']['invalid_responses']} 个响应无效，纳入错误统计。\n"
    yield from table(
        [
            "处理方式",
            "任务状态",
            "澄清且未报价",
            "风险规则阻断",
            "风险召回率",
            "风险精确率",
        ],
        (
            [
                label,
                *[
                    pct(s[key])
                    for key in (
                        "state_accuracy",
                        "clarification_accuracy",
                        "blocking_accuracy",
                        "risk_recall",
                        "risk_precision",
                    )
                ],
            ]
            for label, s in rows
        ),
    )
    yield from table(
        [
            "处理方式",
            "字段正确率",
            "金额正确率",
            "平均毫秒",
            "P95 毫秒",
            "模型轮次",
            "每题 Token",
        ],
        (
            [
                label,
                pct(s["field_accuracy"]),
                pct(s["amount_accuracy"]),
                f"{s['latency_mean_ms']:.2f}",
                f"{s['latency_p95_ms']:.2f}",
                s["model_calls"],
                "—" if s["tokens_per_task"] is None else f"{s['tokens_per_task']:.1f}",
            ]
            for label, s in rows
        ),
    )
    yield "### 每项需求的实际结果\n"
    states = {"clarify": "等待补充", "pending": "送审", "failed": "失败"}

    def cases():
        for sample in data["cases"]:
            actual = sample["actual"]
            yield [
                sample["id"],
                sample["label"],
                states.get(actual["state"], actual["state"]),
                "待补充"
                if actual["state"] == "clarify" and actual.get("total") is None
                else money(actual["total"])
                if "total" in actual
                else "—",
                len(actual["risks"]),
                "通过" if sample["passed"] else "，".join(sample["issues"]),
            ]

    yield from table(
        ["编号", "条件", "实际状态", "参考总额（元）", "风险数", "核验"], cases()
    )


def pricing_section(data):
    yield "## 金额计算与拒绝估价\n"
    yield (
        f"边界样本包含 {data['answerable']} 笔应报价采购和 {data['unanswerable']} 笔应拒报采购。"
        "对照算法直接取原始金额中位数乘以数量，不统一币种、税运费、单位和有效期。\n"
    )
    yield from table(
        [
            "方法",
            "全部正确率",
            "应报时金额正确率",
            "应拒时拒报率",
            "错误报价笔数",
            "调用或格式错误",
        ],
        (
            [
                label,
                pct(row["accuracy"]),
                pct(row["amount_accuracy"]),
                pct(row["abstention_accuracy"]),
                row["false_quotes"],
                row["errors"],
            ]
            for label, row in [
                ("业务规则", data["rules"]),
                ("未筛选中位数", data["naive"]),
                ("单次模型", data["direct"]),
            ]
            if row
        ),
    )
    yield (
        f"规则识别的独立可比样本数与标注一致的比例为 {pct(data['count_accuracy'])}，"
        f"实际入选报价编号完全一致的比例为 {pct(data['sample_accuracy'])}。\n"
    )
    yield from table(
        ["编号", "采购条件", "标注（元）", "业务规则", "未筛选中位数", "单次模型"],
        (
            [
                c["id"],
                c["label"],
                money(c["expected_total"]),
                money(c["rules_total"]),
                money(c["naive_total"]),
                "—"
                if c["direct_ok"] is None
                else "错误"
                if c["direct_error"]
                else money(c["direct_total"]),
            ]
            for c in data["cases"]
        ),
    )


def render(report):
    lines = [
        "# 智能采购评测报告\n",
        f"{report['started_utc']} · {report['platform']} · Python {report['python']} · {report['profile']}\n",
    ]
    models = report["models"]
    if "deepseek" in report["profile"]:
        usage = (
            "未完整返回"
            if models["total_tokens"] is None
            else str(models["total_tokens"])
        )
        lines.append(
            f"请求模型 {models['chat']}，实际报告的版本为 {'、'.join(models['reported_chat_ids'])}。"
            f"共发送 {models['deepseek_http_requests']} 次 HTTP 请求，含重试。Token 总数为 {usage}。\n"
        )
    elif set(report["suites"]) == {"rag"}:
        lines.append(
            "本次只测检索，未调用对话模型。正确返回空结果的比例仅统计业务无答案问题，权限用例单独核对。\n"
        )
    else:
        lines.append(
            "本次未调用真实对话模型。采购流程使用模拟响应，金额计算使用业务规则。"
            "模拟轮次不折算成 Token 或费用，未运行的对照显示为“—”。\n"
        )
    if "agents" in report["suites"]:
        lines.append(
            f"采购流程对话适配器为 {models['chat']}，嵌入版本为 {'、'.join(models['agent_embeddings']) or '未取得'}。\n"
        )
    lines.extend("- " + line for line in summary(report))
    lines.append("")
    if "regressions" in report:
        lines.append(
            "**离线基准检查未通过**\n"
            if report["regressions"]
            else "**离线基准检查通过**\n"
        )
        lines.extend("- " + line for line in report["regressions"])
        lines.append("")
    for suite, section in (
        ("rag", rag_section),
        ("agents", agents_section),
        ("pricing", pricing_section),
    ):
        if suite in report["suites"]:
            lines.extend(section(report["suites"][suite]))
    lines.extend(
        [
            "## 复现信息\n",
            "数据集摘要采用规范化 JSON 的 SHA-256。完整逐题记录保存在同目录的 results.json。\n",
        ]
    )
    lines.extend(f"- {k} · {v}" for k, v in report["dataset_ids"].items())
    lines.append(
        "\n这些数字来自合成数据和本次运行环境，不能用来推断真实采购准确率或并发性能。"
    )
    return "\n".join(lines) + "\n"
