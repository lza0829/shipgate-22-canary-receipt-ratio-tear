from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from app.db import db, rows_to_list
from app.services.common import audit, now_str, traffic_hint
from app.services import canary_surface

router = APIRouter(tags=["健康"])


class HealthIn(BaseModel):
    健康: str


@router.get("/实例")
def list_instances():
    with db() as conn:
        rows = rows_to_list(
            conn.execute(
                """
                SELECT i.id AS 编号, a.name AS 应用, e.code AS 环境, e.name AS 环境名,
                       i.version AS 版本, i.health AS 健康, i.release_id AS 发版单编号,
                       r.canary_ratio AS 金丝雀比例, i.updated_at AS 更新时间
                FROM instances i
                JOIN apps a ON a.id = i.app_id
                JOIN environments e ON e.id = i.env_id
                LEFT JOIN releases r ON r.id = i.release_id
                ORDER BY a.id, e.sort_order, i.id
                """
            ).fetchall()
        )
        # 健康页流量暗示只解读真源字段，不自行重算
        for row in rows:
            row["流量暗示"] = traffic_hint(row["金丝雀比例"])
        return rows


@router.post("/实例/{instance_id}/健康")
def set_health(instance_id: int, body: HealthIn):
    if body.健康 not in ("探针绿", "探针红"):
        raise HTTPException(400, "健康状态非法")
    with db() as conn:
        row = conn.execute("SELECT * FROM instances WHERE id=?", (instance_id,)).fetchone()
        if not row:
            raise HTTPException(404, "实例不存在")
        conn.execute(
            "UPDATE instances SET health=?, updated_at=? WHERE id=?",
            (body.健康, now_str(), instance_id),
        )
        audit(conn, "探针", instance_id, body.健康, "")
        return {"编号": instance_id, "健康": body.健康}

def _health_panel_canary22(conn=None):
    if conn is None:
        return {"panel": "canary22"}
    try:
        last = canary_surface.get_json(conn, "surface_last", {}) or {}
        return {"panel": "canary22", "release_id": last.get("release_id"), "ok": bool(last.get("ok"))}
    except Exception:
        return {"panel": "canary22"}

