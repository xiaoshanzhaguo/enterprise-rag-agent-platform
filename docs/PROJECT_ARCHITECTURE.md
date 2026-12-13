# 知行工作台项目架构与阅读指南

从 [开发指南](phase1-dev.md) 选择运行入口。日常阅读以 `dev` 的 PostgreSQL + Milvus Lite 链路为主，覆盖知识问答、工单审批和通知。

## 目录导航

```text
backend/
├── main.py             SQLite 稳定演示入口，装配完整业务路由
├── dev_app.py          PostgreSQL + Milvus 开发入口，显式选择模型模式
├── postgres_app.py     共享 PostgreSQL 应用装配、鉴权依赖和连接池生命周期
├── config.py           模型、SQLite、ChromaDB 与外部集成配置
├── modules/
│   ├── workspace/      PostgreSQL 登录、会话令牌和用户权限
│   ├── knowledge_bases/ 知识库重命名及事务
│   ├── document_categories/ 文档分类，SQLite 管理接口与 PostgreSQL 模型
│   ├── documents/      上传、索引、发布、删除、检索及流式问答
│   ├── conversations/  PostgreSQL 会话、消息与历史读取
│   └── tickets/        已独立验证的 PostgreSQL 审批事务
├── rag/                解析、切分、向量适配器、检索、证据和工具
├── prompt/             Prompt 模板和组装
├── llm/                语言模型客户端
├── api/                稳定版 HTTP 路由与共享鉴权依赖
├── services/           稳定版 Agent、工单通知、索引及版本等业务服务
├── schema/             稳定版及共享的请求、响应和 SSE 契约
├── db/                 PostgreSQL 会话基础设施与 SQLite 数据访问
└── cli/                数据导入、测试种子、向量审计及故障恢复入口
alembic/                PostgreSQL Schema 历史迁移
frontend-react/         React 工作台，页面、API 和样式
frontend/               旧 Streamlit 入口，仍由独立镜像使用
integrations/           Dify 简化知识问答的部署、DSL 和评测
tests/                  业务回归、真实服务集成、故障注入和浏览器脚本
eval/                   第四周离线评测及 R4 Gold、指标和检索实验
docs/                   架构、开发、部署和历史交付记录
```

运行时依赖、测试输出和备份集中在已忽略的 `eval/local/` 等位置。可在 VS Code 本地 `files.exclude` 中隐藏 `eval/local`、`.venv`、`node_modules`、`__pycache__` 和 `data/chroma`。这些路径中的数据和配置仍可供启动或回退使用。

## 应用怎样启动

| | 稳定版 | 新栈开发版 |
|---|---|---|
| FastAPI 入口 | `backend.main:app`，通过 `startup_event()` 调用 `init_database()` | `backend.dev_app:create_app --factory`，再调用 `create_postgres_app()` 注册路由 |
| 关系数据 | SQLite 保存用户、工单、消息、文档与任务 | PostgreSQL 保存已迁移的用户、消息、文档与任务。Alembic 独立管理 Schema 升级 |
| 向量 | ChromaDB，支持配置 SQLite 关键词检索或失败回退 | Milvus Lite 或独立 Standalone，开发入口执行 Milvus 检索 |
| 模型 | `backend/config.py` 读取环境与本地配置 | `PostgresSettings` 读取 `RAG_MIGRATION_PG_URL`，`dev_app.py` 读取 Milvus 配置并要求指定 `fixture` 或 `live` |
| 业务范围 | SQLite + ChromaDB 的完整工作台 | 已接通核心 RAG、工单提交与审批、审批规则、Dify 投递记录及重试 |

FastAPI 的 `Depends(get_postgres_session)` 在每个请求作用域打开 `AsyncSession`。连接池由应用 lifespan 创建并释放。Router 校验输入、鉴权和转换错误。Service 定义事务边界，Repository 发出查询、行锁及写入。以重命名为例，`KnowledgeBaseService.rename()` 启动事务，Repository 锁定并刷新记录，数据库唯一约束决出并发同名请求，Router 把对应冲突映射为 409。

课程参考是 `hm-insurance/agent-service/app/main.py` 的 lifespan 与集中路由装配、`app/infra/database.py` 的请求级异步 Session，以及 `app/modules/chat_threads/` 的业务分层。这里继续使用项目自己的配置、驱动和 HTTP 契约。

## 沿请求阅读业务链路

