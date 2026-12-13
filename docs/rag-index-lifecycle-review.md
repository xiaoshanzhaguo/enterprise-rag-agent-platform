# RAG 文档索引生命周期与数据一致性审查

审查日期：2026-11-02。项目：enterprise-rag-agent-platform。

代码版本：`c788a4ed9eb25ca5d98e33296d662c56492b5e11`，提交说明为 `fix: 区分管理员职业角色与IT访问意图`。开始检查时，Git 已跟踪文件无修改；工作区另有未跟踪的项目现状报告、原离线基线和 Task 03 报告。本次保留这些文件，仅新增本报告，不提交 Commit。

## 1. 范围、证据与结论口径

本次只做源码、SQL 定义、前端调用链及测试代码阅读。没有导入或启动业务应用，没有连接现有 SQLite/Chroma，没有执行迁移、清理、重新索引或测试，没有读取 `.env`、调用模型 API、下载权重或安装依赖。

- **代码已确认**：能从实际执行语句、分支或 SQL 中直接定位。
- **静态推导风险**：给出可发生的调用顺序或交错；不表示已在当前数据库中复现。
- **测试仅部分覆盖**：读到了相关测试，但其断言或 mock 范围不能覆盖完整生命周期。
- **未实现**：当前代码范围内没有相应实现或入口。
- **无法确认**：依赖现有数据、实际配置、运行环境或 Chroma 内部行为，本次没有检查。

当前代码具备“前端解析文本 → 切块 → SQLite 持久化 → 可选向量写入 → 分类检索”和顺序重复上传复用记录的基础能力，但没有完整的索引状态、文档版本切换、按文档删除、跨库补偿、后台重试与对账机制。不能把 `/rag_status` 的文档存在或历史关键词评测通过，视为 SQLite 与 Chroma 已一致。

## 2. 关键定位索引

下列行号对应本次审查版本。路径相对项目根目录，可从本报告点击定位。

| 环节 | 文件 / 类 / 函数 / 接口 |
| --- | --- |
| React 上传与大小/格式校验 | [KnowledgeAdminPage.tsx](../frontend-react/src/pages/KnowledgeAdminPage.tsx)，`handleFileChange`、`handleUploadDocument` |
| React JSON 请求 | [knowledgeBaseApi.ts](../frontend-react/src/api/knowledgeBaseApi.ts)，`indexKnowledgeBaseDocument`；[httpClient.ts](../frontend-react/src/api/httpClient.ts)，`apiPost` |
| 旧版文件解析 | [file_parser.py](../frontend/file_parser.py)，`extract_text_from_uploaded_file`、`build_text_fingerprint` |
| 旧版批次上传 | [app.py](../frontend/app.py)，约 1425–1505 行；[api_client.py](../frontend/api_client.py)，`index_uploaded_document`、`clear_indexed_document` |
| 索引接口 | [chat.py](../backend/api/chat.py)，`index_document`，326 行，`POST /index_document` |
| 输入/响应 | [chat_schema.py](../backend/schema/chat_schema.py)，`IndexDocumentRequest`、`IndexDocumentResponse`、`RagStatusResponse` |
| 业务标签推断 | `backend/api/chat.py:infer_document_business_fields`，98 行；不是模型推断 |
| 切分 | [chunker.py](../backend/rag/chunker.py)，`normalize_text`、`split_long_paragraph`、`split_text_into_chunks` |
| SQLite/向量协调 | [store.py](../backend/rag/store.py)，`save_document_chunks`，31 行；`clear_document_chunks`，120 行 |
| 文档写入/查重 | [repository.py](../backend/db/repository.py)，`save_document_with_chunks`，610 行 |
| 文档读取/状态/批量删除 | 同文件 `get_document_chunks`，857 行；`get_document_status`，925 行；`delete_session_documents`，1040 行 |
| SQLite 结构与事务 | [schema.py](../backend/db/schema.py)、[connection.py](../backend/db/connection.py)、[init_db.py](../backend/db/init_db.py) |
| Embedding | [embedding_client.py](../backend/rag/embedding_client.py)，`generate_embeddings`、`generate_local_embeddings`、`generate_remote_embeddings` |
| Chroma | [vector_store.py](../backend/rag/vector_store.py)，`get_chroma_collection`、`build_vector_id`、`upsert_document_chunks`、`delete_session_vectors`、`retrieve_similar_chunks` |
| 检索及过滤 | [service.py](../backend/rag/service.py)，`retrieve_rag_chunks_with_mode`、`retrieve_keyword_chunks`、`build_source_label` |
| 知识库作用域 | [knowledge_bases.py](../backend/rag/knowledge_bases.py)，`build_knowledge_base_storage_session_id`、`can_manage_knowledge_base` |
| 聊天删除 | `backend/api/chat.py:clear_chat_session`，约 239 行，`DELETE /chat_session/{session_id}`；`repository.delete_chat_session`，517 行 |
| 检索命中日志 | `repository.save_rag_query_with_hits`，1070 行；[agent_service.py](../backend/services/agent_service.py)，检索后调用该函数 |

