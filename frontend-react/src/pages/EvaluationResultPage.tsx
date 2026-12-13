import { useSearchParams } from 'react-router-dom'
import { metrics, model, executed_at_utc, retrieval_mode, top_k } from '../../../eval/week4_after_fix_report.json'
import { RoutingComparisonPanel } from '../components/RoutingComparisonPanel'
import summary from './evaluationSummary.json'
import '../styles/evaluation.css'

const sections = [
  { key: 'migration', label: '新栈验收' },
  { key: 'retrieval', label: '检索对照' },
  { key: 'history', label: '历史评测' },
]
const historicalMetrics = [
  ['检索命中', metrics.retrieval_hit],
  ['答案引用命中', metrics.citation_hit],
  ['关键词覆盖', metrics.keyword_coverage],
  ['无依据拒答', metrics.refusal_correct],
  ['流程意图识别', metrics.process_intent],
  ['六类路由匹配', metrics.route_correct],
] as const
const pipelineNames = { keyword: '关键词', vector: '向量', hybrid_rrf: '混合（RRF）' } as const
const percent = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 2 })
const reportDate = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit', timeZone: 'Asia/Shanghai' })

export function EvaluationResultPage() {
  const [params, setParams] = useSearchParams()
  const section = sections.find(item => item.key === params.get('view'))?.key ?? 'migration'
  const k = params.get('k')
  const topK = k === '1' || k === '5' ? k : '3'

  function selectView(view: string) {
    setParams(previous => {
      const next = new URLSearchParams(previous)
      if (view === 'migration') next.delete('view')
      else next.set('view', view)
      return next
    })
  }

  return <section className="page-stack record-admin-page evaluation-page">
    <header className="page-header"><h2>评测结果</h2></header>
    <nav className="workspace-tabs" aria-label="评测分类">
      {sections.map(item => <button key={item.key} type="button" aria-current={section === item.key ? 'page' : undefined}
        onClick={() => selectView(item.key)}>{item.label}</button>)}
    </nav>
    {section === 'migration' ? <MigrationResults /> : section === 'history' ? <HistoricalResults />
      : <RetrievalResults topK={topK} onTopK={value => setParams(previous => {
        const next = new URLSearchParams(previous)
        next.set('k', value)
        return next
      }, { replace: true })} />}
  </section>
}

function MigrationResults() {
  const audit = summary.vectorMigration
  return <section className="panel evaluation-panel" aria-labelledby="migration-heading">
    <div className="evaluation-heading">
      <h3 id="migration-heading">PostgreSQL + Milvus Lite</h3>
      <p>Phase 1C 验收快照 · 向量库迁移与固定模型链路</p>
    </div>
    <dl className="evaluation-audit">
      <div><dt>复用历史向量</dt><dd>{audit.vectors}<small>{audit.dimension} 维 · L2 距离</small></dd></div>
      <div><dt>Top-K 排名一致</dt><dd>{audit.matchingRanks} / {audit.queries}<small>ChromaDB 与 Milvus Lite 对照</small></dd></div>
      <div><dt>最大距离误差</dt><dd>{audit.maxDistanceError.toExponential(2)}<small>对照使用已保存的查询向量</small></dd></div>
    </dl>
    <div className="admin-table-scroll" tabIndex={0} role="region" aria-label="新栈验收范围">
      <table className="admin-table evaluation-table">
        <thead><tr><th scope="col">验收项目</th><th scope="col">结果</th><th scope="col">验证范围</th></tr></thead>
        <tbody>
          <tr><th scope="row">向量迁移</th><td>已验证</td><td>{audit.engine}，重复写入和删除 · 新增 Embedding 调用 {audit.embeddingApiCalls} 次</td></tr>
          <tr><th scope="row">文档与检索</th><td>已验证</td><td>真实 PostgreSQL 和 Milvus Lite，覆盖索引重试、生效内容过滤、父块回表与知识库权限。</td></tr>
          <tr><th scope="row">问答链路</th><td>固定模型验收</td><td>覆盖问答、引用、流式响应和会话历史恢复。</td></tr>
          <tr><th scope="row">新栈真实问答质量</th><td>待评测</td><td>需要用同一套题目验证真实 Embedding、生成、引用及拒答。</td></tr>
        </tbody>
      </table>
    </div>
  </section>
}

