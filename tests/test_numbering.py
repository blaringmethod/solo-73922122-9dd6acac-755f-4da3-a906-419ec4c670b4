"""自动版号分配规则的存储层测试。

覆盖修复点：
* 手填靠后版号后，自动领号从原本要发的 B 系列号起取第一个未占用号（连续跨过占用号）；
* 手填撞号返回 409，台账不留新记录，也不消耗自动号（自增序列不前进）；
* 两条登记入口（POST /api/plates、按试算建议登记）行为一致；
* 已被旧实现卡死的 SQLite 库（seq 落后、靠后版号被手填占用）打开即自愈；
* 重算只取已入账的版，且与登记回执的实发版号/遮格一致。
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.demo_data import DEMO_TRIAL_PAYLOAD
from app.main import create_app
from app.storage import PlateCodeConflict, Store


@pytest.fixture()
def client(tmp_path):
    app = create_app(db_path=tmp_path / "numbering.db", seed_demo=False)
    with TestClient(app) as c:
        yield c


def test_auto_skips_occupied_manual_code_and_keeps_going(client):
    # 两张自动号建立基线 B0001/B0002
    r = client.post("/api/plates", json={"mask": ["A1"]})
    assert r.status_code == 201 and r.json()["code"] == "B0001"
    r = client.post("/api/plates", json={"mask": ["A2"]})
    assert r.status_code == 201 and r.json()["code"] == "B0002"

    # 手填一个靠后的版号 B0005
    r = client.post("/api/plates", json={"mask": ["A3"], "code": "B0005"})
    assert r.status_code == 201 and r.json()["code"] == "B0005"

    # 自动号仍按原候选号顺序：先 B0004（id=4 的原生候选），下一次跨过 B0005 取 B0006
    r = client.post("/api/plates", json={"mask": ["A4"]})
    assert r.status_code == 201 and r.json()["code"] == "B0004"
    r = client.post("/api/plates", json={"mask": ["A5"]})
    assert r.status_code == 201, r.text
    assert r.json()["code"] == "B0006"  # 不再撞 B0005 报 409
    # 继续领号保持顺延
    r = client.post("/api/plates", json={"mask": ["A6"]})
    assert r.status_code == 201 and r.json()["code"] == "B0007"


def test_auto_skips_run_of_consecutive_occupied_codes(tmp_path):
    """连续跨过多个已占用版号：B0003/B0004/B0005 均被手填时，自动号取 B0006。"""
    db = tmp_path / "run.db"
    store = Store(db)
    store.create_plate(["A1"])  # B0001
    store.create_plate(["A2"])  # B0002
    for code in ("B0003", "B0004", "B0005"):
        store.create_plate(["B1"], code=code)
    rec = store.create_plate(["C1"])
    assert rec.code == "B0006"
    assert [p.code for p in store.list_plates()] == [
        "B0001", "B0002", "B0003", "B0004", "B0005", "B0006",
    ]


def test_manual_conflict_returns_409_no_record_no_sequence_consumed(client):
    r = client.post("/api/plates", json={"mask": ["A1"], "code": "B0009"})
    assert r.status_code == 201
    before = client.get("/api/plates").json()

    # 手填撞号 -> 409
    r = client.post("/api/plates", json={"mask": ["A2"], "code": "B0009"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "PLATE_CODE_CONFLICT"

    # 台账没有新增记录
    after = client.get("/api/plates").json()
    assert after == before
    assert len(after) == 1

    # 自动号没有被这次失败消耗：下一张自动号仍从原生候选 B0002 起（且不受 B0009 影响）
    r = client.post("/api/plates", json={"mask": ["A3"]})
    assert r.status_code == 201 and r.json()["code"] == "B0002"


def test_auto_after_manual_conflict_does_not_consume_sequence(tmp_path):
    """存储层直测：手填撞号抛 PlateCodeConflict 后，失败事务不推进自增序列。"""
    db = tmp_path / "store.db"
    store = Store(db)
    store.create_plate(["A1"], code="B0007")  # 成功手填：rowid=1，seq=1
    with pytest.raises(PlateCodeConflict):
        store.create_plate(["A2"], code="B0007")  # 撞号回滚，seq 不前进
    # 失败事务不留任何行（含旧实现式的占位行），序列仍停在 1
    with sqlite3.connect(db) as conn:
        codes = [r[0] for r in conn.execute("SELECT code FROM plates")]
        seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='plates'").fetchone()
    assert codes == ["B0007"]
    assert seq[0] == 1
    # 下一张自动号：候选起点 B0002（seq+1），B0007 远在后面不影响，直接发 B0002
    rec = store.create_plate(["A3"])
    assert rec.code == "B0002"
    # 再来一张：B0003，说明失败的撞号没有跳过任何自动号
    rec = store.create_plate(["A4"])
    assert rec.code == "B0003"
    assert seq[0] == 1


def test_no_pending_placeholder_rows_ever_left(tmp_path):
    """正常路径与冲突路径都不应留下 __pending_ 占位行。"""
    db = tmp_path / "pending.db"
    store = Store(db)
    store.create_plate(["A1"])
    with pytest.raises(PlateCodeConflict):
        store.create_plate(["A2"], code="B0001")
    store.create_plate(["A3"])
    with sqlite3.connect(db) as conn:
        placeholders = conn.execute(
            "SELECT COUNT(*) FROM plates WHERE code LIKE '__pending_%'"
        ).fetchone()[0]
    assert placeholders == 0


def test_stuck_legacy_database_self_heals(tmp_path):
    """模拟旧实现卡死现场：seq=4、最大 rowid=5 且 B0005 被手填占用，新代码打开即恢复。"""
    db = tmp_path / "stuck.db"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE plates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            mask_json TEXT NOT NULL,
            cells_json TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            source_trial_id INTEGER,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE trials (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            parent_trial_id INTEGER,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            order_count INTEGER NOT NULL,
            payload_json TEXT NOT NULL,
            result_json TEXT NOT NULL,
            new_plate_count INTEGER NOT NULL
        );
        """
    )
    for code in ("B0001", "B0002", "B0005", "B0004"):
        con.execute(
            "INSERT INTO plates(code, mask_json, cells_json) VALUES(?, '[0]', '[\"A1\"]')",
            (code,),
        )
    con.execute("INSERT INTO sqlite_sequence(name, seq) VALUES('plates', 4)")
    # 旧实现崩溃可能残留的占位行，启动时应被清理
    con.execute(
        "INSERT INTO plates(code, mask_json, cells_json) VALUES('__pending_deadbeef', '[1]', '[\"A2\"]')"
    )
    con.commit()
    con.close()

    store = Store(db)  # init_schema 会清理占位行
    with sqlite3.connect(db) as conn:
        leftover = conn.execute(
            "SELECT COUNT(*) FROM plates WHERE code LIKE '__pending_%'"
        ).fetchone()[0]
    assert leftover == 0

    rec = store.create_plate(["A5"])  # 旧实现此处会永久 409
    assert rec.code == "B0006"
    rec = store.create_plate(["A6"])
    assert rec.code == "B0007"
    # 既有版号/版 ID 原样保留
    assert [(p.id, p.code) for p in store.list_plates()][:4] == [
        (1, "B0001"), (2, "B0002"), (3, "B0005"), (4, "B0004"),
    ]