## 3. 当前实际执行流程

### 3.1 上传与原始文件

**React 管理端，代码已确认：**

1. `handleFileChange` 接收浏览器 `File`，仅允许 `.md`、`.txt` 后缀。
2. 点击上传时检查目标知识库、分类、文件选择和文件大小（最多 2 MiB）。
3. 调用 `File.text()` 读取文本；没有调用后端文件解析服务。此路径没有旧版的 GBK 编码回退。
4. 发送 JSON 到 `/index_document`，字段含 `session_id`、`document_text`、`file_name`、知识库、分类、部门、`process_status`。
5. 当前上传会话固定为 `react-admin-knowledge-upload`，`user_role` 固定模拟 `kb_admin`。
6. 成功后显示响应并刷新 `/rag_status`；catch 显示错误，finally 解除上传中状态。按钮的上传中状态属于 UI 防重复操作，不是服务端幂等锁。

**原始文件保存：未实现。** 这条后端链路不接收 multipart，不写入原始文件目录或对象存储。浏览器中保留所选文件对象；后端最终持久化文档描述和分块文本，没有原始字节、完整正文独立列或原始文件路径。PDF 原件同样没有后端归档链路。

**旧 Streamlit：** `extract_text_from_uploaded_file` 在前端 Python 进程读取上传字节，解析后仍通过 JSON 提交文本。批量文件逐个请求；后一个失败不会撤销前面成功的文档。`rag_index_state` 仅在该前端会话内记批次 MD5 和成功状态，不是持久化索引任务，也不替代数据库查重。

### 3.2 后端先做什么、何时创建 SQLite 记录

`index_document` 的实际顺序：

```text
检查公共知识库上传角色字符串
  → normalize_knowledge_base_id
  → document_text.strip；空正文返回 400
  → split_text_into_chunks；无块返回 400
  → infer_document_business_fields（文件名 + 前 500 字规则）
  → 校验/归一化 knowledge_base_type；非法分类返回 400
  → 合成部门、流程类型、process_status
  → store.save_document_chunks
      → repository.save_document_with_chunks
          → ensure_chat_session（单独事务）
          → 可选 ensure_knowledge_base、知识库存储会话（各自提交）
          → 查重；复用或插入 documents + document_chunks
          → commit SQLite
      → 仅当 RAG_RETRIEVAL_MODE == vector：生成 Embedding，Chroma upsert
  → 返回 IndexDocumentResponse（默认 HTTP 200）
```

因此，解析/切分发生在 SQLite 文档插入前；向量化发生在 SQLite 文档及全部块提交之后。父级会话、知识库记录的建立不与文档主事务合并；后续失败可能留下这些父级记录。

输入校验失败发生在文档写入前时，不会由这条接口创建文档。存储层或 Embedding/Chroma 异常没有索引专用捕获与补偿，会向上冒泡；通常成为非成功 HTTP 响应，实际代理状态码取决于部署。不能根据前端“上传失败”判断 SQLite 没有写入。

### 3.3 格式、解析与切分

| 路径 | 当前实际支持 | 失败处理 / 限制 |
| --- | --- | --- |
| React 管理端 | `.md`、`.txt`，浏览器文本读取 | 后缀与 2 MiB 检查；读取/请求失败显示错误；不是服务端格式验证 |
| Streamlit 解析器 | TXT/MD（UTF-8、UTF-8-SIG、GBK）；文本型 PDF（`pypdf.PdfReader`） | 编码无法识别、PDF 解析异常、无可提取文字均返回错误；页面显示错误并停止当前操作 |
| FastAPI | JSON 中任意 `document_text` | 无 `UploadFile`、服务端 PDF/DOCX/Excel/OCR 解析器；不能依据文件名推断服务端解析了该格式 |

