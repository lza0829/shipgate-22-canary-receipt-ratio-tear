from __future__ import annotations
from fastapi import APIRouter
from app.db import db, rows_to_list
from app.services.common import RELEASE_SELECT, traffic_hint
from app.services import canary_evidence

router = APIRouter(tags=["总览"])


@router.get("/总览")
def overview():
    with db() as conn:
        counts = {}
        for name in ("待入闸", "已入闸", "晋升中", "已放行", "回滚中", "已回滚", "已关闭"):
            counts[name] = conn.execute(
                "SELECT COUNT(*) AS c FROM releases WHERE status=?", (name,)
            ).fetchone()["c"]
        active = rows_to_list(
            conn.execute(
                RELEASE_SELECT
                + " WHERE r.status IN ('已入闸','晋升中','已放行','回滚中') ORDER BY r.id DESC"
            ).fetchall()
        )
        # 金丝雀分布格：直接读真源物化字段，不做事件重放，不另立口径
        canary = rows_to_list(
            conn.execute(
                """
                SELECT r.id AS 编号, r.serial AS 发版单号, a.name AS 应用,
                       e.code AS 环境, r.status AS 状态,
                       r.canary_ratio AS 金丝雀比例,
                       r.artifact_digest AS 制品摘要,
                       r.current_env_id AS 当前环境编号
                FROM releases r
                JOIN apps a ON a.id = r.app_id
                LEFT JOIN environments e ON e.id = r.current_env_id
                WHERE r.status IN ('已入闸','晋升中','已放行','回滚中')
                ORDER BY r.id DESC
                """
            ).fetchall()
        )
        for row in canary:
            row["流量暗示"] = traffic_hint(row["金丝雀比例"])
            # 呈现行并入同一份证据（结论/缺口），与对账逐行可对读
            ev = canary_evidence.evidence_dict(
                conn,
                {
                    "id": row["编号"],
                    "serial": row["发版单号"],
                    "status": row["状态"],
                    "canary_ratio": row["金丝雀比例"],
                    "artifact_digest": row["制品摘要"],
                    "app_name": row["应用"],
                    "env_code": row["环境"],
                    "current_env_id": row["当前环境编号"],
                },
            )
            row["对账结论"] = ev["对账结论"]
            row["可核"] = ev["可核"]
            row["缺口"] = ev["缺口"]
        versions = rows_to_list(
            conn.execute(
                """
                SELECT a.name AS 应用, e.code AS 环境, e.name AS 环境名,
                       v.version AS 版本, v.updated_at AS 更新时间
                FROM app_env_versions v
                JOIN apps a ON a.id = v.app_id
                JOIN environments e ON e.id = v.env_id
                ORDER BY a.id, e.sort_order
                """
            ).fetchall()
        )
        health = rows_to_list(
            conn.execute(
                """
                SELECT i.id AS 编号, a.name AS 应用, e.code AS 环境, i.version AS 版本,
                       i.health AS 健康, i.release_id AS 发版单编号,
                       r.canary_ratio AS 金丝雀比例, i.updated_at AS 更新时间
                FROM instances i
                JOIN apps a ON a.id = i.app_id
                JOIN environments e ON e.id = i.env_id
                LEFT JOIN releases r ON r.id = i.release_id
                ORDER BY a.id, e.sort_order, i.id
                """
            ).fetchall()
        )
        for row in health:
            row["流量暗示"] = traffic_hint(row["金丝雀比例"])
        # 金丝雀计数格：与证据行同一口径实时统计，不叠加任何落库面板值，
        # 事件重放拧花的格在这里立刻显差，不会出现计数格与事件「双数」
        evidence_rows = canary_evidence.all_evidence(conn)
        cells = canary_evidence.count_cells(evidence_rows)
        return {
            "分布": counts,
            "在途": active,
            "金丝雀分布": canary,
            "环境版本": versions,
            "实例": health,
            "金丝雀计数格": cells,
            "计数格对齐": canary_evidence.counts_aligned(cells),
            "物化缺口数": sum(1 for row in evidence_rows if not row["可核"]),
        }

