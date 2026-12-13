# enterprise-rag-agent-platform 项目现状分析报告

> 检查日期：2026-11-02（Asia/Shanghai）。这是对当前代码快照的分析，不是生产上线验收证明。
>
> 本次只阅读代码、执行已有离线检查并新增本报告；未修改业务代码、重构、安装依赖、调用真实模型或 Webhook，也未提交 Git Commit。

## 1. 阅读结论与状态口径

项目已经具备可复用的“企业知识问答 + 流程申请辅助”主链路，主要入口是 React，后端是 FastAPI。Agent 当前是**代码控制的路由与固定步骤编排**，知识库检索已封装为 LangChain `StructuredTool`；它还不是由模型自主选择多个工具、反复执行的通用 Agent。

现阶段最需要补齐的是部署构建输入、真实权限边界、知识索引一致性和当前版本的端到端验证。继续增加展示页面或直接引入复杂 Agent 框架，优先级低于这些工作。

本报告使用四种状态：

| 标记 | 含义 |
| --- | --- |
| A：代码验证已实现 | 已定位实际实现；如有本次自动测试证据，会另外注明。不能仅凭 A 推断外部服务已在线。 |
| B：已实现但测试不足 | 有实际代码，但真实依赖、完整链路、规模或异常场景尚未充分验证。 |
| C：尚未实现 | 只有表结构、设计/文档预留，或在检查范围内未发现实现。建议新增的模块也不属于现有能力。 |
| D：当前无法确认 | 依赖本机服务状态、凭据、模型权重、实际数据等，本次没有运行验证。 |

以下代码路径均相对于项目根目录。证据以源码、配置和本次检查为主；旧文档和已保存评测报告只作历史记录。

## 2. 项目基本信息

| 项目 | 本次检查结果 |
| --- | --- |
| 仓库目录 | `E:/Study/Python+AI/Python-Project/enterprise-rag-agent-platform` |
| 项目标识 | `enterprise-rag-agent-platform`；当前界面仍显示“知行工作台”，并非已全部改成“知行” |
| 当前分支 | `master` |
| HEAD | `e760fc83f05e2a95690836330b4e346bb0e732ad` |
| HEAD 说明 | `feat(chat): 增加会话更多菜单及重命名删除确认弹窗` |
| HEAD 作者时间 | `2026-10-31T15:42:09+08:00` |
| 检查开始时工作区 | 干净，`git status --short` 无输出 |
| 报告生成后的预期变更 | 仅新增 `docs/project-current-status.md`；HEAD 不变 |
| 后端应用版本 | `backend/main.py` 中 `FastAPI(..., version="0.1.0")` |
| 前端包信息 | `frontend-react/package.json` 名称 `frontend-react`，版本 `0.0.0`，不是独立产品版本管理 |

### 2.1 目录与技术栈

```text
backend/
  main.py, config.py       应用入口与配置
  api/                    聊天、知识库、流程、反馈 HTTP 接口
  schema/                 Pydantic 请求/响应契约
  services/               Agent、普通聊天、固定工作流、申请、执行摘要
  llm/                    ChatModel 创建、消息转换、invoke/stream 适配
  prompt/                 基础提示词、模式提示词、意图/改写/提取模板
  rag/                    切分、关键词、Embedding、Chroma、知识库 Tool
  db/                     SQLite 建表、增量补列、原生 SQL 仓储
  models/chat_model.py     空占位；不是实际模型调用入口
frontend-react/            React + TypeScript + Vite 主界面
frontend/                  保留的 Streamlit 界面、文件解析及 API 客户端
eval/                      JSONL 用例、评测脚本、历史报告与逐条复核结果
integrations/n8n/          Webhook 模拟流程模板
integrations/dify/         独立 Dify 部署准备、DSL、提示词、文档清单和评测
tests/                    Python 离线测试、隔离浏览器验收服务、Docker 冒烟脚本
deployment/nginx.conf      静态站点、SPA 回退和后端/SSE 代理
docs/                     设计、验收、部署、演示与样例企业文档
data/                     本地 SQLite、向量库等运行数据
```

主要语言是 Python、TypeScript/TSX、CSS，n8n Code 节点包含 JavaScript，另有 YAML/JSON 配置。

依赖声明与实际环境应分开看：

| 范围 | 当前证据 |
| --- | --- |
| Python 依赖声明 | `requirements.txt` 固定 FastAPI 0.136.0、Pydantic 2.13.2、langchain-core 1.4.0、langchain-deepseek 1.1.0、ChromaDB 1.0.15、sentence-transformers 3.3.1、httpx 0.28.1 等；还同时包含 Streamlit、OpenAI SDK、langchain-openai、pypdf |
| 本次 Python 环境 | `.venv` 的 Python 3.13.9；上述抽查依赖版本与声明一致 |
| 前端声明 | React 19、React Router 7、Vite 8、TypeScript 6、lucide-react；版本范围配合 `package-lock.json` |
| 本次前端环境 | Node v24.22.1，React 19.2.7、React Router 7.18.1、Vite 8.1.3、TypeScript 6.0.3 |
| 容器环境声明 | Python 3.11-slim、Node 22-alpine 构建 React、Nginx 提供静态站点；与本次宿主机环境不同，不能互相替代验收 |

## 3. 整体架构与核心业务流程

### 3.1 后端模块划分

| 模块 | 真实职责与定位 |
| --- | --- |
| `backend/main.py` | 创建应用，注册三个 router，启动时初始化数据库，提供 `/health` |
| `backend/api/chat.py` | 会话 CRUD、三个流式入口、知识库清单、文本入库、检索预览和索引状态；目前文件职责较集中 |
| `backend/api/processes.py` | 字段提取、提交申请、执行记录分页与详情 |
| `backend/api/feedback.py` | 回答反馈、负反馈处理、乐观版本校验 |
| `backend/services/agent_router.py` | 六类意图识别、是否检索和 Query Rewrite，模型失败后规则回退 |
| `backend/services/agent_service.py` | Agent 三阶段流程、检索工具调用、拒答或答案生成、字段提取分支、元数据与 trace |
| `backend/services/chat_service.py` | 普通聊天/文本模式，可附带 RAG；与 Agent 入口不是同一条处理链 |
| `backend/services/workflow_engine.py` | 固定的“总结→分析→建议”文本工作流；不是 n8n 流程引擎 |
| `backend/services/process_submission.py` | SQLite 先记录、调用 Webhook、校验回执、落执行状态 |
| `backend/db/*_repository.py` | 原生 sqlite3 SQL；没有 ORM/独立 Unit of Work 抽象 |