PDF 各页非空文本以空行拼接，页码在此时丢失。当前没有解析器版本、页码、字符偏移、标题层级字段；章节标题即使出现在文本中，也不是独立结构化 Metadata。

`split_text_into_chunks` 使用字符数而非 token 数：默认目标 360 字符、重叠 40 字符；规范换行和过多空行，按段落聚合；超长段落按行再按固定字符切；遇到新章节标题不继承上一节重叠。重叠文本在新块前拼接时未重新强制截到 360，因此 360 是目标长度，不是严格上限。

### 3.4 Chunk ID 是否稳定

- `documents.id`：SQLite `INTEGER PRIMARY KEY AUTOINCREMENT`。
- `document_chunks.id`：SQLite 自增主键，对外部代码别名为 `db_chunk_id`。
- `chunk_index`：每份文档从 1 开始的顺序号，返回时别名为 `chunk_id`。
- 重复请求复用同一文档时，返回已有块及其原 ID；重新插入新文档、删除后重新上传时会产生新 ID。
- 不存在跨版本、跨数据库的内容寻址 Chunk ID，也没有 `chunker_version`。
- 引用标签是 `file_name#chunk-n`。同名文档有多个版本时，该标签不能唯一定位文档；内层虽然有 `document_id`，展示标签及部分响应没有携带它。

## 4. SQLite 与 Chroma 数据结构及关联

### 4.1 SQLite

| 表 | 关键字段 | 约束及生命周期作用 |
| --- | --- | --- |
| `knowledge_bases` | `id`、名称、`owner_role` | ID 主键；角色字段不是登录身份 |
| `chat_sessions` | `id`、mode、title | 文档归属父记录；公共知识库使用内部会话 |
| `documents` | `id`、`session_id`、`knowledge_base_id`、`file_name`、`content_hash`、`source_type`、分类、部门、流程类型/状态、`created_at` | `session_id` 外键 `ON DELETE CASCADE`；`knowledge_base_id` 当前无外键；没有文档去重唯一约束、版本链、索引任务状态或模型版本 |
| `document_chunks` | `id`、`document_id`、`file_name`、`chunk_index`、`chunk_text`、长度、创建时间 | `document_id` 外键级联删除；没有 `(document_id, chunk_index)` 唯一约束或页面信息 |
| `rag_queries` / `rag_hits` | 查询、路由、答案；命中的 `document_chunk_id` | `rag_hits.document_chunk_id` 外键引用 SQLite 块，块删除会级联删除命中日志 |
| `deleted_chat_sessions` | session ID、删除时间 | 防止已删除聊天被迟到写入重新创建；不记录向量清理进度 |

数据库默认配置为 `sqlite:///./data/app.db`，由 `get_connection` 解析路径，开启 `PRAGMA foreign_keys = ON`。文档及其块在一个数据库连接事务中提交，数据库内部可回滚该事务；这不包含此前已提交的父级记录，也不包含后续 Chroma 操作。

部分文档仓储函数使用 `with get_connection()` 而没有 `closing`；连接上下文负责事务，不保证立即关闭连接。此处没有把连接生命周期管理作为跨库一致性机制。

### 4.2 Chroma Collection 与向量关联

`get_chroma_collection()` 延迟导入 `chromadb`，用 `PersistentClient(path=...)` 和 `get_or_create_collection(name='rag_chunks')`。默认目录配置为 `./data/chroma`，Compose 挂载 `/app/data`。未显式指定 collection 距离度量、Embedding 模型指纹或 schema/generation。

```text
SQLite documents.id
    └── document_chunks.document_id
            └── document_chunks.id（db_chunk_id）

Chroma id = "{storage_session_id}:{db_chunk_id}"
Chroma metadata.document_id = SQLite documents.id
Chroma metadata.db_chunk_id = SQLite document_chunks.id
```

两边确实携带相同的 `document_id`，但 Chroma 的主 ID 不是 document ID，而是作用域会话 + SQLite 块 ID。Chroma 与 SQLite 之间没有数据库外键。

Chroma 保存的 Metadata 包括 `session_id`、`knowledge_base_id`、`document_id`、`db_chunk_id`、`file_name`、`chunk_id`、分类、部门、流程类型、`process_status`。没有页码、内容版本、模型版本、删除状态或索引作业 ID。

企业文档的存储会话为 `knowledge_base:{knowledge_base_id}`，不是上传者聊天会话；私有文档使用原 session。删除普通上传会话不应删除公共知识库资料，现有聊天删除测试对此有 SQLite 层断言。

