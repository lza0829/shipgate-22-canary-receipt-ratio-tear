from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from app.db import db, rows_to_list, row_to_dict
from app.services.common import (
    RATIO_AUDIT_KIND,
    RATIO_BASELINE_ACTION,
    RATIO_FROZEN_STATUSES,
    RATIO_EDIT_ACTION,
    RELEASE_SELECT,
    assert_app_enabled,
    audit,
    get_release,
    get_setting,
    next_serial,
    now_str,
    upsert_instance,
    validate_ratio,
)
from app.services import canary_evidence

router = APIRouter(tags=["发版单"])


class ReleaseIn(BaseModel):
    应用编号: int
    目标版本: str = Field(min_length=1)
    制品摘要: str = ""
    金丝雀比例: int | None = None
    备注: str = ""


class PipelineIn(BaseModel):
    流水线: str


class RatioIn(BaseModel):
    金丝雀比例: int


@router.get("/发版单")
def list_releases():
    with db() as conn:
        rows = rows_to_list(conn.execute(RELEASE_SELECT + " ORDER BY r.id DESC").fetchall())
        return canary_evidence.attach_many(conn, rows)


@router.get("/发版单/{release_id}")
def one_release(release_id: int):
    with db() as conn:
        # 详情比例列与各面同读一份证据，不另立口径
        return canary_evidence.attach(conn, row_to_dict(get_release(conn, release_id)))


@router.post("/发版单")
def create_release(body: ReleaseIn):
    with db() as conn:
        assert_app_enabled(conn, body.应用编号)
        ratio = body.金丝雀比例
        if ratio is None:
            ratio = int(get_setting(conn, "金丝雀默认比例", "10") or "10")
        validate_ratio(ratio)
        serial = next_serial(conn)
        now = now_str()
        cur = conn.execute(
            """
            INSERT INTO releases(
              serial, app_id, target_version, artifact_digest, status, pipeline_status,
              canary_ratio, note, created_at
            ) VALUES (?, ?, ?, ?, '待入闸', '未回执', ?, ?, ?)
            """,
            (serial, body.应用编号, body.目标版本, body.制品摘要, ratio, body.备注, now),
        )
        rid = cur.lastrowid
        # 申请即落基线审计：之后每次改比例的旧值都有出处，比例链从第一天可核
        audit(conn, RATIO_AUDIT_KIND, rid, RATIO_BASELINE_ACTION, f"0% -> {ratio}%")
        audit(conn, "发版单", rid, "申请发版", serial)
        return canary_evidence.attach(conn, row_to_dict(get_release(conn, rid)))


@router.post("/发版单/{release_id}/入闸")
def admit(release_id: int):
    with db() as conn:
        r = conn.execute("SELECT * FROM releases WHERE id=?", (release_id,)).fetchone()
        if not r:
            raise HTTPException(404, "发版单不存在")
        if r["status"] != "待入闸":
            raise HTTPException(400, "仅待入闸可入闸")
        assert_app_enabled(conn, r["app_id"])
        must_green = get_setting(conn, "入闸须流水线绿", "是") == "是"
        if must_green and r["pipeline_status"] != "绿":
            raise HTTPException(400, "流水线未绿，禁止入闸")
        if not r["artifact_digest"]:
            raise HTTPException(400, "缺少制品摘要，禁止入闸")
        active = conn.execute(
            """
            SELECT id FROM releases
            WHERE app_id=? AND id!=? AND status IN ('已入闸','晋升中','已放行','回滚中')
            """,
            (r["app_id"], release_id),
        ).fetchone()
        if active:
            raise HTTPException(400, "同应用已有在途发版单，禁止并行入闸")
        test = conn.execute("SELECT id FROM environments WHERE code='测'").fetchone()
        now = now_str()
        conn.execute(
            """
            UPDATE releases SET status='已入闸', admitted_at=?, current_env_id=? WHERE id=?
            """,
            (now, test["id"], release_id),
        )
        # 入闸即挂接实例行：证据链的「挂接行」从入闸起可核，环境旁读有对端
        upsert_instance(conn, r["app_id"], test["id"], r["target_version"], "探针绿", release_id)
        audit(conn, "发版单", release_id, "入闸", r["serial"])
        # 回执由证据给出：入闸不改比例，物化列/事件/计数格该怎样就怎样
        payload = canary_evidence.attach(conn, row_to_dict(get_release(conn, release_id)))
        payload["回执"] = canary_evidence.action_receipt(conn, payload, "入闸")
        return payload


@router.post("/发版单/{release_id}/流水线")
def set_pipeline(release_id: int, body: PipelineIn):
    if body.流水线 not in ("未回执", "绿", "红"):
        raise HTTPException(400, "流水线状态非法")
    with db() as conn:
        r = conn.execute("SELECT * FROM releases WHERE id=?", (release_id,)).fetchone()
        if not r:
            raise HTTPException(404, "发版单不存在")
        conn.execute(
            "UPDATE releases SET pipeline_status=? WHERE id=?",
            (body.流水线, release_id),
        )
        audit(conn, "发版单", release_id, "流水线回执", body.流水线)
        # 流水线回执独立可见，但成功与否仍按三件证据判定
        payload = canary_evidence.attach(conn, row_to_dict(get_release(conn, release_id)))
        payload["回执"] = canary_evidence.action_receipt(conn, payload, "流水线")
        return payload


@router.post("/发版单/{release_id}/金丝雀比例")
def set_canary_ratio(release_id: int, body: RatioIn):
    """比例真源唯一写口：只改物化字段，审计同笔落库。

    与放行共用 BEGIN IMMEDIATE 写事务，撞车时库层串行，不存在双写交错。
    已放行/回滚/关闭单比例冻结，任何事后请求都改不动真源字段。
    """
    validate_ratio(body.金丝雀比例)
    with db() as conn:
        r = conn.execute("SELECT * FROM releases WHERE id=?", (release_id,)).fetchone()
        if not r:
            raise HTTPException(404, "发版单不存在")
        if r["status"] in RATIO_FROZEN_STATUSES:
            raise HTTPException(400, f"{r['status']}发版单比例已冻结，禁止修改")
        old = r["canary_ratio"]
        if old == body.金丝雀比例:
            payload = canary_evidence.attach(conn, row_to_dict(get_release(conn, release_id)))
            payload["回执"] = canary_evidence.action_receipt(
                conn, payload, "改比例", requested=body.金丝雀比例, old=old
            )
            return payload
        # 字段更新与审计记录同一事务提交：半截失败整体回滚，不留脏比例
        conn.execute(
            "UPDATE releases SET canary_ratio=? WHERE id=?",
            (body.金丝雀比例, release_id),
        )
        audit(
            conn,
            RATIO_AUDIT_KIND,
            release_id,
            RATIO_EDIT_ACTION,
            f"{old}% -> {body.金丝雀比例}%",
        )
        payload = canary_evidence.attach(conn, row_to_dict(get_release(conn, release_id)))
        # 回执不写死成功：物化列没落到请求值就挂「物化未动」缺口
        payload["回执"] = canary_evidence.action_receipt(
            conn, payload, "改比例", requested=body.金丝雀比例, old=old
        )
        return payload