function RetrievalResults({ topK, onTopK }: { topK: '1' | '3' | '5'; onTopK: (value: string) => void }) {
  const report = summary.comparison
  return <section className="panel evaluation-panel" aria-labelledby="retrieval-heading">
    <div className="evaluation-heading evaluation-toolbar">
      <div><h3 id="retrieval-heading">Gold v1 检索对照</h3>
        <p>{report.date} · {report.revision} · 历史离线实验</p></div>
      <div className="evaluation-k" role="group" aria-label="返回条数">
        {(['1', '3', '5'] as const).map(k => <button type="button" key={k} aria-pressed={topK === k}
          onClick={() => onTopK(k)}>Top {k}</button>)}
      </div>
    </div>
    <p className="evaluation-context">{report.documents} 份文档、{report.chunks} 个片段 · 开发集 {report.developmentQuestions} 题，其中 {report.scoredQuestions} 题计入召回</p>
    <p className="evaluation-context">SQLite + 隔离 ChromaDB · {report.embedding} · {report.dimension} 维 · {report.distanceMetric}</p>
    <div className="admin-table-scroll" tabIndex={0} role="region" aria-label="检索对照指标">
      <table className="admin-table evaluation-table">
        <caption className="sr-only">Gold v1 开发集 Top {topK}</caption>
        <thead><tr><th scope="col">检索方案</th><th scope="col">文档召回率</th><th scope="col">片段召回率</th>
          <th scope="col">MRR</th><th scope="col">nDCG</th><th scope="col">{report.contextBudget} 字符内片段召回率</th></tr></thead>
        <tbody>{(Object.keys(pipelineNames) as (keyof typeof pipelineNames)[]).map(pipeline => {
          const row = report.pipelines[pipeline][topK]
          return <tr key={pipeline}>
            <th scope="row">{pipelineNames[pipeline]}</th><td>{percent.format(row.documentRecall)}</td>
            <td>{percent.format(row.chunkRecall)}</td><td>{percent.format(row.mrr)}</td>
            <td>{percent.format(row.ndcg)}</td><td>{percent.format(row.visibleChunkRecall)}</td>
          </tr>
        })}</tbody>
      </table>
    </div>
    <p className="evaluation-context">保留集 {report.holdoutQuestions} 题，其中 {report.holdoutScoredQuestions} 题计入召回。关键词 Top {topK} 片段召回率 {percent.format(report.holdoutKeyword[topK])}。向量和混合检索的保留集结果待评测。</p>
  </section>
}

function HistoricalResults() {
  return <>
    <section className="panel evaluation-panel" aria-labelledby="history-heading">
      <div className="evaluation-heading"><h3 id="history-heading">第四周问答验收</h3>
        <p>{reportDate.format(new Date(executed_at_utc))} · {model} · 30 道问题 / 12 份文档 · {retrieval_mode === 'keyword' ? '关键词检索' : retrieval_mode} Top {top_k}</p>
      </div>
      <div className="admin-table-scroll" tabIndex={0} role="region" aria-label="历史问答指标">
        <table className="admin-table evaluation-table">
          <thead><tr><th scope="col">指标</th><th scope="col">比例</th><th scope="col">通过 / 样本</th></tr></thead>
          <tbody>{historicalMetrics.map(([label, score]) => <tr key={label}>
            <th scope="row">{label}</th><td>{score.rate == null ? '—' : percent.format(score.rate)}</td><td>{score.passed} / {score.total}</td>
          </tr>)}</tbody>
        </table>
      </div>
      <p className="evaluation-context">保留当时的真实模型结果。拒答经逐题复核，流程题只验证意图识别。</p>
    </section>
    <RoutingComparisonPanel />
  </>
}
