# 本地 Qdrant

Qdrant 是可选的向量检索服务。离线演示不需要执行本页步骤。项目的 [配置模板](../.env.example) 使用 `DATABASE_BACKEND=sqlite` 和 `VECTOR_BACKEND=mysql`。后者是原有数据库检索模式的名称，使用 SQLite 时也可以保留这个值。

本文介绍已使用 MySQL 的部署如何启用 Qdrant。MySQL 继续保存业务资料、权限、历史版本及加密向量缓存。本地 Ollama/BGE 负责生成向量，Qdrant 负责向量检索。缓存用于恢复索引、重复导入复用和回退，迁移后继续保留。

## 部署

迁移前，确认 `.env` 中的 `DATABASE_BACKEND=mysql`、`MYSQL_*` 连接参数和存储密钥指向待迁移实例。将 `QDRANT_API_KEY` 配置为随机密钥，设置 `QDRANT_URL=http://127.0.0.1:6333`、`QDRANT_COLLECTION_PREFIX=procurement`。在项目根目录启动 Qdrant，待容器就绪后再执行迁移和验证。

```powershell
docker compose -p procurement-vectors -f compose.qdrant.yaml up -d
.venv/Scripts/python.exe -m scripts.migrate_qdrant --report runtime/qdrant/migration.json
.venv/Scripts/python.exe -m scripts.migrate_qdrant --verify-only
```

迁移校验通过后，在 `.env` 设置 `VECTOR_BACKEND=qdrant` 并重启应用。设置 `VECTOR_BACKEND=mysql` 并重启可回退到原检索。显式指定数据目录的隔离测试默认使用旧检索，集成测试会显式启用 Qdrant。

服务绑定本机 6333，启用 API 密钥，关闭遥测。数据与快照使用 Docker 命名卷，容器重启后保留；不要执行 `docker compose down -v`。Docker 引擎需要保持运行，重启策略为 `unless-stopped`。

本机镜像包含 Qdrant v1.20.3、官方 Web UI v0.2.21 和对应服务版本的 OpenAPI 文件。准备脚本会校验三个文件的 SHA256。重新准备该镜像：

```powershell
.venv/Scripts/python.exe -m scripts.prepare_qdrant_image
docker compose -p procurement-vectors -f compose.qdrant.yaml -f compose.qdrant.local.yaml build
docker compose -p procurement-vectors -f compose.qdrant.yaml -f compose.qdrant.local.yaml up -d --pull never
```

`.env` 中的 `QDRANT_IMAGE=procurement-qdrant:1.20.3` 指向本地镜像，因此日常启动只需使用第一个部署命令。

## 网页控制台

打开 [本机 Qdrant 集合列表](http://127.0.0.1:6333/dashboard#/collections)。首次出现 **Set API Key** 时，输入本项目 `.env` 中 `QDRANT_API_KEY` 等号右侧的值，点击 **Apply**。点击集合名，在 **Points** 查看向量点及关联字段。根地址 `http://127.0.0.1:6333/` 只返回服务版本信息。

## 索引与采购规则

集合按 BGE 模型摘要和实际向量维度隔离，使用余弦距离。每个切片的点 ID 根据组织、资料 ID、版本、模型及完整切片内容确定，重复迁移不会增加重复点。Qdrant 不保存正文，仅保存向量和关联字段。

查询仍先应用原组织、资料范围、可见性和采购约束，查询过滤精确限定到获授权版本的内容摘要。为了保持既有规则，首期使用精确检索，查询每个候选文档的所有切片分数，不使用全局 Top-K 截断。最佳分数附近使用原双精度余弦计算复核，保留原阈值、同分时的切片位置选择、供应商/型号优先及最终排序。

新导入先在独立内容摘要下暂存向量，再提交原 MySQL 事务。失败或版本冲突时资料与分类不提交，暂存点不能被其他版本检索到。未引用暂存点可后续统一清理；首期不自动删除历史版本，避免影响运行快照。Qdrant 故障明确返回不可用，不伪装成无结果。MySQL 已缓存数据可重新迁移恢复 Qdrant。

迁移分页读取全部已有向量，包括历史版本和旧模型，不重新 OCR 或重新调用 BGE。逐点核对数量、切片位置和归一化向量；Qdrant 余弦集合会归一化向量，校验允许浮点误差。

## 验证与备份

```powershell
$env:TEST_QDRANT='1'
.venv/Scripts/python.exe -m unittest -v tests.test_qdrant
```

测试只创建 `procurement_test_` 前缀的隔离集合，结束后删除。正式备份应保留 MySQL 备份、`data/storage.key`（或配置的存储密钥）及 `.env` 的安全副本。Qdrant 可通过集合快照 API 创建和下载快照，也可以从加密 MySQL 向量缓存重建。恢复 MySQL 后先重新同步、验证 Qdrant，再开放业务服务，防止使用备份时间之后的索引。
