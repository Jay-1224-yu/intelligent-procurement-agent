# LangChain 与 LangGraph 接入说明

更新日期：2026-12-14。

## 接入范围

本项目已将 LangChain 与 LangGraph 接到采购分析的实际执行入口：

- LangChain：`ChatDeepSeek` 负责五个采购 Agent 的模型调用和工具绑定，LangChain 工具对象执行各阶段获准的业务工具；需求澄清参考生成也走统一模型适配器。
- LangGraph：`StateGraph` 负责采购阶段选择、需求澄清分支和下一阶段路由；每个业务 Agent 的“模型—工具—模型”循环也由图执行。
- 独立监控 Agent：诊断模型调用复用 LangChain 适配器，保留独立进程、三轮诊断预算和原有受控修复协议。监控诊断循环及代码修复子组件没有迁移成采购图。
- MySQL／SQLite：继续使用原数据库租约、事务和加密阶段快照保存进度，不新增第二套任务队列或检查点数据库。

这次没有使用 `create_agent` 的默认执行器：现有项目有明确的授权撤销、引文逐字校验、调用次数、重复行为和结束协议，需要通过显式 LangGraph 节点及边保留这些约束。

## 依赖与运行

`requirements.txt` 固定直接框架依赖版本：

```text
langchain==1.6.0
langgraph==1.3.3
langchain-deepseek==1.2.1
```

在实际启动应用所用的 Python 环境安装依赖：

```powershell
.venv/Scripts/python.exe -m pip install -r requirements.txt
.venv/Scripts/python.exe -m pip check
.venv/Scripts/python.exe server.py
```

PyCharm 若使用项目 `.venv` 以外的解释器，需要在那个解释器中安装同样的依赖。独立监控进程也需使用已安装依赖的解释器。

沿用现有 `DEEPSEEK_MODEL`、`DEEPSEEK_BASE_URL`、`DEEPSEEK_API_KEY` 和 `DEEPSEEK_PROXY`。无需新增 LangSmith 账号、云端部署或 API 密钥。代码通过 `tracing_context(enabled=False)` 关闭该执行路径的远程 tracing，即使宿主环境已设置 LangSmith tracing 开关也不外发运行上下文。

## 实际调用链

```text
FastAPI
  → 现有后台工作器领取数据库租约
  → workflow.execute_stage
  → LangGraph 阶段图
      → 当前采购阶段
      → LangGraph Agent 工具图
          → LangChain ChatDeepSeek 绑定工具并请求模型
          → 原协议、参数、权限和引用校验
          → LangChain 工具执行现有业务函数
          → 根据反馈继续或结束
      → 等待需求澄清／返回下一阶段
  → 原事务保存节点结果、阶段位置并释放租约
  → 后续工作器领取下一阶段
  → 原报告与审批流程
```

阶段图每次只执行一个已领取租约的业务阶段，然后结束本次图调用。下一次通过数据库中保存的阶段重新进入。这保留了现有前端进度、续约、撤回、失败重试和送审事务的边界。

## 状态和恢复的准确边界

| 数据 | 所属机制 |
|---|---|
| 任务领取、租约与续约 | 原数据库任务调度 |
| 已完成节点、证据、错误与下一阶段 | 原加密运行快照 |
| 本轮模型消息、工具缓存、轮次 | 本次 Agent 图的内存状态 |
| 正式报告、审批、订单和通知 | 原业务表与事务 |

没有配置 LangGraph 原生 checkpointer、`interrupt()` 或 `Command(resume=...)`。需求澄清通过图分支返回 `clarify`，再由原业务流程保存和恢复；不应将其描述为已完成原生图检查点恢复。

进程中断后，从未完成阶段重新执行，不恢复到该阶段内部某一次工具调用。这个行为与项目原来的阶段恢复粒度一致。

## 保留的控制机制

- DeepSeek 原生工具调用协议、温度 0、关闭思考模式；需求工具输出预算 5200 tokens，其他采购工具 1600 tokens。
- 单次业务 Agent 最多六轮模型对话、八次工具调用、九十秒；模型 HTTP 请求仍由原逻辑最多尝试三次，SDK 自带重试设为零，避免嵌套重试。
- 单次工具响应中的多条调用串行执行，工具之间重新检查已用资料授权；不会并行执行而跨过预算或撤权检查。
- 组织、分类、共享状态、资料快照和 `model_allowed` 授权保持原有校验。
- 工具参数先通过严格 JSON 参数校验，再交给 LangChain 工具执行；工具响应继续经过引文和结束协议检查。
- 原金额算法、六维评分、供应商名单、风险阻断、审批、知识库 BGE／Qdrant 检索及向量权限过滤保持原有业务实现。
- 原始工具参数字符串保留，截断回复不会被当作可执行工具调用返回。

## 实现位置

| 文件 | 作用 |
|---|---|
| [langchain_chat.py](../backend/infrastructure/langchain_chat.py) | ChatDeepSeek 适配与原协议返回值映射 |
| [model_services.py](../backend/infrastructure/model_services.py) | 模型错误、重试、输出校验、用量和原知识库检索 |
| [agent_graph.py](../backend/services/agent_graph.py) | 阶段图与工具循环图的构建 |
| [background_agent.py](../backend/services/background_agent.py) | 五个 Agent 共用的受控图循环和 LangChain 工具注册 |
| [workflow.py](../backend/services/workflow.py) | 阶段图入口及各阶段业务计算 |
| [business.py](../backend/services/business.py) | 按图路由结果保存澄清状态或下一阶段 |
| [monitoring/agent.py](../backend/monitoring/agent.py) | 独立监控诊断的 LangChain 模型调用 |
| [test_langchain_langgraph.py](../tests/test_langchain_langgraph.py) | 框架接入、协议、路由、预算和撤权验证 |

## 验证命令

```powershell
.venv/Scripts/python.exe -m unittest -v tests.test_langchain_langgraph tests.test_background_agent tests.test_demand_advice_agents tests.test_price_risk_agents tests.test_agent_progress
.venv/Scripts/python.exe -m unittest discover -s tests -t .
```

MySQL、Qdrant 和真实 OCR 集成测试沿用原项目的显式开关，并使用隔离测试数据。测试通过情况应以当前运行日志为准。

原代码修复容器镜像需要用新的依赖清单重新构建后，才具备新增框架依赖；依赖未同步时其隔离回归将失败并保留原文件，不会跳过验证。构建方法见[系统监控说明](SYSTEM_MONITORING.md)。

本次验收使用的 `procurement-code-tests:1` 已同步新依赖，并通过断网、只读文件系统、非特权容器内的回归验证。原镜像 `procurement-code-tests:before-langchain-20261214` 和 `runtime/langchain-langgraph-20261214/` 中的验证日志仅保存在本地。

## 对外介绍建议

> 本项目使用 LangChain 统一大模型和受控工具接口，使用 LangGraph 执行多 Agent 采购阶段路由及阶段内部的工具反馈循环。系统复用数据库阶段快照和租约实现任务恢复，结合本地 BGE-M3、Qdrant 知识库及确定性采购规则，形成可追溯的采购辅助决策流程。

## 官方参考

- [LangChain DeepSeek 集成](https://docs.langchain.com/oss/python/integrations/chat/deepseek)
- [LangChain 工具](https://docs.langchain.com/oss/python/langchain/tools)
- [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api)
- [LangGraph 持久化](https://docs.langchain.com/oss/python/langgraph/persistence)
