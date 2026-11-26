"""金丝雀证据链（可核口径）。

三件必须同命运、同笔可核：
  1. 物化比例列  releases.canary_ratio        —— 唯一真源，事后回改一律禁止
  2. 放行事件    promote_events.canary_ratio  —— 放行当下快照，仅作附件
  3. 金丝雀计数格 —— 每次请求按库内状态实时统计，不叠加、不落任何"面板"值

成功与否只看这三件加审计重放是否可核：任一拧花即挂物化缺口；
缺口未清，对账不得自称已对齐，回执不得只改成功文案陪绿。

缺口口径：
  脏比例        —— 事件附件与真源不符且无事件后改比例审计支撑
  半截比例编辑  —— 改比例审计链与物化列接不上（字段改了没审计 / 审计有了没落字段）
  制品摘要空    —— digest 旁读为空，证据不完整
  放行事件缺失  —— 已放行却查不到放行事件
  审计锚缺失    —— 事件找不到同笔晋升审计锚点（无法按自增 id 定序重放）
  审计时序错位  —— 同一发版单的事件审计锚没有随事件 id 递增
  挂接行缺失    —— 在途发版单没有挂到实例
  环境旁读拧花  —— 挂接实例的环境与发版单当前环境不符
"""

from __future__ import annotations

import re
import sqlite3

from app.services.common import (
    RATIO_AUDIT_KIND,
    RATIO_BASELINE_ACTION,
    RATIO_EDIT_ACTION,
    RATIO_MEND_ACTION,
    traffic_hint,
)

ACTIVE_STATUSES = ("已入闸", "晋升中", "已放行", "回滚中")
ALL_STATUSES = ("待入闸", "已入闸", "晋升中", "已放行", "回滚中", "已回滚", "已关闭")
DIGEST_REQUIRED_STATUSES = ("已入闸", "晋升中", "已放行", "回滚中", "已回滚", "已关闭")

_NOTE_RE = re.compile(r"(\d+)% -> (\d+)%")


# ---------- 归一化：兼容裸行、RELEASE_SELECT 行与证据行 ----------

def _norm(row: dict | sqlite3.Row) -> dict:
    rel = dict(row)
    return {
        "id": rel.get("id") if rel.get("id") is not None else rel.get("编号"),
        "serial": rel.get("serial") or rel.get("发版单号") or "",
        "status": rel.get("status") or rel.get("状态") or "",
        "materialized": rel["canary_ratio"] if "canary_ratio" in rel else rel.get("金丝雀比例"),
        "digest": rel.get("artifact_digest") or rel.get("制品摘要") or "",
        "app_name": rel.get("app_name") or rel.get("应用") or "",
        "env_code": rel.get("env_code") or rel.get("当前环境"),
        "env_id": rel.get("current_env_id") if rel.get("current_env_id") is not None else rel.get("当前环境编号"),
        "pipeline": rel.get("pipeline_status") or rel.get("流水线") or "",
    }


# ---------- 放行事件与审计锚 ----------