### 4.3 Embedding 实现

- `embedding_provider=local` 默认模型名为 `BAAI/bge-m3`，`get_local_embedding_model` 延迟创建并缓存 `SentenceTransformer`；`encode(..., normalize_embeddings=True)`。
- `embedding_provider=openai` 使用 OpenAI 兼容 Embedding 客户端；独立 URL/Key 都未配置时复用通用客户端，缺一项时报错。远程接口以最多 10 条文本为一批调用 `embeddings.create`。
- 先生成当前请求全部块的向量，再检查数量与块数一致，最后调用一次 `collection.upsert`。远程较早批次成功、后续批次失败时，当前函数尚未调用 Chroma upsert，但 SQLite 已提交。
- 数量校验不能替代向量维度、模型版本和跨库完整性验证。SDK 内部重试/超时不等价于可追踪的索引任务恢复，本次没有验证 SDK 内部行为。
- 实际部署是否启用 vector、当前模型权重是否存在、当前 collection 使用过哪些模型和维度：**无法确认**，本次不读实际运行配置或数据。

## 5. 重复上传、更新与删除的实际语义

### 5.1 顺序重复上传

`save_document_with_chunks` 计算 `SHA-256('\n\n'.join(chunks))`。查重条件为：

- 公共文档：同 `knowledge_base_id` + 同 `file_name`（包括两者均 NULL）+ 同 `content_hash`。
- 私有文档：同 `session_id` + 同 `file_name` + 同 `content_hash`。

命中时复用旧文档和块，同时更新分类、部门、流程状态等标签；vector 模式仍重新生成向量并 upsert 相同 ID。顺序重传可用于手动补做此前失败的向量写入，但不会跳过重复的模型成本，也没有持久化“待重试”记录。

`content_hash` 是切块后拼接文本的指纹，不是原文件字节指纹。它不包含元数据、解析器/切分器/Embedding 版本；而且 `['a','b']` 与 `['a\n\nb']` 的拼接输入相同，无法表达块边界差异。不能把它当作完整索引配置指纹。

### 5.2 更新文档

没有按 `document_id` 更新正文的接口。

- 同名、同内容、改分类：更新现有 SQLite 标签；vector 模式再覆盖相同向量 ID。向量写入失败时，SQLite 新标签与 Chroma 旧标签可能不一致。
- 同名、不同内容：新增一份 `documents` 和对应块，不清理旧记录或旧向量，也没有“当前版本”切换。
- 同内容、改文件名：视为新文档。
- 关键词和向量检索均没有自动选最新版本。`process_status` 虽被保存，但没有作为 active-only 过滤；它是业务元数据，不是索引 ready/failed 状态。

因此，不能将“上传修订后的同名文件”描述为已实现文档替换。旧制度可能继续召回；相同文件名和局部块序号还可能形成相同的展示引用标签。

### 5.3 删除指定文档

**按文档精确删除：未实现。** 当前没有 `DELETE /documents/{document_id}` 或 document-ID 级服务函数；Chroma 虽保存 `document_id`，现有删除函数只使用 session 过滤。

已实现的两个入口具有不同顺序：

| 入口 | 实际顺序 | 失败窗口 |
| --- | --- | --- |
| `DELETE /clear_document/{session_id}` | vector 模式先 `collection.delete(where={'session_id': ...})`，再 SQL 删除该 session 全部 documents | Chroma 失败则 SQL 尚未删；Chroma 成功但 SQL 失败则 SQLite 文本仍在、向量已无 |
| `DELETE /chat_session/{session_id}` | 先写聊天墓碑并删除 chat session，SQLite 级联删文档/块，再 `clear_document_chunks` | SQLite 已删除而 Chroma 失败时，旧向量残留且无清理任务；请求失败不能回滚此前 SQLite 删除 |

`clear_document_chunks` 两条路径均仅在**当前**模式为 vector 时清向量。如果资料曾经在 vector 模式写入，后来改用 keyword 再删除，历史向量不会清除。日后切回 vector 可能再次检索到已删资料。

`clear_indexed_document` 旧前端辅助清理既不检查 HTTP 状态码，又吞掉请求异常。调用方继续操作不能证明清理成功。React 管理页目前只提供上传、列表和状态，没有按文档删除/更新/重建操作。

## 6. 已实现的保护机制及其边界

