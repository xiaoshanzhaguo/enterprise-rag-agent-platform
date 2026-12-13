# 知行工作台 · 企业知识与流程助手

`master` 使用 SQLite + ChromaDB 演示知识问答、工单和审批。`dev` 的 PostgreSQL + Milvus Lite 入口支持父子分块、BM25 与向量混合检索、引用和会话历史，也支持工单提交、审批、发送记录和重试。配置已发布的 Dify 工作流后即可开启通知投递。启动与回归命令见[开发指南](docs/phase1-dev.md)，代码结构和阅读顺序见[项目架构学习指南](docs/PROJECT_ARCHITECTURE.md)。

一个面向企业内部资料查询和轻量流程辅助的 RAG + Agent 项目。以 React 工作台为主要入口，用 FastAPI、LangChain、SQLite 与可选 ChromaDB 串起文档入库、引用回答、工单审批和执行记录；通过 Dify 投递工单通知，另用独立 Dify 应用复刻简化知识问答，比较代码实现与低代码交付。

![蓝色工作台与执行日志](docs/screenshots/blue-theme-desktop.png)

## 可以演示什么

- **知识问答**：上传分类文档，进行意图判断与 Query Rewrite，通过知识库 Tool 检索，展示回答、来源片段和实际检索方式。
- **执行摘要**：每条完整回答保留追踪编号、业务路由、检索结果和阶段耗时，刷新后可核对；跳过检索、拒答与模型回答分别展示。
- **工单中心**：提交工单后按部门和申请类型分配审批人。审批和通知事件先保存，Dify 根据事件发送提醒。管理员可核对并重试失败事件。
- **无依据拒答**：资料没有所问事实时明确说明缺少依据；不把“未找到”解释为“未披露”或“不存在”。
- **执行记录**：从 SQLite 读取真实申请，支持状态筛选、编号查询、分页、详情与超时提示。
- **可复核评测**：30 题覆盖 HR、财务、IT、产品、流程申请和无依据拒答，区分离线检索基线与真实模型输出。
- **回答反馈**：对已保存的回答标记有帮助或无帮助、选择问题原因并补充说明；评测页按状态处理负反馈，记录复核说明，并回到原会话核对。
- **RAG 索引管理（R1）**：原子保存文档、Chunk 与索引任务，展示文本保存和向量索引的独立状态；支持查询、继续执行、失败重试，以及受控 CLI 人工恢复。
- **单文档删除（R2）**：确认后立即退出正常检索范围，精确清理稳定 Vector ID；独立删除任务支持查询、显式重试与受控人工恢复，正在索引的文档拒绝删除。
- **文档版本管理（R3）**：显式选择逻辑文档上传新版本，索引成功后通过 CAS 自动发布；支持历史回退、停用及历史版本删除，正常检索只使用当前生效版本。

审批结果由 FastAPI 保存。配置并发布 Dify 邮件分支后，提交时可通知审批人，审批通过或驳回时可通知发起人。审批结果可在工单中心查看。

## 架构

```mermaid
flowchart LR
  U[员工 / 管理员] --> UI[React 工作台]
  UI --> API[FastAPI]
  API --> Router[意图分类 / Query Rewrite]
  Router --> Tool[LangChain 知识库 Tool]
  Tool --> Search[关键词检索 / 可选 ChromaDB]
  Search --> Answer[证据上下文 + ChatModel]
  Answer --> UI
  API --> Extract[结构化字段提取]
  Extract --> Confirm[用户核对并确认]
  Confirm --> Submit[申请服务 / 编号去重]
  Submit --> DB[(SQLite)]
  Submit --> Events[保存工单与通知事件]
  Events --> Workflow[Dify 工单工作流]
  Workflow --> Receipt[校验回执并记录投递状态]
  Receipt --> DB
  DB --> Logs[执行日志 API]
  Logs --> UI
  Dify[Dify 简化问答] --> Shared[同类样例文档]
  Eval[独立评测库 / 30 题] --> Router
```

这是逻辑架构；原生运行、可选容器代理、数据流与持久化说明见 [架构说明](docs/architecture.md)。R1 索引链路采用 API → Service → Repository / Adapter：Repository 管理 SQLite 事务与任务状态，Service 编排领取、绑定与执行，Adapter 复用现有 Embedding 和 ChromaDB。Dify 工单工作流与简化问答应用分别发布，项目内问答继续走 FastAPI。

## 本地开发启动

默认采用本机原生运行，知识库与 R1/R2/R3 管理可在本机直接运行。SQLite 和 ChromaDB 使用本地文件存储，无需单独启动数据库服务。

在项目根目录操作。后端建议使用 Python 3.11；本机既有 Python 3.13 虚拟环境也已完成单元测试。前端使用 Node.js 22.12+ 的 22.x 版本及 npm。已有可用 `.venv` 时跳过创建步骤。

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

