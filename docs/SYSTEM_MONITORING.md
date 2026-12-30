# 系统监控 Agent

2026-12-14 更新：独立监控诊断的模型调用已接入共用 LangChain ChatDeepSeek 适配器；独立进程、诊断预算、降级、依赖恢复和发布权限保持原有控制。监控诊断循环与代码修复子组件不属于采购 LangGraph。新增依赖后，代码修复容器镜像需按本文步骤重新构建。详见 [框架接入说明](LANGCHAIN_LANGGRAPH.md)。

独立监控进程按规则检查系统，发现异常后由运维 Agent 调查原因、选择受控修复或给出人工建议。后续检查负责验证恢复。数据库、采购服务或模型故障时，仍能在本地保存异常和待投递通知。

## 启动与查看

离线演示不启动独立监控。常规服务使用新版 [配置模板](../.env.example) 创建 `.env` 时，以下开关均为 `false`。已有部署的代码缺省值仍为 `true`，省略变量会沿用原有行为。请显式设置需要关闭的功能，保留现有的本地连接配置和密钥。

| 开关 | 设为 `true` 后的行为 |
| --- | --- |
| `MONITOR_AUTOSTART` | 启动常规采购服务时检查并启动独立监控 |
| `MONITOR_AI_ENABLED` | 允许监控使用配置的 DeepSeek 服务诊断异常 |
| `MONITOR_REPAIR_ENABLED` | 允许诊断后尝试下文列出的依赖恢复动作 |
| `MONITOR_CODE_REPAIR_ENABLED` | 允许向模型发送脱敏代码片段并隔离验证候选修复 |
| `MONITOR_CODE_AUTO_PUBLISH` | 允许自动应用通过验证的特定日志保护模板 |

只需本地规则监控时，开启 `MONITOR_AUTOSTART` 并保留其他四项为 `false`。监控会按下表检查已配置的服务，检查 DeepSeek 连通性可能访问其模型列表接口。

启用自动启动后，通过 PyCharm、`python server.py` 或 `python -m backend.api.server` 启动采购服务时，业务初始化完成后会自动检查监控目录的进程锁。已有监控运行时复用该进程，否则会使用当前 Python 解释器在后台启动独立监控。启动失败会记录日志，采购服务仍可使用。首次检查完成后，管理员页面会显示最新心跳。

采购服务退出时不会主动停止监控。自动检查只在服务启动时执行，未注册系统开机任务，也不会在运行中自动重启退出的监控进程。若由服务管理器单独托管监控，在 `.env` 中设置 `MONITOR_AUTOSTART=false`，重启采购服务后生效。此开关不会停止已有监控。

如需手动启动或查看状态，可在项目目录执行以下命令。启动脚本在后台运行，不打开窗口或切换焦点。

```powershell
./scripts/start-monitor.ps1
./scripts/start-monitor.ps1 -Status
```

也可以用 Python 直接运行，适合服务管理器或容器：

```powershell
.venv/Scripts/python.exe -m scripts.monitor
.venv/Scripts/python.exe -m scripts.monitor --once
.venv/Scripts/python.exe -m scripts.monitor --status
```

`--once` 执行一轮采集和探测，不运行持续诊断和通知发送循环；`--status` 直接查询本地状态，无需登录采购服务或连接 MySQL。只有持续运行的监控进程才提供持续检测。操作系统文件锁确保同一监控目录只有一个监控进程；进程退出时自动释放锁。

管理员登录后，左侧「系统监控」展示检查结果、未处理异常、处理历史和诊断证据，可标记关注、标记已处理或重新请求诊断。顶部站内信入口提供异常和恢复通知。页面按需每约 15 秒刷新，导航异常数量约 30 秒更新。普通组织角色不能读取全局异常或执行监控操作。

生产部署应由 Windows 服务管理器、容器或其他进程管理器独立守护采购服务和监控进程。监控进程停止后，采购服务页面会显示心跳中断。整台电脑断电、断网或监控自身完全失效时，需由另一台机器检查心跳并通过独立渠道告警。

## 检查范围与默认规则