def test_suggested_register_uses_same_auto_numbering(client):
    """按试算建议登记入口与直接登记共用编号规则：跨过手填占用号。"""
    # 手填占用下一次自动号 B0001
    r = client.post("/api/plates", json={"mask": ["H8"], "code": "B0001"})
    assert r.status_code == 201

    r = client.post("/api/trials", json=DEMO_TRIAL_PAYLOAD)
    assert r.status_code == 201
    plan = r.json()
    slot = plan["new_plates"][0]["no"]
    expected_mask = plan["new_plates"][0]["mask_cells"]
    tid = plan["trial_id"]

    r = client.post(f"/api/trials/{tid}/new-plates/{slot}/register", json={})
    assert r.status_code == 201, r.text
    receipt = r.json()
    # B0001 被占用 -> 自动顺延到 B0002
    assert receipt["code"] == "B0002"
    assert receipt["mask_cells"] == expected_mask
    assert receipt["source_trial_id"] == tid

    # 重算只取已入账的版；选中这张版时版号与遮格须与回执一致
    r = client.post(f"/api/trials/{tid}/recompute", json={})
    assert r.status_code == 201
    plan2 = r.json()
    served = next(
        a for a in plan2["assignments"] if a.get("plate_code") == receipt["code"]
    )
    assert served["mask_cells"] == receipt["mask_cells"]
    ledger = next(p for p in client.get("/api/plates").json() if p["id"] == receipt["id"])
    assert ledger["code"] == receipt["code"]
    assert ledger["mask_cells"] == receipt["mask_cells"]


