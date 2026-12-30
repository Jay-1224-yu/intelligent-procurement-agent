# 系统架构与采购流程

[首页](../README.md) · [图解演示](DEMO.md) · [部署说明](DEPLOYMENT.md) · [操作手册](OPERATIONS.md)

系统把“从文本理解需求”和“依据制度执行采购”分开处理。模型可以选择受控工具、指出资料缺口并提出核验建议。程序负责原文匹配、供应商准入、金额计算、风险阻断和审批状态变更。

## 服务与数据

~~~mermaid
flowchart TB
    browser["桌面浏览器"] --> api["FastAPI · 会话与组织权限"]
    api --> flow["采购任务与阶段调度"]
    api --> kb["知识库 · 分片上传与文档解析"]
    api --> approve["审批、订单与验收"]
    flow --> graph["LangGraph · 阶段路由与工具循环"]
    graph --> tools["证据工具与业务规则"]
    graph --> model["LangChain · DeepSeek"]
    kb --> embedding["Ollama · BGE-M3"]
    embedding --> index["内置检索或 Qdrant"]
    tools --> index
    kb --> db[("MySQL 或 SQLite")]
    tools --> db
    flow --> db
    approve --> db
    flow --> report["版本化报告与 Word"]
    report --> approve
    monitor["可选独立监控进程"] -.-> api
    monitor -.-> db
~~~

- [接口层](../backend/api/server.py) 提供前端资源、登录、资料、任务和审批接口。浏览器只调用工作台 API。
- [业务层](../backend/services/business.py) 协调任务与组织内访问。[编排器](../backend/services/workflow.py) 驱动五阶段分析，[状态图](../backend/services/agent_graph.py) 处理工具返回和阶段路由。
- [领域规则](../backend/domain/procurement_rules.py) 负责核验输入和比价。[风险逻辑](../backend/domain/supplier_risk.py) 和[服务条款](../backend/domain/supplier_terms.py) 将缺失信息保留为待核验项。
- [数据层](../backend/infrastructure/database.py) 管理账号、租约、会话、加密记录及审计。[模型与检索](../backend/infrastructure/model_services.py) 联接外部服务。向量检索只辅助找出候选资料，原文和版本仍需可追溯。
- [离线适配器](../backend/demo.py) 使用固定场景的工具调用和本地关键词向量，替代图中的外部模型与向量服务。演示专用的 SQLite 目录、日志与 Cookie 由[演示启动程序](../scripts/offline_demo.py)和应用工厂隔离。

## 一笔申请如何流转

~~~mermaid
flowchart TD
    start["提交采购需求"] --> demand["需求概况 · 原文、数量、预算与规格"]
    demand --> enough{"关键字段完整且一致？"}
    enough -->|否| clarify["需求人补充或确认"]
    clarify --> demand
    enough -->|是| bg["背景调查 · 主体与资质"]
    bg --> price["价格分析 · 独立样本与可比价"]
    price --> risk["风险预警 · 交付、付款和规则核对"]
    risk --> advice["采购建议 · 候选与核验事项"]
    advice --> draft["生成报告版本与待办"]
    draft --> leader["直属领导审批"]
    leader -->|通过| finance["财务审批"]
    leader -->|退回| revise["修订申请"]
    finance -->|退回| revise
    revise --> demand
    finance -->|通过| final["锁定正式报告"]
    final --> order["采购办理、下单、到货、验收"]
~~~

图中展示主要路径。审批人还可以按权限退回、发起重分析或要求补证。存在未解除的阻断项时，审批受到规则限制。每级时限和逾期处理见[审批规则](OPERATIONS.md#审批与采购进度)。

| 边界 | 具体实现 |
| --- | --- |
| 模型建议与规则判断 | 工具参数、结果与证据必须通过校验。无有效报价时保留缺口，金额由同口径报价计算 |
| 检索与资料访问 | 按组织、可见性、分类、版本和授权筛选资料，记录报告使用的来源 |
| 中断与恢复 | 数据库记录任务租约和阶段快照。临时故障按预算重试，必要时由操作人恢复 |
| 复核与留痕 | 报告按版本保存，审批完成前导出草稿，通过后锁定正式版本。审批与办理逻辑见[源代码](../backend/services/approvals.py) |
| 后台运行 | 文件上传和采购任务依赖应用内工作器，目前按单应用进程运行。独立监控服务按需部署 |

更多细节见 [LangGraph 运行边界](LANGCHAIN_LANGGRAPH.md)、[采购报告实现](../backend/services/report_output.py) 和[知识库大文件处理](large-pdf-upload-optimization.md)。
