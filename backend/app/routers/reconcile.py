from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from app.db import db, rows_to_list
from app.services.common import (
    RATIO_AUDIT_KIND,
    RATIO_MEND_ACTION,
    audit,
    now_str,
)
from app.services import canary_evidence
from app.services.canary_evidence import post_event_ratio_support, ratio_chain

router = APIRouter(tags=["对账"])

# 比例真源（物化臂）口径声明：
#   真源 = releases.canary_ratio（放行当下物化、在途可改、落定冻结）
#   附件 = promote_events.canary_ratio（放行事件里的比例快照）
# 对账按事件重放出"回放比例"，与真源字段对读：
#   一致        —— 两套数吻合
#   待下次快照  —— 差额由放行后的合法改比例产生（有改比例审计），下一次放行事件会重新对齐
#   脏比例      —— 无改比例审计支撑的差额（事件被外部改坏等半截脏写），纠偏把事件附件改回真源
# 纠偏永远只改事件附件，绝不改真源字段；真源长期唯一。


class RepairIn(BaseModel):
    发版单编号: int


def _ratio_audit_after_event(conn, release_id: int, event_id: int) -> list[dict]:
    """最新放行事件之后、由唯一写口落下的改比例审计（供纠偏判定）。"""
    return post_event_ratio_support(conn, release_id, event_id)


def _replay_from(evidence_rows: list[dict]) -> list[dict]:
    out = []
    for ev in evidence_rows:
        out.append(
            {
                "编号": ev["编号"],
                "发版单号": ev["发版单号"],
                "应用": ev["应用"],
                "状态": ev["状态"],
                "当前环境": ev["当前环境"],
                "真源比例": ev["真源比例"],
                "回放比例": ev["事件比例"],
                "差额": ev["差额"],
                "对账结论": ev["对账结论"],
                "流量暗示": ev["流量暗示"],
                "最新事件编号": ev["事件编号"],
                "审计锚": ev["审计锚"],
                "审计链末位": ev["审计链末位"],
                "缺口": ev["缺口"],
                "缺口说明": ev["缺口说明"],
                "可核": ev["可核"],
            }
        )
    return out


@router.get("/对账")
def reconcile():
    with db() as conn:
        release_stats = {
            "申请数": conn.execute("SELECT COUNT(*) AS c FROM releases").fetchone()["c"],
            "已放行": conn.execute(
                "SELECT COUNT(*) AS c FROM releases WHERE status='已放行'"
            ).fetchone()["c"],
            "已回滚": conn.execute(
                "SELECT COUNT(*) AS c FROM releases WHERE status='已回滚'"
            ).fetchone()["c"],
            "在途": conn.execute(
                """
                SELECT COUNT(*) AS c FROM releases
                WHERE status IN ('已入闸','晋升中','已放行','回滚中')
                """
            ).fetchone()["c"],
        }
        version_vs_instance = rows_to_list(
            conn.execute(
                """
                SELECT a.name AS 应用, e.code AS 环境,
                       v.version AS 名册版本,
                       GROUP_CONCAT(i.version, ',') AS 实例版本们,
                       SUM(CASE WHEN i.health='探针红' THEN 1 ELSE 0 END) AS 红灯数
                FROM app_env_versions v
                JOIN apps a ON a.id = v.app_id
                JOIN environments e ON e.id = v.env_id
                LEFT JOIN instances i ON i.app_id = v.app_id AND i.env_id = v.env_id
                GROUP BY v.app_id, v.env_id
                ORDER BY a.id, e.sort_order
                """
            ).fetchall()
        )
        promote_count = conn.execute("SELECT COUNT(*) AS c FROM promote_events").fetchone()["c"]
        # 一次重放即定稿：对账行、计数格、缺口全部从同一份证据派生，
        # 保证「事件重放与对账差额须同刷」不会因二次重放分叉
        evidence_rows = canary_evidence.all_evidence(conn)
        canary_rows = _replay_from(evidence_rows)
        canary_summary = {
            "一致": sum(1 for x in canary_rows if x["对账结论"] == "一致"),
            "待下次快照": sum(1 for x in canary_rows if x["对账结论"] == "待下次快照"),
            "脏比例": sum(1 for x in canary_rows if x["对账结论"] == "脏比例"),
            "未放行": sum(1 for x in canary_rows if x["对账结论"] == "未放行"),
        }
        # 缺口未清时对账不得自称已对齐：结论完全由证据行汇总给出
        cells = canary_evidence.count_cells(evidence_rows)
        gaps = [
            {
                "编号": x["编号"],
                "发版单号": x["发版单号"],
                "状态": x["状态"],
                "缺口": x["缺口"],
                "缺口说明": x["缺口说明"],
            }
            for x in canary_rows
            if not x["可核"]
        ]
        event_gaps = [
            {
                "编号": e["编号"],
                "发版单编号": e["发版单编号"],
                "发版单号": e["发版单号"],
                "缺口": e["缺口"],
                "缺口说明": e["缺口说明"],
            }
            for e in canary_evidence.all_events(conn)
            if not e["可核"]
        ]
        aligned = (
            not gaps
            and not event_gaps
            and canary_evidence.counts_aligned(cells)
        )
        return {
            "发版统计": release_stats,
            "晋升事件数": promote_count,
            "名册与实例": version_vs_instance,
            "比例真源": "releases.canary_ratio（物化字段）",
            "金丝雀对账": canary_rows,
            "金丝雀对账汇总": canary_summary,
            "金丝雀计数格": cells,
            "计数格对齐": canary_evidence.counts_aligned(cells),
            "物化缺口": gaps,
            "放行事件缺口": event_gaps,
            "已对齐": aligned,
            "对账结论": "已对齐" if aligned else "存在物化缺口，未对齐",
        }


