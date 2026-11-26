import React, { useEffect, useState } from 'react'
import { api } from '../api'
import CanaryMeter from '../components/CanaryMeter'

export default function Overview() {
  const [data, setData] = useState(null)
  const [err, setErr] = useState('')
  const load = () => api('/总览').then(setData).catch((e) => setErr(e.message))
  useEffect(() => { load() }, [])
  if (err) return <div className="panel err">{err}</div>
  if (!data) return <div className="panel">加载中</div>
  const d = data.分布 || {}
  const cells = data.金丝雀计数格 || []
  const mismatched = cells.filter((c) => c.差 !== 0)
  return (
    <div className="panel">
      <h2>总览</h2>
      <div className="grid">
        {Object.entries(d).map(([k, v]) => (
          <div className="stat" key={k}><div className="n">{v}</div><div className="l">{k}</div></div>
        ))}
      </div>
      <h2>金丝雀计数格（与放行事件同命运）</h2>
      <p className="muted">
        每格按物化比例列与放行事件重放实时统计，不叠加任何面板值。
        当前{data.计数格对齐 ? '计数格对齐' : '计数格与事件重放拧花'}，
        物化缺口 {data.物化缺口数 ?? 0} 张发版单。
      </p>
      <div className="grid">
        {cells.map((c) => (
          <div className={`stat cell-${c.差 === 0 ? 'ok' : 'gap'}`} key={c.状态}>
            <div className="n">{c.值}</div>
            <div className="l">{c.状态}　可核 {c.可核}　差 {c.差}</div>
          </div>
        ))}
      </div>
      {mismatched.length > 0 && (
        <p className="err">
          拧花格：{mismatched.map((c) => `${c.状态}(差${c.差})`).join('、')} —— 请到对账页纠偏事件附件或收束半截比例编辑。
        </p>
      )}
      <h2>金丝雀分布（真源：发版单物化比例列）</h2>
      <div className="table-wrap">
        <table>
          <thead><tr><th>发版单号</th><th>应用</th><th>状态</th><th>当前环境</th><th>比例分布</th><th>流量暗示</th><th>对账结论</th><th>缺口</th></tr></thead>
          <tbody>
            {(data.金丝雀分布 || []).map((r) => (
              <tr key={r.编号} className={r.可核 ? '' : 'row-脏比例'}>
                <td>{r.发版单号}</td><td>{r.应用}</td><td>{r.状态}</td><td>{r.环境 || '-'}</td>
                <td><CanaryMeter ratio={r.金丝雀比例} hint={r.流量暗示} /></td>
                <td>{r.流量暗示}</td>
                <td><span className={`conclusion con-${r.对账结论}`}>{r.对账结论}</span></td>
                <td className="gaps-cell">{(r.缺口 || []).join('、') || '—'}</td>
              </tr>
            ))}
            {(!data.金丝雀分布 || data.金丝雀分布.length === 0) && (
              <tr><td colSpan="8" className="muted">暂无在途发版</td></tr>
            )}
          </tbody>
        </table>
      </div>
      <h2>在途发版</h2>
      <div className="table-wrap">
        <table>
          <thead><tr><th>发版单号</th><th>应用</th><th>目标版本</th><th>状态</th><th>当前环境</th><th>流水线</th><th>金丝雀比例</th></tr></thead>
          <tbody>
            {(data.在途 || []).map((r) => (
              <tr key={r.编号}><td>{r.发版单号}</td><td>{r.应用}</td><td>{r.目标版本}</td><td>{r.状态}</td><td>{r.当前环境 || '-'}</td><td>{r.流水线}</td><td>{r.金丝雀比例}%</td></tr>
            ))}
          </tbody>
        </table>
      </div>
      <h2>各环境版本</h2>
      <div className="table-wrap">
        <table>
          <thead><tr><th>应用</th><th>环境</th><th>版本</th><th>更新时间</th></tr></thead>
          <tbody>
            {(data.环境版本 || []).map((v, i) => (
              <tr key={i}><td>{v.应用}</td><td>{v.环境}</td><td>{v.版本}</td><td>{v.更新时间}</td></tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="row"><button type="button" className="secondary" onClick={load}>刷新</button></div>
    </div>
  )
}
