# PostgreSQL 与 Milvus 开发指南

`master` 用于 SQLite + ChromaDB 稳定演示。`dev` 保留该演示入口，同时提供 PostgreSQL + Milvus Lite 开发入口，涵盖核心 RAG 和工单审批。以下 PowerShell 命令均从仓库根目录执行，前端启动命令另开终端。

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

开发入口为 `backend.dev_app:create_app`。本机验收使用 PostgreSQL 16、PyMilvus 3.0.4 和 Milvus Lite 3.2.2。原生 FastAPI 和 React 无需 Docker。PostgreSQL 路由和连接池统一由 `backend/postgres_app.py` 装配。独立固定模型冒烟入口位于 `tests/phase1c_smoke.py`。

如果当前仓库已有本机验收依赖和数据，复用 Git 忽略的 `eval/local`。新环境先安装 `requirements.txt`、`requirements-postgres.txt` 与 `requirements-milvus-lite.txt`，再准备本机 PostgreSQL 与独立的 `rag_migration_dev_*` 数据库。连接字符串使用 `postgresql+asyncpg`，由 `RAG_MIGRATION_PG_URL` 注入。

本机已有 `eval/local` 验收配置时，可以从仓库根目录一键启动：

```powershell
.\start-dev-backend.ps1
```

脚本复用固定模型验收库和 Milvus Lite 数据，必要时启动本机 PostgreSQL，并在 `127.0.0.1:8000` 前台运行后端。按 Ctrl+C 停止后端。如果端口上已有固定模型后端，脚本会提示直接访问。使用此脚本时，前端的 `BACKEND_PROXY_TARGET` 设为 `http://127.0.0.1:8000`。

