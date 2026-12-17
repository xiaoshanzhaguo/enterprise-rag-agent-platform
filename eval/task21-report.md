# 任务 2.1 · 零付费检索基线

## 配置与复现

开发提交为 `06d189c7c805fa9e8fe5a34c8e9ca38a1281e81d`。受跟踪文件没有改动。两份原始 JSON 分别记录运行时 Git 状态，后启的任务可见先完成的评测产物。评测使用本机专用 `rag_migration_tests`、PostgreSQL 16.16、迁移 `0005_parent_chunks`、PyMilvus 3.0.4、Milvus Lite 3.2.2。两套题集分别建立临时 Lite 集合和独立知识库，使用现有评测执行器清理测试数据。

两套题集分别复用 103 和 23 条缓存向量，模型为 `qwen3.7-text-embedding-flash`，1024 维，未额外归一化。每个题集内三组共享同一索引，子块 500 字符、重叠 50 字符，标题计入子块预算。使用 Jieba BM25、FLAT/L2、每路最多 10，Dense 门槛 0.6，RRF 等权且常量 60。单路对照在评测进程跳过另一路，并直接保留该路原排名与原分数。三组共享现有 SQL 复核、父块去重及上下文渲染，取前五个父块用于评分，按前 3 个生成上下文。预算模拟调用生产 `generate_deltas`，用本地回调捕获 Prompt，并复现 live 适配器的 UTF-8 4096 字节总预算。原始报告包含渲染后的实际文本、实现文件摘要、题集及缓存内容摘要。合成集的语料和题目来自同一 JSON，因此两个字段记相同的整个文件内容摘要。

使用已有本机测试库的配置，输出路径必须未存在。下列命令假定仓库本地依赖和已迁移测试库可用。

```powershell
$env:PYTHONPATH = "eval/local/migration-deps;eval/local/milvus-phase1c-deps"
$env:RAG_MIGRATION_TEST_PG_URL = [IO.File]::ReadAllText((Resolve-Path 'eval/local/pg16-sandbox/test.url')).Trim()
$env:USE_TORCH = '0'
$env:USE_TF = '0'
$py = '.\.venv\Scripts\python.exe'

& $py -B -m eval.dev_retrieval_baseline --cache eval/local/hybrid-qa-consistent-v2-cache.json --output eval/task21-week4-repeat.json
& $py -B -m eval.dev_retrieval_baseline --cache eval/local/synthetic-enterprise-v1-cache.json --dataset eval/synthetic_enterprise_qa.json --output eval/task21-synthetic-repeat.json
& $py -B -m eval.summarize_retrieval_baseline eval/task21-week4-repeat.json eval/task21-synthetic-repeat.json
```

付费 Embedding、LLM 和 Rerank API 调用各 0 次。

## 指标

池召回以至少一个候选子块经 PostgreSQL 回查后能定位金标文件及完整摘录计分，取父块 Top-K 之前的池。Recall@K 为父块前 K 的问题命中率。MRR@5 和二元 nDCG@5 使用首个支持金标摘录的父块排名，未命中计零。同一摘录重复出现只计一次。实际预算完整率要求完整摘录在 Top-3 的同一个父块可见正文中。第四周的有据分母为 20，合成题集为 9，全部成功映射。每题只有一个可定位摘录，表内池召回与单摘录召回数值相同，多证据完整率不可计算。无依据题单列。可见性违规检查覆盖送入回查的版本 ID 与父块结果，适配器内部已拒绝的返回不纳入该计数。

延迟包括 PostgreSQL 白名单、Milvus 分支搜索、融合和 PostgreSQL 父块回查。每套首个 Hybrid 查询单独观测，第四周 281.33 ms、合成集 290.21 ms，Lite 集合已加载且建库时间未计入。随后每组预热一次，每题每组测 5 次。热态样本包括无依据题，每组分别 125 和 65 个样本，P95 采用最近秩，查询按固定组序执行。未计入诊断查询、上下文构造、在线 Embedding、生成与 HTTP。

| 题集 | 组 | 池召回 | 父块 Recall@1/3/5 | MRR@5 | nDCG@5 | 预算后完整 | 无据非空 | 违规 | P50/P95 ms |
|---|---|---:|---|---:|---:|---:|---:|---:|---:|
| 第四周 | BM25 | 20/20 | 18/20 · 20/20 · 20/20 | .9417 | .9565 | 19/20 | 5/5 | 0 | 28.21/44.16 |
| 第四周 | Dense | 19/20 | 19/20 · 19/20 · 19/20 | .9500 | .9500 | 19/20 | 0/5 | 0 | 25.64/40.50 |
| 第四周 | RRF | 20/20 | 20/20 · 20/20 · 20/20 | 1.0000 | 1.0000 | 20/20 | 5/5 | 0 | 36.80/47.58 |
| 合成制度 | BM25 | 9/9 | 8/9 · 9/9 · 9/9 | .9444 | .9590 | 9/9 | 4/4 | 0 | 13.13/15.07 |
| 合成制度 | Dense | 9/9 | 9/9 · 9/9 · 9/9 | 1.0000 | 1.0000 | 9/9 | 0/4 | 0 | 12.33/15.21 |
| 合成制度 | RRF | 9/9 | 8/9 · 9/9 · 9/9 | .9444 | .9590 | 9/9 | 4/4 | 0 | 16.06/21.58 |

## 差异与失败

- 第四周 `finance_03` 的 Dense 路为空。BM25 和 Hybrid 均在首位保留金标，说明词面分支补回证据。本轮不区分阈值以下有无正确候选。
- 第四周 `it_03` 的 BM25 金标父块排第 3，截断后摘录不完整。Dense 与 Hybrid 将它排第 1，预算内完整。第四周 `product_01` 在 BM25 第 2，Dense 和 Hybrid 第 1，三组都保留了完整摘录。
- 合成制度 `expense_02` 的 Dense 金标排第 1，BM25 和 Hybrid 第 2。三组 Top-3 均完整保留摘录。Hybrid 相比 BM25 没有观察到正例排名进步。
- 正例失败分布按组和题计。候选池缺失 1，预算造成的金标丢失 1。没有观测到金标映射失败、父块过滤或归并丢失、单独 Top-3 截断造成的金标缺失。预算截断文本可以存在而不影响金标，逐题见原始 JSON 的 context。无依据题非空为检索现象。
- Hybrid 在第四周指标饱和，合成制度的各组 Top-3 和预算指标也饱和。真实答案质量、延迟泛化及 Rerank 的收益需要新证据。下一轮优先人工复核已有题中的多证据、长父块、同词异义、版本相近和主题相关但缺少所问事实的样例，建立能在候选池中找到关键证据、却在最终位置或预算中丢失的对照。

逐题原始结果见 [第四周](task21-week4.json) 和 [合成制度](task21-synthetic.json)。
