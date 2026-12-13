# RAG 索引状态管理与失败恢复技术方案（R1）

日期：2026-11-02。依据代码：`c788a4ed9eb25ca5d98e33296d662c56492b5e11`。

本文件是**待实现方案**，不是已上线能力说明。仅设计向量索引任务、可观测状态和失败恢复；不实施迁移，不修改业务代码、数据库、原始评测或历史报告，不提交 Commit。

## 1. 当前问题、根因与范围

已从实际代码确认：

- [store.py](../backend/rag/store.py) 的 `save_document_chunks` 先调用 `repository.save_document_with_chunks`，SQLite 提交后才在 vector 模式执行 `upsert_document_chunks`。
- [repository.py](../backend/db/repository.py) 的 `save_document_with_chunks` 在函数内部自行提交；不能在调用结束后补插任务，就声称文档和任务处于同一事务。
- [vector_store.py](../backend/rag/vector_store.py) 的 `upsert_document_chunks` 先生成全部向量，再以 `{storage_session_id}:{db_chunk_id}` upsert；相同已持久化块具备复用 ID 的基础。
- [chat.py](../backend/api/chat.py) 的 `/index_document` 不返回 document ID、操作 ID 或向量状态，`/rag_status` 只聚合 SQLite 文档与块。
- [KnowledgeAdminPage.tsx](../frontend-react/src/pages/KnowledgeAdminPage.tsx) 上传成功后刷新列表；[knowledgeBaseApi.ts](../frontend-react/src/api/knowledgeBaseApi.ts) 走 JSON POST；[httpClient.ts](../frontend-react/src/api/httpClient.ts) 的 POST 没有默认超时或结果恢复协议。
- `process_status` 是业务标签，不能用它表达向量索引是否完成。

根因是持久化提交与外部索引之间没有可靠的操作记录和确认协议。SQLite 与 Chroma 无共同事务；简单把先后顺序调换，不能消除一边成功另一边失败的窗口。

### 1.1 本次推荐方案

新增一张 SQLite `rag_index_tasks` 表，**每份 SQLite 文档对应一个规范索引任务（canonical operation）**。文档、Chunk、任务在同一短事务提交；外部 Embedding/Chroma 在事务外执行；根据结果用条件更新确认状态。首次采用同步执行与显式重试，不引入 Redis、Celery、独立消息队列或长期数据库锁。

任务的操作 ID 长期稳定；多次 attempt 不创建新文档、Chunk 或新的任务 ID。该 ID 标识文档的这项索引工作，不是 HTTP 请求编号，也不是每次尝试的编号。

统一分层为 **API → RAG Indexing Service → Repository / Vector Store**。Service 负责完整业务流程，Repository 只负责 SQLite 事务和任务状态，Vector Store 通过 Embedding 适配器负责向量生成和 Chroma 操作。第 5 节明确兼容入口；底层 `store.py` 不反向导入或调用 Service。

### 1.2 非目标及能力边界

- 不改变关键词/向量召回、分类过滤、阈值、回退和 Agent Router。
- 不实现文档删除协调、旧版本切换、跨 collection 模型迁移或权限重构。
- 不清理已有重复数据，不自动重建历史向量。
- 不承诺 exactly-once 模型调用；承诺相同任务的向量 ID 不因重试变化，并把外部执行与状态确认的不确定性显式记录。
- 不把索引 ready 当作实际检索质量或 collection 永久完整的保证。
- R1 不解决删除与迟到 upsert 的竞争；不通过偷偷改检索过滤来声称已解决 R2。

## 2. 状态及转换

### 2.1 持久化状态

| 状态 | 含义 | 进入条件 | 允许的后续行为 |
| --- | --- | --- | --- |
| `not_requested` | 文本及块已保存，本任务尚未请求向量索引 | 新文档在 keyword 模式保存 | 不调用模型；以后显式以 vector 上传相同输入时可转 pending |
| `pending` | 向量任务已持久化，可能待领取，也可能正在执行 | 首次 vector 保存、显式启用向量或获准重试 | 只有成功领取者执行；其他请求只读当前回执 |
| `ready` | 本任务的全部块 upsert 正常返回，且成功确认已提交 SQLite | 持有执行 token 的成功 attempt 完成 | 相同输入重复上传/重复 retry 只返回现有结果，不再付费或写向量 |
| `failed` | 本次 attempt 失败且失败状态已成功记录 | Embedding、Chroma、输入校验或恢复过程报错 | 保留文档/块和错误；满足条件后显式重试 |

`failed` **不意味着 Chroma 一条都没有写入**。客户端报错时，外部操作可能已成功；只表示业务没有完整确认本次工作完成。

`pending` 不增加 `running` 枚举：`attempt_token IS NULL` 表示尚无执行者，非 NULL 表示已领取。查询接口公开 `execution_claimed` 和领取时间，不公开内部 token。前者提供显式“继续执行”，后者只允许查询；是否领取必须以服务端最新 CAS 结果为准。

### 2.2 历史数据的 unknown

迁移前已有文档但没有任务记录时，API 派生 `status='unknown'`、`tracking_source='legacy_untracked'`、`operation_id=null`。`unknown` 不写入新任务表，不等于失败或 not_requested。

这避免把已有向量文档误标为“未请求过”，也避免未经验证就标 ready。新建 keyword 文档必须有 not_requested 任务；旧文档在 keyword 模式重复上传仍可维持 unknown，不隐式生成向量。只有用户显式在 vector 模式索引该文档，才为它创建新管理任务。

### 2.3 状态转换图

```mermaid
stateDiagram-v2
    [*] --> not_requested: 新文档以 keyword 保存
    [*] --> pending: 新文档以 vector 保存
    not_requested --> not_requested: keyword 重复请求
    not_requested --> pending: 显式 vector 请求
    pending --> pending: 领取执行或读取已有回执
    pending --> ready: upsert 返回且确认事务提交
    pending --> failed: 失败状态成功持久化
    failed --> pending: 版本匹配的显式 retry
    ready --> ready: 相同输入重复上传或 retry
```

补充：崩溃或状态写入失败时，数据库可能一直保留 pending。不能凭客户端超时将其改 failed，也不能由 GET 状态查询触发执行。确认旧执行已停止后，维护恢复将其标 failed/interrupted，再由正常 retry 进入 pending。

## 3. 推荐数据结构

### 3.1 为什么新增任务表，不直接塞进 documents

状态之外还要保存操作 ID、执行 token、尝试次数、目标快照和错误信息。独立表能避免把业务 `process_status`、文档元数据和执行控制混在一起，也无需给已有 documents 加许多默认值不准确的字段。

R1 采用一个任务行对应一个文档，不引入多版本索引、任务 DAG 或 attempt 历史表。只记录最近执行结果；未来若需要完整尝试审计，可另外新增 append-only attempt 表，当前不预先实现。

### 3.2 建议 Schema

以下 SQL 为设计草案，**本次不执行**：