| 对象 | 检测方式 |
| --- | --- |
| 采购服务 | 从独立进程请求 `/api/health`，核对响应结构；该接口仍仅代表进程存活 |
| 接口 | 增量采集 5xx 和超过 10 秒的请求；预期的 4xx 业务拒绝不作故障告警 |
| 五个采购 Agent | 采集节点失败、检索降级和租约失效事件；独立只读检查正在运行的任务，超过 600 秒无阶段进展则记录停滞 |
| 数据库 | 独立连接，执行只读连通性和运行进度查询；不使用会自动建库建表的业务 Store 初始化 |
| DeepSeek | `/models` 检查连通和鉴权，不定时发送付费推理请求；实际调用失败同时从业务日志检测 |
| Ollama / BGE | `/api/tags` 检查服务与配置模型是否存在；实际向量生成失败从业务日志检测 |
| Qdrant | 启用 Qdrant 时检查 `/collections` 的访问权限和可达性 |
| 后台工作器 | 采购服务每 5 秒写心跳；两个采购工作器在空闲及节点执行期间更新活跃时间，超过 90 秒或数量不足则判定异常 |
| 磁盘 | 检查项目所在磁盘，剩余不足 1024 MB 时预警 |
| 浏览器 | 登录期间捕获 JavaScript、未处理异步异常、资源加载失败和接口 5xx/连接失败；每账号每分钟最多接受 10 条 |

默认每轮间隔 30 秒，依赖连续失败 3 次告警、连续成功 2 次记录恢复。探测耗时另外计入周期。任务停滞仅检查当前正在执行的运行，不把等待需求补充、审批或采购办理当作异常。

异常按组件、错误码、接口或阶段、稳定消息特征归并，保留累计次数与最多 20 个最近证据样本。同一请求的堆栈和终止事件尽量合并；跨进程、跨采集批次的记录仍可能形成独立证据。持续异常每 15 分钟最多新增一轮通知；恢复后复发会重新打开原事件并生成新的通知与诊断。标记关注不停止采集，标记已处理后如果故障继续发生，系统会重新打开异常。

依赖故障与任务停滞可自动恢复。一次性接口或浏览器错误不能仅凭“之后没有新日志”确认已修复，保留待处理状态，由管理员核查后标记已处理。处理动作记录在独立监控操作历史中。

## 日志与本地持久化

- 读取现有 `LOG_DIR/app.log` 及轮转文件，兼容文本和 JSON。首次只扫描当前文件最近 256 KB 中十分钟内的记录，不把历史轮转文件全部重放为新告警。
- 持久化文件标识、读取偏移和内容前缀，处理追加、轮转、截断及未写完的行；记录和采集进度同事务提交，避免重启时重复消费已提交批次。
- 每轮最多读取 2 MB；发现截断、超长行或已知日志文件丢失时记录采集缺口。超出日志保留范围的故障无法完整还原。
- `runtime/monitor/monitor.sqlite` 是独立 SQLite WAL 库，异常证据、诊断和通知载荷使用 AES-256-GCM 加密，密钥为同目录 `monitor.key`。标题、级别、组件、时间和处理状态等检索元数据保持可查询。
- 日志进入异常库、页面和模型上下文前再次脱敏。浏览器上报去除 URL 查询参数和片段，不主动采集请求体、采购正文、文件内容或完整模型提示。
- 独立进程的日志写入 `runtime/monitor/monitor.log`，避免与业务进程争用同一个轮转文件。默认保留 30 天内的已处理异常；未处理异常及待投递通知保留。
- 备份监控记录时，需要 SQLite 一致性备份及 `monitor.key`；业务 `manage.py backup` 的范围不自动包含监控库。删除密钥会使历史监控证据无法解密。

`MONITOR_DIR` 可独立配置。测试和显式指定数据目录的应用自动使用其目录下的 `monitor/`，不会读取或写入生产监控库。

## 诊断与自动修复

如需模型诊断，设置 `MONITOR_AI_ENABLED=true` 并配置 DeepSeek。每次诊断限制 25 秒、3 轮、6 次工具调用，工具范围如下。

```text
read_recent_errors      当前异常的脱敏样本
read_trace              当前异常已关联 trace_id 的日志元数据
check_dependencies      最近依赖检查结果
inspect_run_progress    当前异常关联运行的状态元数据
read_incident_history   同组件历史异常摘要
submit_diagnosis        提交辅助诊断结果
request_repair          提交诊断并请求一次符合条件的修复
```

模型先读取证据，最后一轮只允许提交结果。修复请求必须先在前一轮查询依赖状态。模型只提交诊断摘要、可能原因、证据和建议，执行程序按异常组件选择固定动作。模型不能指定程序、命令、端口、容器名称或 SQL，不能修改代码、采购数据、审批结果或重启整个采购服务。模型未配置、超时、返回错误或请求未授权工具时，保留规则告警，管理员可以重新请求诊断。