def latest_event(conn: sqlite3.Connection, release_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT id, canary_ratio, created_at, decision
        FROM promote_events
        WHERE release_id=? ORDER BY id DESC LIMIT 1
        """,
        (release_id,),
    ).fetchone()


def event_anchor(conn: sqlite3.Connection, release_id: int, event_id: int | None) -> int | None:
    """事件同笔写入的晋升审计行 id。

    备注以「事件<id>｜」锚定，带全角竖线，避免 事件1 误吸 事件10 的行；
    找不到锚点即无法定序重放，按缺口处理，不得陪绿。
    """
    if event_id is None:
        return None
    row = conn.execute(
        "SELECT MIN(id) AS aid FROM audit_events WHERE kind='晋升' AND ref_id=? AND note LIKE ?",
        (release_id, f"事件{event_id}｜%"),
    ).fetchone()
    return row["aid"] if row and row["aid"] is not None else None


def _parse_note(note: str | None) -> tuple[int, int] | None:
    m = _NOTE_RE.search(note or "")
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def post_event_ratio_support(conn: sqlite3.Connection, release_id: int, event_id: int | None) -> list[dict]:
    """最新放行事件之后、由唯一写口落下的改比例审计。

    只采信 action='修改金丝雀比例'；半截收束是账本对账动作，不得拿来
    给事件后的外部改值背书（否则脏比例可被洗白）。
    """
    boundary = event_anchor(conn, release_id, event_id)
    if boundary is None:
        return []
    rows = conn.execute(
        """
        SELECT id, note FROM audit_events
        WHERE kind=? AND ref_id=? AND action=? AND id > ?
        ORDER BY id
        """,
        (RATIO_AUDIT_KIND, release_id, RATIO_EDIT_ACTION, boundary),
    ).fetchall()
    out = []
    for row in rows:
        parsed = _parse_note(row["note"])
        if parsed is None:
            continue
        out.append({"编号": row["id"], "旧": parsed[0], "新": parsed[1]})
    return out


# ---------- 改比例审计链（半截编辑检测） ----------

def ratio_chain(conn: sqlite3.Connection, release_id: int, materialized: int | None) -> dict:
    """按自增 id 串改比例审计，检查链是否接到物化列。

    半截收束（RATIO_MEND_ACTION）是显式重锚点：从它开始以新值续链，
    不要求与断点前一条相接，但收束之后仍须与物化列吻合。
    """
    rows = conn.execute(
        """
        SELECT id, action, note FROM audit_events
        WHERE kind=? AND ref_id=? AND action IN (?, ?, ?)
        ORDER BY id
        """,
        (RATIO_AUDIT_KIND, release_id, RATIO_BASELINE_ACTION, RATIO_EDIT_ACTION, RATIO_MEND_ACTION),
    ).fetchall()
    entries = []
    for row in rows:
        parsed = _parse_note(row["note"])
        if parsed is not None:
            entries.append({"编号": row["id"], "动作": row["action"], "旧": parsed[0], "新": parsed[1]})

    if not entries:
        # 从未改过比例的干净单：没有链可核，不凭空造缺口
        return {"ok": True, "末位": None, "条数": 0, "断点": None}

    expected = None
    for item in entries:
        if item["动作"] == RATIO_MEND_ACTION:
            expected = item["新"]
            continue
        if expected is not None and item["旧"] != expected:
            return {
                "ok": False,
                "末位": expected,
                "条数": len(entries),
                "断点": f"审计{item['编号']}旧值{item['旧']}%与此前链尾{expected}%不接",
            }
        expected = item["新"]

    if materialized is not None and expected != materialized:
        return {
            "ok": False,
            "末位": expected,
            "条数": len(entries),
            "断点": f"审计链末位{expected}%与物化列{materialized}%不符",
        }
    return {"ok": True, "末位": expected, "条数": len(entries), "断点": None}


# ---------- 单发版单证据 ----------

def _linkage_gap(conn: sqlite3.Connection, rel: dict, gaps: list[str], notes: list[str]) -> None:
    if rel["status"] not in ACTIVE_STATUSES:
        return
    inst = conn.execute(
        """
        SELECT id, env_id FROM instances
        WHERE release_id=? ORDER BY updated_at DESC, id DESC LIMIT 1
        """,
        (rel["id"],),
    ).fetchone()
    if inst is None:
        gaps.append("挂接行缺失")
        notes.append("在途发版单没有挂到实例")
        return
    if rel["env_id"] is not None and inst["env_id"] != rel["env_id"]:
        gaps.append("环境旁读拧花")
        notes.append(f"实例{inst['id']}环境与发版单当前环境不一致")


def evidence_dict(conn: sqlite3.Connection, row: dict | sqlite3.Row) -> dict:
    rel = _norm(row)
    rid = rel["id"]
    materialized = rel["materialized"]
    digest = rel["digest"] or ""
    ev = latest_event(conn, rid)
    ev_id = ev["id"] if ev else None
    ev_ratio = ev["canary_ratio"] if ev else None

    if ev is None:
        state = "未放行"
    elif materialized == ev_ratio:
        state = "一致"
    else:
        support = post_event_ratio_support(conn, rid, ev_id)
        legit = bool(support) and any(s["新"] == materialized for s in support)
        state = "待下次快照" if legit else "脏比例"

    diff = None if ev_ratio is None or materialized is None else materialized - ev_ratio
    gaps: list[str] = []
    notes: list[str] = []

    if rel["status"] in DIGEST_REQUIRED_STATUSES and not digest.strip():
        gaps.append("制品摘要空")
        notes.append("制品摘要旁读为空，三件证据不完整")
    if rel["status"] == "已放行" and ev is None:
        gaps.append("放行事件缺失")
        notes.append("状态已放行，但查不到放行事件附件")
    if state == "脏比例":
        gaps.append("脏比例")
        shown = f"{ev_ratio}%" if ev_ratio is not None else "缺失"
        notes.append(f"事件附件{shown}与物化列{materialized}%不符，且无事件后改比例审计支撑")

    chain = ratio_chain(conn, rid, materialized)
    if not chain["ok"]:
        gaps.append("半截比例编辑")
        notes.append(chain["断点"])

    anchor = event_anchor(conn, rid, ev_id)
    if ev is not None and anchor is None:
        gaps.append("审计锚缺失")
        notes.append(f"事件{ev_id}找不到同笔晋升审计锚点，无法定序重放")

    _linkage_gap(conn, rel, gaps, notes)

    return {
        "编号": rid,
        "发版单号": rel["serial"],
        "应用": rel["app_name"],
        "状态": rel["status"],
        "当前环境": rel["env_code"],
        "流水线回执": rel["pipeline"],
        "制品摘要": digest,
        "真源比例": materialized,
        "事件编号": ev_id,
        "事件比例": ev_ratio,
        "差额": diff,
        "对账结论": state,
        "审计锚": anchor,
        "审计链末位": chain["末位"],
        "缺口": gaps,
        "缺口说明": notes,
        "可核": not gaps,
        "流量暗示": traffic_hint(materialized),
    }


def all_evidence(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT r.id, r.serial, a.name AS app_name, r.status,
               r.artifact_digest, r.canary_ratio, r.pipeline_status,
               r.current_env_id, e.code AS env_code
        FROM releases r
        JOIN apps a ON a.id = r.app_id
        LEFT JOIN environments e ON e.id = r.current_env_id
        ORDER BY r.id
        """
    ).fetchall()
    return [evidence_dict(conn, row) for row in rows]


