"""收口臂夹具：物化比例列 ∪ 放行事件 ∪ 金丝雀计数格 + 审计重放可核。

四路分测：
  A 物化旧          —— 动作声称成功但物化列没落请求值 → 挂「物化未动」，回执不绿
  B 计数格不动      —— 事件拧花时计数格必须显差，不得与事件重放双数
  C 对账闪错        —— 缺口稳定复现，修好后缩回；缺口未清不得报已对齐
  D 比例编辑与放行半截 —— 并发后回执与物化列不得双账
另测：假日常放行回执（入闸）不得只改成功文案、digest 旁读空值、挂接行、环境旁读、
半截比例编辑收束、放行事件列表与审计时序同刷、各面计数格同源。
"""
from __future__ import annotations
import threading

from conftest import admit_flow, create_release, first_release_id, raw_sql


def _reconcile_row(client, rid):
    return next(x for x in client.get("/api/对账").json()["金丝雀对账"] if x["编号"] == rid)


def _cell(client, status, source="对账"):
    data = client.get("/api/对账").json() if source == "对账" else client.get("/api/总览").json()
    key = "金丝雀计数格"
    return next(c for c in data[key] if c["状态"] == status)


def _set_source(rid, value):
    raw_sql(lambda c: c.execute(
        "UPDATE releases SET canary_ratio=? WHERE id=?", (value, rid)
    ))


def _break_event(rid, value):
    raw_sql(lambda c: c.execute(
        "UPDATE promote_events SET canary_ratio=? WHERE release_id=? ORDER BY id DESC LIMIT 1",
        (value, rid),
    ))


# ---------- A 物化旧：回执不得绿，缺口必挂 ----------

def test_receipt_not_green_when_materialized_stale(client):
    rid = create_release(client, ratio=10)
    client.post(f"/api/发版单/{rid}/流水线", json={"流水线": "绿"})
    _set_source(rid, 42)  # 外部改坏物化列，没有改比例审计 → 半截比例编辑
    res = client.post(f"/api/发版单/{rid}/入闸", json={})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["回执"]["成功"] is False
    assert "半截比例编辑" in body["回执"]["物化缺口"]
    # 旧实现会在此把 回执.成功 抹绿并顺手 COALESCE 物化列；现在物化列原样
    assert raw_sql(lambda c: c.execute(
        "SELECT canary_ratio FROM releases WHERE id=?", (rid,)
    ).fetchone())["canary_ratio"] == 42
    assert body["可核"] is False


def test_action_receipt_flags_unmoved_materialized(client):
    from app.db import connect
    from app.services import canary_evidence

    rid = create_release(client, ratio=10)
    admit_flow(client, rid)
    res = client.post(f"/api/发版单/{rid}/金丝雀比例", json={"金丝雀比例": 30})
    assert res.status_code == 200 and res.json()["回执"]["成功"] is True

    # 库层把物化列拨回旧值：审计链说 30、物化列说 10
    _set_source(rid, 10)
    row = client.get(f"/api/发版单/{rid}").json()
    conn = connect()  # 只读连接，不起写事务
    try:
        receipt = canary_evidence.action_receipt(conn, row, "改比例", requested=30, old=10)
    finally:
        conn.close()
    # 动作声称改到 30，物化列仍是 10 → 回执不绿，缺口点名物化未动
    assert receipt["成功"] is False
    assert "物化未动" in receipt["物化缺口"]
    # 同一行在详情/对账也挂同一缺口，不只改回执文案
    assert "半截比例编辑" in row["缺口"] and row["可核"] is False
    cr = _reconcile_row(client, rid)
    assert cr["可核"] is False and client.get("/api/对账").json()["已对齐"] is False


# ---------- B 计数格与事件/物化同命运 ----------