如需允许下表的恢复动作，启用模型诊断并设置 `MONITOR_REPAIR_ENABLED=true`。维护前可将其设为 `false` 并重启独立监控和采购服务。已有监控在采购服务重启时会被复用，因此只重启采购服务不会更新独立监控的配置。关闭 AI 也会关闭自动修复。

| 适用故障 | 执行条件和动作 |
| --- | --- |
| 采购工作器退出 | 采购服务核实有工作器任务已经结束后补齐缺失的任务，保留仍在运行的任务。只出现心跳延迟时不强行替换。 |
| Ollama 离线 | 仅在本机默认地址连接失败且 11434 端口拒绝连接时，使用本机已安装的 Ollama 启动回环地址服务。不会下载模型。 |
| MySQL 或 Qdrant 容器异常退出 | 仅针对本机 Docker 的 `mysql` 和 `procurement-vectors-qdrant-1`。核实镜像、默认端口、容器退出状态和退出码 1 至 124，确认端口拒绝连接后按已检查的容器 ID 启动。不会创建容器或重启运行中的容器。 |

只有未被管理员标记关注或处理、仍在连续失败且证据未过期的适用依赖异常可触发动作。每次异常最多尝试一次，同类操作默认冷却 1800 秒，可通过 `MONITOR_REPAIR_COOLDOWN` 调整。重新诊断不会重放已执行的动作。默认连续两次探测正常后确认恢复。复查超时则停止自动操作并请求追加诊断。管理员可在「系统监控」展开异常，查看自动修复、复查结果和处理记录。历史接口错误和其他不满足条件的异常保留人工判断。

## Python 代码修复

新增异常进入监控库时，代码修复队列从后端堆栈最内层的项目文件、函数、行号和异常类型定位。它与依赖恢复分开运行，不会批量重放过去的告警。只有包含可识别堆栈的接口 5xx、后端异常和采购节点报错才会触发。支持 AttributeError、TypeError、ValueError、KeyError、IndexError、ZeroDivisionError 和 UnboundLocalError。浏览器上报的内容不能触发代码发布。

1. Agent 查找目标函数和调用位置。它会把该函数附近的脱敏代码片段（最多约 90 行）、签名、错误位置和引用位置发给已配置的 DeepSeek 服务。由于会传输部分源码，禁止外发源码的部署需设置 `MONITOR_CODE_REPAIR_ENABLED=false` 并重启监控。
2. 模型提交一处函数内替换或选择固定空值保护，并生成 JSON 用例。原版必须在同一文件同一行触发相同异常。首次复现后固定用例和预期返回值，最多尝试三轮。模型不能改已有测试，也不能提供测试命令。
3. 每次在独立的本机 Linux 容器中验证。容器禁用网络、只读根文件系统、非特权用户、无宿主目录挂载。输入包括项目 Python 文件、测试、模式文件、依赖清单和笔记本电脑示例，不含运行目录、采购数据库或项目 .env。只接受可直接用 JSON 参数调用且结果可比较的同步函数。修复版须通过复现用例和 unittest 发现的全部可运行测试。按环境跳过的用例会单独计数。Docker 不可用或验证失败时保留原文件。
4. 生成原文件和候选版本的加密快照，记录版本、差异、用例、轮次和结果。发布前再次核查源码及测试树哈希、异常批次和处理状态。发现冲突会停止。标记关注或处理可以阻止未发布任务进入自动发布。
5. 发布后检查服务实际加载的文件版本和两轮独立健康探测。观察期间原异常复发、连续探测失败、验证超时或加载超时，会尝试恢复原文件。若文件已被其他人改动，停止回滚并保留现场。验证通过后如需回滚，可使用本机命令。回滚仅涉及源码，不会更改业务数据。原告警保留供管理员复核。

### 发布范围

| 级别 | 规则 |
| --- | --- |
| 自动发布 | 仅限 `backend/runtime_logs.py` 的 `_domain`、`_pairs`、`_record` 三个函数。只允许系统生成的固定保护语句，将指定的空日志字段转成空字符串。自动加载和回滚仅针对该模板。设置 `MONITOR_CODE_AUTO_PUBLISH=false` 可改为全部人工审核。 |
| 本机审核 | 文件导入、报告展示、部分查询、格式化和日志解析函数。精确清单见 `backend/monitoring/code_agent.py` 的 `REVIEW`。模型生成的自由代码必须由维护人员审核差异并按完整 SHA-256 批准。写入后需在 15 分钟内重启采购服务加载。审核版回滚后也需重启相关进程。 |
| 仅诊断 | 金额计算、供应商评分、权限、审批、数据库、监控自身及其余未列出的代码。无可靠复现、没有足够证据或不支持的故障需人工分析。 |