```sql
CREATE TABLE IF NOT EXISTS rag_index_tasks (
    operation_id TEXT PRIMARY KEY,
    document_id INTEGER NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (
        status IN ('not_requested', 'pending', 'ready', 'failed')
    ),
    input_manifest_json TEXT NOT NULL,
    input_sha256 TEXT NOT NULL,
    target_profile_json TEXT,
    target_sha256 TEXT,
    expected_chunk_count INTEGER NOT NULL CHECK (expected_chunk_count > 0),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    state_version INTEGER NOT NULL DEFAULT 1 CHECK (state_version > 0),
    attempt_token TEXT,
    owner_instance_id TEXT,
    claimed_at TEXT,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE,
    CHECK (status = 'pending' OR attempt_token IS NULL),
    CHECK (
        (attempt_token IS NULL AND owner_instance_id IS NULL AND claimed_at IS NULL)
        OR
        (attempt_token IS NOT NULL AND owner_instance_id IS NOT NULL
         AND claimed_at IS NOT NULL AND status = 'pending')
    ),
    CHECK (
        (status = 'not_requested' AND target_profile_json IS NULL AND target_sha256 IS NULL)
        OR
        (status <> 'not_requested' AND target_profile_json IS NOT NULL AND target_sha256 IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_rag_index_tasks_status_updated
ON rag_index_tasks(status, updated_at);
```

`document_id UNIQUE` 保证一个现有 SQLite 文档只有一个任务；它不等价于修复所有旧入口的文档重复问题。`operation_id` 由服务端生成 UUID；数据库约束负责最终唯一性。

不另存容易产生双重真相的 `retry_count`：公开时计算 `max(attempt_count - 1, 0)`。每次成功领取执行才增加 attempt_count，查询、重复点击、冲突请求和 ready 重放不增加。

所有新时间字段统一使用 UTC ISO-8601，不修改已有表的时间值。

### 3.3 输入与目标快照

`input_manifest_json` 持久化：

- manifest schema 版本（初始 1）；document ID、存储 session、knowledge_base_id。
- 有序的 `db_chunk_id`、局部 chunk_index、每块文本 SHA-256；不重复存储完整正文。
- file_name、分类、部门、process_type、process_status 等即将写入向量的 Metadata。

`input_sha256` 对规范化 JSON（排序键、固定分隔符、固定 Unicode 编码）计算，包括块边界与 Metadata，不能复用现有仅对拼接文本计算的 content_hash。

`target_profile_json` 建议扩展以下参数；已有 JSON 字段可容纳，无需为它们增加数据库列：

| 参数 | 含义与来源 | R1 重试兼容性 |
| --- | --- | --- |
| provider / model | 当前 Embedding 适配器和模型标识 | 必须相同，不静默切换 |
| collection_name / 存储标识 / endpoint 标识 | 实际写入目标及非敏感配置摘要 | 必须相同，不跨目标重放 |
| `embedding_dimension` | 每条输出向量的维度；已知配置或实际输出核验 | 已绑定后必须相同；未知时不能猜模型维度 |
| `normalize_embeddings` | **客户端适配器**是否实施向量归一化 | 必须相同；不能以“同模型名”为由改变向量处理 |
| `distance_metric` | 目标 collection 实际采用的距离度量 | 已核实后必须相同；不能把未显式设置推断为 cosine 或其他默认值 |
| `profile_schema_version` | 此 JSON 的解释版本 | 不支持的版本拒绝执行，不靠字段忽略做兼容 |

初次请求的结构示例（null 表示尚待核实，不表示兼容任意值）：

```json
{
  "profile_schema_version": 2,
  "provider": "local",
  "model": "BAAI/bge-m3",
  "collection_name": "rag_chunks",
  "endpoint_fingerprint": null,
  "vector_store_fingerprint": "sha256:non-sensitive-location-digest",
  "embedding_dimension": null,
  "normalize_embeddings": true,
  "distance_metric": null
}
```

当前代码 local 路径明确 `normalize_embeddings=True`；远程路径没有客户端归一化步骤，因此记录 false，仅表示“不额外归一化”，**不推断供应商是否已归一化**。首期不得为统一数值分布而新增远程归一化或修改现有向量计算。

Vector Store 根据安装版本可验证的 collection 配置读取实际 distance_metric；不将“应用代码没设置”当成某个已知值。无法核实时，写入前返回受控的 `collection_profile_unverified`，不自动换度量、重建 collection 或猜测配置。具体读取适配能力需在实现时核验，当前代码尚未提供这一方法。

可提前检查的 collection/profile 约束应先于真实 Embedding 核验，避免为已知不兼容目标付费。超时、并发名额、轮询间隔和凭据轮换不改变向量含义，不加入 target_sha256；调整这些运行参数不应令原任务失去重试资格。

维度若在准备事务前未知，先以 null 保存任务；得到本次所有 Embedding 后，验证非空、维度一致、满足已配置约束，并通过**当前 attempt_token 的条件更新**绑定实际维度。距离度量同样可在首次确认 collection 后绑定。两项都应在首次 upsert 前持久化，更新 target_sha256 和 state_version；绑定事务失败则不继续 upsert。只允许首次 null → 已验证值的单向收敛，不允许已知值改为另一个值。若 Embedding 在绑定前失败，下次 attempt 仍需重新核验。

`target_sha256` 覆盖 input_sha256 与规范化 profile，不能用带 null 的请求 profile 与已绑定 profile 直接做字符串相等比较。先核对不可变配置和已知约束；配置未声明维度时，以任务已绑定维度约束本次实际输出，而不是把缺省配置视为变更。查询中的 `current_config_compatible=true` 只表示**静态已知配置未冲突**，另给 `runtime_validation_required`，不能声称未生成的向量已经过形状校验。

endpoint/目录仅保存去敏后的规范标识摘要；摘要前先移除 URL 用户信息和敏感查询参数，不把密钥编码进摘要。不得保存 API Key、原始敏感连接字符串、凭据 URL 或 SDK 原始异常。

任务执行前从 SQLite 读取既有块，核对 ID、顺序、数量、文本摘要及 Metadata。重试不重新解析/切块，输入不一致时记录 `index_input_changed` 并拒绝写向量。

profile 是重试的配置保护，不是 R5 的模型版本管理系统。只有当前模型/目标配置与快照一致才执行；配置不符拒绝重试，不静默将旧任务迁移至新模型。凭据轮换不加入摘要；同一 endpoint/model 的 Key 更新不应改变任务目标。

维度、客户端归一化和实际距离度量均会影响本次写入兼容性，不能全部推迟到 R5；但模型权重 revision、tokenizer/预处理版本、质量基准及跨模型映射等属于后续版本管理，本次不增加全库清单、collection generation 或迁移。供应商在同一模型名后改变实现仍不能由这些字段完全检测，需如实保留这一边界。

### 3.4 任务输入固定与重复上传边界

同一任务固定其已保存输入和向量目标，保证网络不确定后重复 upsert 的是同一内容。仅允许第 3.3 节首次核验将未知维度/度量绑定为实际值；这不是改换目标。R1 不设计“相同任务 ID 悄悄切换 Metadata/模型目标”。

因此，**已纳入任务管理的同文档，重复上传若企图改变 Metadata 或已有目标 profile，返回 409，且不先修改 documents**；正文真正改变时仍沿用现有“新增一份 SQLite 文档”的行为，不在 R1 实现替换。

这是明确的兼容性收窄：当前仓储对同内容重传会更新标签。实施前需把该差异写入接口说明并增加测试，不能在已有 UPDATE 后才检查任务导致半更新。用户若需要修改已跟踪文档标签，应作为后续独立刷新/更新操作设计，不通过恢复入口绕过输入固定约束。