| 保护 | 已确认作用 | 不保证的内容 |
| --- | --- | --- |
| 文本和分类校验 | 空文本/空切块、非法分类在写入前被拒绝 | 不限制后端正文大小，不验证原始文件格式 |
| SQLite 文档+块事务 | 同一次主事务的块插入失败可回滚文档和块 | 不回滚父级会话，不回滚已提交 SQL 与外部 Chroma |
| 外键级联 | 文档删块、聊天删文档、块删命中日志 | 不会触发 Chroma 删除 |
| 顺序查重 | 相同范围、文件名、块拼接文本复用记录和 ID | 无数据库唯一约束，不能防并发查重竞争 |
| 稳定 upsert ID | 对同一既有 SQLite 块重复写向量使用相同 ID | 并发产生两个文档后，两组 db_chunk_id 不同，无法去重 |
| Embedding 数量检查 | 防止块数与生成向量数不同仍继续 upsert | 不校验索引模型指纹、版本和向量存量完整性 |
| 检索范围和分类过滤 | keyword 按库/会话、分类；vector 按 Metadata 过滤 | 不是认证授权；不校验向量对应 SQLite 块是否仍存在 |
| 聊天墓碑 + `BEGIN IMMEDIATE` | `ensure_chat_session` 拒绝复活被删聊天 | 不覆盖文档查重事务，也不取消 SQL 提交后的迟到向量 upsert |
| `/rag_status` | SQLite 文档、块数量和标签聚合 | 不查询 Chroma 或显示向量失败；`expires_in_seconds=0` |
| `/health` | SQLite 可连接、向量目录可写探针 | 不检查 collection、模型配置或跨库一致性；本次未调用该接口 |

## 7. 数据一致性失败矩阵

以下是代码顺序推导，**不是现有数据损坏的观测结果**。

| 情况 | SQLite 可能状态 | Chroma 可能状态 | 当前恢复能力 |
| --- | --- | --- | --- |
| 文档 SQL 主事务失败 | 主事务回滚；父级记录可能已提交 | 本请求尚未写向量 | 异常冒泡，无索引任务记录 |
| SQLite 成功，Embedding 失败 | 文档和块完整存在 | 本请求没有新增/更新向量；既有重复项可仍是旧 Metadata | 手动重传同内容可复用块重做；无自动重试 |
| SQLite 成功，Chroma upsert 报错 | 文档和块已提交 | 是否无写入、部分写入或已写但未收到确认，本次无法确认 | 没有状态、补偿、对账；不能把抛错直接等同于零写入 |
| Chroma 成功，SQLite“后置更新”失败 | 当前上传链路没有这样的后置更新步骤 | 不适用 | 不能捏造当前存在 ready 状态更新；真实风险是响应丢失、并发删除或其他后续请求失败 |
| 标签 SQL 更新成功，重向量化失败 | 新标签 | 同 ID 的旧标签或缺向量 | 两种检索方式可能使用不同分类/状态 |
| 当前 keyword 模式删除旧 vector 文档 | 文档/块已删 | 历史向量仍在 | 没有自动清理；切回 vector 可能暴露 |
| 清文档时 Chroma 已删、SQL 失败 | SQLite 块仍在 | 对应向量已无 | keyword 仍可能命中；无清理作业状态 |
| 删聊天后向量清理失败 | 文档/块已级联删除 | 孤儿向量 | 墓碑不负责重试向量删除 |
| 从 keyword 切到 vector | 原有块存在 | 旧文档可能从未向量化 | 无自动 backfill；空结果关键词回退可能掩盖缺索引 |
| 更换 Embedding 模型或维度 | 不记录该变化 | 继续复用同一个 collection | 可能不兼容/报错；实际表现无法在本次确认 |

向量检索直接信任 Chroma 返回的 text 和 Metadata，没有以 SQLite 当前文档/版本为准重新核验。若命中孤儿块，随后 `save_rag_query_with_hits` 又会按 `db_chunk_id` 插入带外键的日志，可能触发外键失败，使 Agent 请求报错。若调用路径不写此日志，仍可能把孤儿向量文本作为证据。因此“残留向量不会被使用”不成立。

`retrieve_rag_chunks_with_mode` 的关键词回退只处理向量函数正常返回空结果；向量异常不在此捕获，不能据此宣称 Embedding/Chroma 故障时会自动降级。

## 8. 并发、幂等及删除竞争

### 8.1 同文档并发索引：应用层没有保证

查重是 SELECT 后 INSERT，文档事务没有包住查重的 `BEGIN IMMEDIATE`，也没有唯一约束。前置 `ensure_chat_session` 的锁在自己的事务提交后已经释放，不能保护后面的文档查重。