### 3.2 主前端模块

`frontend-react/src/routes/AppRouter.tsx` 注册以下页面，共用 `layouts/MainLayout.tsx`：

| 路由 | 页面与功能 |
| --- | --- |
| `/chat` | `ChatWorkspacePage.tsx` 管理最近 50 个会话、URL 会话编号、创建/切换/重命名/删除；`ChatPage.tsx` 负责提问、流式回答、检索范围、引用与过程信息 |
| `/admin/knowledge` | `KnowledgeAdminPage.tsx` 选择知识库与分类、上传文本、查看文档状态 |
| `/workflow` | `ProcessAssistantPage.tsx` 提取字段、人工补充、确认提交、恢复申请编号和查询结果 |
| `/logs` | `ExecutionLogPage.tsx` 读取流程记录，支持状态/编号筛选、分页及详情 |
| `/eval` | `EvaluationResultPage.tsx` 展示构建时的历史质量快照；`RoutingComparisonPanel.tsx` 展示路由专项；`FeedbackReviewPanel.tsx` 读取可处理的真实反馈 |

`api/` 下按业务封装请求，`types/` 定义前端类型。状态主要由 React hooks 管理，没有全局状态库。旧版 `frontend/app.py`、`api_client.py`、`state_manager.py`、`renderers.py` 仍保留，不能把旧版能力直接视为 React 已支持。

最新会话交互已有实际代码：主标题固定“智能问答”；每条会话右侧的 `SessionActionsMenu.tsx` 提供重命名/删除，`SessionActionDialog.tsx` 使用原生 `<dialog>.showModal()` 弹窗，删除需要再次确认。操作目标按 `actionId` 而非强制当前会话确定。

### 3.3 主链路

```mermaid
flowchart TD
  UI[React 智能问答] --> API[POST /agent_stream]
  API --> Router[模型意图分类 + Query Rewrite / 规则回退]
  Router --> Scope[确定知识库与分类]
  Scope --> Tool[StructuredTool: search_knowledge_base]
  Tool --> Search[关键词 / Chroma 向量 + 无命中时关键词回退]
  Search --> Branch{处理分支}
  Branch -->|流程申请| Extract[提取用户提供的六字段 JSON]
  Branch -->|需要证据但无命中| Refuse[固定无依据拒答]
  Branch -->|有证据或普通对话| Model[ChatModel stream]
  Extract --> Save[保存回答、引用和执行摘要]
  Refuse --> Save
  Model --> Save
  Save --> SSE[SSE final 返回 React]
  Form[流程助手页面] --> ExtractAPI[POST /process_fields/extract]
  ExtractAPI --> Confirm[人工核对并确认]
  Confirm --> Submit[POST /process_applications]
  Submit --> DB[(SQLite 先记录申请)]
  DB --> N8N[n8n Webhook 模拟流程]
  N8N --> Ack[校验回执 + 更新 SQLite]
```

注意：Agent 的流程申请分支**不会自动提交 n8n**。目前“智能问答里提取流程字段”和“独立流程助手页面确认提交”是两条入口；`ChatPage.tsx` 没有把 `process_extraction` 直接变成可提交表单的完整桥接。

## 4. 数据库与持久化设计

状态：A。定义在 `backend/db/schema.py`，`init_db.py` 负责创建表和缺失列，`connection.py` 只支持 SQLite URL 并开启 `PRAGMA foreign_keys = ON`。

| 表 | 数据与关系 |
| --- | --- |
| `chat_sessions` | TEXT 会话主键、模式、标题、创建/更新时间 |
| `chat_messages` | 消息、原始内容、顺序、JSON 元数据；关联会话，级联删除 |
| `deleted_chat_sessions` | 删除墓碑；阻止聊天迟到写入重新创建已删除会话 |
| `knowledge_bases` | 知识库名称、描述、`owner_role`；没有真实用户/租户模型 |
| `documents` | 存储会话、知识库 ID、文件名、内容哈希、分类/部门/流程类型/状态 |
| `document_chunks` | 文档外键、局部 chunk 序号、正文、长度；随文档级联删除 |
| `rag_queries` | 检索问题、Top K、实际检索模式、路由/理由/改写、知识库范围、答案 |
| `rag_hits` | 查询与命中 chunk 的关联、排名、分数 |
| `n8n_execution_records` | 申请编号、状态、输入输出、错误、HTTP 状态和执行时间；会话/消息删除时 `SET NULL` 保留记录 |
| `answer_feedback` | 以 assistant 消息 ID 为主键的最新反馈、处理状态、说明和 `revision`；随消息级联删除 |
| `eval_cases` / `eval_results` | 已建表；没有发现业务仓储或评测脚本向这两表写入，现有评测使用 JSONL/JSON 文件 |

关键实现：

- `ensure_chat_session()`、`delete_chat_session()` 使用事务与删除墓碑；`save_chat_message()` 保存引用/路由/执行摘要等元数据。
- 公共文档放在 `knowledge_base:{id}` 内部存储会话下，删除普通聊天不会删除公共文档；`tests/test_chat_sessions.py` 验证了边界。
- `n8n_execution_records.request_id` 有唯一索引，`start_process_execution()` 先占位，重复请求返回 409，相关并发场景有离线测试。
- `answer_feedback` 一条回答保留一份最新反馈；`review_feedback()` 校验 `expected_revision`，冲突返回 409。不是完整反馈事件历史，也没有处理人身份记录。

需要完善：没有版本化迁移工具；`documents.knowledge_base_id` 未声明到知识库表的外键；未见用户/组织/权限表。部分仓储使用 `with get_connection()`，该写法提交/回滚事务但并不保证显式关闭连接；新仓储已部分采用 `closing()`，连接生命周期尚未完全统一。