代码修复依赖 `MONITOR_AI_ENABLED` 和 `MONITOR_REPAIR_ENABLED`。重启采购服务会复用已运行的监控进程，所以修改监控配置后还需要重启监控。每个异常批次最多建立一个修复任务。排队超过 30 分钟或监控中途退出的验证任务转人工处理。代码快照和对应事件不会被普通告警清理任务删除，备份时应同时保存监控库和密钥。

### 查看、审核和手动回滚

管理员展开「系统监控」里的异常可查看处理记录、版本和代码差异。发布权限只提供给有项目目录访问权的本机维护人员，不提供网页执行命令接口。以下命令从项目根目录执行，将尖括号中的占位符换成实际值。使用 `show` 核对原始差异、修复用例和测试报告，不要仅凭模型建议批准。

```powershell
.venv/Scripts/python.exe -m scripts.code_repair list
.venv/Scripts/python.exe -m scripts.code_repair show <异常ID> <批次>
.venv/Scripts/python.exe -m scripts.code_repair approve <异常ID> <批次> --sha256 <完整sha>
.venv/Scripts/python.exe -m scripts.code_repair rollback <异常ID> <批次> --sha256 <完整sha>
```

### 重建本机隔离镜像

只有选择启用隔离代码修复时才需要 `procurement-code-tests:1`。在 Linux x86-64 Docker 环境构建时，使用独立构建目录，只放入依赖清单和 Linux CPython 3.12 的依赖包。不要把整个项目作为构建上下文。

```powershell
New-Item -ItemType Directory -Force runtime/code-repair-setup
Copy-Item requirements.txt runtime/code-repair-setup/requirements.txt
.venv/Scripts/python.exe -m pip download -r requirements.txt --only-binary=:all: --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux_2_27_x86_64 --platform manylinux_2_24_x86_64 --platform manylinux_2_26_x86_64 --python-version 3.12 --implementation cp --abi cp312 -d runtime/code-repair-setup/wheels
docker build --network=none -f docker/repair.Dockerfile -t procurement-code-tests:1 runtime/code-repair-setup
.venv/Scripts/python.exe -c "from backend.monitoring.code_sandbox import source_tree,run_tests; print(run_tests(source_tree('.')))"
```

## 通知

新异常、持续异常和恢复事件写入独立持久化通知队列。采购服务恢复后，把站内通知投递给所有组织中启用的管理员，使用固定消息 ID 防止崩溃重试生成重复消息。无有效管理员或数据库不可用时保留待投递状态，并指数退避重试。

外部通知是可选通道，需要部署者配置 `MONITOR_WEBHOOK_URL`。未配置时不向外发送任何通知。外部告警接收端须支持本文的 JSON 格式，可由自建接收器再接入企业微信、钉钉或邮件；这些平台的原生机器人地址未必直接兼容：

```json
{
  "incident_id": "异常ID",
  "title": "database 检查异常",
  "component": "database",
  "code": "DEPENDENCY_UNAVAILABLE",
  "severity": "error",
  "generation": 1,
  "kind": "opened",
  "at": 1796980000
}
```

`kind` 为 `opened`、`continuing` 或 `recovered`。请求包含 `X-Monitor-Delivery-Id`，接收端应按此去重。配置 `MONITOR_WEBHOOK_SECRET` 时增加 `X-Monitor-Signature`，值为原始 UTF-8 请求体的 HMAC-SHA256 十六进制摘要。5 秒超时，不跟随重定向；失败后持久化退避重试，上限间隔 1 小时。默认站内信依赖采购服务和业务库恢复；要在采购服务宕机期间主动收到通知，必须配置独立外部通道。

## 配置与验收

配置模板见根目录 `.env.example` 的 `MONITOR_*` 项。诊断和探测均复用现有 DeepSeek、BGE、MySQL 与 Qdrant 地址；不更改采购规则或业务表结构。

```powershell
.venv/Scripts/python.exe -m unittest -v tests.test_code_repair tests.test_monitor_recovery tests.test_monitoring tests.test_logging
```

隔离测试覆盖日志轮转与续读、归并与冷却、连续失败/恢复、任务停滞、通知失败与幂等重试、权限、脱敏、诊断工具白名单及超时降级。验收中的数据库断连与服务退出模拟使用临时数据和本地模拟服务，不停止真实 MySQL、Ollama 或 Qdrant。