| 链路 | `dev` 开发入口 | 稳定版入口 |
|---|---|---|
| 登录与权限 | `modules/workspace/router.py:login()` → `WorkspaceService.login()` → `WorkspaceRepository`。后续请求由 `current_postgres_user()` 解析 Cookie 与会话，由各路由检查模块权限 | `api/workspace_auth.py:login(), current_user(), require_module()`，SQLite 持久化 |
| 知识库管理 | `modules/documents/router.py:list_bases(), list_categories()` 提供读取。重命名由 `modules/knowledge_bases/router.py:edit_knowledge_base()` → `KnowledgeBaseService.rename()`。新增、删除知识库及分类写入仍由稳定版提供 | `api/chat.py:knowledge_bases(), create_knowledge_base(), edit_knowledge_base(), remove_knowledge_base()` → `rag/knowledge_bases.py`；分类由 `modules/document_categories/router.py` 处理 |
| 文档上传与索引 | `modules/documents/router.py:extract(), upload_compatible()` → `rag/document_text.py:extract_document_text()`、`modules/documents/indexing.py:stage_version(), execute_index()` → `rag/milvus_adapter.py:MilvusChunkStore`。元数据与任务先提交，向量 RPC 在数据库事务外执行，随后核对任务状态 | `api/chat.py:read_document_text(), index_document()` → `IndexManagementService` → `services/rag_indexing.py` → `rag/index_adapters.py` |
| 版本发布与删除 | `modules/documents/router.py:publish(), remove()` → `service.py:publish_version()`、`deletion.py:stage_deletion(), execute_deletion()`。PostgreSQL 当前版本指针控制可见性，Milvus 按稳定 ID 写入或清理。部分管理操作保留 Phase 1C 专用 HTTP 路径 | `api/document_versions.py` → `DocumentVersionService`。删除由 `api/document_deletion.py:delete_document(), retry_deletion()` → `services/document_deletion.py` |
| RAG 检索 | `modules/documents/qa.py:load_evidence()` → `retrieval.py:retrieve()` → `repository.py:eligible_document_ids()` → Milvus 预过滤 → `hydrate_visible_chunks()` 二次检查并回读正文 | `api/chat.py:agent_stream()` → `services/agent_service.py:run_agent_stream()` → `services/agent_router.py:route_question()` → `rag/tools.py:create_knowledge_search_tool()`，按配置走向量或关键词，结合改写及回退 |
| Agent、审批与通知 | `/agent_stream` 提供知识问答。`modules/tickets/router.py` 调用 `service.py:submit(), decide()` 在 PostgreSQL 事务中保存工单和通知事件，提交后由 `delivery.py:deliver_event()` 领取和投递 | Agent 意图、工具调用与工单中心分别见 `services/agent_service.py`、`api/process_tickets.py:create_ticket(), decide_ticket()`。工单和通知事件先落库，随后由 `services/process_ticket_events.py:deliver_ticket_event()` 投递 |
| SSE 与历史 | `modules/documents/router.py:stream()` → `qa.py:generate_deltas()` → `persist_answer()`。事件为 `workflow_start → delta → final`，失败发 `error`。最终校验引用和当前生效版本，提交消息后才发 `final`。刷新由 `modules/conversations/router.py:session_detail()` → `owned_history()` 恢复 | `api/chat.py:agent_stream(), chat_session_detail()`，分别进入稳定版 Agent 服务和 SQLite 会话读取。两条链路使用 `utils/stream_helper.py:to_sse()` |

React 从 `frontend-react/src/pages/` 发起操作，经 `src/api/` 请求 FastAPI。开发时在 Vite 的 `BACKEND_PROXY_TARGET` 选择相应后端。新栈支持管理员维护用户、部门和审批规则。部门改名会同步更新用户归属和审批规则，工单仍可查看其提交时的部门名称。文档分类支持新增、编辑和删除，已有文档按稳定分类 ID 关联。部分版本管理接口仍待对齐。

## 阅读顺序

| 阶段 | 先看什么 | 读懂后应能解释 |
|---|---|---|
| 1. 启动与依赖 | `backend/dev_app.py:create_app()` → `postgres_app.py:create_postgres_app()` → `db/postgres.py:get_postgres_session()` | 应用级连接池、请求级 Session、哪一层负责提交 |
| 2. 权限与事务 | `modules/workspace/router.py:current_postgres_user()` → `modules/knowledge_bases/service.py:rename()` | Cookie 与权限的区别、行锁与唯一约束各防什么 |
| 3. 文档和向量 | `modules/documents/indexing.py:stage_version(), execute_index()` → `service.py:publish_version()` → `deletion.py:execute_deletion()` | 两个存储没有共享事务时，如何用状态、CAS 和稳定 ID 恢复 |
| 4. 检索与回答 | `modules/documents/repository.py:visible_documents()` → `retrieval.py:retrieve()` → `qa.py:persist_answer()` → `router.py:stream()` | 为什么查询前、召回后和持久化前均需校验生效版本，为什么 final 必须在提交后 |
| 5. Agent 与工单 | `services/agent_router.py:route_question()` → `services/agent_service.py:run_agent_stream()`，另读 `api/process_tickets.py:decide_ticket()` 和 `process_ticket_events.py` | 问答工具与工单写入的边界，审批与外部投递怎样处理异常 |
| 6. 测试与评测 | `tests/test_postgres_documents.py`、`tests/test_phase1c_crash.py`、`tests/phase1c_browser_smoke.py`、`eval/run_week4.py`、`eval/r4/run_baseline.py` | 真实存储与固定模型各证明什么，文件级命中、Chunk 证据召回与生成质量的区别 |

## 保留的兼容边界

- 正式切换到 PostgreSQL + Milvus 前，先补齐知识库与文档管理剩余接口。用相同的 React 页面验收权限、状态恢复和持久化后，再退役旧运行入口。
- 当前的 `api/`、`services/`、`schema/` 和 SQLite Repository 仍被稳定入口或两栈共享逻辑调用。等相应业务迁移并通过 API、权限和回归验收后再整理各模块。
- `tests/phase1c_smoke.py` 是使用独立临时 Lite 集合的 FastAPI 工厂。`tests/phase1c_browser_smoke.py` 是连接运行中 React 的验收脚本。真实服务专项由测试环境变量控制，运行命令见[开发指南](phase1-dev.md)。
- `backend/cli/` 的数据导入、手动恢复和向量核验面向不同操作，Alembic 历史版本供旧库升级。Gold 与历史实验依赖文件路径和摘要，继续保留在 `eval/`。
