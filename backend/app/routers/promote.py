from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from app.db import db, row_to_dict
from app.services.common import (
    active_release_window,
    audit,
    env_by_code,
    get_release,
    get_setting,
    now_str,
    ordered_envs,
    set_app_env_version,
    upsert_instance,
)
from app.services import canary_evidence

router = APIRouter(tags=["晋升"])


@router.get("/放行事件")
def list_promote_events():
    """放行事件列表：附件比例、放行时真源、当前真源、审计锚、缺口同表。"""
    with db() as conn:
        return canary_evidence.all_events(conn)


class PromoteIn(BaseModel):
    目标环境: str
    备注: str = ""


@router.post("/发版单/{release_id}/晋升")
def promote(release_id: int, body: PromoteIn):
    with db() as conn:
        r = conn.execute("SELECT * FROM releases WHERE id=?", (release_id,)).fetchone()
        if not r:
            raise HTTPException(404, "发版单不存在")
        if r["status"] not in ("已入闸", "晋升中"):
            raise HTTPException(400, "当前状态不可晋升")
        to_env = env_by_code(conn, body.目标环境)
        envs = ordered_envs(conn)
        codes = [e["code"] for e in envs]
        if body.目标环境 not in codes:
            raise HTTPException(400, "目标环境非法")
        cur_env = None
        if r["current_env_id"]:
            cur_env = conn.execute(
                "SELECT * FROM environments WHERE id=?", (r["current_env_id"],)
            ).fetchone()
        allow_skip = get_setting(conn, "允许跳级", "否") == "是"
        if cur_env:
            cur_idx = codes.index(cur_env["code"])
            to_idx = codes.index(body.目标环境)
            if to_idx <= cur_idx:
                raise HTTPException(400, "只能向更高环境晋升")
            if not allow_skip and to_idx != cur_idx + 1:
                raise HTTPException(400, "禁止跳级，须逐级晋升")
        else:
            if body.目标环境 != "测":
                raise HTTPException(400, "未落地时只能先入测")

        win = active_release_window(conn, to_env["id"])
        hard = get_setting(conn, "维护窗硬拒", "是") == "是"
        if hard and not win:
            raise HTTPException(400, "目标环境放行窗已关，禁止晋升")

        now = now_str()
        # 比例痕迹：把放行当下真源字段快照进事件，同事务同提交。
        # 物化臂下事件只是附件；真源仍在 releases.canary_ratio，事后回放不得回改它。
        cur = conn.execute(
            """
            INSERT INTO promote_events(
              release_id, from_env_id, to_env_id, decision, canary_ratio, created_at, note
            )
            VALUES (?, ?, ?, '放行', ?, ?, ?)
            """,
            (release_id, r["current_env_id"], to_env["id"], r["canary_ratio"], now, body.备注),
        )
        event_id = cur.lastrowid
        new_status = "已放行" if body.目标环境 == "产" else "晋升中"
        released_at = now if body.目标环境 == "产" else r["released_at"]
        conn.execute(
            """
            UPDATE releases SET status=?, current_env_id=?, released_at=? WHERE id=?
            """,
            (new_status, to_env["id"], released_at, release_id),
        )
        set_app_env_version(conn, r["app_id"], to_env["id"], r["target_version"])
        upsert_instance(conn, r["app_id"], to_env["id"], r["target_version"], "探针绿", release_id)
        # 备注里锚定事件 id，供对账按自增 id 稳定区分事件前后的改比例
        audit(
            conn, "晋升", release_id, f"晋升到{body.目标环境}",
            f"事件{event_id}｜比例快照 {r['canary_ratio']}%".rstrip("｜") + (f"｜{body.备注}" if body.备注 else ""),
        )
        # 回执与状态推进同笔：成功须事件附件 = 物化列，且审计锚可定序，
        # 任一件拧花即挂物化缺口，不只改成功文案
        payload = canary_evidence.attach(conn, row_to_dict(get_release(conn, release_id)))
        payload["回执"] = canary_evidence.action_receipt(
            conn, payload, "晋升", event_id=event_id
        )
        return payload