需要手动配置时，可以用下面的命令在 8001 端口启动：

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
& $py -m uvicorn backend.dev_app:create_app --factory --host 127.0.0.1 --port 8001
```

新开发库在启动前可用 `& $py -m backend.cli.seed_phase1c_dev --username <自选测试账号>` 初始化，命令交互读取密码。脚本只接受本机独立开发库，已有账号的密码和权限保持原样。验收库已有账号时，可以用同一指令创建自己的测试账号。

另开一个 PowerShell：

```powershell
cd frontend-react
$env:BACKEND_PROXY_TARGET = 'http://127.0.0.1:8001'
npm.cmd run dev -- --host 127.0.0.1 --port 15171 --strictPort
```

固定模型模式用于开发与验收存储链路。真实模型模式要求显式授权，并使用已准备好的历史向量集合。Standalone 需独立服务和独立数据库后再验收。未迁移的接口会明确提示不可用，开发入口不回退到 SQLite 或 ChromaDB。

新栈会用首条问题自动填写默认会话标题，保留手动设置的名称。新版流程助手使用审批规则和结构化表单，工单状态通过 PostgreSQL 保存，Dify 通知通过工单事件投递。旧版文本字段提取和独立模拟流程随稳定版保留。

### 第四周同题验收

按下文回归命令设置测试依赖及 `RAG_MIGRATION_TEST_PG_URL` 后，在根目录运行以下命令。脚本使用独立知识库和临时 Milvus Lite 集合，复用 79 条文档向量和原题的查询向量，输出独立报告。

```powershell
& $py -m eval.dev_week4_retrieval --output eval/local/dev-week4-retrieval.json
```

获得费用授权后可为命令加 `--live --confirm-paid`，另设 `RAG_PHASE1C_ALLOW_PAID=I_ACCEPT_MODEL_CHARGES`，并选择真实入口允许的 `LLM_MODEL`。实际生成最多 25 次，无额外 Embedding 请求。5 道流程题单列，引用及拒答语义仍需复核。每次使用新的输出文件名。

### 混合检索

新栈默认采用向量检索。体验安心保式的 BM25 与向量双路召回时，先准备独立的 `rag_migration_dev_hybrid_*` PostgreSQL 数据库，执行 `alembic upgrade head`，再按本页的方式初始化测试账号和知识库。启动时在当前 PowerShell 中设置：

```powershell
$env:RAG_PHASE1C_RETRIEVAL_MODE = 'hybrid'
$env:RAG_PHASE1C_MILVUS_URI = "$local\hybrid-dev.db"
$env:RAG_PHASE1C_MILVUS_COLLECTION = 'rag_migration_hybrid_dev'
```

继续使用 `fixture` 模式的启动命令，上传少量 Markdown 测试资料。混合集合保存带章节路径的子块正文，由 Milvus 生成 BM25 稀疏向量。两路各取最多 10 个候选，RRF 融合后复核生效版本、回查并去重父块，再按问答的 Top-K 截断。Lite 使用 Jieba，Standalone 使用课程配置中的中文分析器。

### 工单审批与 Dify 通知

在已运行 `alembic upgrade head` 的本机独立开发库创建演示账号。已有符合角色、部门和权限要求的账号可以直接使用。初始化命令保留已有同名账号的原设置，请为演示选用新用户名。

```powershell
& $py -m backend.cli.seed_phase1c_dev --username demo-applicant --ticket-role applicant
& $py -m backend.cli.seed_phase1c_dev --username demo-approver --ticket-role approver
& $py -m backend.cli.seed_phase1c_dev --username demo-admin --ticket-role admin
```

三个账号归属「工单演示部」。已有管理员时，可以直接在「设置 → 用户管理」新增账号、编辑工作邮箱或调整模块权限。用 `demo-admin` 登录后，在「设置 → 审批规则」把「工单演示部 / 请假」分配给 `demo-approver`。用申请人提交请假，再用审批人到「工单中心」处理。管理员可在侧栏「执行日志 → 工单自动化记录」查看投递状态。

未开启投递时，通知事件会留在「待发送」。需要验证真实投递时，在「设置 → 用户管理」为申请人和审批人填写你能控制的测试邮箱，并确认 Dify 工单工作流已发布。在 `.env` 中配置 `DIFY_TICKET_API_BASE_URL`、`DIFY_TICKET_API_KEY`，再设置以下开关。地址和密钥的配置见 [Dify 工单工作流](deployment.md#dify-工单工作流)。

```dotenv
RAG_PHASE1C_ENABLE_TICKET_DELIVERY=1
DIFY_TICKET_APPROVER_EMAIL_ENABLED=true
DIFY_TICKET_APPLICANT_EMAIL_ENABLED=true
```

停止旧后端后，在项目根目录重新执行 `powershell -ExecutionPolicy Bypass -File .\start-dev-backend.ps1`。如果曾在 PowerShell 中设置同名环境变量，先执行 `Remove-Item Env:RAG_PHASE1C_ENABLE_TICKET_DELIVERY -ErrorAction SilentlyContinue`，让启动读取 `.env`。用管理员登录，在「执行日志 → 工单自动化记录」确认页面显示「Dify 投递已开启」。此前积压的事件可在详情中逐个发送。

「已收到回执」表示 Dify 返回了成功回执。需要确认邮件送达时，再核对测试邮箱和邮件服务记录。投递失败可在核对 Dify 日志后使用同一事件编号重试。进程在发送中断开时，事件可能停在「发送中」，需要先核对 Dify 结果再处理，当前没有自动回收机制。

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

可单独核验导入数据的当前生效版本查询。以下命令使用只读校验，连接必须指向本机历史导入库：

```powershell
$env:RAG_MIGRATION_PG_URL = [IO.File]::ReadAllText("$local\pg16-sandbox\import.url").Trim()
$env:RAG_VERIFY_IMPORTED_DOCUMENT_VISIBILITY = '1'
& $py -m unittest tests.test_postgres_document_visibility -v
Remove-Item Env:RAG_VERIFY_IMPORTED_DOCUMENT_VISIBILITY
```

项目分层、运行入口和阅读顺序见[项目架构学习指南](PROJECT_ARCHITECTURE.md)。
