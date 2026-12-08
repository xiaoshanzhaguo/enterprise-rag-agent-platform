# PostgreSQL 与 Milvus 开发指南

`master` 用于 SQLite + ChromaDB 稳定演示。`dev` 保留该演示入口，同时提供 PostgreSQL + Milvus Lite 核心 RAG 开发入口。以下 PowerShell 命令均从仓库根目录执行，前端启动命令另开终端。

## 稳定演示

使用项目原有 `.env` 和数据目录。已有 `.venv` 时，可直接调用其 Python，无需激活虚拟环境。

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

```powershell
cd frontend-react
$env:BACKEND_PROXY_TARGET = 'http://127.0.0.1:8000'
npm.cmd run dev
```

## 新栈开发

开发入口为 `backend.phase1c_dev:create_phase1c_dev_app`。本机验收使用 PostgreSQL 16、PyMilvus 3.0.4 和 Milvus Lite 3.2.2。原生 FastAPI 和 React 无需 Docker。阶段早期的 `backend.catalog_pilot`、`backend.workspace_pilot` 和 `backend.phase1c_smoke` 保留用于独立验收。

如果当前仓库已有本机验收依赖和数据，复用 Git 忽略的 `eval/local`。新环境先安装 `requirements.txt`、`requirements-postgres.txt` 与 `requirements-milvus-lite.txt`，再准备本机 PostgreSQL 与独立的 `rag_migration_dev_*` 数据库。连接字符串使用 `postgresql+asyncpg`，由 `RAG_MIGRATION_PG_URL` 注入。

本机已有的验收配置可以这样使用：

```powershell
$py = '.\.venv\Scripts\python.exe'
$local = (Resolve-Path 'eval/local').Path
$env:PYTHONPATH = "$local\migration-deps;$local\milvus-phase1c-deps"
$env:RAG_MIGRATION_PG_URL = [IO.File]::ReadAllText("$local\phase1c-final-browser\browser.url").Trim()
$env:RAG_PHASE1C_MODEL_MODE = 'fixture'
$env:RAG_PHASE1C_MILVUS_URI = "$local\phase1c-final-browser\browser.db"
$env:RAG_PHASE1C_MILVUS_COLLECTION = 'rag_migration_final_browser'
$env:USE_TORCH = '0'
$env:USE_TF = '0'
& $py -m alembic upgrade head
& $py -m uvicorn backend.phase1c_dev:create_phase1c_dev_app --factory --host 127.0.0.1 --port 8001
```

新开发库在启动前可用 `& $py -m backend.cli.seed_phase1c_dev --username <自选测试账号>` 初始化，命令交互读取密码。脚本只接受本机独立开发库，已有账号的密码和权限保持原样。验收库已有账号时，可以用同一指令创建自己的测试账号。

另开一个 PowerShell：

```powershell
cd frontend-react
$env:BACKEND_PROXY_TARGET = 'http://127.0.0.1:8001'
npm.cmd run dev -- --host 127.0.0.1 --port 15171 --strictPort
```

固定模型模式用于开发、手写练习与演示存储链路。真实模型模式要求显式授权，并使用已准备好的历史向量集合。Standalone 需独立服务和独立数据库后再验收。未迁移的接口会明确提示不可用，开发入口不回退到 SQLite 或 ChromaDB。

### 回归命令

从仓库根目录复用前述依赖路径。测试库连接与开发库分开，Lite 测试路径使用新名称。

```powershell
$env:PYTHONPATH += ";$((Resolve-Path tests).Path)"
$env:RAG_MIGRATION_TEST_PG_URL = [IO.File]::ReadAllText("$local\pg16-sandbox\test.url").Trim()
$env:RAG_MIGRATION_PG_URL = $env:RAG_MIGRATION_TEST_PG_URL
& $py -m alembic upgrade head
& $py -m alembic check
$env:RAG_MIGRATION_LITE_TEST_DIR = $local
$env:RAG_MIGRATION_MILVUS_DATABASE = 'default'
$env:RAG_MIGRATION_MILVUS_URI = "$local\dev-tests-$([guid]::NewGuid().ToString('N')).db"
$env:HF_HUB_OFFLINE = '1'
& $py -W ignore::ResourceWarning -m unittest discover -s tests
```

前端在 `frontend-react` 运行 `npm.cmd test`、`npx.cmd tsc -b`、`npm.cmd run lint` 和 `npm.cmd run build`。浏览器验收脚本 `tests/phase1c_browser_smoke.py` 使用本机 Chrome、Playwright 和独立测试账号。真实故障测试使用专用 PostgreSQL 和 Lite，验收数据禁止指向稳定演示库。

## 手写练习

以下两个 TODO 有专用测试。普通回归会跳过；手写完成后显式开启。审批事务和 Milvus 检索过滤继续作为阅读任务。

### 知识库重命名

- 练习文件 `practice/rename_knowledge_base.py`。
- 课程参考 `hm-insurance/agent-service/app/modules/chat_threads/service.py` 的 `ChatThreadService.rename()`。
- 阅读本项目 `backend/modules/knowledge_bases/router.py`、`schemas.py`、`repository.py`，完成后对照 `service.py`。
- 输入为 `AsyncSession`、知识库 ID、名称及描述。输出为 `KnowledgeBaseItem`。在一个事务内锁定并更新记录，保留 ID、角色和创建时间，处理不存在、同名冲突与并发。Router 已负责模块授权。
- 验收时要求四项通过，涉及改名、权限及输入边界、冲突回滚和并发。

```powershell
$env:RAG_MIGRATION_TEST_PG_URL = [IO.File]::ReadAllText("$local\pg16-sandbox\test.url").Trim()
$env:RAG_RUN_RENAME_EXERCISE = '1'
& $py -m unittest tests.test_postgres_catalog.RenameExerciseTests -v
Remove-Item Env:RAG_RUN_RENAME_EXERCISE
```

### 当前生效版本过滤

- 练习文件 `practice/current_document_filter.py`。
- 课程参考 `hm-insurance/agent-service/app/rag/retriever.py` 的 `ParentChunkRetriever.retrieve()`。
- 阅读本项目 `backend/modules/documents/models.py` 的逻辑文档与索引任务关系，再读 `retrieval.py`。完成后对照 `repository.py` 的 `visible_documents()`。
- 输入为知识库 ID，返回选择有效文档 ID 的 SQLAlchemy `Select`。必须核对知识库、存储会话、逻辑文档的当前指针、启用状态、版本生命周期和索引任务状态。
- 测试直接执行练习代码生成的 SQL，与独立导入库中的期望结果对照。不存在的知识库应返回空结果。

```powershell
$env:RAG_MIGRATION_PG_URL = [IO.File]::ReadAllText("$local\pg16-sandbox\import.url").Trim()
$env:RAG_RUN_DOCUMENT_FILTER_EXERCISE = '1'
& $py -m unittest tests.test_document_filter_exercise -v
Remove-Item Env:RAG_RUN_DOCUMENT_FILTER_EXERCISE
```

两个练习都不修改稳定演示数据。重命名测试只在独立测试库中创建并清理临时记录。版本过滤测试只读导入库。