对历史未跟踪文档，显式首次纳管可沿用原有标签处理并建立新快照；keyword 重复请求不冒充已验证向量状态。该区别要由服务端判断，不能让客户端传 `legacy=true` 绕过。

## 4. Schema 迁移方案

复用 [schema.py](../backend/db/schema.py) 的 `CREATE_TABLE_SQL`、`CREATE_INDEX_SQL` 和 [init_db.py](../backend/db/init_db.py) 的初始化流程：

1. 在 documents 建表语句之后添加任务表，在索引清单增加任务状态索引。
2. 新表使用 `CREATE TABLE IF NOT EXISTS`，不需要给 documents 添加列，不修改 `TABLE_COLUMN_MIGRATIONS` 中既有字段。
3. 重复启动不会重建任务或重置计数；`ON DELETE CASCADE` 只沿用既有文档删除语义，不作为删除恢复设计。
4. **不执行自动历史 backfill、不扫描 Chroma、不加载 Embedding、不更新旧文档内容或金标。** 历史缺任务用 unknown 显示。
5. 将迁移单独在临时旧版数据库验证：新增表后旧数据保持相同、重复初始化不变、外键与索引存在；再安排实际部署备份及升级。
6. 代码回退时保留新表，旧代码可忽略它。不要自动 drop 表。若旧代码继续写数据，再升级后应按 unknown/输入校验处理，不宣称旧写入也被追踪。

新任务表与旧数据之间不会仅靠部署就产生真实模型费用。本次只记录方案，不打开现有数据库验证迁移。

## 5. 分层架构与 Repository / Store 最小调整

### 5.0 依赖方向与兼容入口

```text
API（参数、HTTP 回执）
  → backend/services/rag_indexing.py（业务编排、执行占用、预算、恢复协议）
      → Repository（原子准备、CAS、任务查询、完成确认）
      → Vector Store（配置核验、Embedding、Chroma upsert）
          → Embedding adapter / Chroma client

legacy 调用方 → Service 的兼容签名入口 → 同一业务编排
底层 store.py → Repository / 现有低层存储适配（不指向 Service）
```

API 不直接开启事务、调用 Embedding 或 upsert；Service 不写 SQL，也不经 `store.py` 绕回自身。Repository 不导入 Service/Vector Store；Vector Store 不导入 Service/Repository，不负责 SQL 状态确认。新的回执类型放 schema 或独立数据类型模块，不经 API 模块互相导入。

兼容现有 `save_document_chunks(...)` 的做法是：由 **Service 暴露相同函数名与参数的兼容入口**，保留调用方可忽略返回值的用法；将需要完整索引的调用方 import 改到 Service，而不是在 `backend/rag/store.py` 内转发 Service。已确认的迁移点包括 `backend/api/chat.py`、`eval/run_week4.py`、`eval/run_eval.py`、`tests/chat_ui_fixture.py` 和 `tests/workspace_ui_fixture.py`，只改入口引用，不改金标或历史报告。

`store.py` 的读取/现有删除接口保持原层级；旧写入函数若保留，只能明确作为低层文本持久化适配，不能暗中继续进行不建任务的向量编排。所有受管索引调用先迁移到 Service，不以“保持旧 import 不变”为由引入反向依赖。**兼容的是业务签名与调用语义，不承诺原 Store import 路径仍承担完整索引流程。** 不使用函数内延迟导入 Service、启动时回填回调或 Service→Store→Service 作为循环依赖补丁。

### 5.1 原子准备事务

新增一个协调用 Repository 方法，例如 `prepare_document_index(...) -> PreparedIndex`：

```text
现有会话/知识库父记录准备（可复用现有逻辑）
  → 打开短连接，BEGIN IMMEDIATE
  → 在该连接内查重并获取/保存文档及全部块
  → 检查已存在任务及输入，不允许先更新标签后才报冲突
  → 按模式创建 not_requested/pending 任务，或复用现有操作
  → commit
  → 返回真实 document_id、持久化块数、operation_id、状态、是否新建/复用
```

必须将当前 `save_document_with_chunks` 的文档查重/插入主体提为接受 connection 的内部 helper，由调用方控制 commit；保留原公开包装函数的返回类型和调用方式，避免修改与 R1 无关的业务调用。准备新任务时使用这个 helper，不能套一层函数却仍调用内部自行提交的旧函数。

父级 ensure 操作可以仍在前面独立提交；本设计要求原子的是**文档/块和任务**，不假称整个父级准备也在一个事务。旧公开仓储被低层调用直接保存且没有任务时，状态查询应如实显示未跟踪，而不是伪造 ready。

短事务覆盖新协调入口的查重与任务唯一性；不在本次迁移清除历史重复文档或增加全库文档去重唯一约束。所有新索引 HTTP 请求必须走统一协调入口，不能保留不建任务的 vector 写入旁路。

### 5.2 执行与确认方法

建议在新 `backend/db/index_repository.py` 提供：

- `get_index_operation(operation_id)`：只读，返回任务与文档摘要。
- `claim_index_operation(operation_id, expected_state_version, owner_instance_id)`：短事务 CAS，领取 token、加 attempt_count、加 state_version。
- `prepare_index_retry(operation_id, expected_state_version)`：失败任务转 pending，或返回已有状态；不自行调用模型。
- `finish_index_operation(operation_id, attempt_token, status, error_code, error_message)`：仅当前 token 可完成，清理领取信息并递增 state_version。
- `load_index_input(operation_id)`：根据 manifest 读取并验证既有块。

`claim` 的核心条件是 `status='pending' AND attempt_token IS NULL AND state_version=?`；`finish` 的核心条件是 `status='pending' AND attempt_token=?`，检查受影响行数，不能无条件覆盖别人的状态。

准备重试时清空最近一次 error_code/error_message，更新 updated_at；只有 claim 成功才增加 attempt_count。确认 ready 时同样清空错误；确认 failed 时写本次受控错误。该表只保留最近结果，过往错误需要从带 operation ID 的日志定位，不把它描述为完整尝试审计。

新 `backend/services/rag_indexing.py` 编排准备、领取、调用和确认，直接调用 Repository 与 Vector Store；API 和兼容调用方调用该 Service，Store 不反向转发。`closing(get_connection())`、SQL 和事务边界由 Repository 封装，**不能在 Embedding 或 Chroma 调用期间持有 SQLite 写事务**。

Vector Store 复用现有 `build_vector_id` 和 upsert 逻辑，不改变向量 ID、collection、查询语义。Vector Store 返回已核验 profile/向量准备结果，由 Service 调 Repository 绑定未知参数，再调用 Vector Store 完成 upsert；不为“一次函数调用”把 SQL 回调塞入 Vector Store。必要时把现有写入方法拆成“准备向量”和“按已有 ID 写入”两个低层方法，保留一个兼容包装。测试利用 `generate_embeddings` / `get_chroma_collection` 边界注入 Fake。

## 6. 详细执行时序

### 6.1 正常 vector 索引

