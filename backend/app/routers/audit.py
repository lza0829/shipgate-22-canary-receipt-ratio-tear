from __future__ import annotations
from fastapi import APIRouter
from app.db import db, rows_to_list
from app.services import canary_evidence

router = APIRouter(tags=["审计"])


@router.get("/审计")
def list_audit():
    with db() as conn:
        rows = rows_to_list(
            conn.execute(
                """
                SELECT id AS 编号, kind AS 类别, ref_id AS 关联编号,
                       action AS 动作, created_at AS 时间, note AS 备注
                FROM audit_events ORDER BY id DESC LIMIT 200
                """
            ).fetchall()
        )
        # 审计行原样返回，不注入、不改写；对齐结论另挂，供审计页与对账并读
        alignment = canary_evidence.ledger_alignment(conn)
        return {
            "行": rows,
            "审计锚可核": not alignment["放行事件缺口"],
            "已对齐": alignment["已对齐"],
            "物化缺口": alignment["物化缺口"],
        }