## 5. RAG 知识库模块

### 5.1 文档接入、解析与切分

状态：文本主链路 A，完整文档平台 B。

1. React `KnowledgeAdminPage.handleFileChange()` 仅允许 `.md`、`.txt`；`handleUploadDocument()` 限制 2MB，使用 `File.text()` 读文本。
2. `POST /index_document` 接收 `IndexDocumentRequest.document_text` JSON，**不是 multipart 文件上传接口**，后端不解析 PDF 文件。
3. `infer_document_business_fields()` 基于文件名和前 500 字做分类/部门/流程类型推断；请求可显式提供元数据。
4. `split_text_into_chunks()` 先规范换行，再按段落、Markdown/章节标题和长段落拆分。默认 `chunk_size=360`、`overlap=40`，计量是字符而非 token；拼接重叠后并非严格 360 字上限。
5. `save_document_with_chunks()` 将文档与 chunk 保存到 SQLite；按范围、同文件名和 chunk 内容 SHA-256 去重。
6. 只有 `RAG_RETRIEVAL_MODE=vector` 时，`save_document_chunks()` 才同步写 Chroma；keyword 模式不做向量化。

旧版 `frontend/file_parser.py::extract_text_from_uploaded_file()` 有 txt/md 编码尝试和 pypdf 文本 PDF 解析，遇到扫描件返回需 OCR 的提示。**不能据此说 React 已支持 PDF、OCR、Word、Excel 或复杂表格解析。** 本次未专门验证这些解析路径。

### 5.2 Embedding 与 Chroma

状态：接入代码 A，真实依赖链路 B/D。

- `embedding_client.py` 支持 `local` 和 `openai` 两种 provider。
- local：惰性创建并缓存 `SentenceTransformer(settings.embedding_model)`，默认 `BAAI/bge-m3`，`encode(..., normalize_embeddings=True)`。
- openai：使用 OpenAI 兼容 `embeddings.create()`，每批 10 条；可独立设置 `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY`，未单独配置时复用通用客户端。不能默认认为聊天服务地址一定提供该 Embedding 模型。
- `vector_store.py::get_chroma_collection()` 使用 `chromadb.PersistentClient` 与 `rag_chunks` collection。
- `upsert_document_chunks()` 写文档、向量和 metadata，向量 ID 为 `session_id:db_chunk_id`。
- `retrieve_similar_chunks()` 将距离转换为 `1 / (1 + distance)` 分数，按默认 0.6 阈值筛选。collection 创建没有显式指定距离空间，因此该分数不能宣传为已校准的 cosine 相似度或概率。
- 本次没有下载权重、调用远程 Embedding 或重新执行真实 Chroma 向量检索。现有 Tool 测试中的向量/回退断言主要通过 mock 完成。

### 5.3 关键词、回退与过滤

| 能力 | 结论与证据 |
| --- | --- |
| 关键词检索 | A。`retriever.py::tokenize()` 使用英文词和中文二字片段；`retrieve_top_chunks()` 以重叠计数、整句加分、匹配密度排序，并设短中文问题/覆盖率门槛 |
| 向量检索 | A/B。`retrieve_similar_chunks()` 代码完整，但本次没有真实向量端到端复测 |
| 向量无命中回退关键词 | A。`service.py::retrieve_rag_chunks_with_mode()`，由 `rag_keyword_fallback_enabled` 控制；本次相关 mock 测试通过 |
| 检索异常时自动降级 | 未实现统一异常降级；上述回退主要处理“返回空命中”，不能把 Embedding/Chroma 抛异常等同于已回退成功 |
| 真正混合检索 | C。没有并行稠密/稀疏召回、RRF/加权融合、BM25 或 reranker；现有机制是串行回退 |
| Metadata Filter | A，但范围有限。Chroma 用知识库 ID 或会话 ID作为基础条件，分类用 `$and`；关键词先限定数据库范围再按 `knowledge_base_type` 筛选 |
| 部门/状态等过滤 | metadata 已存储 `department`、`process_type`、`process_status`，但当前查询没有提供通用过滤接口，也没有自动排除 draft/archived 文档 |

默认配置是 `keyword`，这是 `backend/config.py`、根 `.env.example` 和 Compose 的默认值，不代表当前实际部署一定选择了向量检索。

### 5.4 Prompt 增强、引用与拒答

状态：A，语义可靠性仍属 B。

- `build_rag_context_from_chunks()` 把命中文本、文件名、chunk 序号、分数和检索方式组装为证据上下文，要求以 `[来源: 文件名#chunk-n]` 引用。
- `agent_service._retrieve_agent_rag_chunks()` 先调用改写问题，无命中时再用原始问题调用同一个知识库 Tool。
- `run_agent_stream()` 将命中、实际查询、路由信息、回答及每条消息的引用快照保存到 SQLite；前端能按回答恢复来源，而不是把整段历史共用一份引用。
- 非流程申请且“需要知识库但没有命中”时，Agent 分支直接输出固定拒答，不再让回答模型猜测。
- 流程申请分支即使没命中，也可提取用户明确提供的字段；这是字段整理，不是基于缺失制度作审批结论。
- **普通 `/chat_stream` 和 `/workflow_stream` 的无依据处理主要依赖提示词**，没有完全复用 Agent 的固定拒答短路。
- 有命中但不包含所问细节时，仍主要依赖模型服从证据约束；运行时没有逐句证据支持检查或引用合法性拦截。引用指标验证存在于离线评测，不等于线上强制校验。

### 5.5 RAG 数据生命周期的实际缺口

以下均来自代码顺序和查询条件，不是已经复现的所有线上故障：