```mermaid
sequenceDiagram
    participant UI as 管理页面
    participant API as 索引接口
    participant DB as SQLite
    participant S as 索引服务
    participant R as Repository
    participant V as Vector Store
    UI->>API: POST /index_document
    API->>S: 保存并索引
    S->>R: 原子准备文档、块、任务
    R->>DB: 同事务提交
    R-->>S: document_id / operation_id
    S->>S: 非阻塞申请执行名额
    S->>R: CAS claim；读取与核验输入
    R->>DB: 短事务 / 只读查询
    S->>V: 核验目标、生成向量
    V-->>S: 向量及实际 profile
    S->>R: 首次未知参数绑定并提交
    R->>DB: token 条件更新
    S->>V: 同一 ID 集合执行 Chroma upsert
    V-->>S: 正常返回
    S->>R: token 条件确认 ready
    R->>DB: commit
    R-->>S: 确认成功
    S-->>API: ready 回执
    API-->>UI: HTTP 200，文本已保存 / 向量成功
```

ready 只能在最后确认事务成功之后返回。如果重复请求发现任务已被其他请求领取，返回 202 和查询地址，不另起执行。

未拿到执行名额时不 claim，任务保持 pending/unclaimed，返回 202 与显式继续执行入口；没有后台队列会自动消费它。

### 6.2 故障处理

| 失败点 | 当前已知事实 | 持久化动作 | 客户端行为 |
| --- | --- | --- | --- |
| 文档/块/任务事务明确回滚 | 主事务没有完成 | 不留下无任务文档或无文档任务 | 返回 503；不显示文本已保存 |
| 初始 commit 结果不确定 | 不应直接假定未保存 | 尽量返回预生成 operation ID，查询确认 | 不自动换 ID 制造新操作 |
| Embedding 失败或数量不匹配 | 文本已保存，本次未调用 upsert | token CAS 写 failed、受控错误代码及摘要 | 显示文本已保存/向量失败，允许显式 retry |
| Chroma 明确抛异常 | 文本已保存，向量结果可能未知 | 写 failed；未知结果用 `upsert_outcome_unknown` | 同一任务重试，不删块，不新建文档 |
| Chroma 正常返回，ready 确认 SQL 失败 | 向量调用已返回，但未可靠确认 ready | 尝试记录失败；若 SQL 仍不可用，保留最后可确认状态 | 返回 503、state_confirmed=false；恢复后查询原 operation |
| 失败状态 SQL 写入也失败 | 无法可靠声明 failed | 不伪造成功/失败已落库；保留原任务用于恢复 | 显示“状态暂无法确认”，不自动重复提交 |
| 进程在执行中退出 | 任务可能 pending 且有旧 token | 等待安全恢复，不按 elapsed time 强行接管 | 查询展示处理中/可能中断；维护恢复后重试 |

错误摘要使用稳定错误代码和受控中文说明，限制长度；不要把 API Key、连接 URL、完整文档正文或原始 SDK exception 原样写入数据库/响应。日志可附 operation ID、document ID、attempt_count、阶段及结果，不记录敏感输入。

### 6.3 keyword 模式

- 新文档：同事务保存块与 not_requested 任务，attempt_count=0，不初始化 Embedding/Chroma。
- 相同未请求文档再次上传：复用任务，不变 failed，也不生成向量。
- 已有 ready/failed/pending 任务而当前切换 keyword：保留原任务事实，不把它覆盖为 not_requested 或 ready；回执另给 `effective_retrieval_mode='keyword'`。
- 旧文档没有任务：状态 unknown，继续沿用现有关键词检索能力。
- 只有显式 vector 上传能将 not_requested 升级 pending；keyword 下点击 retry 返回 409 `vector_index_disabled`，不偷偷启用向量服务。

### 6.4 同步执行、阻塞与超时边界

**FastAPI 边界：** 首期上传、retry、resume 使用同步 `def` 路由调用同步 Service，由框架工作线程执行；不得在 `async def` 中直接运行同步 Embedding、SQLite 或 Chroma。若项目必须保留 async 路由，应将**整段同步 Service 调用**明确卸载到线程，而不是只包装部分调用；请求 await 被取消也不能在路由 finally 中清理仍运行的 attempt。

Service 用进程内非阻塞执行名额限制长索引占用，建议首期每进程最多 1 个。先持久化任务，再申请名额，取得名额后才 CAS claim；没有名额立即回 202/pending/unclaimed，不把工作塞进未持久化的线程队列等待。取得名额但 CAS 失败必须释放；真正执行者在同步调用实际结束及状态确认处理后释放。SQLite CAS 仍是跨请求/多进程同任务互斥依据，进程内名额不能替代它，也不能保证跨进程总并发上限。

状态 GET 只做短 SQL 查询，不使用该长任务名额；限流是为了避免索引占满所有可用于查询的工作线程。首期不采用 `BackgroundTasks`、fire-and-forget future 或消息队列：一次主动执行与同步调用同生存期，未领取任务只能显式继续执行。

**建议预算（待实施配置，非现有能力）：**

| 层次 | 首期策略 | 超时后的处理 |
| --- | --- | --- |
| Service attempt | 从 claim 起使用单调时钟，建议 120 秒**协作式预算**；每个批次、模型加载/调用及 upsert 前检查剩余预算 | 尚未开始下一步且预算耗尽时，不开始该步；当前调用已结束后才记 failed/`attempt_budget_exceeded` |
| 远程 Embedding | 显式设置连接/读取/写入/连接池等待上限，例如 5/30/10/5 秒，并按剩余预算收窄；本条索引执行禁用 SDK 隐式重试 | SDK 确实返回超时异常后，才记 failed/`embedding_timeout`；远端可能仍计费，不承诺取消远端计算 |
| 本地 Embedding | 请求内禁止临时下载权重，部署前准备本地资源；进入调用前检查预算 | 不声称能在 120 秒强制中断 Python/native 计算；仍阻塞时保持 claimed，不能另开同任务 |
| 嵌入式 Chroma | 核验适配器能提供的真实超时能力；当前 PersistentClient 同步调用没有本项目实现的可中止期限 | 不编造通用 `upsert(timeout=...)` 参数；调用未返回时保持 claimed；返回异常后按已知/未知结果分类 |
| 浏览器 / 反向代理 | 建议浏览器等待 150 秒，现有 Nginx 读取等待为 180 秒；这些是连接等待上限，不是执行租约 | 连接结束只提示结果待确认，GET 原 operation；不清 token、不自动 retry/resume |

远程分阶段 I/O timeout 也不等于严格总时限；多批次必须共享 Service 剩余预算。本地计算或 Chroma 如果超出预算仍未返回，HTTP/代理可能先结束，但执行者继续持有名额与 claim。**不能用 `asyncio.wait_for`、线程 future 超时或“放弃 await”假装底层已取消，更不能此时写 failed 并允许并行重试。** 若业务将来要求严格可杀死时限，应另行设计隔离执行进程，本 R1 首期不提供这一保证。

若本地 Embedding 迟到返回且剩余预算不足，不再开始 upsert，安全记录预算失败；若已经开始的 upsert 迟到正常返回，则仍按 token 完成 ready 确认，不因时钟超预算把已成功写入误报成“未写入”。upsert 返回超时/断连类异常时用 `upsert_outcome_unknown`，显式同 ID 重试。