def test_count_cells_expose_event_mismatch(client):
    rid = first_release_id(client)
    client.post(f"/api/发版单/{rid}/晋升", json={"目标环境": "预"})  # 状态晋升中，事件 10
    _break_event(rid, 99)  # 事件拧花，无审计支撑
    cr = _reconcile_row(client, rid)
    assert cr["对账结论"] == "脏比例"
    assert cr["可核"] is False

    cell = _cell(client, "晋升中")
    assert cell["值"] == 1 and cell["可核"] == 0 and cell["差"] == 1
    assert client.get("/api/对账").json()["计数格对齐"] is False
    assert client.get("/api/总览").json()["计数格对齐"] is False

    # 计数格与发版详情/总览比例列读的是同一物化真源，不被事件带偏
    detail = client.get(f"/api/发版单/{rid}").json()
    assert detail["金丝雀比例"] == 10 and detail["对账结论"] == "脏比例"
    dist = next(x for x in client.get("/api/总览").json()["金丝雀分布"] if x["编号"] == rid)
    assert dist["金丝雀比例"] == 10 and dist["流量暗示"] == "金丝雀 10%"

    # 纠偏后同一格回到可核，计数格与事件同刷
    assert client.post("/api/对账/金丝雀纠偏", json={"发版单编号": rid}).status_code == 200
    assert _cell(client, "晋升中")["差"] == 0
    assert client.get("/api/对账").json()["计数格对齐"] is True


def test_count_cells_same_across_faces(client):
    rid = first_release_id(client)
    for name in ("待入闸", "已入闸", "晋升中", "已放行", "回滚中", "已回滚", "已关闭"):
        rec = _cell(client, name, "对账")
        ov = _cell(client, name, "总览")
        assert (rec["值"], rec["可核"], rec["差"]) == (ov["值"], ov["可核"], ov["差"])
        assert rec["值"] == client.get("/api/总览").json()["分布"].get(name, 0)


# ---------- C 对账闪错后缩回，缺口未清不得报已对齐 ----------

def test_reconcile_gap_persists_then_shrinks(client):
    rid = first_release_id(client)
    client.post(f"/api/发版单/{rid}/晋升", json={"目标环境": "预"})
    _break_event(rid, 77)
    # 连续两次读都报同一缺口：不是一闪而过的假象，也不会被面板抹平
    first = client.get("/api/对账").json()
    second = client.get("/api/对账").json()
    assert first["已对齐"] is False and second["已对齐"] is False
    assert first["对账结论"] == "存在物化缺口，未对齐"
    assert any(g["缺口"] == ["脏比例"] for g in first["物化缺口"])
    assert first["金丝雀对账汇总"]["脏比例"] == 1

    assert client.post("/api/对账/金丝雀纠偏", json={"发版单编号": rid}).status_code == 200
    third = client.get("/api/对账").json()
    assert third["已对齐"] is True and third["物化缺口"] == []
    assert third["金丝雀对账汇总"]["脏比例"] == 0


def test_digit_summary_with_empty_digest_not_green(client):
    rid = first_release_id(client)  # 已入闸，digest 有值
    raw_sql(lambda c: c.execute(
        "UPDATE releases SET artifact_digest='' WHERE id=?", (rid,)
    ))
    detail = client.get(f"/api/发版单/{rid}").json()
    assert detail["制品摘要"] == "" and detail["可核"] is False
    assert "制品摘要空" in detail["缺口"]
    rec = client.get("/api/对账").json()
    assert rec["已对齐"] is False
    assert any(g["缺口"] == ["制品摘要空"] for g in rec["物化缺口"])
    assert _cell(client, "已入闸")["差"] == 1


# ---------- D 比例编辑与放行半截并发：不得双账 ----------