- SQLite 文档事务提交在 Chroma upsert 之前，两者没有共同事务、索引状态表或补偿任务；向量化失败可能留下“SQLite 有文档、向量缺失”的不一致。
- 同名文件内容变化会新增文档，没有明确的“替换旧版本/只检索当前版本”操作；同名不同文档的局部 chunk 序号可能形成相同展示来源标签。
- keyword 入库后切换 vector，没有自动批量补建历史向量；更换模型/维度也没有模型指纹、版本集合或重建机制。
- `clear_document_chunks()` 是否删向量取决于**当时**的检索模式；删除跨 SQLite/Chroma 也不具备原子性。
- `RAG_STORE_TTL_SECONDS`、`RAG_STORE_MAX_SESSIONS` 仍在配置中，但当前 SQLite 持久化仓储没有对应 TTL/容量淘汰实现，`get_document_status()` 返回 `expires_in_seconds=0`。不能把配置项当成已生效的清理任务。
- 当前管理员界面缺少按文档 ID 的删除、替换、版本恢复和重建入口；`/clear_document/{session_id}` 是按存储会话清理的较粗粒度接口。

## 6. Agent、Tools、编排与记忆

### 6.1 Router 与意图识别

状态：A。

`AgentRouteType` 有六类：`knowledge_qa`、`process_apply`、`it_support`、`finance_process`、`product_doc`、`irrelevant`。

`route_question()` 优先调用 `_decide_need_knowledge_base_by_llm()`，模型以 temperature=0 返回路由、布尔检索开关、理由和改写 query；JSON 解析失败或调用失败后使用 `route_question_by_rules()`。规则区分“咨询申请条件”和“明确发起申请”，也处理产品发布治理、IT 安全制度等边界。关闭 RAG 不会取消流程申请识别，但会关闭检索。

限制：模型结果不是严格 Pydantic 路由协议，未知类型会回到默认分类，模型失败被捕获后通常静默回退；`rewritten_query` 限长 120 字。意图分类和改写只输入当前 `question`，未使用多轮历史做指代消解。

### 6.2 Tool Calling 与多步骤能力

| 能力 | 当前结论 |
| --- | --- |
| LangChain 知识库工具 | A。`rag/tools.py::create_knowledge_search_tool()` 返回 `StructuredTool`，名称 `search_knowledge_base` |
| 工具输入契约 | A。`KnowledgeSearchInput` 只有 `query` 且 `extra='forbid'`；session/知识库/分类/Top K 在工厂中绑定，工具输入不能额外指定范围 |
| 实际调用者 | A。`agent_service.py` 的 Python 代码显式执行 `knowledge_tool.invoke({"query": ...})` |
| 模型自主 Tool Calling | C。未发现 `bind_tools`、`AIMessage.tool_calls`/`ToolMessage` 分发循环或模型自主挑选/组合工具的实现 |
| LangChain Retriever | C。现有 `rag/retriever.py` 是自定义关键词函数，不是 `BaseRetriever`；目前选用的是 Tool 封装 |
| 固定多步骤流程 | A。Agent 有判断→检索→生成；另一个 `workflow_engine.py` 有总结→分析→建议 |
| 动态任务规划/重规划 | C。没有通用 planner-executor、工具注册分发器、最大迭代步数、任务图检查点或持久化恢复 |
| n8n 执行 | A/B。后端 HTTP 服务接了一个已定义模拟流程；它不是 ChatModel 可自主调用的写入 Tool |
| Skills 加载 | C。业务代码中没有技能目录扫描、manifest/schema、版本、技能路由、受控装载和执行接口；Codex 的开发辅助技能不属于产品运行能力 |

固定文本工作流三个步骤都主要围绕原始输入生成，没有把前一步的结果构造成动态依赖图。应区分这类工作流、问答 Agent 和 n8n 自动化三种概念。

### 6.3 多轮上下文与记忆

状态：会话持久化 A，智能记忆 B/C。

- SQLite 保存消息、标题和元数据；前端按 URL `?session=` 恢复，最近列表上限 50。
- `ChatPage.tsx` 发送最近 12 条 complete 消息；Agent 的 `_build_agent_model_history()` 再筛选步骤外壳、用户/assistant 配对，默认最多留 6 条模型历史。
- 后端模型上下文来自请求的 `history`，不是根据 `session_id` 强制从数据库重建的可信历史。
- 没有 token 预算压缩、摘要记忆、长期用户记忆、偏好记忆或历史检索。上下文存在不等于已经实现长期 Memory。
- 切换会话会 Abort 前端流接收并过滤迟到事件；不能据此保证后端正在执行的同步模型调用已经取消。

## 7. 大模型、Prompt 与 SSE

### 7.1 模型封装与 Prompt

状态：A。

- 真实模型入口是 `backend/llm/client.py::get_client()`，缓存 `ChatDeepSeek`；业务通过 `BaseChatModel` 标注与适配层访问，不直接遍布 OpenAI chat 调用。
- `llm/chat_model.py` 将 dict 转为 `SystemMessage` / `HumanMessage` / `AIMessage`，`invoke_chat_model()` 调用 `.invoke()`，`stream_chat_model()` 调用同步 `.stream()` 并抽取文本块。
- 意图分类、会话标题和字段提取使用 invoke；问答与固定文本工作流使用 stream。当前没有基于 async ChatModel 的完整异步执行链。
- `prompt/agent_prompts.py` 将意图、改写规则和 JSON 示例封装为 `PromptTemplate`；`process_prompts.py` 封装字段提取模板，且把用户输入视为待提取数据。
- `prompt_builder.py`、`agent_service.py`、`workflow_engine.py` 仍有格式化字符串和内嵌 Prompt。`prompt_templates.py` 主要是模式字符串字典，不是全部提示词都已模板化或有版本管理。
- `ProcessFields` 严格校验六字段：申请类型、申请人、部门、权限级别、审批人、补充信息；拒绝额外字段，缺失值为 null，`missing_fields` 由服务端重算。

配置差异：`Settings` 默认模型是 `deepseek-chat`，根 `.env.example` 示例是 `deepseek-flash`，历史主评测使用 `deepseek-chat`。本次未读取真实密钥或确认当前运行时模型选择，应在后续验收中明确记录配置。

### 7.2 SSE 协议与容错

状态：A；更完整的连接治理 B。