**客户端断开：** 在已 claim 后，浏览器关闭、AbortSignal、HTTP 超时或代理 504 不代表索引取消。只要进程与同步调用仍在运行，它应继续记录最终 ready/failed；不监听断开事件去释放执行权。进程被终止或状态最终无法提交时，保留 pending/claimed，按第 7.4 节人工安全恢复。客户端只通过 GET 获取后续事实，不创建新操作。

**容量与失败确认：** SQL 领取/完成操作也须使用有界数据库等待，忙时返回状态未确认；不得为写入失败无限占锁。上述等待配置和线程占用需在实现时以 Fake 阻塞/断开测试验证，不能仅凭参数大小宣称请求永不阻塞。

## 7. 幂等、重复请求和失败恢复

### 7.1 三层幂等

1. **持久化幂等**：统一入口在短事务内复用现有文档及块；任务 document_id 唯一。相同输入复用 canonical operation ID。
2. **执行幂等**：领取使用 CAS 和 attempt_token，活动任务重复请求不增加 attempt，不并发调用模型。
3. **外部写入幂等**：重试使用相同块列表、Metadata、模型目标和既有向量 ID；不按 retry_count 或 operation ID 重建向量主键。

Embedding 可能重复计算并再次收费；相同任务重放只保证向量 ID 集合不膨胀，不保证模型调用只发生一次。首期不做隐式自动重试循环，人工一次 retry 最多触发一次新的 attempt。

### 7.2 重复上传策略

| 已有情况 | 相同输入再次 POST /index_document |
| --- | --- |
| ready、目标兼容 | 200 返回已有回执，不再次生成向量 |
| pending、有领取者 | 202 返回现有回执，不开启第二个执行 |
| pending、未领取 | 202 返回回执；通过显式 resume/retry 或首次获准执行者完成领取，不由任意重传循环抢跑 |
| failed | 返回已保存/失败回执，不把再次上传隐式当 retry；让用户调用明确 retry 接口 |
| not_requested、当前 keyword | 200 复用，无模型调用 |
| not_requested、当前显式 vector | 同事务冻结目标并转 pending，之后正常领取 |
| 已跟踪输入/目标不同 | 409，不改旧输入、不重切已有文档 |
| 未跟踪历史文档、当前 keyword | 保持 unknown，不自动纳管为 ready |

未收到上传响应时，可先刷新状态列表寻找操作；也可以**完全相同输入**重发上传请求以拿到 canonical 回执。由于 failed/pending/ready 的重传不会偷偷再执行，这不是盲目启动新的模型任务。不能仅按文件名推断文档身份，列表与回执使用 document ID 和操作 ID。

### 7.3 retry / resume 的防重复协议

retry 与 resume 均须携带 GET 返回的 `expected_state_version`，API 明确拆分两个操作，Service 复用相同的名额与 claim 协议。

- failed 且版本匹配：CAS 转 pending，commit 后尝试 claim。
- pending 且已领取：两个接口都只返回 202 当前回执，不增加计数，也不抢占。
- pending 且未领取、版本匹配：仅 resume 可尝试获取名额并 CAS claim；两请求最多一个成功领取。没有名额返回 202 且仍为 unclaimed。
- retry 收到 pending/unclaimed：409 `resume_required` 并附继续执行入口，不能把它当成又一次失败重试。
- resume 收到 failed：409 `retry_required`，由用户改用明确重试动作。
- ready 且输入目标未改变：200 返回已有 ready，不重新执行。
- failed 但版本已变化：409，附当前回执；不能将旧的重试点击解释为下一次失败后的新重试。
- not_requested/unknown：不通过 retry 隐式创建向量意图；使用显式 vector 上传。
- 当前配置不匹配任务目标或 vector 未启用：409，错误原因明确；不要使用新配置重放旧任务。

例如 failed v3 → retry 变 pending v4 → attempt 领取 v5 → 再失败 v6。重复到达的 v3 请求不能触发第二次 retry；用户刷新后基于 v6 再明确操作才算新请求。

resume 领取也增加 attempt_count，因为实际开始了一次执行；它不会创建新任务或先做 failed→pending 转换。若 retry 已将任务转 pending 但没有名额，本请求的 `retry_applied=false`（未启动 attempt），此后页面改为“继续执行”，不反复调用 retry。

### 7.4 崩溃与遗留 pending 的恢复

首期推荐保守的**手动恢复**，不把超时当成 worker 已死亡的证据：

1. 无 token 的 pending：`POST .../resume` 可尝试获取名额并领取。
2. 有 token 的 pending：HTTP retry/resume 都只返回 202，不能凭超时清掉 token。
3. 若确认执行进程已中断，先停止所有会写该 SQLite/Chroma 的应用实例；用维护命令按 operation ID 和期望 state_version 将遗留任务记为 failed/interrupted，清除旧领取信息，保持 attempt_count 不变。
4. 重启服务后通过普通 retry 执行；旧任务仍使用相同快照和向量 ID。

拟新增维护入口如 `scripts/recover_rag_index.py`，需要明确操作参数及“写入者已停止”的运维前置条件。布尔确认、进程 PID 或经过若干分钟本身都不是独占执行证明；不能对仍在运行的其他 worker 强制接管。本次不实现或执行该工具。

若未来确需自动恢复，可另设计 heartbeat/lease 与多实例协议；数据库 token 只能防止旧执行者覆盖 SQL 状态，不能阻止它向 Chroma 写入，不能将简单 lease 到期宣称为完整 fencing。本阶段无需为此引入新的基础设施。

## 8. API 设计

### 8.1 保留并扩展 POST /index_document

保留现有请求正文、旧响应字段；附加实际持久化结果。成功示例：

```json
{
  "session_id": "react-admin-knowledge-upload",
  "knowledge_base_id": "enterprise_default",
  "file_name": "leave_policy.md",
  "chunk_count": 6,
  "knowledge_base_type": "hr",
  "department": "HR",
  "process_type": "leave",
  "process_status": "active",
  "document_id": 42,
  "text_status": "persisted",
  "document_reused": false,
  "effective_retrieval_mode": "vector",
  "vector_index": {
    "operation_id": "ee157631-447b-42ee-987a-1af4e074b2b9",
    "status": "ready",
    "state_version": 3,
    "attempt_count": 1,
    "retry_count": 0,
    "execution_claimed": false,
    "current_config_compatible": true,
    "error_code": null,
    "error_message": null,
    "status_url": "/rag_index_operations/ee157631-447b-42ee-987a-1af4e074b2b9"
  }
}
```

该版本示例假设目标已知，从 pending v1 → claim v2 → ready v3；首次维度/度量绑定等条件更新也会增加版本，实际以服务端为准。chunk_count 必须来自保存/复用后的真实块数，不能只返回当前请求切分数量。

HTTP 约定：

| HTTP | 含义 |
| --- | --- |
| 200 | 文本已保存，且 keyword 不要求向量或任务 ready；ready 复用也为 200 |
| 202 | 文本已保存、任务 pending；返回 Location、operation ID 和状态 URL |
| 400/422 | 输入非法；不进入索引执行 |
| 409 | 已跟踪输入/目标冲突、状态版本冲突、模式不允许；附受控原因及可公开的当前回执 |
| 502 | Embedding/外部响应失败且 failed 已记录；正文保留 document ID、操作 ID、text_status 与 vector_index |
| 503 | 索引存储/SQLite 暂不可用；有已确认文本回执时保留 ID，不伪造确认状态 |