def test_edit_and_promote_receipts_do_not_double_book(client):
    rid = first_release_id(client)
    results = []

    def change():
        res = client.post(f"/api/发版单/{rid}/金丝雀比例", json={"金丝雀比例": 45})
        results.append(("ratio", res.status_code, res.json()))

    def promote():
        res = client.post(f"/api/发版单/{rid}/晋升", json={"目标环境": "预"})
        results.append(("promote", res.status_code, res.json()))

    t1 = threading.Thread(target=change)
    t2 = threading.Thread(target=promote)
    t1.start(); t2.start(); t1.join(); t2.join()

    for kind, code, body in results:
        assert code == 200, (kind, body)
    # 两条回执各自报的物化比例都是同一列的当时值，没有第二本账
    materialized = raw_sql(lambda c: c.execute(
        "SELECT canary_ratio FROM releases WHERE id=?", (rid,)
    ).fetchone())["canary_ratio"]
    ratio_receipt = next(b for k, _, b in results if k == "ratio")
    promote_receipt = next(b for k, _, b in results if k == "promote")
    assert ratio_receipt["回执"]["物化比例"] in (10, 45)
    assert materialized in (10, 45)
    # 两笔回执各自只读同一物化列，回执里没有第二本账
    assert promote_receipt["回执"]["物化比例"] == promote_receipt["金丝雀比例"]
    # 事件快照与真源的关系只能落在两种合法态，计数格与对账同刷
    cr = _reconcile_row(client, rid)
    if cr["对账结论"] == "一致":
        assert cr["差额"] == 0
    else:
        assert cr["对账结论"] == "待下次快照"
        assert cr["差额"] == materialized - cr["回放比例"]
    assert _cell(client, cr["状态"])["差"] == 0
    assert client.get("/api/对账").json()["已对齐"] is True


# ---------- 半截比例编辑：可测、可收束、不洗白脏事件 ----------

def test_half_ratio_edit_detected_and_mended(client):
    rid = first_release_id(client)
    _set_source(rid, 55)  # 字段改了，没落审计 → 半截
    cr = _reconcile_row(client, rid)
    assert "半截比例编辑" in cr["缺口"]
    assert cr["真源比例"] == 55 and cr["可核"] is False
    assert client.post(
        f"/api/发版单/{rid}/金丝雀比例", json={"金丝雀比例": 55}
    ).json()["回执"]["成功"] is False  # 同值写口也补不了断链，必须显式收束

    res = client.post("/api/对账/半截比例收束", json={"发版单编号": rid})
    assert res.status_code == 200, res.text
    assert res.json()["审计链可核"] is True
    # 物化列绝不因收束被回改
    assert raw_sql(lambda c: c.execute(
        "SELECT canary_ratio FROM releases WHERE id=?", (rid,)
    ).fetchone())["canary_ratio"] == 55
    assert "半截比例编辑" not in _reconcile_row(client, rid)["缺口"]

    # 已可核后重复收束被拒
    again = client.post("/api/对账/半截比例收束", json={"发版单编号": rid})
    assert again.status_code == 400


def test_mend_cannot_launder_dirty_event(client):
    rid = first_release_id(client)
    client.post(f"/api/发版单/{rid}/晋升", json={"目标环境": "预"})  # 事件 10
    _set_source(rid, 88)  # 物化被外部改坏：脏比例 + 半截链
    assert client.post("/api/对账/半截比例收束", json={"发版单编号": rid}).status_code == 200
    cr = _reconcile_row(client, rid)
    # 收束只补审计链，不替脏事件背书
    assert "半截比例编辑" not in cr["缺口"]
    assert cr["对账结论"] == "脏比例" and "脏比例" in cr["缺口"]
    assert cr["可核"] is False
    rep = client.post("/api/对账/金丝雀纠偏", json={"发版单编号": rid})
    assert rep.status_code == 200 and rep.json()["纠偏后比例"] == 88


# ---------- 在途放行格 / 挂接行 / 环境旁读 ----------

def test_release_event_list_and_audit_ordering(client):
    rid = first_release_id(client)
    client.post(f"/api/发版单/{rid}/晋升", json={"目标环境": "预"})
    client.post(f"/api/发版单/{rid}/金丝雀比例", json={"金丝雀比例": 40})
    client.post(f"/api/发版单/{rid}/晋升", json={"目标环境": "产"})

    events = client.get("/api/放行事件").json()
    mine = [e for e in events if e["发版单编号"] == rid]
    assert len(mine) == 2
    assert all(e["可核"] for e in mine)
    assert mine[0]["审计编号"] < mine[1]["审计编号"]
    assert mine[1]["附件比例"] == mine[1]["当前真源"] == 40
    assert mine[0]["附件比例"] == 10  # 旧事件历史快照不退让

    # 事件列表差额与对账差额同刷
    cr = _reconcile_row(client, rid)
    assert cr["回放比例"] == mine[-1]["附件比例"]
    assert cr["差额"] == mine[-1]["差额"]

    # 锚点被抹掉 → 事件列表与对账同时报缺口，不同步不行
    raw_sql(lambda c: c.execute(
        "DELETE FROM audit_events WHERE kind='晋升' AND ref_id=? AND id=?",
        (rid, mine[0]["审计编号"]),
    ))
    events = client.get("/api/放行事件").json()
    mine = [e for e in events if e["发版单编号"] == rid]
    assert any(not e["可核"] for e in mine)
    assert client.get("/api/对账").json()["放行事件缺口"]