- 三个入口：`POST /agent_stream`、`/chat_stream`、`/workflow_stream`，返回 `StreamingResponse(media_type="text/event-stream")`。
- `schema/chat_schema.py::StreamEvent` 定义 `workflow_start`、`step_start`、`delta`、`step_complete`、`final`、`error`，含 session、task、step、metadata、is_final 等字段；message_id 可空。
- `utils/stream_helper.py::to_sse()` 输出 `data: {JSON}\n\n`。事件种类在 JSON 内，没有使用 SSE 的独立 `event:` 字段。
- Agent 的 final 附持久化 assistant 消息编号、路由、引用及执行摘要；其他两个流入口的 final 没有同等完整的消息编号/trace 保证。
- React `api/chatApi.ts::streamAgentAnswer()` 通过 POST fetch 读流，支持 UTF-8 分块、CRLF 和末尾无空行，校验 session_id；断流缺少 final/error 会明确报错，不自动重发。
- 没有心跳、递增事件序号、Last-Event-ID/断点续传、服务端取消协议或独立 SSE 事件 schema 的前端运行时完整校验。
- `get_client()` 在聊天接口创建 StreamingResponse 之前执行；初始化失败不一定被内部 generator 的 error 事件覆盖。不能认为所有错误都会统一变成 SSE error。

### 7.3 日志与执行摘要

- `ExecutionTrace` 使用 UUID 和 `perf_counter()`，记录 routing/retrieval/answer 的耗时、完成/失败/跳过、路由、命中数、回答策略。
- 完整回答的摘要保存到消息 metadata；异常分支有同 trace_id 的 SSE error 和 warning 日志，但没有统一的持久化失败 Agent Run 表。
- total_ms 不是浏览器端到端耗时，也不覆盖最终保存/发送的全部过程；没有 token 用量、费用、首字延迟和统一指标出口。
- 未发现统一请求日志中间件、统一异常处理器、日志脱敏策略或完整分布式追踪配置。部分异常转友好 HTTP 提示，部分聊天错误直接 `str(e)` 返回，应统一审查信息暴露与排错能力。

## 8. 流程申请与 n8n

状态：后端/前端实现 A，真实外部联调 B/D。

`ProcessAssistantPage.tsx` 已实现输入→提取→字段编辑→人工确认→提交→结果查询。前端同步锁和 busy 状态阻止快速重复点击，发送前把 UUID 与申请保存到 sessionStorage；刷新后以查询为主，不自动重发。

后端 `ProcessSubmissionRequest` 要求申请类型、申请人、部门必填，其余字段可空。`submit_process_application()` 的顺序是：

1. `start_process_execution()` 插入 running 记录并占用唯一 request_id。
2. `_call_n8n_webhook()` 使用配置好的 URL、`X-Webhook-Token`、显式超时调用；不跟随重定向、不自动重试，`trust_env=False`。
3. 校验回执 schema、`status='simulated'`、申请编号一致、工单编号和动作列表。
4. 成功保存 simulated；超时保存 timeout；其他调用失败保存 failed；落库异常给出“先核对、勿重复提交”的提示。
5. 页面收到有效结果后展示“流程已触发 / 已记录”、申请编号和模拟工单编号，执行日志从 SQLite 查询。

`integrations/n8n/process_application.json` 实际包括 Webhook、字段校验、三个 Code 模拟节点和回执节点。所谓写表、通知、创建工单，当前只是组装模拟 JSON，**没有真实表格服务、通知发送、授权或审批系统集成**。

缺口：没有执行超时后的自动对账/回调恢复、宕机后 running 状态回收、跨服务事务或外部执行端完整幂等机制。当前防重复是在本地申请编号层面，不能称为跨服务 exactly-once。

## 9. 关键 API 索引

| 接口 | 代码位置 / 用途 |
| --- | --- |
| `GET /health` | `main.py`；数据库可连接、向量目录可写；不代表模型、Embedding、Chroma collection 或 n8n 已可用 |
| `GET /chat_sessions`、`GET /chat_session/{id}` | `api/chat.py`；会话列表/消息恢复 |
| `POST /chat_session`、`PATCH/DELETE /chat_session/{id}` | 会话创建/命名/删除，保护 `knowledge_base:` 保留前缀 |
| `POST /chat_history` | 旧版按模式恢复兼容入口 |
| `POST /agent_stream`、`/chat_stream`、`/workflow_stream` | 三条不同流式链路 |
| `GET /knowledge_bases`、`/knowledge_base_categories` | 知识库与分类列表 |
| `POST /index_document`、`/rag_preview` | 文本索引与检索预览 |
| `GET /rag_status/{id}`、`DELETE /clear_document/{id}` | 文档状态与按存储会话清理 |
| `POST /process_fields/extract` | `api/processes.py`；模型不可用 503、提取失败 502 |
| `POST /process_applications` | 申请提交；重复 409、无效回执 502、配置/存储错误 503、超时 504 |
| `GET /process_applications`、`GET /process_applications/{request_id}` | 执行记录分页/筛选/详情 |
| `POST /chat_session/{id}/messages/{message_id}/feedback` | `api/feedback.py`；针对已保存 assistant 回答提交反馈 |
| `GET /answer_feedback`、`POST /answer_feedback/{message_id}/review` | 反馈列表与带 revision 的处理提交 |

## 10. 评测、测试与本次通过情况

### 10.1 本次实际运行

| 检查 | 结果与范围 |
| --- | --- |
| Python unittest discover | **83/83 通过**，16 个 `test_*.py` 文件，输出 `Ran 83 tests in 12.448s / OK` |
| 前端 Node 原生测试 | **8/8 通过**，覆盖 SSE 解码、跨会话隔离、断流、取消、502、历史引用/反馈/trace 恢复 |
| TypeScript | `tsc -b` 通过 |
| ESLint | 全项目前端检查通过 |
| 当前生产打包 / Docker / 浏览器 E2E | 本次未执行，不能从类型检查或旧截图推断其通过 |
| 真实模型 / 远程 Embedding / n8n / Dify | 本次未调用或启动，无新增在线验收结论 |

实际命令：

