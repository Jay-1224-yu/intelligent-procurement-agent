# 智能采购工作台 · Intelligent Procurement Agent

输入一段采购需求，工作台从知识库核对供应商、价格和风险，生成可追溯的报告。直属领导和财务依次审批后，采购人员可以继续下单、登记到货和验收。

[80 秒演示](docs/media/demo.mp4) · [快速开始](#快速开始) · [架构图](docs/ARCHITECTURE.md) · [评测结果](docs/EVALUATION_RESULTS.md) · [版本记录](CHANGELOG.md)

[![观看智能采购工作台演示，100 把办公椅、3 家报价、2 级审批](docs/media/cover.png)](docs/media/demo.mp4)

**[观看或下载 MP4](docs/media/demo.mp4)**　1080p · 1 分 20 秒 · 9.51 MB · 中文旁白及画面字幕　｜　[独立字幕](docs/media/demo.zh-CN.srt) · [分步图解](docs/DEMO.md)

视频使用虚构数据和离线模拟模型。工具执行、证据核对、金额计算、审批及 Word 导出均走项目的业务代码。若当前页面不支持视频预览，可下载 MP4 后播放。

## 这笔采购为什么估价 33,500 元

> 采购 100 把办公椅，承重 ≥ 120 kg，带可调腰靠，送到上海仓，含税到货预算 3.6 万元。

三家独立供应商按同一口径报出每把 320、335 和 350 元。系统取中位数 335 元，估算总额 **33,500 元**，比预算低 **2,500 元**。其中一家要求预付 40%，超过演示制度的 30% 门槛，报告会提示复核担保和退款条款。采购人员最终选择哪家供应商，还要结合交期、付款条件和审批意见。

![同规格报价对照、参考总额及与预算的差异](docs/images/price.png)

## 快速开始

任选一种方式，在仓库根目录执行。首次构建或安装依赖需要网络。演示运行时无需配置 API 密钥、下载模型或单独启动数据库。

### Docker Compose

~~~sh
docker compose --env-file .env.example -f compose.yaml up --build
~~~

使用 Docker 的 Linux 容器环境。等待服务启动后，复制终端显示的随机演示密码。停止服务可按 Ctrl+C，演示数据保留在专用卷里。

### Python

推荐使用 64 位 Python 3.12。在已激活的独立虚拟环境中运行以下命令。首次使用可展开下方分平台步骤。

~~~sh
python -m pip install -r requirements.txt -r requirements.lock
python manage.py init-demo
python server.py --demo
~~~

<details>
<summary>首次安装时创建独立虚拟环境</summary>

在 Windows PowerShell 中执行下列命令，无需修改执行策略。

~~~powershell
python -m venv .venv-demo
.\.venv-demo\Scripts\python.exe -m pip install -r requirements.txt -r requirements.lock
.\.venv-demo\Scripts\python.exe manage.py init-demo
.\.venv-demo\Scripts\python.exe server.py --demo
~~~

在 macOS 或 Linux 中使用以下命令。

~~~sh
python3 -m venv .venv-demo
.venv-demo/bin/python -m pip install -r requirements.txt -r requirements.lock
.venv-demo/bin/python manage.py init-demo
.venv-demo/bin/python server.py --demo
~~~

</details>

### 走一遍审批流程

1. 打开[离线工作台](http://127.0.0.1:8010)，选择需求人 `demo-buyer`，输入终端显示的密码。
2. 点击「填入示例」提交需求，或打开「我的采购任务」里的预置申请。记下申请编号。将 100 把改为 80 把再次提交，参考总额应为 **26,800 元**。
3. 退出后依次使用 `demo-leader` 和 `demo-finance`，选择同一编号完成审批。需求人随后可导出正式 Word 报告。
4. 使用 `demo-proc` 办理采购和验收。管理员 `demo-admin` 可查看账号、审批配置与运行记录。

同一演示实例的角色共用随机密码。Python 模式下再次执行 `python manage.py init-demo` 会显示原密码并保留任务。Docker 模式的找回方法见[演示指南](docs/DEMO.md)。请勿上传启动日志或真实业务资料。

## 系统如何工作

**LangGraph** 负责五个阶段的路由和工具反馈循环。**LangChain** 对接模型。业务代码负责校验原文、计算金额、控制权限和审批流转。独立的运维监控进程按需开启。

![工作台内的五阶段分析与价格节点执行记录](docs/images/workflow.png)

| 阶段 | 关键判断 |
| --- | --- |
| 需求概况 | 逐项核对品名、规格、数量与预算，缺少关键条件时请申请人补充 |
| 背景调查 | 按组织权限、资料版本和供货条件筛选供应商，标出待核验的资质 |
| 价格分析 | 统一税费、运费、币种和计量单位。独立可比样本不足时不报总价 |
| 风险预警 | 检查交期、付款比例和资质条件，列出证据与需人工复核的事项 |
| 采购建议 | 复核候选方案，保留报告版本与依据，交接给审批和采购人员 |

[架构与工作流](docs/ARCHITECTURE.md) · [五阶段协作细节](docs/升级后五个Agent技术与协作说明.md) · [知识库和独立监控](docs/六个Agent与知识库技术介绍.md) · [源码索引](智能采购系统使用的技术.md)

## AI 效果评测

评测集包含 **31 道检索问题、12 条采购需求和 20 个金额案例**。它们使用独立标注的合成数据。以下结果来自两种不同的实验。

| 实验 | 实测结果 | 解读 |
| --- | --- | --- |
| 本地真实 BGE-M3 检索 | 21 道正例的文档 Recall@5 为 100%，固定长度分块的证据召回率为 95.24% | 一道制度题找对了文件，但返回片段漏掉关键原文。改用段落或标题分块后，本组证据召回率为 100% |
| 无答案与权限检查 | 6 道无答案开放问题均出现无关候选，2 道权限检查均通过 | 文档召回高仍可能误报，详见[失败案例和门槛实验](docs/EVALUATION_RESULTS.md) |
| 离线模拟模型与实际业务流程 | 12/12 条需求按预期送审或澄清，20/20 个金额案例通过 | 仅验证本组业务规则及工作流。尚未据此评估真实 DeepSeek 的端到端准确率 |

在已安装依赖的虚拟环境中运行离线评测。结果写入 `runtime/evaluation/` 下的独立目录。若要用本机 BGE-M3 复现检索结果，参见[评测指南](docs/EVALUATION.md)。

~~~sh
python -m evaluation --check
~~~

## 部署与边界

| 模式 | 依赖 | 默认地址 |
| --- | --- | --- |
| 离线演示 | SQLite、办公椅示例、模拟对话与向量 | `127.0.0.1:8010` |
| 常规工作台 | FastAPI、DeepSeek、Ollama/BGE，新配置默认 SQLite 与内置检索 | `127.0.0.1:8000` |
| 完整配置示例 | 宿主机应用，独立的 MySQL 和 Qdrant 服务 | `127.0.0.1:8011` |

- 桌面端使用 HTML、CSS 和 JavaScript，由 FastAPI 提供资源。知识库支持 PDF、DOCX、PPTX、XLSX、CSV、Markdown 和文本。扫描件识别依赖 Windows OCR 语言组件。
- 演示仅支持约定的办公椅需求，使用独立数据目录和登录会话。`python server.py` 不带 `--demo` 时加载常规配置。已有部署请保留原配置与密钥。
- 本项目用于本地演示。真实模式会将获准的资料片段发送至配置的模型服务。每个审批阶段的时限为 48 小时，满足规则的逾期申请可能自动通过。部署前请核对[审批规则](docs/OPERATIONS.md#审批与采购进度)与[运行边界](SECURITY.md)。

## 测试

在不含真实配置的干净副本中执行。以下命令对应[离线持续集成](.github/workflows/ci.yml)的主要检查，真实依赖测试需要单独启用。

~~~sh
python -m unittest discover -s tests -t .
python -m unittest discover -s evaluation/tests -t .
python -m evaluation --check
~~~

## 深入阅读

- [部署与版本锁定](docs/DEPLOYMENT.md) · [账号、审批、备份与日志](docs/OPERATIONS.md) · [项目目录](docs/OPERATIONS.md#代码目录)
- [LangGraph 与 LangChain](docs/LANGCHAIN_LANGGRAPH.md) · [需求及建议](docs/DEMAND_ADVICE_AGENTS.md) · [背景调查](docs/BACKGROUND_AGENT.md) · [价格和风险](docs/PRICE_RISK_AGENTS.md)
- [向量检索](docs/QDRANT.md) · [大文件导入](docs/large-pdf-upload-optimization.md) · [供应商评分](docs/SUPPLIER_SCORING.md) · [系统监控](docs/SYSTEM_MONITORING.md)

## 授权说明

本仓库用于个人作品展示。当前版本未采用开源许可证。如需复用、修改后发布或分发本项目的代码及演示素材，请先联系作者。第三方依赖适用各自的许可条款。