def test_linkage_and_env_side_read(client):
    rid = create_release(client, ratio=10)
    assert client.post(f"/api/发版单/{rid}/流水线", json={"流水线": "绿"}).status_code == 200
    assert client.post(f"/api/发版单/{rid}/入闸", json={}).status_code == 200  # 入闸即挂接实例
    assert client.get(f"/api/发版单/{rid}").json()["可核"] is True

    raw_sql(lambda c: c.execute(
        "DELETE FROM instances WHERE release_id=?", (rid,)
    ))
    cr = _reconcile_row(client, rid)
    assert "挂接行缺失" in cr["缺口"] and cr["可核"] is False
    assert _cell(client, "已入闸")["差"] == 1

    # 挂回实例但环境旁读拧花（用只读连接取元数据，避免再压写锁）
    release = client.get(f"/api/发版单/{rid}").json()
    app_id = release["应用编号"]
    prod_env = next(r["编号"] for r in client.get("/api/环境").json() if r["代号"] == "产")
    raw_sql(lambda c: c.execute(
        "INSERT INTO instances(app_id, env_id, version, health, release_id, updated_at) "
        "VALUES (?, ?, '9.9.9', '探针绿', ?, '2999-01-01 00:00:00')",
        (app_id, prod_env, rid),
    ))
    cr = _reconcile_row(client, rid)
    assert "环境旁读拧花" in cr["缺口"]
    assert client.get("/api/实例/对齐").json()["已对齐"] is False


def test_audit_page_returns_raw_rows_with_alignment(client):
    rid = first_release_id(client)
    client.post(f"/api/发版单/{rid}/金丝雀比例", json={"金丝雀比例": 20})
    has_event = raw_sql(lambda c: c.execute(
        "SELECT COUNT(*) AS c FROM promote_events WHERE release_id=?", (rid,)
    ).fetchone())["c"]
    if has_event:
        _break_event(rid, 70)
    body = client.get("/api/审计").json()
    assert isinstance(body["行"], list) and body["行"]
    assert any(r["类别"] == "金丝雀" and r["动作"] == "修改金丝雀比例" for r in body["行"])
    aligned = client.get("/api/审计").json()
    # 审计行只原样返回，不注入伪造行；对齐结论另挂，与对账同一份重放
    assert all(r["类别"] != "surface" for r in aligned["行"])
    receipt = client.get("/api/审计").json()
    assert receipt["已对齐"] is True


# ---------- 假日常放行回执不得只改成功文案 ----------

def test_admit_receipt_reflects_evidence_not_copy(client):
    rid = create_release(client, ratio=10)
    client.post(f"/api/发版单/{rid}/流水线", json={"流水线": "绿"})
    res = client.post(f"/api/发版单/{rid}/入闸", json={})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["回执"]["成功"] is True
    assert body["回执"]["物化缺口"] == []
    assert body["回执"]["口径"].startswith("物化比例列 ∪ 放行事件 ∪ 金丝雀计数格")
    assert body["回执"]["物化比例"] == body["金丝雀比例"] == 10
    # 旧实现会在回执里补 状态=已放行 / surface_ok 并改写物化列；现在全部不出现
    assert "surface_ok" not in body
    assert body["状态"] == "已入闸"
    assert raw_sql(lambda c: c.execute(
        "SELECT canary_ratio FROM releases WHERE id=?", (rid,)
    ).fetchone())["canary_ratio"] == 10