失败正文可采用 `{ "detail": "文本已保存，向量索引失败。", "receipt": { ... } }`，兼容当前 `formatApiError` 的 detail 字符串，并允许新页面解析 receipt。不把 failed 当普通 200 成功，避免旧前端继续显示“索引已完成”。

如果状态确认写入失败，错误回执给 `state_confirmed=false`、已知 operation ID 和状态 URL；`vector_index` 可为 null，不能谎称 failed 已入库。初始文本事务结果不明时，同样不凭猜测设置 text_status=persisted。

### 8.2 GET /rag_index_operations/{operation_id}

- UUID 参数校验；只读 SQLite，不调用 Embedding、Chroma、执行器或更新 claimed_at。
- 返回 document ID、文件/知识库摘要、text_status、vector_index 和 updated_at；retryable/resumable 根据模式、目标匹配及执行领取状态计算。
- 增加 `resume_url`、`retry_url` 和 `runtime_validation_required`。仅 pending/unclaimed 可给 `resumable=true`，仅 failed 可给 `retryable=true`，都须满足当前模式/静态目标校验；pending/claimed 和 ready 两者均 false。这些是快照提示，不能替代 POST 的 CAS。
- 404 表示当前没有可见任务，不是证明任何旧请求绝未写入；503 表示状态存储不可用。
- 不暴露内部执行 token、endpoint、目录路径或原始错误。

### 8.3 POST /rag_index_operations/{operation_id}/retry

```json
{
  "expected_state_version": 6
}
```

不接受原始文档文本、Chunk、目标 URL、模型名或 scope 覆盖。只根据该任务已保存输入执行。首期同步执行：成功 200、他人持有/仍 pending 202、冲突 409、已记录执行失败 502/503。响应含 `retry_applied`，表示本请求是否实际启动了新 attempt，不由 HTTP 状态猜测。

retry 的可执行起点是 failed；pending/unclaimed 返回 `resume_required`，pending/claimed 只返回已有回执。failed 成功转 pending 后若暂时无执行名额，返回 202、`retry_applied=false`、`resumable=true`；不留一个隐藏后台 future 等名额。

重复请求达到 ready 时返回 `retry_applied=false`；若实际由另一个请求领取，也返回 false。API 层不提供“强制释放其他执行者”的 HTTP 参数。

### 8.3.1 POST /rag_index_operations/{operation_id}/resume

请求同样只含 `expected_state_version`，专门对应 pending/unclaimed 的“继续执行”。Service 先核验模式/已知目标，非阻塞取得名额后，按版本 CAS claim；不重建文档和 Chunk，不先构造 failed 状态。

- claim 并执行成功：200，`resume_applied=true`，返回 ready。
- 任务已被领取，或没有执行名额：202，`resume_applied=false`，返回真实 execution_claimed；后者仍允许用户稍后继续。
- ready：200，`resume_applied=false`，不重复执行。
- failed、not_requested、unknown 或未领取状态的版本冲突：409，附当前状态及可用动作，不自动转换为 retry。
- 实际执行报错：与 retry 相同的 502/503 回执。若确实启动 attempt，`resume_applied=true` 仅表示执行已启动，不表示成功。

GET /rag_status 每份文档的 vector_index 也使用同一动作字段，页面不必额外发一次 GET 才能确定基本按钮。两种 POST 的响应丢失都先查询，不能自动携新版本反复提交。

### 8.4 扩展 GET /rag_status/{session_id}

保留所有原有计数字段和 has_document 的文本存在语义，不改检索算法；通过 LEFT JOIN 将每份文档附加 `text_status`、`vector_index`、`tracking_source`。没有任务的老文档明确 unknown。

增加 `vector_index_summary`，统计 ready/pending/failed/not_requested/unknown 的**文档数**。这些计数不是实际向量条数，也不是实时 Chroma 检查结果。LEFT JOIN 必须先聚合块数量，避免连接导致 chunk_count 被重复累加。

现有权限机制不能保证共享部署安全；新增状态/重试路由至少复用既有管理入口及资源范围校验，不扩大资源可见范围。R1 不声称以请求中的 user_role 实现了可靠身份认证，也不在此重构认证系统；外部共享仍受既有 R7 约束。

## 9. 前端交互方案

计划涉及 `KnowledgeAdminPage.tsx`、`knowledgeBaseApi.ts`、`types/knowledgeBase.ts` 和错误回执解析，当前只设计。

| 文本状态 / 向量状态 | 展示 | 操作 |
| --- | --- | --- |
| 未确认文本提交 | 保存结果暂无法确认 | 查询/刷新；不要自动生成新任务 |
| persisted / not_requested | 文本已保存；当前使用关键词检索 | 不显示“向量失败”，不自动请求 Embedding |
| persisted / pending，execution_claimed=false | 文本已保存；向量索引尚未领取 | resumable 时提供“继续执行”，携当前版本 POST resume；不自动点击 |
| persisted / pending，execution_claimed=true | 文本已保存；向量索引正在执行 | 只允许查询/刷新；不提供 retry/resume，也不通过超时解锁 |
| persisted / ready | 文本已保存；向量索引成功 | 无需重试 |
| persisted / failed | 文本已保存；向量索引失败 + 受控原因 | 可重试时显示“重试向量索引”，使用同一 operation ID |
| persisted / unknown | 文本已保存；历史向量状态未跟踪 | 不伪造成功；只有显式 vector 操作才纳管 |
| state_confirmed=false | 状态暂无法确认 | 只查询原操作；不显示“文件未保存”或自动再执行 |

上传响应即使为非 2xx，也先读取 receipt；错误信息和“文本已保存”可以同时显示。展示 document ID、operation ID、最近更新时间和尝试次数，帮助定位任务。

轮询只用 GET，例如 2 秒起步、逐步至 5 秒；页面切换/卸载停止轮询，网络失败暂停并给刷新入口。停止轮询不等于取消后端任务。failed/ready/not_requested 为普通终态；pending 长时间未变只能提示可能中断，不能自动判失败或释放执行者。

retry/resume 共用一个同步 busyRef 防双击，发出当前 state_version；响应丢失后 GET 原操作。旧 version 的冲突先刷新，不自动把刷新后的版本继续提交，否则会绕过防重复协议。首次“继续执行”与另一执行者竞争输了，按最新回执切换到只查询；没有名额时保持尚未领取，不假显示正在执行。

failed 显示“重试向量索引”，pending/unclaimed 显示“继续执行”，ready 不显示执行按钮。模式不允许或目标不兼容时保留状态说明，禁用相应动作并提示原因，不能只根据 failed 字样启用。长时间 claimed 仅提示可能中断及维护恢复途径，不自动切成可继续。

列表刷新请求失败不能抹掉已有上传回执。当前上传 POST 可设置明确客户端等待上限，但超时文案必须为“结果暂未确认”；不能因浏览器等待结束把已提交的文本/任务视为回滚。

## 10. 故障注入测试方案

所有新增测试使用临时 SQLite，不访问业务库。Fake Embedding 生成预设小维度向量；Fake Collection 用字典保存 `id -> vector/text/metadata`，可配置写前报错、写后报错和阻塞点。不调用真实 API、不下载权重，也不以安装模型作为测试前提。