```powershell
# 项目根目录，使用已有环境；ResourceWarning 被显式过滤，不表示已修复连接生命周期
.venv/Scripts/python.exe -W ignore::ResourceWarning -m unittest discover -s tests -p 'test_*.py' -q

# frontend-react 目录；本次 node 使用宿主应用自带的现有运行时
node --test tests/chat.test.mjs
node node_modules/typescript/bin/tsc -b
node node_modules/eslint/bin/eslint.js .
```

Python 测试使用 unittest、mock、临时 SQLite，以及部分 FastAPI TestClient/httpx 适配；n8n Code 节点也有显式代码校验。多数模型和向量分支用模拟依赖，不是全部真实服务集成测试。

覆盖分布：Prompt 4；知识库 Tool 7；意图边界 3；产品边界 2；安全路由/检索 3；会话 6；反馈 6；反馈处理 7；执行摘要 6；字段提取 5；提取 API 3；流程提交 6；执行持久化 6；流程日志 3；完整评测指标/适配 11；路由评测 5。

`tests/chat_ui_fixture.py`、`process_ui_fixture.py`、`workspace_ui_fixture.py` 是需显式启动的隔离浏览器验收服务，不是自动 UI 测试套件。当前没有自动覆盖会话“…”菜单、原生弹窗、页面布局和用户操作链路的浏览器测试。`tests/docker_deployment_smoke.py` 也不会被 unittest discover 自动执行。

### 10.2 RAG 和 Agent 评测能力

- `eval/week4_questions.jsonl`：30 题，HR/财务/IT/产品/流程申请/拒答各 5 题，配 12 份样例文档与内容指纹。
- `eval/run_week4.py`：offline 验证规则和检索，不生成假答案；live 调用实际 Agent generator，收集路由、答案、chunk、提取字段和阶段结果。使用隔离临时库，不提交 n8n。
- `week4_metrics.py`：预期文件检索命中；答案引用必须匹配真实召回标签与预期文件；答案关键词按事实组计；流程意图二分类含 TP/FP/FN/TN；六类路由；提取字段逐项严格匹配。
- 拒答正确性依赖与答案 SHA-256 绑定的逐条复核 JSON。出现“没有依据”字样本身不等于语义拒答正确。
- `eval/run_routing_eval.py`：模型路由专项；原 30 题 + 产品 8 题，可追加安全 8 题；记录问题/Prompt 指纹、模型、耗时、模型错误和修复前后变化。它不生成完整答案。
- `eval/run_eval.py` 是较早的检索/上下文评测，“citation_hit”检查的是构造上下文，而非真实生成答案，不能与第四周指标混用。

### 10.3 已保存报告不等于当前版本复测

| 历史文件 | 保存结果 | 正确解释 |
| --- | --- | --- |
| `week4_after_fix_report.json`，2026-10-26 18:51（北京时间） | keyword / Top 3 / deepseek-chat；检索 20/20、引用 20/20、关键词事实组 50/50、拒答复核 5/5、流程二分类 30/30、六类路由 25/30 | 仓库中的历史 live 快照；本次未重跑。报告记录的 Agent service、router、意图 Prompt 文件哈希与当前文件不一致，不能宣称为当前完整代码的全项结果 |
| `routing_after_report.json`，2026-10-28 19:36 | 路由 36/38 | 仅产品路由专项，非完整问答质量 |
| `security_routing_after_report.json`，2026-10-28 20:00 | 路由 45/46；流程二分类 46/46；安全样例检索开关 8/8 | 仅路由专项。余下 `refusal_05`：金标 finance_process、预测 it_support，存在业务分类交叉 |

额外产品/安全问题是开发回归样例，不是第三方盲测。当前没有标准化语义忠实度、逐句引用支持率、召回排序质量、延迟分位数、token/成本等完整指标；也没有动态多工具任务成功率评测，因为该执行器尚未实现。

## 11. 部署与工程化

### 11.1 已有部署代码

- `docker-compose.yml` 默认后端 + React web；Streamlit 使用 `legacy-streamlit` profile，n8n 使用 `automation` profile；数据挂载在 `/app/data`，默认宿主机端口绑定 127.0.0.1。
- `Dockerfile.web` 通过 npm ci 构建 React，再用 Nginx；`Dockerfile.backend` / `Dockerfile.frontend` 安装同一套 Python 依赖及 CPU Torch。
- `deployment/nginx.conf` 提供 SPA 回退、`/api/` 代理、关闭响应缓冲/缓存、180 秒代理读写超时，且 `proxy_next_upstream off` 避免自动重试流程提交。
- Vite 开发代理支持 `BACKEND_PROXY_TARGET`，默认后端 18000；前端 API 默认 `/api`。
- `config.py` 通过 dotenv + frozen dataclass 读取配置；`.env.example`、前端环境示例和 `.dockerignore` 已存在。本次未读取或输出真实密钥。

### 11.2 明确发现的当前构建缺口

**静态确认：当前 `Dockerfile.web` 缺少四份评测 JSON 构建输入。**

`RoutingComparisonPanel.tsx` 导入：

```text
../../../eval/routing_before_report.json
../../../eval/routing_after_report.json
../../../eval/security_routing_before_report.json
../../../eval/security_routing_after_report.json
```

但 Dockerfile 只 `COPY frontend-react/ ./` 和单独复制 `week4_after_fix_report.json`；前四个文件在宿主机存在，不等于它们进入了构建阶段的 `/app/eval/`。因此当前干净镜像构建缺少这些输入，预计 TypeScript/Vite 解析失败。此判断来自 import 与 COPY 的直接核对，**本次没有执行 Docker build，也没有修复**。旧的“React 镜像构建通过”记录不能覆盖后来新增的 import。

### 11.3 其他工程化边界

- 没有发现仓库内 CI 流水线配置，离线测试、构建、浏览器和容器验收尚未形成自动门禁。
- Python 单一 requirements 同时包含后端、旧版 UI 和重型 Embedding 依赖，keyword 演示也会安装较重环境；镜像兼容性需在目标 Python/Node 环境单独验证。
- `apiPost()` 默认没有请求超时；字段提取和提交流程的前端调用没有统一的 deadline。`apiGet` / PATCH / DELETE 已有部分 15 秒超时保护。
- ChatModel 只设置重试次数，没有配置统一显式超时；评测脚本自己覆盖 timeout/retries，不等于生产入口已有同样设置。
- `/health` 仅检测数据库和目录写入，不能证明整套 RAG/模型/自动化就绪。
- SQLite 使用手工补列迁移；未见业务级备份/恢复自动化、部署回滚验证、负载测试、限流或监控面板。