可能交错为 A/B 都未查到 → A 插入提交 → B 随后插入另一份记录。SQLite 会串行化写入，但这不等于保证业务唯一性；具体调度也可能表现为锁错误。本次没有实际并发复现，不能断言每次并发都会重复。

重复记录带来两组不同的 `db_chunk_id` 和向量 ID，Chroma upsert 不会把它们合并。默认连接没有应用层重试、文档锁或索引租约。

### 8.2 删除与索引并发：存在迟到写入窗口

```text
A：SQL 文档及块提交，开始慢 Embedding
B：删除聊天/文档，清理 SQL 与当前已有向量
A：Embedding 完成，继续 upsert 先前拿到的块 ID
结果：SQLite 已不存在的块，被迟到向量写入重新留下
```

聊天墓碑只约束后续会话创建；A 已跨过 SQL 提交后，向量函数不会重读墓碑或文档状态。直接清文档也没有文档墓碑/代际令牌。这是静态可达的竞争窗口，尚无并发测试覆盖。

## 9. 问题、风险等级与最小修复建议

P0：当前没有足够证据认定存在必须立即停机的事件；这不是对现网数据或访问安全的背书。P1 表示会影响索引正确性、删除语义或共享环境数据安全；P2 为应排入近期迭代的可靠性缺口；P3 为后续治理或可观测性改善。下表全部为审查建议，本次未实施。

| 编号 | 等级 | 问题 / 触发条件 | 最小修复方向 | 对应模块 |
| --- | --- | --- | --- | --- |
| R1 | P1 | SQL 先提交，向量失败后无状态；列表把持久化块当作已索引；标签可能分叉 | 增加可持久化的向量索引状态/任务与错误，区分 not_requested、pending、ready、failed；返回 document_id、operation_id 和向量状态；复用已有块做幂等重试 | store、repository、schema、index_document、状态页 |
| R2 | P1 | 删除依赖当前模式、两条顺序不同，迟到 upsert 可留下孤儿；无精确文档删除 | 持久化删除意图/代际；检索先排除已删或非当前代际；按库/会话+document_id 清向量并可重试；统一聊天和文档清理协调 | chat.clear_chat_session/clear_document、store、vector_store、repository |
| R3 | P1 | 同名内容变化只追加，旧制度继续召回，引用标签碰撞 | 明确新增与替换两个操作；保留旧版本直至新索引 ready，再原子切换 active version；随后清理旧向量；引用带 document/version 标识 | repository.save_document_with_chunks、schema、service、vector_store、响应类型 |
| R4 | P2 | 并发查重无唯一性保证；内容哈希不包含块边界/切分版本 | 同一 SQL 事务内取锁查重并建立规范化 dedupe_key 唯一约束；向量 upsert 复用持久化块 ID；切分版本单独记录 | repository、schema、chunker |
| R5 | P2 | 模型变化、keyword→vector 无索引兼容检查或重建入口 | 记录 provider/model/dimension/切分版本及 generation；已有块可重建向量；提供显式重建/补齐入口和只读对账，不静默全库重嵌入 | embedding_client、vector_store、索引服务/任务（待新增） |
| R6 | P2 | vector 异常不降级；请求超时后是否已入库不清楚 | 区分可重试索引失败、查询后端故障和 no_hit；按明确策略降级，不吞掉故障；以操作 ID 查询状态并幂等重试 | rag.service、index_document、httpClient、KnowledgeAdminPage |
| R7 | P1（共享部署前） | 公共写入角色由请求字符串决定；clear_document 无认证/资源权限校验，可接收内部知识库存储 session；聊天接口的前缀保护没有覆盖它 | 用服务端身份校验写/删资源归属，阻断外部把内部存储 session 当普通会话操作；私有 session 与公共 KB 命名空间分开校验 | chat.index_document/clear_document、knowledge_bases、认证依赖（待实现） |
| R8 | P2 | 索引请求 session_id 可为空字符串，仓储静默返回 [] 而接口仍回 200 和输入切块数 | schema 校验非空 ID；仓储返回持久化结果，接口据实际 document/chunk 及向量结果响应；统一正文/块数上限 | chat_schema.IndexDocumentRequest、repository、index_document |
| R9 | P2 | 传入公共 knowledge_base_id='session_scoped' 可按该值跨私有会话检索；该字符串同时作为私有记录占位值使用 | 保留值不允许作为外部公共库 ID；用明确 scope 类型和服务端资源授权选择查询条件 | knowledge_bases、repository.get_document_chunks、rag.service |
| R10 | P3 | 原文件、页码、解析/切分版本缺失；引用不能稳定定位具体版本 | 按展示需要保存可追溯来源与解析版本，PDF 保留页码；已有 chunk 可用于重建向量，但不能等价恢复原文件 | parser、schema、chunker、source label |
| R11 | P3 | TTL/max_sessions 配置未用于当前持久化存储；健康检查不能识别缺索引 | 明确长期保存还是过期策略；对外状态不要误称完整向量健康；增加索引统计/对账结果 | config、get_document_status、main.health |