建议补入 `tests/test_rag_index_state.py`、`tests/test_rag_index_api.py`、`tests/test_rag_index_recovery.py`；名称可在实现时按现有 unittest 结构调整。

| 编号 | 用例 | 关键断言 |
| --- | --- | --- |
| T01 | 正常 vector 索引 | Fake Embedding 开始前，另一 SQLite 连接已看到完整文档/块/pending 任务；最后 ready，数量与 ID 对齐 |
| T02 | 文档与任务原子事务 | 插任务或插任一块时报错，文档/块/任务主事务全部回滚；没有已提交的孤立文档 |
| T03 | Embedding 抛错 | 文档/块保留，failed 和安全摘要持久化；Chroma 未调用 |
| T04 | Embedding 返回数量错误 | failed，不执行 upsert，不误记 ready |
| T05 | Chroma 写前报错 | failed，SQL 文本保留；显式 retry 成功后 ready |
| T06 | Chroma 写后抛错（模拟确认丢失） | 第一次 failed 但 Fake 已有全部 ID；重试覆盖同 ID，向量总数不增长 |
| T07 | 部分 Fake 向量写入后报错 | 重试补齐预期 ID 集合，不创建 Chunk；不假设真实 Chroma 失败必定零写入 |
| T08 | 重试成功 | operation/document/Chunk ID 全部不变；不再调用 parser/chunker；attempt_count 恰好增加 1 |
| T09 | ready 重复 retry | 返回原回执，不增加计数，不调用 Fake Embedding/upsert |
| T10 | 两请求同时 retry | 事件屏障固定时序；只有一个 claim、一次模型调用；其他请求得到现状 |
| T11 | 同版本 retry 延迟重放 | 失败 v6 后旧 v3 请求不能启动下一 attempt，需明确新版本请求 |
| T12 | 重复上传 ready/pending/failed | 复用 canonical ID；不新增文档/块，不把重传当重试 |
| T13 | keyword 新文档 | not_requested、attempt_count=0；Embedding/Chroma factory 均不得调用 |
| T14 | 当前 keyword、历史 failed/ready 任务 | 不覆盖历史状态；retry 为 409，不启动向量服务 |
| T15 | not_requested 显式 vector | 同操作 ID 冻结目标并执行，不重新生成块 |
| T16 | GET 状态及列表 | 不产生模型、Chroma、状态写入或计数副作用；非法 UUID/不存在/存储故障处理正确 |
| T17 | ready 确认写入失败 | 不返回 ready；可提供未确认回执；原任务能够在安全恢复后重试 |
| T18 | failed 确认写入也失败 | 不伪造 failed 已持久化；保留 pending，查询/维护恢复路径可用 |
| T19 | 崩溃于准备后、claim 前 | pending 无 owner，可显式 resume；一次成功领取 |
| T20 | 崩溃于 claim/upsert 后 | 有 owner 的 pending 不按时间自动接管；停写入者的维护恢复后，同 ID 重试 |
| T21 | 旧 token 迟到完成 | SQL CAS 不能覆盖新 attempt 状态；不把这一测试宣称为 Chroma 外部 fencing |
| T22 | 输入/目标不兼容 | 返回 409/受控失败，Metadata 未先改动；不加载模型，不用当前新目标静默重放 |
| T23 | 旧库迁移与重复初始化 | 原行不变，新表为空；历史文档 unknown；无自动 Embedding/backfill |
| T24 | 原24/8条 Router、原30题评测及现有后端测试 | 不改金标和历史报告，关键词检索结果和路由行为不因状态展示改变 |
| T25 | 前端状态与错误回执 | failed 非2xx仍显示文本已保存；双击只发一次请求；超时只查询；轮询卸载停止 |
| T26 | 状态摘要 | 多文档/多块 join 后文档数与块数不膨胀，unknown 单独计数 |
| T27 | 分层及兼容入口 | API/兼容调用方只经 Service；Store/Repository/Vector Store 不导入 Service；不存在延迟导入绕环，兼容签名仍使用受管事务 |
| T28 | 执行名额耗尽 | 新任务仍已持久化，但 pending/unclaimed、attempt_count 不变；202 给 resume 入口，无等待名额的隐藏 future |
| T29 | HTTP 断开/浏览器超时 | 用 Fake 阻塞执行并模拟 ASGI 断开；任务仍 claimed，不清 token；同 ID POST 不启动第二次，释放阻塞后最终状态可 GET |
| T30 | 远程 Embedding 超时 | Fake 客户端记录显式 I/O 上限和禁 SDK 重试配置；真实函数抛出受控 timeout 后才 failed，不触发 upsert |
| T31 | 预算在 Embedding 后耗尽 | 使用 Fake 单调时钟，不实际长 sleep；不再开始 upsert，当前执行结束后记录预算失败 |
| T32 | 本地 Embedding / Chroma 超过预算仍阻塞 | 超时通知或放弃 await 不释放 claim/名额；Fake 未实际返回前无第二 attempt；GET 仍可响应 |
| T33 | upsert 迟到正常返回 | 即使 HTTP 等待已结束，仍可确认 ready；抛写后超时则 failed/结果未知，同 ID 重试不增向量数 |
| T34 | pending 动作矩阵 | unclaimed 显示继续执行并调用 resume；claimed 只有查询；failed 显式 retry；ready 无需执行；不受轮询定时器自动触发 |
| T35 | resume 并发/过期版本 | 两个 resume 或 resume 与首次执行竞争最多一个 claim；拿不到名额仍 unclaimed，409 后不自动用新版本再发请求 |
| T36 | 维度绑定与 mismatch | null 首次绑定须在 upsert 前成功提交；返回向量维度不一致/违反已绑定维度时无 upsert；已知值不得改写，绑定 SQL 失败不继续写向量 |
| T37 | 归一化/距离兼容 | local 记录 true、远程仅记录无客户端处理；策略或实际 metric 改变拒绝写入；无法核实 metric 不猜默认值、不重建 collection |
| T38 | profile 预检与信息保护 | 缺省维度不被误判为已绑定值变化；仅静态兼容时标 runtime_validation_required；超时参数/Key 轮换不改变 target，敏感连接信息不入库 |

Fake 方法必须验证收到的文本、ID、scope 和 Metadata，而不只返回“成功”。SQL 故障注入需分别覆盖准备、领取、完成三个事务。测试结果要区分执行器单元测试与真实 Chroma 集成能力；R1 验收不需要真实模型。

## 11. 计划文件修改清单

以下是后续实施清单，**不是本次已修改文件**：

