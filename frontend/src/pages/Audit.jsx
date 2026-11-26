import React, { useEffect, useState } from 'react'
import { api } from '../api'

export default function Audit() {
  const [data, setData] = useState(null)
  const [err, setErr] = useState('')
  const load = () => api('/审计').then(setData).catch((e) => setErr(e.message))
  useEffect(() => { load() }, [])
  if (err) return <div className="panel err">{err}</div>
  if (!data) return <div className="panel">加载中</div>
  const rows = data.行 || []
  const gaps = data.物化缺口 || []
  return (
    <div className="panel">
      <h2>审计流水</h2>
      <p className="muted">
        审计行原样展示，不注入对齐行；对齐结论由审计重放另算：
        当前{data.已对齐 ? '已对齐' : '存在物化缺口，未对齐'}。
      </p>
      {!data.已对齐 && (
        <div className="gaps">
          {gaps.map((g) => (
            <p className="err" key={`${g.编号}-${g.缺口.join(',')}`}>
              发版单 {g.发版单号}（{g.状态}）：{g.缺口.join('、')} —— {(g.缺口说明 || []).join('；')}
            </p>
          ))}
        </div>
      )}
      <div className="table-wrap">
        <table>
          <thead><tr><th>时间</th><th>类别</th><th>动作</th><th>关联</th><th>备注</th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.编号}><td>{r.时间}</td><td>{r.类别}</td><td>{r.动作}</td><td>{r.关联编号 || '-'}</td><td>{r.备注}</td></tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="row"><button type="button" className="secondary" onClick={load}>刷新</button></div>
    </div>
  )
}