R7/R9 描述的是当前代码授权/作用域缺口，不代表已经发生攻击。本地演示可暂时限定可访问范围，但若准备多人共享，应先解决这些问题。不要将“检索参数由 Tool 工厂绑定”误当成用户权限校验。

R8 的依据是 `IndexDocumentRequest.session_id` 仅为普通 `str`，`save_document_with_chunks` 对空 ID 提前返回，API 不使用仓储写入结果而直接返回 `len(chunks)`。这是静态可推导的虚假成功路径，常规 React 固定 ID 没有触发它，但接口本身仍需校验。

## 10. 测试覆盖审查

本次没有运行测试。此前任务的“87 项通过”不作为本次生命周期测试通过结果。以下只说明现有代码里有哪些测试及其证明边界。

| 目标 | 当前证据 | 覆盖判断 / 缺失 |
| --- | --- | --- |
| 上传 HTTP 请求与解析 | UI fixture 和 eval 会读取样例并直接调用存储；未找到 `/index_document` 完整上传断言 | 缺空正文、空 ID、格式/大小、权限、HTTP 返回与真实持久化结果测试 |
| 文本/PDF 解析失败 | `frontend/file_parser.py` 有错误返回 | 未找到解析器成功/损坏 PDF/扫描 PDF/编码失败单测 |
| 切分 | 安全检索测试和 eval 间接调用真实切分 | 缺标题、长行、重叠边界、确定性和切分版本变化专项测试 |
| 文档更新/替换 | 未找到对应接口和测试 | 缺同名改内容、元数据更新失败、active 版本与旧引用行为测试 |
| 重复索引 | 仓储有顺序查重；无专门生命周期用例 | 缺重复上传计数/ID不变、元数据变化、同名不同内容及并发重复测试 |
| SQLite 文档删除 | `tests/test_chat_sessions.py:test_delete_cascades_but_preserves_shared_docs_and_audit` | 有 SQLite 级联和共享文档保留断言；向量清理函数被 mock，不证明 Chroma 清理 |
| 公共库删除保护 | `test_public_knowledge_base_cannot_be_managed_as_chat` | 只覆盖聊天 get/delete/patch 的 403；未覆盖 clear_document 的内部 session 与权限路径 |
| 查询 Tool / 分类过滤 | `tests/test_knowledge_tool.py`，7 个方法；`test_security_route_boundaries.py:test_security_route_retrieves_real_sample_in_it_scope` | Tool 的 vector 分支使用 mock；有真实 SQLite 样例关键词检索，不是向量写入测试 |
| 空命中回退 | `test_vector_and_keyword_fallback` | 只证明 vector 返回空时切换；不覆盖抛异常、缺失 collection、错误模型维度 |
| Embedding 失败 | 未找到针对写入链路的故障注入 | 缺 SQL 已提交后的失败状态、分批失败及重试幂等测试 |
| Chroma 写入/删除失败 | 未找到 upsert/delete 故障注入或真实临时 collection 生命周期测试 | 缺双边计数、ID、Metadata 一致性与未知提交结果处理 |
| 索引恢复与重试 | 没有持久化索引作业实现 | 缺崩溃重启恢复、状态查询、重试/重建以及失败队列测试 |
| 并发删除/重建 | 聊天墓碑有迟到聊天消息测试 | 未覆盖 SQL 提交后慢 Embedding、删除与 upsert 交错 |
| 部署冒烟 | `tests/docker_deployment_smoke.py` 为显式脚本 | 以 keyword 配置检查部署，不是 Chroma 一致性验收；本次未运行 |
| 评测 | `eval/run_week4.py` keyword 模式准备真实文本块；`test_week4_eval.py` 检查评分、语料和 SSE 适配 | 检索准确率与评测脚本测试不能替代更新/删除/失败恢复测试 |