| 文件 | 计划调整 |
| --- | --- |
| `backend/db/schema.py` | 新任务表及索引，不改 process_status |
| `backend/db/init_db.py` | 尽量沿用现有流程，仅必要时调整建表顺序；不自动 backfill |
| `backend/db/repository.py` | 提取 connection-aware 文档 helper，保留旧公开接口；状态摘要 LEFT JOIN |
| `backend/db/index_repository.py`（新增） | 查询、领取、版本 CAS、重试准备、完成与输入读取 |
| `backend/services/rag_indexing.py`（新增） | 同步业务编排、执行名额/预算、故障分类、固定目标校验、兼容签名；直接依赖 Repository / Vector Store |
| `backend/rag/store.py` | 保持低层读/删适配；旧写入口弃用或明确仅文本持久化，不向 Service 转发；受管写调用方迁至 Service |
| `backend/rag/vector_store.py` | 复用向量 ID/upsert；补实际 profile 核验、向量准备与写入分界，不导入 SQL/Service，不改查询 |
| `backend/rag/embedding_client.py`、`backend/config.py` | 索引调用的显式 I/O 超时/禁隐式重试适配和协作预算配置；保持现有归一化计算，不影响检索调用默认行为 |
| `backend/schema/chat_schema.py` | 扩展现有索引/状态响应，增加 typed vector_index；请求补非空 ID 校验 |
| `backend/schema/rag_index_schema.py`（可新增） | 状态、任务回执、retry 请求模型，避免继续扩大 chat_schema |
| `backend/api/chat.py` | 索引响应、错误回执和状态查询字段；不改 Agent Router/检索 |
| `backend/api/rag_index.py`（新增）及 `backend/main.py` | 操作 GET/retry/resume 同步路由与注册，仅调用 Service，不自动扫描执行旧任务 |
| `frontend-react/src/types/knowledgeBase.ts` | typed 索引状态、操作 ID、摘要与 unknown |
| `frontend-react/src/api/knowledgeBaseApi.ts` | 查询/retry/resume 方法，按服务端动作字段和版本提交 |
| `frontend-react/src/api/httpClient.ts` | 允许页面提取 receipt，明确超时处理；不为失败 POST 增加自动重试 |
| `frontend-react/src/pages/KnowledgeAdminPage.tsx` | 状态、重试和轮询交互 |
| `frontend/api_client.py` / `frontend/app.py` | 保留旧 Streamlit 时同步理解 202/失败回执，不能继续笼统“索引成功” |
| `eval/run_week4.py`、`eval/run_eval.py`、`tests/chat_ui_fixture.py`、`tests/workspace_ui_fixture.py` | 完整索引调用改从 Service 导入兼容签名；只调整入口，不改评测问题/评分口径或历史报告 |
| `scripts/recover_rag_index.py`（新增） | 停写条件下按 operation ID 恢复遗留 claim；默认不批量执行 |
| `tests/test_rag_index_*.py`、前端相关测试 | 实现上述离线故障与交互验收 |

不修改 `backend/services/agent_router.py`、原始评测 JSONL/金标、历史 JSON/Markdown 报告、`docs/project-current-status.md` 或生命周期审查报告。RAG 检索函数不增加 ready 过滤，避免越界改变现有召回语义。

## 12. 风险与兼容性分析

1. **旧页面兼容**：现有 Streamlit 只把 200 当成功，新前端也没有解析复杂回执；必须与新接口一起更新，或通过开关控制新状态协议的发布。不能后端先把 failed 改成 200 让旧页面假成功。
2. **重复上传标签行为收窄**：已跟踪任务输入固定，会拒绝此前允许的同内容改标签；必须在实现审查时明确接受该限制，不在此引入完整元数据刷新/版本系统。未解决这一协议差异前不能静默发布。
3. **历史状态不可推断**：新表为空时大量 unknown 是诚实结果，不是迁移失败；后台不能为“好看”自动写 ready。
4. **SQLite 写锁**：只在短准备/claim/finish 事务取锁；外部调用不持锁。数据库忙时返回可查询错误，不无限重试写锁。
5. **状态确认不等于双库事务**：ready 记录的是成功确认；外部成功、确认失败仍可能 pending。靠相同输入重放收敛，不靠回滚 SQLite 删除已保存文本。
6. **进程恢复**：多 worker 下自动过期接管会产生两个外部执行者；首期不自动接管，维护恢复先停所有写入者。同步模型调用卡住时 UI 只能查状态，需显式运维恢复。
7. **删除/版本/权限仍是独立缺口**：任务行会随 documents 的既有级联删除消失；它不是删除补偿日志，不能解决 R2，也不作为删除审计。共享部署仍需后续认证授权。
8. **模型目标变化**：固定目标保护重试安全，但不能完成模型迁移；配置变更时保留既有 ready 事实并显示 current_config_compatible=false，不宣称当前模型可用。
9. **检索行为**：failed 文本仍可通过现有关键词检索命中；部分或旧向量仍可能被现有向量检索看见。本阶段只管理状态，不将 pending/failed 当作新的检索过滤条件。
10. **维护范围**：如果所有文本持久化入口并未统一通过协调层，可能继续产生未跟踪文档；状态必须显示 unknown，测试应定位旁路而不是伪造默认值。
11. **不可强制取消的同步调用**：120秒仅为协作式预算，本地 native 计算/嵌入式 Chroma 可超过它；客户端断开不是取消证明。不得借“实现超时”释放仍运行的 claim，名额控制与状态查询须有故障测试。
12. **profile 核验成本与未知项**：维度首次核验可能需要一次真实 Embedding；度量无法确认时首期保守拒绝写入，需实现安装版本的读取适配。这是重试前置保护，不授权自动重建 collection、改变度量或进行 R5 模型迁移。

## 13. 分阶段实施及验收

### 阶段 A：数据与原子准备

实现任务表、Repository CAS 和 connection-aware helper；以临时数据库验证迁移不改旧行、keyword not_requested、vector pending、文档/块/任务同事务。先不接真实模型。接口差异（尤其同内容改标签）在进入下一阶段前审查确认。

### 阶段 B：同步执行与手动恢复

接通分层 Service 与 Embedding/upsert，增加受控错误、相同 ID 重试及 pending/unclaimed 的 resume；用 Fake 完成写前/写后报错、ready 确认失败、预算与实际阻塞区分、客户端断开、profile 首次绑定和重复执行竞争验收。维护恢复只针对明确操作且写入者已停止，不增加自动后台扫描。

### 阶段 C：API 回执与前端

扩展上传回执、操作查询、显式 retry/resume 和状态列表；适配 React，保留 Streamlit 时一起更新。验收用户能区分文本保存、尚未领取与正在执行，未领取可显式继续、已领取只查询、failed 可重试、ready 无需执行；超时不自动再执行，关闭页面不丢操作 ID。

### 阶段 D：离线整体回归

运行新增 Fake 故障测试、现有后端测试、前端检查和原30题 keyword 评测；使用新输出路径，保持金标与历史报告不变。检查本阶段没有修改 Router、检索排序/过滤或删除语义，再决定是否做单独代码审查与提交。

自动调度、有限次数后台重试、任务历史、文档更新、删除一致性与权限安全均为后续独立任务，不作为 R1 验收前提，也不宣称已被本方案解决。

## 14. 本次交付核对

本技术方案初次新增后，本次针对性修订仍只更新此原文件，未另建重复报告。修订统一了分层与兼容入口、同步阻塞/超时策略、profile 参数核验，以及 pending 的 resume/API/UI/测试协议；R1 核心状态、SQLite 持久化及同 ID 恢复机制保持不变。

没有执行以上 SQL、维护命令、模型调用或测试，没有连接现有数据库。现有业务代码、数据集、金标、历史报告及生命周期审查保持原样。所有新增 Schema、函数、接口和文件均为待实现设计，不提交 Commit。
