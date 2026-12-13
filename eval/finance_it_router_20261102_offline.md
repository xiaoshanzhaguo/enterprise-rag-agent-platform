# 财务与 IT 路由边界修复后离线评测（2026-11-02）

基于 `b56917a1c3429014c9eb2d30cd33f042aa7c8d95` 的未提交 Router 修改；原基线未覆盖。仅 offline / keyword / top_k=3，30 题和 12 份语料与基线签名完全一致。未调用真实模型 API 或下载权重，保护触发次数为 0。

| 指标 | 原基线 | 修复后 |
| --- | --- | --- |
| 文件级检索命中 | 20/20 | 20/20 |
| 规则路由 | 29/30（96.67%） | 30/30（100%） |
| 流程意图 | 30/30 | 30/30 |
| 执行异常 | 0 | 0 |
| 生成答案、引用、拒答正确性、字段提取 | 未评估 | 未评估 |

根因：通用 IT 的账号关键词规则先于财务规则，忽略账号所属的业务对象。新增 `_resolve_system_access_route`，组合系统对象与后续邻近的管理员/账号/密码/凭据/权限/登录/认证意图，在通用关键词前进行判断；下一系统对象与句末边界截断关联，允许短语内逗号，窗口最多 24 字。同一句多个对象从后向前选择带访问意图者。财务应用的凭据归财务，服务器/数据库/操作系统的凭据归 IT；保持明确申请、产品治理和企业安全规则原有优先级。

仅 `refusal_05` 从 it_support 修复为 finance_process；没有新回归。五道拒答题依然无片段命中，但本评测不执行完整 Agent 拒答分支，不能把该结果当作拒答准确率。

新增 `tests/test_finance_it_route_boundaries.py`：24 个独立表达，涵盖财务应用、VPN 访问财务应用、财务服务器/数据库/操作系统、财务员工 IT 故障、产品/安全/流程相邻意图；还检查真实规则降级路径和 RAG 开关。修复前 14/24，修复后 24/24。完整后端 85 项测试通过（原有 83 + 新增 2 个参数化测试方法）。

附加原有产品相似表达和安全样例共 16 条：修复前 14/16，修复后 14/16，无新增回归；holdout_product_01（需求何时锁定）和 holdout_product_02（隐含灰度）的表达仍未被现有规则识别，本次未顺带修复。

限制：规则仅覆盖有限系统对象与邻近表达；长距离指代、未列别名及多独立任务仍需进一步设计。模型路由有效时仍以模型输出为准，本次不证明真实模型分类已改善。全量逐题结果、原/新源码指纹、边界原/新对照、指标公式均在同名 JSON。首次测试保护误拦本机回环已在测试进程调整；最终全套重跑通过。没有修改 RAG、Agent Service、金标或语料，没有提交 Commit。

以下为执行器输出，N/A 或 None 表示未评估。

# 第四周评测报告

- 模式：offline；模型：None；检索：keyword；top_k=3
- 时间：2026-11-02T10:06:10.679690+00:00；错误：0；待复核拒答：0
- 范围：真实 Agent 服务或离线规则/检索，不包含 HTTP、浏览器与 n8n 提交。

| 指标 | 通过/适用数 | 比率 |
| --- | ---: | ---: |
| 检索命中 | 20/20 | 100.0% |
| 答案引用命中 | 0/0 | N/A |
| 答案关键词覆盖 | 0/0 | N/A |
| 无依据拒答（逐条复核） | 0/0 | N/A |
| 流程意图二分类 | 30/30 | 100.0% |
| 六类路由完全匹配 | 30/30 | 100.0% |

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
| refusal_05 | finance_process | None | None | N/A | None | N/A |  |