建议未来先用临时 SQLite + 假 Embedding + 可注入故障的 Fake Collection 验证协调语义；再增加使用预设小向量的临时 Chroma 集成测试，不需要调用外部模型或下载权重。测试必须断言 SQL/向量两边的 ID、数量、Metadata、状态与可检索性，而不只断言 HTTP 200。

## 11. 推荐最小修复顺序

### 第一阶段：让失败可见、可重试，不改检索算法

1. 定义一个文档索引协调入口，复用现有仓储、Embedding 和 upsert；区分文本已持久化与向量 ready。不要把业务 `process_status` 改作索引状态。
2. 在 SQLite 同一事务中记录文档、块和待执行的向量操作/状态；外部写入成功后再确认 ready，失败保留错误和可重试任务。keyword 模式为 not_requested，不应误报为向量失败。
3. 响应返回文档 ID、操作 ID、created/reused 和向量状态；前端显示“文本已保存/向量失败”，可按操作 ID 查询，避免超时后盲目新建任务。
4. 增加 R1/R8 相关故障注入用例。不要只交换 SQLite/Chroma 写入顺序：先写向量同样可能在随后 SQL 失败时产生孤儿。

### 第二阶段：统一删除与并发保护

1. 新增按 document ID 删除入口，删除前持久化 tombstone/代际，先让检索排除待删除文档；统一聊天删除与清文档的协调逻辑。
2. 按历史索引记录决定清理哪些 collection/generation，而不是只看当前检索模式。也不要简单让所有 keyword 请求都强制初始化 Chroma，制造新的硬依赖。
3. 保留可重试的清理操作至确认完成；慢任务写入前后检查代际/删除状态，配合清理补偿处理最后一刻的竞争。
4. 用 SQLite 当前有效块校验向量命中，并处理命中日志的外键竞争；不能只过滤展示而仍将旧文本送入 Prompt。
5. 增加向量删除失败、keyword 模式删旧 vector 文档、慢 Embedding 与删除交错测试。

### 第三阶段：更新语义、唯一性和重建

1. 明确用户操作“新增”与“替换”的区别，定义 logical document 与版本；新版本准备成功后切换可检索版本，之后清理旧版本。
2. 在文档事务内实现可靠查重，使用规范化且非空的作用域/文件名/内容或 dedupe_key 唯一性；不能直接依赖包含 NULL 的普通多列唯一索引覆盖所有情况。
3. 添加唯一约束前先做**只读**历史重复分析，单独制定迁移方案；不在代码修复时自动清除现有记录。
4. 保存模型、维度、切分版本和索引 generation，提供“从已有 SQLite 块重建向量”入口。重建到新 generation 后验证再切换，不直接覆盖在线 collection。
5. 增加只读对账：SQLite 有块但无向量、孤儿向量、Metadata 不同、模型/generation 不符；默认仅报告，修复需显式执行。

若在这些阶段前计划开放给其他用户，R7/R9 的写删权限和作用域隔离应作为共享部署门槛先完成。当前任务不实施这些建议。

## 12. 当前无法确认的事项

- 实际业务 SQLite/Chroma 中是否已经存在重复文档、孤儿向量或 Metadata 分叉，以及数量和影响范围。
- 本地实际运行的 Embedding provider/model、collection 维度/距离设置、历史模型切换记录、模型缓存与服务可用性。
- 某次 Chroma upsert/delete 报错时的具体原子性与磁盘持久化结果；应用未记录足够状态，本次不运行故障试验。
- 当前部署是否有代码以外的认证网关、额外限流/备份/定时修复作业；仓库未提供对应生命周期实现，不据此猜测外部设施存在。
- 真实并发下某次请求会重复写入还是抛锁错误；静态上缺少业务唯一性保证，但没有执行竞争测试。

本次没有检查或改变现有数据。后续如要确认数据存量，应先单独设计只读对账，再决定迁移、补齐或清理方案。

## 13. 最值得优先解决的三个问题

1. **向量索引失败没有持久状态和恢复入口。** 先解决“文本已保存但向量失败仍看似成功”，建立幂等任务、状态查询和重试。
2. **删除与迟到向量写入缺乏统一协调。** 先阻止已删资料重新被召回，再做按文档、跨模式、可恢复的清理。
3. **同名文档更新没有版本替换语义。** 防止旧制度与新版同时召回，并让引用稳定定位具体文档版本。