编辑 `.env` 中的模型配置：`DEEPSEEK_API_KEY`、`BASE_URL`、`LLM_MODEL`。示例使用官方 DeepSeek API 地址；接兼容服务时按实际地址与可用模型填写。[DeepSeek 配置说明](https://api-docs.deepseek.com/)

示例默认 `RAG_RETRIEVAL_MODE=keyword`，便于先跑通。选择 `vector` 后需要可用的 Embedding 服务或本地模型；首次加载本地模型需下载权重，实际检索方式会记录在结果中。

2026-11-03 的 R1 真实验收使用 `EMBEDDING_PROVIDER=openai`、`EMBEDDING_MODEL=qwen3.7-text-embedding-flash`，实际返回 1024 维；服务地址与 Key 使用已有的 `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY`。修改 `.env` 后重启 FastAPI。受管索引要求目标 Collection 已存在，不会自动重建；历史业务向量的模型来源未确认，即使同为 1024 维，也不能据此认定与新模型可混用。详见 [配置与兼容性](docs/deployment.md#r1-向量配置与恢复)。

```powershell
.venv\Scripts\python.exe -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
```

另一个终端：

```powershell
cd frontend-react
npm ci
npm run dev
```

打开 Vite 输出的地址，默认为 [工作台](http://127.0.0.1:5173)。默认 `/api` 代理至 `http://127.0.0.1:8000`，可在 `frontend-react/.env.local` 设置 `BACKEND_PROXY_TARGET` 后重启 Vite。后端启动时初始化 SQLite，[健康检查](http://127.0.0.1:8000/health)与 [API 文档](http://127.0.0.1:8000/docs)可单独访问。

### 可选配置 MinerU 文档解析

在项目根目录的 `.env` 填入以下配置，安装 `requirements.txt` 后重启后端。

```dotenv
DOCUMENT_PARSER=mineru
MINERU_TOKEN=你的_MinerU_解析令牌
```

MinerU 将 PDF（含扫描件）、Word、PowerPoint 和受支持的图片转换成 Markdown，然后进入现有入库流程。Markdown 与 TXT 直接读取，文件上限仍为 2 MB。此模式会把二进制文件发送给 MinerU 云服务，请用允许外传的文档。使用 `DOCUMENT_PARSER=local` 可恢复本机解析，DOC、PPT 和 PPTX 只在 MinerU 模式下启用。

## Docker 启动（可选历史部署方式）

先启动 Docker Desktop 的 Linux 引擎，准备好 `.env`，再执行：

```powershell
docker compose config --quiet
docker compose up -d --build backend web
```

| 入口 | 默认本机地址 | 说明 |
| --- | --- | --- |
| React 工作台 | [localhost:8080](http://localhost:8080) | Nginx 提供静态页面并代理 `/api` |
| FastAPI | [127.0.0.1:18000/docs](http://127.0.0.1:18000/docs) | 容器内部仍监听 8000 |
| Dify（独立部署） | [localhost:18080](http://localhost:18080) | 见独立部署说明 |

默认 Compose 启动 React 与后端；旧版 Streamlit 使用 `legacy-streamlit` profile，可通过 `docker compose --profile legacy-streamlit up -d --build frontend` 启动，端口 8501。端口覆盖、数据保存、SSE 代理、升级和排错见 [部署说明](docs/deployment.md)。

本机第 27 天检查中 React 镜像构建成功，但后端构建期间 Docker containerd 崩溃，CPU 后端与整套容器联调尚未验证。实际通过项和受阻项见 [交付记录](docs/day27_delivery.md)。

## 接入 Dify

工单事件使用已发布的 Dify Workflow。在后端 `.env` 填写 `DIFY_TICKET_API_BASE_URL` 与 `DIFY_TICKET_API_KEY`，按需开启审批人和发起人邮件。现有 Dify 工单工作流、API Key 和输入契约可以继续使用。具体步骤见[部署说明](docs/deployment.md#dify-工单工作流)。

Dify 不随根 Compose 启动。简化问答对照应用独立部署，见 [Dify 部署与导入说明](integrations/dify/README.md)。

## 测试与效果记录

```powershell
# 单元测试：模拟外部模型与 Dify，不触发真实申请
.venv\Scripts\python.exe -m unittest discover -s tests -v

# 离线规则路由 + 真实检索
.venv\Scripts\python.exe eval/run_week4.py --mode offline --output eval/local/offline_report.json

# 真实模型 Agent（需要已配置模型服务）
.venv\Scripts\python.exe eval/run_week4.py --mode live --output eval/local/live_report.json
```

前端在 `frontend-react` 目录执行 `npm test`、`npm run build` 与 `npm run lint`。旧的 `eval/run_eval.py` 仍服务于旧语料，不代表第四周结果。

R1 于 2026-11-03 完成原生环境真实浏览器验收：上传后 SQLite 任务为 `ready`，React 显示索引成功且刷新可恢复，真实向量检索召回测试文档并展示引用。本轮后端针对性测试 71/71、前端 25/25，类型检查、ESLint、生产构建通过；完整后端沿用此前 227/227 基线，未重复全量运行。离线检索 20/20、规则路由及流程意图 30/30，离线模式不评估生成答案与引用质量。详细范围见 [R1 验收记录](docs/day27_delivery.md#r1-原生环境最终验收2026-11-03)；接口见 [数据与接口协议](docs/data_contract.md#6-r1-索引任务与管理接口)。

R2 于 2026-11-04 提交 `30fb954`，范围保护修复独立提交为 `508463a`。原生浏览器与隔离的真实 ChromaDB 已验证部分删除失败、刷新恢复、显式重试及其他文档保留；使用确定性测试向量，未调用 Embedding。最终审查修复后受影响后端 58/58、前端 28/28，类型检查、ESLint、构建通过；此前完整回归结果与版本边界见 [R2 验收记录](docs/day27_delivery.md#r2-单文档删除验收2026-11-04)。claimed 任务须确认旧执行者停止后才能人工恢复；删除不支持撤销，也不包含文档版本管理。接口见 [R2 数据协议](docs/data_contract.md#7-r2-单文档删除与生命周期)。

R3 于 2026-11-04 提交 `f450739`，补充 `logical_documents` 身份、不可变版本记录和当前版本指针。版本号在事务内递增，索引失败保持旧版本；发布、回退和停用使用独立 CAS，当前版本须先切换或停用才能删除。历史 Document 各自迁移为独立 V1，保留 Document/Chunk ID，不合并同名记录、不重建历史向量。启动时会应用 SQLite 兼容迁移；业务库升级前应备份，本轮只在临时旧库验证迁移。

R3 最终提交前完整后端 308/308、前端 49/49，TypeScript、ESLint、生产构建通过。实现阶段已用原生浏览器验证上传 V3、自动发布、回退、刷新恢复、停用和重新发布；采用临时 SQLite 与 Fake 向量组件，检索预览走 keyword，不能作为真实 Embedding/Chroma 验收。最终审查修复后使用专项及全量回归，未再次运行浏览器链路。见 [R3 协议](docs/data_contract.md#8-r3-逻辑文档与版本管理)和[验收记录](docs/day27_delivery.md#r3-文档版本管理验收2026-11-04)。2026-11-05 本次仅核对代码和更新文档，未重跑测试或质量评测。

当前检索为 keyword 或 vector，vector 无可靠命中才回退 keyword；尚无 Hybrid 融合或 Rerank。已有文件级 Top-K 命中不能代替 Chunk Recall@K、排序质量或答案正确性；R4 的代码现状与实施顺序见 [检索质量调研](docs/architecture.md#r4-检索质量现状与下一步2026-11-05)。

2026-10-26 的修复后单次真实模型基线（`deepseek-chat`、keyword、top_k=3）：

| 指标 | 结果 |
| --- | --- |
| 检索来源命中 | 20/20 |
| 答案引用命中 | 20/20 |
| 答案关键词事实组覆盖 | 50/50 |
| 无依据拒答 | 5/5，Codex 逐条阅读复核 |
| 流程意图二分类 | 30/30 |
| 六类路由完全匹配 | 25/30 |

这些是有限样例下的指标，不能等同于所有问题的准确率；引用指标不逐句判断蕴含关系，关键词覆盖不等于完整语义正确。语料哈希、逐题回答、失败分析、拒答复核和运行边界见 [评测说明](docs/day25_evaluation.md)与[修复对照](docs/week4_eval_fixes.md)。更换模型后应重新评测。前端评测页显示构建时快照。

## 演示与交付资料

- [3 分钟演示脚本](docs/demo_script_3min.md)：知识问答、流程申请、无依据拒答三条链路。
- [第 26 天 UI 与日志验收](docs/day26_workspace_ui.md)：桌面、手机、超时和隔离测试记录。
- [12 份虚拟知识文档](docs/sample_knowledge_base/README.md)：按 HR、财务、IT、产品分类。
- [第 27 天交付检查](docs/day27_delivery.md)：本轮构建与部署验证范围。
- [多会话管理验收](docs/chat_sessions.md)：新建、命名、历史与引用恢复、流式隔离、删除边界。
- [回答反馈验收](docs/answer_feedback.md)：消息编号、反馈持久化、问题原因与评测页查看。
- [回答执行摘要](docs/answer_execution.md)：计时边界、异常展示与历史恢复验收。
- [求职展示渐进优化](docs/portfolio_improvements.md)：后续按质量、稳定性和可复现演示逐步推进。
- [产品路由修复对照](docs/product_routing_improvement.md)：原 30 题从 25/30 到 28/30，另有 8 题相似表达回归；仅评测路由。
- [安全规范路由修复对照](docs/security_routing_improvement.md)：原 30 题从 28/30 到 29/30，安全回归 4/8 到 8/8；同题报告及实际检索过滤回归。

## 项目范围

工作台提供登录、模块权限检查和按用户隔离的问答会话。React 支持新建、命名、切换和删除会话，可通过会话地址恢复历史消息及引用。权限粒度以工作台模块和会话归属为主，多租户和知识库逐员工授权仍待实现。

稳定演示入口已接入指定人员审批和 Dify 工单通知。实际邮件送达依赖已发布的 Dify 工作流与邮件服务配置。执行日志页目前聚合流程申请记录，统一的跨服务追踪仍待完善。
