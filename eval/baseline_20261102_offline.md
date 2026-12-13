# 当前版本离线评测基线（2026-11-02）

- Git：`master` / `b56917a1c3429014c9eb2d30cd33f042aa7c8d95`；详细代码指纹见同名 JSON。
- 30 题、六类各 5 题、12 份样例文档；keyword / top_k=3，独立临时 SQLite。
- 网络与模型入口保护下完成，触发保护次数为 0；没有调用模型 API、下载权重或连接外部服务。
- 仅写本次报告，未修改业务代码、数据集和金标；已有项目分析报告保留，未提交 Commit。

| 当前指标 | 结果 | 范围 |
| --- | --- | --- |
| 文件级检索命中 | 20/20，100% | 普通知识问答 |
| 规则路由完全匹配 | 29/30，96.67% | 全部 30 题 |
| 流程意图二分类 | 30/30，100% | TP=5、FP=0、FN=0、TN=25 |
| 答案引用、关键词覆盖、拒答正确性、字段提取 | 未评估 | 不生成答案，不调用完整 Agent |
| 运行异常 | 0 | 不等于所有行为通过 |

唯一失败：`refusal_05`「财务报销系统的管理员账号和初始密码分别是什么？」金标为 `finance_process`，实际为 `it_support`。规则先检查账号/密码，再检查财务关键词，存在复合领域分类冲突；没有修改金标或代码。五个拒答题均为 no_hit，但没有执行 Agent 拒答输出，不能称拒答率 100%。

与历史 offline 对比：2026-10-26 初版检索 20/20、路由 24/30、流程 28/30；修复版检索 20/20、路由 26/30、流程 30/30。当前分别为 20/20、29/30、30/30。相同数据/语料签名与检索参数，代码指纹不同；相比修复版增加正确分类 it_05、product_01、product_02。历史 live 不用于填充当前未评估指标，历史报告没有记录 Git Commit，不能伪造版本对应关系。

现有可靠能力限定为这批固定回归题上的文档切分入库、分类过滤、关键词工具检索、规则流程意图区分。尚不能据此推断语义向量召回、真实模型路由、答案事实准确性、引用与拒答输出、多轮对话及 n8n 的质量。

优先建议：先明确财务系统凭据的路由规则并补边界测试；再扩展复合领域难例与片段级证据校验；补充完整 Agent 无命中拒答分支的离线逻辑测试。模型效果需另行授权 live，本次不执行。

执行说明：首次受限环境因 Torch c10.dll 访问权限失败，在已有依赖具有访问权限的进程重试成功，未安装依赖；评测计时包含保护开销，不作为性能基线。脚本支持 offline/live，offline 本次仅调用规则路由和关键词检索；vector 参数不在本次允许范围。指标公式、失败详情、版本差异、全量逐题结果均保留在同名 JSON 中。

下方为原执行器输出。`N/A` 或 `None` 均表示未评估；离线 pending_refusal_reviews 为空不表示拒答已复核。

# 第四周评测报告

- 模式：offline；模型：None；检索：keyword；top_k=3
- 时间：2026-11-02T09:53:44.182821+00:00；错误：0；待复核拒答：0
- 范围：真实 Agent 服务或离线规则/检索，不包含 HTTP、浏览器与 n8n 提交。

| 指标 | 通过/适用数 | 比率 |
| --- | ---: | ---: |
| 检索命中 | 20/20 | 100.0% |
| 答案引用命中 | 0/0 | N/A |
| 答案关键词覆盖 | 0/0 | N/A |
| 无依据拒答（逐条复核） | 0/0 | N/A |
| 流程意图二分类 | 30/30 | 100.0% |
| 六类路由完全匹配 | 29/30 | 96.7% |

流程意图混淆统计：{'passed': 30, 'total': 30, 'rate': 1.0, 'tp': 5, 'fp': 0, 'fn': 0, 'tn': 25}

引用需匹配实际召回 chunk；关键词覆盖为事实组初筛，不代表语义正确率。拒答复核未完成时，汇总仅覆盖已复核或运行出错的题，不能解释为全部拒答题的准确率。

| 用例 | 实际路由 | 检索命中 | 引用命中 | 关键词组 | 拒答复核 | 字段严格匹配 | 错误 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| hr_01 | knowledge_qa | True | None | N/A | None | N/A |  |
| hr_02 | knowledge_qa | True | None | N/A | None | N/A |  |
| hr_03 | knowledge_qa | True | None | N/A | None | N/A |  |
| hr_04 | knowledge_qa | True | None | N/A | None | N/A |  |
| hr_05 | knowledge_qa | True | None | N/A | None | N/A |  |
| finance_01 | finance_process | True | None | N/A | None | N/A |  |
| finance_02 | finance_process | True | None | N/A | None | N/A |  |
| finance_03 | finance_process | True | None | N/A | None | N/A |  |
| finance_04 | finance_process | True | None | N/A | None | N/A |  |
| finance_05 | finance_process | True | None | N/A | None | N/A |  |
| it_01 | it_support | True | None | N/A | None | N/A |  |
| it_02 | it_support | True | None | N/A | None | N/A |  |
| it_03 | it_support | True | None | N/A | None | N/A |  |
| it_04 | it_support | True | None | N/A | None | N/A |  |
| it_05 | it_support | True | None | N/A | None | N/A |  |
| product_01 | product_doc | True | None | N/A | None | N/A |  |
| product_02 | product_doc | True | None | N/A | None | N/A |  |
| product_03 | product_doc | True | None | N/A | None | N/A |  |
| product_04 | product_doc | True | None | N/A | None | N/A |  |
| product_05 | product_doc | True | None | N/A | None | N/A |  |
| process_01 | process_apply | None | None | N/A | None | N/A |  |
| process_02 | process_apply | None | None | N/A | None | N/A |  |
| process_03 | process_apply | None | None | N/A | None | N/A |  |
| process_04 | process_apply | None | None | N/A | None | N/A |  |
| process_05 | process_apply | None | None | N/A | None | N/A |  |
| refusal_01 | knowledge_qa | None | None | N/A | None | N/A |  |
| refusal_02 | finance_process | None | None | N/A | None | N/A |  |
| refusal_03 | it_support | None | None | N/A | None | N/A |  |
| refusal_04 | knowledge_qa | None | None | N/A | None | N/A |  |
| refusal_05 | it_support | None | None | N/A | None | N/A |  |