### 11.4 Dify 对照应用

状态：准备与调用代码 A，当前可用性 D。

`prepare_local.py` 固定 Dify 1.18.0，并准备独立 Compose 环境；`compose.local.yaml` 覆盖端口 18080、卷和运行 profile。DSL 定义的是简单 chat 应用，`agent_mode.enabled=false`、tools 为空，Top K 3、不开 rerank，使用独立知识库数据集和自己的模型配置。

`run_eval.py` 调用 Dify `/chat-messages`，检查关键词与来源并保存报告；存在 `acceptance_result.json` 历史结果，标记 `real_dify_api` / passed。它是独立对照应用，FastAPI 生产问答没有调用 Dify。DSL 中的数据集 ID 与本地安装绑定，移植到新实例仍需重新绑定；不能将 DSL 文件存在解释为新环境已经导入并可用。

### 11.5 README 与文档

有实际 README、架构、部署、数据契约、各阶段验收、3 分钟演示、会话/反馈/执行摘要、路由专项和样例知识库文档。可用于交接，但截图、模型名称、测试数量和验收范围会随代码变化而过时。

本次已发现历史完整评测不是当前代码快照、镜像构建输入落后于界面 import 等情况。后续文档应链接到可重跑的命令和报告指纹，不能只维护“已完成”描述。代码中也仍有较多教学式注释、空占位模块和少量旧类型注解，与真实运行入口要区分。

## 12. 安全与多用户适用范围

**当前应定位为本机/受控演示系统，而不是已经具备企业多租户安全边界的成品。**

代码依据：

- 未发现登录、JWT/session 身份认证、服务端用户权限依赖、租户或会话归属校验。
- 知识库上传依赖请求体 `user_role`，React 管理页固定传 `kb_admin`；`can_manage_knowledge_base()` 只是字符串角色白名单。这是模拟角色，不是真正鉴权。
- 检索知识库 ID、聊天 session_id 等可由客户端提交；会话/反馈/流程查询没有绑定经过认证的用户。
- Tool 工厂限制 query 不能修改检索范围，这是有价值的接口约束，但范围仍来自未经身份授权的请求，不能表述成完整 ACL。
- 业务接口缺少统一输入大小/速率限制；React 2MB 上传限制不能替代后端直接调用限制。请求 `history` 允许 system 角色，也需要在真实多用户部署时重新定义可信边界。
- 未验证针对企业资料注入、跨知识库访问、恶意长输入及敏感信息泄露的系统性对抗测试。

这些限制不妨碍本机样例演示，但引入可写工具、真实审批或对外部署前必须处理。

## 13. 能力完成度总表

| 能力 | 状态 | 可复用内容 / 主要边界 |
| --- | --- | --- |
| React 五模块与侧栏 | A/B | 路由、样式、状态与 API 调用已存在；缺自动浏览器回归 |
| 会话持久化、引用恢复、每行菜单和二次确认 | A/B | 代码完整，会话仓储与 SSE 有测试；菜单/弹窗不是现有 8 项测试的覆盖范围 |
| Markdown/TXT 索引、切分与关键词检索 | A | 可以直接复用；规模、版本与后端上传限制需补 |
| 本地/远程 Embedding 与 Chroma | B/D | 可复用接入代码；真实向量链路及重建未充分验收 |
| Metadata Filter | A/B | 知识库/会话/分类已接；部门、状态和权限过滤未完整实现 |
| PromptTemplate | A | 意图、改写、提取可复用；其余 Prompt 仍分散 |
| Agent Router + 固定编排 | A | 六路由、规则回退、原问题重试可复用 |
| 自主 Tool Calling / 动态执行图 | C | 尚无工具选择/循环执行/任务恢复框架 |
| Skills 运行时 | C | 尚无应用级加载、版本、权限和执行机制 |
| 无命中拒答 | A/B | Agent 有固定短路；证据不足/误路由/其他流入口仍需完善 |
| 六字段提取 + 人工确认 + n8n 提交 | A/B | 校验、状态机、幂等占位与前端交互可复用；外部动作仅模拟 |
| 反馈与复核 | A | 可复用持久化与版本冲突控制；无身份与完整历史审计 |
| 评测集/脚本 | A/B | 可复用指纹与指标定义；当前全链路需重跑，不是在线实时评测 |
| eval_cases/results 数据库评测管理 | C | 只有表，未接管理与运行服务 |
| Docker/Compose 交付 | B | 配置存在；当前 web 镜像输入缺失；本次无容器验收 |
| 真实外部服务在线状态 | D | 本次没有确认模型、权重、n8n 激活、Dify 数据集和容器运行情况 |

## 14. 后续开发建议（按优先级）

### P0：先消除确定阻塞和部署边界

| 建议 | 对应模块 | 为什么优先 / 可验收结果 |
| --- | --- | --- |
| 修复 React 镜像的评测资源复制 | `Dockerfile.web`、`RoutingComparisonPanel.tsx`、`tests/docker_deployment_smoke.py` | 当前源码与镜像输入明确不匹配。验收应包含干净构建、SPA 各路由、API 代理和 POST SSE，而不只运行宿主机 Vite |
| 若进入共享/对外环境，先实现真实认证与范围授权 | `api/chat.py`、`api/processes.py`、`api/feedback.py`、`rag/knowledge_bases.py`、数据库 schema | 客户端角色不能作为企业权限。验收需证明跨用户会话、跨知识库读取/写入被拒绝，管理和反馈处理均使用服务端身份；本机演示阶段也应明确边界 |

### P1：稳定现有核心链路

