# 第一阶段基础功能验收总结

**第一阶段通过，工程开发收尾。** 签收范围为本机开发环境的核心功能。固定验收代码为 `ebb9515218efd350075e3006a98e95b6d2780618`。React 经本机 Vite 访问实际 FastAPI 开发入口，存储使用独立 PostgreSQL 和 Milvus Lite。SQLite 与 Chroma 稳定演示入口继续保留。

## 阶段结果

| 阶段 | 结果与证据 |
| --- | --- |
| A · Fixture 与人工功能 | 已完成。按原验收覆盖文档解析、分块、知识库上传、版本发布和回退、作用域及工作台。收尾前另有固定版后端 24 项、前端 29 项专项通过。 [入库验收方案](document-ingestion-test-plan.md) |
| B · 真实 Embedding 入库 | 已通过。合成 DOCX 两版各 12 个父块、12 个子块，`qwen3.7-text-embedding-flash` 返回 1024 维向量，按 10 + 2 分批。完成 Milvus 回读、PostgreSQL 关联、失败期间旧版可见、重试及切换，共 7 次历史云端请求。 [原入库结果](document-ingestion-test-plan.md#3-真实-embedding-验收结果) |
| C · 真实问答 | 已通过。历史单轮 13 题中 9 道有依据题答齐事实并引用金标，4 道无依据题标准拒答，13 道成功落库。该次报告只记录 `working_tree`，完整代码快照无法追溯。固定版另在 Chrome 中完成同一会话的两轮真实问答及刷新回读。 [历史评测说明](rag-hybrid-qa-evaluation.md#拒答交付优化后复测) |

## 固定版 Chrome 验收

第一轮回答临时管理员权限默认有效期为 24 小时。第二轮把上一轮的用户原问与本轮问题用于重新检索，回查当前生效的 `it.md#parent-1`，回答到期自动撤销、无需自行处理；对生产 VPN 公网 IP 单独标准拒答。两轮均引用 `it.md#parent-1`。直接核对 PostgreSQL 和 Chrome 刷新后的历史，两问两答的正文、消息 ID、引用均一致，没有重复记录或跨会话事件。

| 轮次 | `workflow_start` 到达 | 第一个 `delta` 到达 | `final` 到达 | 正文事件 |
| --- | ---: | ---: | ---: | ---: |
| 1 | 19.1 ms | 2993.4 ms | 2996.9 ms | 16 |
| 2 | 34 ms | 3097.6 ms | 3103.1 ms | 22 |

以上为 Chrome 158.0.8127.109 从提交请求到收到事件的单次观测。正文在引用校验和数据库保存之后分段交付。两轮共 **2 次查询 Embedding、2 次生成、245 个实际输出 token**，分别为 86 和 159。模型为 `qwen3.7-text-embedding-flash` 和 `deepseek-v4-flash`，每次生成上限 1024 token。四份合成制度的 10 个文档向量来自冻结缓存，文档向量重新生成和自动重试均为零。检索为 L2 与 BM25、RRF 融合、父块 Top‑3，稠密门槛 0.6。 [环境、缓存和预算](phase1c-browser-acceptance.md)

## 故障与处置

- 首次 Chrome 尝试的查询 Embedding 成功，生成请求因进程继承机器级 `DEEPSEEK_API_KEY` 而返回 401。浏览器收到终态错误，没有保存消息。只在验收启动进程内清除该继承变量并使用 `.env` 后，认证成功。这次失败尝试另计查询 1 次和生成请求 1 次。
- 第一轮真实回答已保存，原验收脚本随后在 Playwright 的活动事件循环内调用嵌套的 `asyncio.run()` 而中止。续验改用异步 Playwright 和 asyncpg，先以零模型调用核对账户、数据库及刷新历史，并用模拟 SSE 通过事件采集检查。第二轮有两条异步生成器跟踪记录，分别对应恢复前后的问题文本；验收按首次原始问题快照核对，实际生成请求只有一次。随后通过只读证据复核和 Chrome 刷新完成签收，期间阻断新的模型请求。

## 原始证据

原始文件保留于 Git 忽略的 `eval/local/`，仓库提交验收结论与脚本。以下证据不包含在提交中。

- `synthetic-enterprise-v1-refusal-verified.json` 与 `synthetic-enterprise-v1-cache.json` 为历史单轮结果和冻结向量。
- `phase1c-chrome-ebb9515-report.json` 与 `phase1c-chrome-ebb9515-server.jsonl` 记录首次 401。
- `phase1c-chrome-ebb9515-authorized-report.json` 与 `phase1c-chrome-ebb9515-authorized-server.jsonl` 记录成功的第一轮、用量和当次脚本中止。
- `phase1c-chrome-ebb9515-resume-preflight-verified.json` 记录零调用预检，`phase1c-chrome-ebb9515-resume-report.json` 与 `phase1c-chrome-ebb9515-resume-server.jsonl` 保留第二轮原始事件与用量。
- `phase1c-chrome-ebb9515-final-verification.json` 汇总两轮事件、PostgreSQL 四条记录和只读 Chrome 刷新结果。文件 SHA‑256 为 `03a1b5856a457fb4ca767a2ce80ceb6671b94aeea4cc084e3167c92a669493c9`。

## 能力边界

追问只沿用同用户、同会话、同知识库中最近一轮明确可承接的用户原问，历史答复不作为制度依据。复杂指代、跨多轮话题切换和任意企业文档上的回答质量仍需独立验收。现有引用校验覆盖来源及部分明确金额，逐句语义支持仍需复核。生产部署、Milvus Standalone、复杂多轮对话及性能优化留待后续阶段。
