# 第一阶段真实浏览器验收准备

状态为待授权。阶段 A、B 和已有 13 道真实单轮问答沿用归档结论。此次只验收两轮追问、部分证据、浏览器 SSE 和历史回读，结果另行保存。

## 固定证据

- [合成语料与金标](../eval/synthetic_enterprise_qa.json) 的规范化 JSON SHA‑256 为 `f2f6dd43d78a6ea56e2fcef37ed500b99f4ccea6ed65bece9fc8bc0fde61cd51`。
- 本地忽略路径 `eval/local/synthetic-enterprise-v1-cache.json` 的规范化 JSON SHA‑256 为 `83a6f137aa227e1f701d9eb7fda36c87ee03449d6edcd441ef07276b8806f095`。缓存中的十个文档向量用于索引准备。
- 历史原始报告在 `eval/local/synthetic-enterprise-v1-refusal-verified.json`。其中代码版本字段为 `working_tree`，实际快照无法完整追溯。验收启动前记录此次固定提交的完整 SHA，确认问答、入口和评测依赖未被工作树改动覆盖。

## 启动配置

沿用[开发环境说明](phase1-dev.md)的依赖路径、本机 PostgreSQL 和 Milvus Lite。单独创建 `rag_migration_dev_hybrid_phase1c`，用 Alembic 迁移并通过 `backend.cli.seed_phase1c_dev` 初始化验收账号。以下命令在根目录运行，连接文件和模型凭据保留在 Git 忽略路径。

```powershell
$local = (Resolve-Path 'eval/local').Path
$py = '.\.venv\Scripts\python.exe'
$env:PYTHONPATH = "$local\migration-deps;$local\milvus-phase1c-deps"
$env:RAG_MIGRATION_PG_URL = [IO.File]::ReadAllText("$local/phase1c-browser-final.url").Trim()
$env:RAG_PHASE1C_MILVUS_URI = "$local/phase1c-browser-verified.db"
$env:RAG_PHASE1C_MILVUS_COLLECTION = 'rag_migration_hybrid_phase1c_browser_final'
$env:RAG_PHASE1C_RETRIEVAL_MODE = 'hybrid'
$env:USE_TORCH = '0'
$env:USE_TF = '0'
& $py -B -m alembic upgrade head
& $py -B -m backend.cli.seed_phase1c_dev --username phase1c-browser
& $py -B -m eval.prepare_phase1c_browser
```

已成功导入的专用库直接复用。导入脚本校验摘要、全部缓存输入及维度，遇到已有文档或向量文件会退出，准备过程调用模型零次。

收到授权后，在同一 PowerShell 启动单进程真实应用。下例从固定提交的独立检出启动，沿用原仓库虚拟环境、隔离数据和既有凭据。浏览器提交两轮前通过 `/phase1c/model_mode` 核对选中的模型。

```powershell
$env:RAG_PHASE1C_MODEL_MODE = 'live'
$env:RAG_PHASE1C_ALLOW_PAID = 'I_ACCEPT_MODEL_CHARGES'
$env:RAG_PHASE1C_ANSWER_BUDGET = '2'
$env:RAG_PHASE1C_EMBEDDING_BUDGET = '2'
$env:LLM_MODEL = 'deepseek-v4-flash'
$repo = (Get-Location).Path
$fixed = 'C:\Users\shanzhaguo\.codex\worktrees\phase1c-signoff\enterprise-rag-agent-platform'
Set-Location $fixed
& "$repo/.venv/Scripts/python.exe" -B -m uvicorn backend.dev_app:create_app --factory --env-file "$repo/.env" --host 127.0.0.1 --port 8001
```

另开 PowerShell 启动 React。

```powershell
Set-Location 'C:\Users\shanzhaguo\.codex\worktrees\phase1c-signoff\enterprise-rag-agent-platform\frontend-react'
$env:BACKEND_PROXY_TARGET = 'http://127.0.0.1:8001'
node .\node_modules\vite\bin\vite.js --host 127.0.0.1 --port 15171 --strictPort
```

实际应用使用 `qwen3.7-text-embedding-flash` 的 1024 维向量，L2 与 BM25 分别召回后做 RRF，稠密阈值 0.6，浏览器验收使用父块 Top‑3。查询输入上限 1024 UTF‑8 字节，生成输入的 Prompt、问题与证据共享 4096 字节预算，输出最多 1024 token。查询和生成超时分别为 20 秒和 25 秒，自动重试均为 0。两条固定验收查询与缓存中的原查询文本不同，使用实际适配器重新生成查询向量，不生成文档向量。

## 两轮验收

1. Chrome 打开 React 工作台，在“本机 RAG 验收库”创建新会话，问“临时管理员权限默认多久到期？”。预期答默认 24 小时并引用 `it.md#parent-1`。
2. 在同一会话问“那到期后需要我自己处理吗？另外，生产 VPN 的公网 IP 是什么？”。预期据当前生效制度回答无需手工处理、到期自动撤销并引用 `it.md#parent-1`，另行拒答公网 IP。记录模型调用前的实际检索文本和回查证据，勿记录凭据或用户 Cookie。
3. 记录两轮 Chrome Network 中 SSE 事件的到达时间和顺序，以及终态消息 ID、正文、引用和会话 ID。正文在校验及保存成功后交付。比对 PostgreSQL 消息和刷新后的 React 历史，必须准确恢复两问两答及引用，每条消息仅出现一次。失败后保留证据，停止本轮。