| 建议 | 对应模块 | 为什么优先 / 可验收结果 |
| --- | --- | --- |
| 建立当前 HEAD 的完整质量基线和 UI 回归 | `eval/run_week4.py`、`week4_metrics.py`、`tests/`、`frontend-react/tests/` | 旧的完整答案报告已不能代表当前代码。先保留现有语料与金标，分别记录规则/模型/向量模式，再补会话菜单、弹窗、字段核对、超时不重发的浏览器回归；真实模型评测应单独控制额度与复核范围 |
| 完善索引生命周期与一致性 | `rag/store.py`、`vector_store.py`、`db/repository.py`、`KnowledgeAdminPage.tsx` | 增加索引状态、失败补偿、文档 ID/版本、模型指纹和重建流程，明确同名更新/删除语义。验收应覆盖向量化失败、切模式、换模型、旧版本排除和删后不召回 |
| 统一生产模型超时、流式错误和失败记录 | `llm/client.py`、三个流服务、`execution_trace.py`、`api/httpClient.ts` | 防止字段提取/问答长期悬挂，并可定位失败。统一错误码/trace、显式 deadline、失败 Run 持久化；前端中断不应被宣称为已取消后端生成 |
| 让多轮上下文来源可信且支持追问改写 | `agent_router.py`、`_build_agent_model_history()`、`db/repository.py`、`ChatPage.tsx` | 目前 Router 不读历史，后端依赖客户端 history。先做服务端会话归属和上下文拼装，再处理“那需要谁审批”等指代追问，并设置 token 预算 |
| 对接问答中的流程提取与确认页面 | `agent_service.py`、`ChatPage.tsx`、`ProcessAssistantPage.tsx` | 现在提取 JSON 与提交表单分离。可用受控“转为申请草稿”入口复用六字段；必须由用户确认，不能把普通制度咨询变成自动提交 |

### P2：在可验证边界内扩展 Agent / Tools / Skills

| 建议 | 对应模块 | 为什么 / 推荐验收方式 |
| --- | --- | --- |
| 先建立小型受控工具注册与调用协议 | 复用 `rag/tools.py`，增加工具执行服务及 schema；连接 `agent_service.py` | 不必重写现有 Router。先支持知识库搜索、只读申请状态查询等少数工具，统一输入/输出、授权范围、超时、trace、最大步数和预算，再尝试 `bind_tools` 执行循环 |
| 引入最小 Skills 目录与加载器 | 建议新增 `backend/skills/`，复用 `prompt/` 与工具注册层 | 定义技能名称/版本/说明/输入输出/允许工具，而非把任意 Markdown 或 Python 文件当可执行指令。先做静态登记、schema 校验和人工选择，再考虑自动匹配；用 2～3 个真实场景验收 |
| 提升 RAG 质量，而不是立即堆叠框架 | `rag/retriever.py`、`service.py`、`vector_store.py`、`eval/` | 有对照基线后再选择混合检索、rerank、查询分解或引用校验。优先证明比当前 keyword/回退机制改善，而不是只增加组件数量 |
| 把反馈转成可复核回归样例 | `feedback_repository.py`、反馈 UI、`eval/` | 记录原问题、原答案、来源和修复版本，经人工确认再加入用例；不要自动改金标来提高指标 |
| 补 CI、依赖分层和环境一致性 | Dockerfiles、requirements、前端 lock、建议新增 CI 配置 | 自动运行离线测试、类型/Lint、前端构建和可选容器冒烟；拆分旧 UI/向量依赖，记录 Python/Node/模型版本，减小本地通过而容器失败的差异 |
| n8n 执行对账与真实适配器 | `process_submission.py`、`process_repository.py`、`integrations/n8n/` | 在真实写表/通知/工单前补回调/查询、超时核对、幂等与审计；不要在结果未知时自动重发 |

### 14.1 是否适合继续引入 Agent、Tools、Skills

**适合渐进扩展，现阶段不需要整体推翻。** 已有可复用的 ChatModel 适配、PromptTemplate、StructuredTool、Pydantic 契约、持久化、执行摘要和评测工具。

但目前没有工具调度/任务状态/授权上下文的统一边界。建议顺序是：修复交付与安全范围 → 固定当前质量基线 → 统一工具协议 → 增加一个只读 Tool → 验证受限多步骤执行 → 最小 Skills 加载。是否引入 LangGraph 等框架，应由确实需要恢复、分支、人机确认和图执行的任务决定，不能把加依赖当成功能完成。

## 15. 供后续协作使用的定位清单

| 后续问题 | 首先阅读 |
| --- | --- |
| API 与字段契约 | `backend/api/`、`backend/schema/` |
| 模型、更换 provider、超时 | `backend/llm/client.py`、`backend/llm/chat_model.py`、`backend/config.py` |
| 分类不对/改写失败/追问 | `backend/services/agent_router.py`、`backend/prompt/agent_prompts.py` |
| 未检索/错误过滤/无依据仍回答 | `agent_service.py`、`rag/service.py`、`rag/retriever.py`、`rag/vector_store.py` |
| 文档更新、索引不一致 | `rag/store.py`、`db/repository.py::save_document_with_chunks()`、`vector_store.py` |
| 申请重复、超时或假成功 | `process_submission.py`、`process_repository.py`、`process_submission_schema.py`、`ProcessAssistantPage.tsx` |
| 会话、菜单、弹窗与流串线 | `ChatWorkspacePage.tsx`、`SessionActionsMenu.tsx`、`SessionActionDialog.tsx`、`api/chatApi.ts` |
| 反馈覆盖/处理冲突 | `db/feedback_repository.py`、`api/feedback.py`、`FeedbackReviewEditor.tsx` |
| 评测值是否可信 | `eval/week4_metrics.py`、`eval/run_week4.py`、报告指纹和 `RoutingComparisonPanel.tsx` |
| 容器构建、代理与持久化 | 三个 Dockerfile、`docker-compose.yml`、`deployment/nginx.conf`、`tests/docker_deployment_smoke.py` |

后续修改前应重新核对 HEAD、工作区和运行配置。本报告没有确认真实数据库内容、当前模型服务可用性、Chroma 权重/索引是否就绪、n8n 是否激活、Dify 是否在线，也没有把历史截图和验收记录当成本次实测结果。
