# 文档处理与向量入库验收方案

## 通过条件

用同一份文档串起正文提取、Markdown 结构、切分、Embedding、Milvus 写入和发布。记录 `document_id`、`operation_id`、`chunk_count`、`vector_index.status`、`is_current_version` 和问答引用。HTTP 200 时继续核对状态字段，只有 `ready` 且当前版本切换成功，才算发布通过。

## 1. 自动化回归

在仓库根目录使用 PowerShell。先按 [开发环境说明](phase1-dev.md#回归命令) 启动本机 PostgreSQL，并确认专用测试库的 Alembic 版本为 head。以下命令使用独立的临时 Milvus Lite 文件。

```powershell
$local = (Resolve-Path 'eval/local').Path
$env:PYTHONPATH = "$local\migration-deps;$local\milvus-phase1c-deps;$((Resolve-Path tests).Path)"
$testUrl = [IO.File]::ReadAllText((Join-Path $local 'pg16-sandbox/test.url')).Trim()
$address = [uri]$testUrl
if ($address.Host -notin @('localhost', '127.0.0.1') -or $address.AbsolutePath -ne '/rag_migration_tests') {
    throw '请选择本机专用 rag_migration_tests 数据库'
}
$env:RAG_MIGRATION_TEST_PG_URL = $testUrl
$env:RAG_MIGRATION_PG_URL = $testUrl
$env:RAG_MIGRATION_LITE_TEST_DIR = Join-Path ([IO.Path]::GetTempPath()) ('rag-ingestion-' + [guid]::NewGuid().ToString('N'))
[IO.Directory]::CreateDirectory($env:RAG_MIGRATION_LITE_TEST_DIR) | Out-Null
$env:RAG_MIGRATION_MILVUS_DATABASE = 'default'
$env:RAG_MIGRATION_MILVUS_URI = Join-Path $env:RAG_MIGRATION_LITE_TEST_DIR 'ingestion.db'
$env:DOCUMENT_PARSER = 'local'
$env:HF_HUB_OFFLINE = '1'
.\.venv\Scripts\python.exe -B -m unittest -v tests.test_document_text tests.test_document_chunking tests.test_rag_index_adapters tests.test_milvus_adapter tests.test_milvus_integration tests.test_postgres_documents tests.test_postgres_parent_chunks
```

| 验收项 | 通过标准 |
| --- | --- |
| 解析与 Markdown | PDF 可提取文本，图片 OCR 能识别样本文字，DOCX 保留标题与表格单元格边界。空文件、超限、损坏文件和无文本 PDF 返回可理解的错误。 |
| 平铺与父子切分 | 平铺不超过 360 字符，父子模式的子块含标题也不超过 500 字符。章节之间没有重叠，代码围栏里的标题不会开新章节。 |
| Embedding 协议 | 模拟远端的乱序响应能还原到输入顺序。返回缺项或维度错误时阻止写入，后续批次失败时没有部分向量进入写入阶段。 |
| Milvus 分批写入 | 用 Milvus Lite 实际写入和回读。第二批故障后可用同一组 ID 重试，向量数量与输入一致。 |
| 发布与恢复 | 首版发布后可预览和引用。替换版索引失败时旧版可用，重试后切换到新版。验证跨知识库访问限制及历史版本回退。 |

浏览器文本读取单测可从 `frontend-react` 运行 `npm test`，再运行 `npm run build` 检查应用编译。

## 2. 工作台手工验收

按 [开发环境说明](phase1-dev.md) 启动 fixture 后端和 React 工作台，使用有知识库权限的测试账号。先用默认 vector 模式走一次平铺流程。需要手工核对父块引用时，按同一文档的混合模式说明切换到独立测试库。固定模型返回确定性的向量，适合检查状态、数据和引用链路。

1. 新建测试知识库，上传 UTF-8 的 `差旅制度.md`。正文使用 `# 差旅制度`、`## 打车报销`、`## 住宿报销` 两级标题，在第一节写入 `TAXI-7319 差旅打车须附电子发票`，第二节写入 `住宿上限 300 元`。加一段足够长的中文正文触发多块，加表格和带 `# 示例注释` 的代码围栏。
2. 确认索引 `ready`、当前版本生效，文档预览仍能读到表格与代码。用标记串提问并核对实际引用。平铺引用以 `#chunk-N` 结尾，父子模式以 `#parent-N` 结尾。再切到空测试知识库，验证同一问题读取不到该文档。
3. 在同一逻辑文档提交 V2，把住宿上限改为 350 元。发布后，核对当前预览和问答证据包含 350 元。重试、故障期间的旧版可见性和版本回退使用第 1 节的故障注入测试复验。
4. 另传一份带标题和表格的 DOCX、一份文本 PDF、一张清晰文字图片。对 TXT 或 Markdown 再试 UTF-8 BOM 与非法 UTF-8。非法文件应提示重新保存，文档列表无新增记录。使用扫描 PDF 测本地失败分支，MinerU 云端分支用合成文件单独验收。

## 3. 真实 Embedding 验收结果

云端配额恢复后，使用 `qwen3.7-text-embedding-flash` 返回的 **1024 维**向量，在本机专用 PostgreSQL 测试库和临时 Milvus Lite 中完成了验收。测试从合成 DOCX 上传开始，V1 和 V2 的住宿报销上限分别为 300 元和 350 元。

| 验收项 | 实际结果 |
| --- | --- |
| 解析、切分及批量向量化 | 每版生成 12 个父块和 12 个子块，按 10 + 2 分批提交，成功返回 12 条向量。 |
| V1 写入与回查 | Milvus 回读 12 条向量。同一查询命中 `policy.docx#parent-1`，检索证据和预览均显示 300 元。 |
| V2 写入后故障 | 实际写入 12 条向量后，注入一次写入确认丢失。V2 标记为 `failed`，检索仍使用 V1 的 300 元。 |
| 重试与版本切换 | 重试复用全部 12 个向量 ID。V2 成为当前版本，检索和预览返回 350 元，V1 的预览入口返回 404。 |

查询 1 次，V1、V2 故障和 V2 重试各 2 次，共 7 次云端 Embedding 请求。验收结束后清理专用库中的测试记录和临时 Milvus Lite 文件。

## 4. 使用自己的文档复跑

准备同一份文档的两个版本，保留相同主题并改动一条可检索的事实。为每个版本选一段唯一的原文作为预期，例如 `300 元` 和 `350 元`。共用的查询可以带章节名称或文档内的唯一业务标记。脚本会把查询和切分后的正文发给 `.env` 中配置的 OpenAI 兼容 Embedding 服务。DOCX、PDF 等二进制文件按 `DOCUMENT_PARSER` 配置通过正文提取接口处理。

按第 1 节设置依赖路径及 `RAG_MIGRATION_TEST_PG_URL`，确认本机 `rag_migration_tests` 已迁移到 head。脚本会自动创建临时 Milvus Lite 文件和独立知识库。DOCX 等本地可解析格式可沿用第 1 节的 `DOCUMENT_PARSER=local`。在仓库根目录运行 [验收脚本](../tests/live_document_ingestion.py)。

```powershell
.\.venv\Scripts\python.exe -B -m tests.live_document_ingestion `
  --v1 'D:\test-docs\policy-v1.docx' `
  --v2 'D:\test-docs\policy-v2.docx' `
  --query '出差住酒店每天能报多少钱？HOTEL-R42' `
  --expect-v1 '300 元' `
  --expect-v2 '350 元'
```

脚本会输出每批输入数、向量维度、父子块数量、Milvus 回读数量和命中的引用。它会核对预期原文是否出现在当前版本的前五条检索证据和预览中。故障注入发生在 V2 的真实 Milvus 写入之后，随后通过索引重试接口再次执行。最后一行 `stage=passed` 表示所有检查通过，失败时进程退出码为 1。云端请求次数随两版文档的切分数量变化。前端页面可按第 2 节单独验收。
