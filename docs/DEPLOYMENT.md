# 本地部署与持续集成

以下命令从项目根目录执行。已有工作台可继续使用原启动方式。试用时使用单独的代码副本和新虚拟环境，保留原有 `.env`、数据目录、密钥、容器和启动配置。

| 用途 | 应用地址 | 数据位置 | 外部服务 |
| --- | --- | --- | --- |
| Docker 演示 | http://127.0.0.1:8010 | 独立 Compose 命名卷 | 运行时使用模拟模型 |
| Python 演示 | http://127.0.0.1:8010 | `runtime/offline-demo/` | 运行时使用模拟模型 |
| 完整 AI 环境 | http://127.0.0.1:8011 | 独立 MySQL、Qdrant 卷及 `runtime/full/` | 本地 Ollama 和 DeepSeek API |

两种演示方式任选其一。第一次构建镜像或安装依赖需要联网。演示只处理办公椅示例，账号使用随机生成的演示密码。不要导入真实采购资料。

## Docker 一步演示

使用支持 Compose v2 的 Docker Linux 容器环境。

```sh
docker compose --env-file .env.example -f compose.yaml up --build
```

在本机终端查看演示密码，打开 [采购工作台](http://127.0.0.1:8010)，选择 `demo-buyer` 登录。如果需要在后台运行，给 `up` 加上 `-d`，通过以下命令查看状态、重新显示密码或停止演示。

```sh
docker compose --env-file .env.example -f compose.yaml ps
docker compose --env-file .env.example -f compose.yaml exec demo python manage.py init-demo
docker compose --env-file .env.example -f compose.yaml stop
```

以上三条命令按需执行。终端和容器日志可能包含演示密码，分享截图前请遮挡。再次执行 `up` 会沿用演示卷里的账号和任务。需要全新环境时，先停止当前演示，然后在所有 Compose 命令的 `-f` 前加上相同的新项目名，例如 `-p procurement-preview-2`。无需删除已有卷。

镜像只接收 [.dockerignore](../.dockerignore) 允许的代码与依赖文件。容器以普通用户运行，在容器内监听 8010，宿主机只发布到回环地址。Compose 通过显式 `--env-file` 避免读取工作目录的 `.env`，不会把模板中的业务配置注入容器。演示服务不会调用远程模型。存活检查使用 `GET /api/health`，它只验证 API 可响应。

## Python 与依赖版本

推荐使用 64 位 CPython 3.12。以下命令在新的工作副本中建立环境。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --only-binary=:all: -r requirements.txt -r requirements.lock
python -m pip check
python manage.py init-demo
python server.py --demo
```

在 Linux 或 macOS 上将激活命令换成 `source .venv/bin/activate`。若 8010 被占用，执行 `python server.py --demo --port 18010` 并访问新端口。重新执行 `init-demo` 可以查看原密码。演示运行时无需手动复制 `.env`。

直接依赖和兼容范围见 [requirements.txt](../requirements.txt)，直接及间接依赖的版本锁见 [requirements.lock](../requirements.lock)。两个文件同时安装可以让安装器检查版本约束是否冲突。更新时在独立虚拟环境中执行下列命令，再审查版本变化并跑完回归测试。

```sh
python -m pip install uv==0.14.0
uv pip compile requirements.txt --python-version 3.11 --universal --only-binary :all: --no-header --no-annotate --output-file requirements.lock
```

## 可选的完整 AI 环境

在**新的工作副本**中完成上述 Python 环境安装，跳过演示初始化和启动。先安装并启动本机 Ollama，再执行 `ollama pull bge-m3`。本模式使用真实 API，可能发生费用并向模型服务发送业务内容。请使用已获授权的资料。

1. 把 [配置模板](../.env.full.example) 复制为 `.env.full`。已有同名文件时保留原文件。填写三个各不相同的随机值 `FULL_MYSQL_ROOT_PASSWORD`、`FULL_MYSQL_PASSWORD`、`FULL_QDRANT_API_KEY` 和自己的 `DEEPSEEK_API_KEY`。可用 `python -c "import secrets; print(secrets.token_urlsafe(32))"` 每次生成一个随机值。请勿公开配置文件或终端输出。
2. 启动独立的数据库服务。确认 MySQL 显示 `healthy` 且 Qdrant 正在运行。默认拉取官方 Qdrant 镜像。如果已按 [Qdrant 说明](QDRANT.md)构建了同版本本地镜像，可在 `.env.full` 中设置 `FULL_QDRANT_IMAGE=procurement-qdrant:1.20.3` 复用镜像。两种方式都使用这套配置的独立数据卷。

   ```sh
   docker compose --env-file .env.full -f compose.full.yaml up -d --wait
   docker compose --env-file .env.full -f compose.full.yaml ps
   ```

3. 在已激活的虚拟环境中创建管理员并启动工作台。首次建号会创建业务表，密码由终端交互输入。

   ```sh
   python -m dotenv -f .env.full run -- python manage.py add-account procurement-admin local-org admin 采购管理员
   python -m dotenv -f .env.full run -- python server.py
   ```

4. 访问 [完整工作台](http://127.0.0.1:8011)，使用新管理员创建各角色账号、配置审批关系，再导入资料。日后启动只需启动依赖并执行最后一条服务命令。停止应用后使用 `docker compose --env-file .env.full -f compose.full.yaml stop` 停止该环境的依赖。

完整模式在宿主机运行应用，便于调用本地 Ollama 和 Windows OCR。MySQL、Qdrant 只映射到 `127.0.0.1:13306` 和 `127.0.0.1:16333`。请使用干净的终端环境，防止同名环境变量覆盖 Compose 配置。显式的 dotenv 命令负责读取 `.env.full`，模板中的 `PYTHON_DOTENV_DISABLED=1` 会阻止应用再次自动加载根目录 `.env`。完整模式不启动独立监控和自动代码修复。

数据库初始化完成后，修改模板密码不会同步变更已有 MySQL 账号。请将 `runtime/full/data/storage.key` 和匹配的业务数据妥善备份。不要删除已有卷或替换密钥。扫描件 OCR 还需要 Windows 相应的语言组件。

## 本地复现 CI

[GitHub Actions 工作流](../.github/workflows/ci.yml) 监听推送、拉取请求或手动触发。它先检查 Git 索引中的高风险文件和常见凭据格式，再检查 Python、JavaScript、Compose 配置并运行测试。脚本只提供初筛，无法识别图片、PDF 里的个人资料或全部密钥格式。公开前请人工检查所有截图和演示资料。

在已暂存拟提交文件的 Git 仓库里运行 `python -m scripts.check_public_files`。它检查暂存版本，不会上传、提交或改动文件。空索引会返回失败。其他检查也可在尚未初始化 Git 的工作副本运行。

以下命令使用新虚拟环境和不含真实配置的工作副本，避免连接已有服务。测试默认使用临时 SQLite 与模拟模型。保持 `TEST_MYSQL`、`TEST_QDRANT`、`TEST_REAL_BGE`、`TEST_REAL_OCR` 未设置。

```sh
python -m pip install ruff==0.17.8 coverage==7.18.1
python -m ruff check --isolated --target-version py311 --select E9,F63,F7,F82 backend scripts tests evaluation manage.py server.py
python -m ruff format --isolated --target-version py311 --check manage.py server.py scripts/check_public_files.py scripts/offline_demo.py backend/demo.py tests/test_demo_models.py tests/test_demo_isolation.py evaluation
node --check frontend/app.js
python -m coverage run --source=backend -m unittest discover -s tests -t .
python -m coverage report --skip-covered
python -m unittest discover -s evaluation/tests -t .
python -m evaluation --check
```

语法和未定义名称检查覆盖 Python 应用、运维脚本与测试。格式检查覆盖两个根入口、提交检查工具、演示模块和配套测试。CI 分别在 Linux Python 3.11 和 Windows Python 3.12 执行隔离测试，报告后端行覆盖率。真实外部服务、Windows 实机 OCR 和容器集成需另行验证。

[AI 评测](EVALUATION.md)使用独立测试目录，CI 仅运行离线基准，不需要密钥或运行中的模型服务。评测代码不进入应用容器和自动修复沙箱。
