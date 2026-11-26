import React, { useEffect, useState } from 'react'
import { api } from '../api'
import CanaryMeter from '../components/CanaryMeter'

export default function Reconcile() {
  const [data, setData] = useState(null)
  const [events, setEvents] = useState([])
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(null)
  const [note, setNote] = useState('')
  const load = async () => {
    setData(await api('/对账'))
    setEvents(await api('/放行事件'))
  }
  useEffect(() => { load().catch((e) => setErr(e.message)) }, [])
  const repair = async (id) => {
    setErr(''); setNote(''); setBusy(id)
    try {
      await api('/对账/金丝雀纠偏', { method: 'POST', body: JSON.stringify({ 发版单编号: id }) })
      await load()
    } catch (e) { setErr(e.message) } finally { setBusy(null) }
  }
  const mend = async (id) => {
    setErr(''); setNote(''); setBusy(id)
    try {
      const res = await api('/对账/半截比例收束', { method: 'POST', body: JSON.stringify({ 发版单编号: id }) })
      setNote(`发版单 ${id} 已收束：审计链末位 ${res.收束后末位}%，物化列仍 ${res.物化比例}%（真源未改）`)
      await load()
    } catch (e) { setErr(e.message) } finally { setBusy(null) }
  }
  if (err && !data) return <div className="panel err">{err}</div>
  if (!data) return <div className="panel">加载中</div>
  const s = data.发版统计 || {}
  const sum = data.金丝雀对账汇总 || {}
  const cells = data.金丝雀计数格 || []
  const gaps = data.物化缺口 || []
  const eventGaps = data.放行事件缺口 || []
  return (
    <div className="panel">
      <h2>发布对账</h2>
      {err && <p className="err">{err}</p>}
      {note && <p className="muted">{note}</p>}
      <p className={`banner ${data.已对齐 ? 'banner-ok' : 'banner-gap'}`}>
        对账结论：{data.对账结论}
        {!data.已对齐 && ` —— 物化缺口 ${gaps.length} 张发版单、放行事件缺口 ${eventGaps.length} 条；缺口未清不得视为已对齐。`}
      </p>
      <div className="grid">
        {Object.entries(s).map(([k, v]) => (
          <div className="stat" key={k}><div className="n">{v}</div><div className="l">{k}</div></div>
        ))}
        <div className="stat"><div className="n">{data.晋升事件数}</div><div className="l">晋升事件数</div></div>
      </div>
      <h2>金丝雀比例对读（物化列 ∪ 放行事件 ∪ 计数格）</h2>
      <p className="muted">
        真源：{data.比例真源}。回放比例按放行事件附件重放，仅作对读；
        一致＝两套数吻合，待下次快照＝放行后合法改比例（有审计），脏比例＝无审计支撑的差额（纠偏只纠附件、真源不动），
        半截比例编辑＝改比例审计链与物化列接不上（收束只补重锚审计、不改列）。
      </p>
      <div className="grid">
        {Object.entries(sum).map(([k, v]) => (
          <div className={`stat reconcile-tag tag-${k}`} key={k}><div className="n">{v}</div><div className="l">{k}</div></div>
        ))}
      </div>
      <h2>金丝雀计数格</h2>
      <div className="grid">
        {cells.map((c) => (
          <div className={`stat cell-${c.差 === 0 ? 'ok' : 'gap'}`} key={c.状态}>
            <div className="n">{c.值}</div><div className="l">{c.状态}　可核 {c.可核}　差 {c.差}</div>
          </div>
        ))}
      </div>
      {(gaps.length > 0 || eventGaps.length > 0) && (
        <div className="gaps">
          <h2>物化缺口</h2>
          {gaps.map((g) => (
            <p className="err" key={`r-${g.编号}`}>
              发版单 {g.发版单号}（{g.状态}）：{g.缺口.join('、')} —— {(g.缺口说明 || []).join('；')}
            </p>
          ))}
          {eventGaps.map((g) => (
            <p className="err" key={`e-${g.编号}`}>
              放行事件 {g.编号}（发版单 {g.发版单号}）：{g.缺口.join('、')} —— {(g.缺口说明 || []).join('；')}
            </p>
          ))}
        </div>
      )}
      <div className="table-wrap">
        <table>
          <thead>
            <tr><th>发版单号</th><th>应用</th><th>状态</th><th>环境</th><th>真源比例（物化列）</th><th>回放比例（事件重放）</th><th>差额</th><th>结论</th><th>缺口</th><th>操作</th></tr>
          </thead>
          <tbody>
            {(data.金丝雀对账 || []).map((r) => (
              <tr key={r.编号} className={`row-${r.对账结论}`}>
                <td>{r.发版单号}</td><td>{r.应用}</td><td>{r.状态}</td><td>{r.当前环境 || '-'}</td>
                <td><CanaryMeter ratio={r.真源比例} hint={r.流量暗示} /></td>
                <td>{r.回放比例 === null || r.回放比例 === undefined ? '—' : `${r.回放比例}%`}</td>
                <td>{r.差额 === null || r.差额 === undefined ? '—' : (r.差额 > 0 ? `+${r.差额}` : r.差额)}</td>
                <td><span className={`conclusion con-${r.对账结论}`}>{r.对账结论}</span></td>
                <td className="gaps-cell">{(r.缺口 || []).join('、') || '—'}</td>
                <td>
                  {r.对账结论 === '脏比例' && (
                    <button
                      type="button" className="danger"
                      disabled={busy === r.编号}
                      onClick={() => repair(r.编号)}
                    >{busy === r.编号 ? '纠偏中…' : '纠偏事件附件'}</button>
                  )}
                  {(r.缺口 || []).includes('半截比例编辑') && (
                    <button
                      type="button" className="secondary"
                      disabled={busy === r.编号}
                      onClick={() => mend(r.编号)}
                    >{busy === r.编号 ? '收束中…' : '收束半截编辑'}</button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <h2>放行事件列表（附件比例、审计锚、缺口）</h2>
      <div className="table-wrap">
        <table>
          <thead>
            <tr><th>事件</th><th>发版单号</th><th>应用</th><th>裁决</th><th>附件比例</th><th>当前真源</th><th>差额</th><th>审计编号</th><th>时间</th><th>缺口</th></tr>
          </thead>
          <tbody>
            {events.map((e) => (
              <tr key={e.编号} className={e.可核 ? '' : 'row-脏比例'}>
                <td>{e.编号}</td><td>{e.发版单号}</td><td>{e.应用}</td><td>{e.裁决}</td>
                <td>{e.附件比例 === null || e.附件比例 === undefined ? '—' : `${e.附件比例}%`}</td>
                <td>{e.当前真源 === null || e.当前真源 === undefined ? '—' : `${e.当前真源}%`}</td>
                <td>{e.差额 === null || e.差额 === undefined ? '—' : e.差额}</td>
                <td>{e.审计编号 ?? '缺失'}</td>
                <td>{e.时间}</td>
                <td className="gaps-cell">{(e.缺口 || []).join('、') || '—'}</td>
              </tr>
            ))}
            {events.length === 0 && (
              <tr><td colSpan="10" className="muted">暂无放行事件</td></tr>
            )}
          </tbody>
        </table>
      </div>
      <h2>名册与实例</h2>
      <div className="table-wrap">
        <table>
          <thead><tr><th>应用</th><th>环境</th><th>名册版本</th><th>实例版本们</th><th>红灯数</th></tr></thead>
          <tbody>
            {(data.名册与实例 || []).map((r, i) => (
              <tr key={i}><td>{r.应用}</td><td>{r.环境}</td><td>{r.名册版本}</td><td>{r.实例版本们 || '-'}</td><td>{r.红灯数}</td></tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="row"><button type="button" className="secondary" onClick={() => load().catch((e) => setErr(e.message))}>刷新</button></div>
    </div>
  )
}