@router.post("/对账/金丝雀纠偏")
def repair_canary(body: RepairIn):
    """脏比例纠偏：只把最新放行事件的附件比例改回真源字段，真源不动。

    合法的'待下次快照'不允许纠（那是正常在途状态，没有脏数）。
    """
    with db() as conn:
        r = conn.execute(
            "SELECT id, canary_ratio FROM releases WHERE id=?", (body.发版单编号,)
        ).fetchone()
        if not r:
            raise HTTPException(404, "发版单不存在")
        latest_event = conn.execute(
            "SELECT id, canary_ratio FROM promote_events WHERE release_id=? ORDER BY id DESC LIMIT 1",
            (body.发版单编号,),
        ).fetchone()
        if not latest_event:
            raise HTTPException(400, "无放行事件，无需纠偏")
        if latest_event["canary_ratio"] == r["canary_ratio"]:
            raise HTTPException(400, "事件附件与真源一致，无需纠偏")
        later_audits = _ratio_audit_after_event(conn, body.发版单编号, latest_event["id"])
        legit = bool(later_audits) and any(
            a["新"] == r["canary_ratio"] for a in later_audits
        )
        if legit:
            raise HTTPException(400, "差额有事件后的改比例审计支撑，属待下次快照，禁止纠偏")
        conn.execute(
            "UPDATE promote_events SET canary_ratio=? WHERE id=?",
            (r["canary_ratio"], latest_event["id"]),
        )
        audit(
            conn,
            RATIO_AUDIT_KIND,
            body.发版单编号,
            "脏比例纠偏",
            f"事件{latest_event['id']}附件 {latest_event['canary_ratio']}% -> {r['canary_ratio']}%（真源未改）",
        )
        return {"编号": body.发版单编号, "纠偏后比例": r["canary_ratio"], "时间": now_str()}


class MendIn(BaseModel):
    发版单编号: int


@router.post("/对账/半截比例收束")
def mend_ratio_chain(body: MendIn):
    """半截比例编辑收束：审计链与物化列接不上时，补一笔显式重锚审计。

    只补审计、不改物化列（真源永远是库里的那一列）。收束后链从物化列
    当时值续起，缺口即清；收束本身也进审计，供重放核对。
    """
    with db() as conn:
        r = conn.execute(
            "SELECT id, canary_ratio, status FROM releases WHERE id=?", (body.发版单编号,)
        ).fetchone()
        if not r:
            raise HTTPException(404, "发版单不存在")
        chain = ratio_chain(conn, body.发版单编号, r["canary_ratio"])
        if chain["ok"]:
            raise HTTPException(400, "比例审计链与物化列一致，无需收束")
        expected = chain["末位"]
        base = expected if expected is not None else r["canary_ratio"]
        audit(
            conn,
            RATIO_AUDIT_KIND,
            body.发版单编号,
            RATIO_MEND_ACTION,
            f"{base}% -> {r['canary_ratio']}%（重锚真源，未改物化列）｜断点：{chain['断点']}",
        )
        after = ratio_chain(conn, body.发版单编号, r["canary_ratio"])
        return {
            "编号": body.发版单编号,
            "收束后末位": after["末位"],
            "物化比例": r["canary_ratio"],
            "审计链可核": after["ok"],
            "断点": chain["断点"],
            "时间": now_str(),
        }