def attach(conn: sqlite3.Connection, row: dict | sqlite3.Row) -> dict:
    """把证据字段并到既有发版单行，不另立第二套数。"""
    out = dict(row)
    ev = evidence_dict(conn, row)
    for key in ("对账结论", "事件编号", "事件比例", "差额", "审计锚", "缺口", "缺口说明", "可核"):
        out[key] = ev[key]
    return out


def attach_many(conn: sqlite3.Connection, rows) -> list[dict]:
    return [attach(conn, row) for row in rows]


# ---------- 计数格 ----------

def count_cells(evidence_rows: list[dict]) -> list[dict]:
    """金丝雀计数格：每格由证据行实时统计，可核数与事件重放同一口径。"""
    cells = []
    for status in ALL_STATUSES:
        rows = [r for r in evidence_rows if r["状态"] == status]
        verifiable = sum(1 for r in rows if r["可核"])
        cells.append(
            {
                "状态": status,
                "值": len(rows),
                "可核": verifiable,
                "差": len(rows) - verifiable,
            }
        )
    return cells


def counts_aligned(cells: list[dict]) -> bool:
    return all(cell["差"] == 0 for cell in cells)


# ---------- 放行事件列表 ----------

def all_events(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT e.id, e.release_id, r.serial, a.name AS app_name,
               e.decision, e.canary_ratio, e.created_at, e.note,
               r.canary_ratio AS materialized
        FROM promote_events e
        JOIN releases r ON r.id = e.release_id
        JOIN apps a ON a.id = r.app_id
        ORDER BY e.id
        """
    ).fetchall()
    prev_anchor: dict[int, int] = {}
    out = []
    for row in rows:
        rid = row["release_id"]
        ratio = row["canary_ratio"]
        anchor = event_anchor(conn, rid, row["id"])
        gaps = []
        notes = []
        if anchor is None:
            gaps.append("审计锚缺失")
            notes.append(f"事件{row['id']}找不到晋升审计锚点")
        else:
            if rid in prev_anchor and anchor <= prev_anchor[rid]:
                gaps.append("审计时序错位")
                notes.append(f"事件{row['id']}审计锚{anchor}未随事件递增")
            prev_anchor[rid] = anchor
        diff = None if ratio is None or row["materialized"] is None else row["materialized"] - ratio
        out.append(
            {
                "编号": row["id"],
                "发版单编号": rid,
                "发版单号": row["serial"],
                "应用": row["app_name"],
                "裁决": row["decision"],
                "附件比例": ratio,
                "放行时真源": ratio,
                "当前真源": row["materialized"],
                "差额": diff,
                "时间": row["created_at"],
                "备注": row["note"],
                "审计编号": anchor,
                "缺口": gaps,
                "缺口说明": notes,
                "可核": not gaps,
            }
        )
    return out


def events_aligned(events: list[dict]) -> bool:
    return all(event["可核"] for event in events)


# ---------- 回执 ----------

def action_receipt(
    conn: sqlite3.Connection,
    row: dict | sqlite3.Row,
    action: str,
    *,
    requested: int | None = None,
    old: int | None = None,
    event_id: int | None = None,
) -> dict:
    """动作回执：成功只由三件证据 + 审计重放给出，绝不靠面板标记。

    「回执可先绿」指流水线回执独立可见；动作成功与否仍以物化列为准，
    物化未落或事件/计数格拧花时挂物化缺口。
    """
    rel = _norm(row)
    ev = evidence_dict(conn, row)
    gaps = list(ev["缺口"])
    notes = list(ev["缺口说明"])

    if action == "改比例":
        if requested is not None and rel["materialized"] != requested:
            if "物化未动" not in gaps:
                gaps.append("物化未动")
                notes.append(f"请求 {requested}%，物化列仍是 {rel['materialized']}%")
    elif action in ("晋升", "放行"):
        latest = latest_event(conn, rel["id"])
        if event_id is None or latest is None or latest["id"] != event_id:
            if "放行事件缺失" not in gaps:
                gaps.append("放行事件缺失")
                notes.append("动作声称放行，但库内没有对应的放行事件附件")
        elif latest["canary_ratio"] != rel["materialized"]:
            gaps.append("物化未动")
            notes.append(f"事件快照{latest['canary_ratio']}%与物化列{rel['materialized']}%不符")
        if event_id is not None and event_anchor(conn, rel["id"], event_id) is None:
            if "审计锚缺失" not in gaps:
                gaps.append("审计锚缺失")
                notes.append(f"事件{event_id}没有同笔晋升审计锚点")

    return {
        "动作": action,
        "编号": rel["id"],
        "发版单号": rel["serial"],
        "成功": not gaps,
        "流水线回执": rel["pipeline"],
        "物化比例": rel["materialized"],
        "事件编号": ev["事件编号"] if ev["事件编号"] is not None else event_id,
        "事件快照": ev["事件比例"],
        "原比例": old,
        "请求比例": requested,
        "对账结论": ev["对账结论"],
        "物化缺口": gaps,
        "缺口说明": notes,
        "口径": "物化比例列 ∪ 放行事件 ∪ 金丝雀计数格，加审计重放可核才成功",
    }


# ---------- 全局对齐 ----------

def ledger_alignment(conn: sqlite3.Connection) -> dict:
    evidence_rows = all_evidence(conn)
    cells = count_cells(evidence_rows)
    events = all_events(conn)
    gaps = [
        {
            "编号": row["编号"],
            "发版单号": row["发版单号"],
            "状态": row["状态"],
            "缺口": row["缺口"],
            "缺口说明": row["缺口说明"],
        }
        for row in evidence_rows
        if not row["可核"]
    ]
    event_gaps = [
        {
            "编号": event["编号"],
            "发版单编号": event["发版单编号"],
            "发版单号": event["发版单号"],
            "缺口": event["缺口"],
            "缺口说明": event["缺口说明"],
        }
        for event in events
        if not event["可核"]
    ]
    aligned = not gaps and not event_gaps and counts_aligned(cells)
    return {
        "证据": evidence_rows,
        "计数格": cells,
        "计数格对齐": counts_aligned(cells),
        "物化缺口": gaps,
        "放行事件缺口": event_gaps,
        "事件": events,
        "已对齐": aligned,
    }