def test_suggested_register_manual_conflict_is_409_and_untracked(client):
    """建议登记入口手填撞号同样 409，不留记录、不消耗自动号。"""
    r = client.post("/api/trials", json=DEMO_TRIAL_PAYLOAD)
    plan = r.json()
    tid, slot = plan["trial_id"], plan["new_plates"][0]["no"]

    client.post("/api/plates", json={"mask": ["A1"], "code": "B0003"})
    r = client.post(
        f"/api/trials/{tid}/new-plates/{slot}/register", json={"code": "B0003"}
    )
    assert r.status_code == 409

    # 失败后不带 code 再登记：失败的 409 不消耗序列；B0003 只占 rowid=1，
    # 候选起点为 B0002，自动号从 B0002 起发放
    r = client.post(f"/api/trials/{tid}/new-plates/{slot}/register", json={})
    assert r.status_code == 201
    assert r.json()["code"] == "B0002"
    # 下一张候选 B0003 被占用 -> 跳过，发 B0004
    r = client.post(f"/api/trials/{tid}/new-plates/{slot}/register", json={})
    assert r.status_code == 201
    assert r.json()["code"] == "B0004"


def test_recompute_uses_only_committed_plates_and_matches_receipt(client):
    """重算只用已入账的版：未登记的建议新版不会出现，登记回执与重算选中版一致。"""
    r = client.post("/api/trials", json=DEMO_TRIAL_PAYLOAD)
    plan1 = r.json()
    tid1 = plan1["trial_id"]
    assert plan1["new_plate_count"] == 2

    # 仅登记第 1 张建议新版
    mask1 = plan1["new_plates"][0]["mask_cells"]
    r = client.post(f"/api/trials/{tid1}/new-plates/1/register", json={})
    assert r.status_code == 201
    receipt = r.json()
    assert receipt["mask_cells"] == mask1

    r = client.post(f"/api/trials/{tid1}/recompute", json={})
    plan2 = r.json()
    assert plan2["new_plate_count"] == 1
    codes = {a.get("plate_code") for a in plan2["assignments"] if a["mode"] == "old"}
    assert receipt["code"] in codes
    chosen = next(a for a in plan2["assignments"] if a.get("plate_code") == receipt["code"])
    assert chosen["mask_cells"] == receipt["mask_cells"]
    # 尚未登记的第 2 张建议版没有进入台账
    ledger_codes = {p["code"] for p in client.get("/api/plates").json()}
    assert len(ledger_codes) == 1 and receipt["code"] in ledger_codes


def test_legacy_sqlite_file_opens_with_full_history(tmp_path):
    """原 SQLite 库直接可用：既有版号、版 ID、遮格、历史试算均保留。"""
    db = tmp_path / "legacy.db"
    # 先用当前实现造一份带完整台账与试算历史的库
    app1 = create_app(db_path=db, seed_demo=False)
    with TestClient(app1) as c1:
        c1.post("/api/plates", json={"code": "B0001", "mask": ["A1", "A2"]})
        c1.post("/api/plates", json={"code": "B0008", "mask": ["B2"]})  # 靠后手填号
        r = c1.post("/api/trials", json=DEMO_TRIAL_PAYLOAD)
        tid = r.json()["trial_id"]
        r = c1.post(f"/api/trials/{tid}/recompute", json={})
        assert r.status_code == 201

    # 用新 app 重新打开同一文件（模拟容器/进程重启），数据照旧且可继续领号
    app2 = create_app(db_path=db, seed_demo=False)
    with TestClient(app2) as c2:
        plates = c2.get("/api/plates").json()
        assert {p["code"] for p in plates} == {"B0001", "B0008"}
        assert plates[0]["mask_cells"] == ["A1", "A2"] and plates[0]["id"] == 1
        trials = c2.get("/api/trials").json()
        assert len(trials) == 2
        detail = c2.get(f"/api/trials/{tid}").json()
        assert json.loads(json.dumps(detail))["trial_id"] == tid
        # 两张手填已占 rowid 1、2（seq=2），自动候选从 B0003 起；B0008 尚远，先发 B0003
        r = c2.post("/api/plates", json={"mask": ["C3"]})
        assert r.status_code == 201 and r.json()["code"] == "B0003"
        # 一路领号到撞上 B0008 时必须跳过它
        for expected in ("B0004", "B0005", "B0006", "B0007"):
            r = c2.post("/api/plates", json={"mask": ["C4"]})
            assert r.status_code == 201 and r.json()["code"] == expected
        r = c2.post("/api/plates", json={"mask": ["C5"]})
        assert r.status_code == 201 and r.json()["code"] == "B0009"
