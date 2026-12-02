"""API 端到端测试：校验退回、合版、登记旧版、重算替代、SQLite 持久化。"""

import pytest
from fastapi.testclient import TestClient

from app.demo_data import CONFLICT_TRIAL_PAYLOAD, DEMO_TRIAL_PAYLOAD, TOO_MANY_ORDERS_PAYLOAD
from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(db_path=tmp_path / "api.db", seed_demo=False)
    with TestClient(app) as c:
        yield c


def test_docs_and_openapi_and_landing(client):
    r = client.get("/docs")
    assert r.status_code == 200
    assert "swagger" in r.text.lower()

    r = client.get("/")
    assert r.status_code == 200 and "合版" in r.text

    r = client.get("/openapi.json")
    assert r.status_code == 200
    paths = r.json()["paths"]
    for path in [
        "/api/health",
        "/api/plates",
        "/api/trials",
        "/api/trials/{trial_id}/recompute",
        "/api/trials/{trial_id}/new-plates/{slot}/register",
    ]:
        assert path in paths


def test_health_empty_db(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["grid_size"] == 8 and body["cell_count"] == 64
    assert body["plate_count"] == 0 and body["trial_count"] == 0


def test_conflict_order_rejected_and_nothing_persisted(client):
    r = client.post("/api/trials", json=CONFLICT_TRIAL_PAYLOAD)
    assert r.status_code == 422
    body = r.json()
    assert body["error"]["code"] == "TRIAL_VALIDATION_FAILED"
    assert "既必遮又必留" in body["error"]["message"]
    # 被退回的试算不落库
    assert client.get("/api/trials").json() == []


def test_too_many_orders_rejected(client):
    r = client.post("/api/trials", json=TOO_MANY_ORDERS_PAYLOAD)
    assert r.status_code == 422


def test_exactly_fourteen_orders_accepted_and_empty_rejected(client):
    payload = {
        "orders": [
            {"ref": f"O{i:02d}", "must_mask": ["A1"], "must_keep": []}
            for i in range(14)
        ]
    }
    r = client.post("/api/trials", json=payload)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["order_count"] == 14
    # 14 单都只要求遮 A1、无必留、库内无旧版 -> 合做 1 张新版即可
    assert body["new_plate_count"] == 1
    assert body["new_plates"][0]["mask_cells"] == ["A1"]

    r = client.post("/api/trials", json={"orders": []})
    assert r.status_code == 422


def test_invalid_cell_rejected(client):
    r = client.post("/api/trials", json={"orders": [{"ref": "BAD", "must_mask": ["Z9"]}]})
    assert r.status_code == 422
    assert "A1–H8" in r.json()["error"]["message"] or "格坐标" in r.json()["error"]["message"]


def test_cell_accepts_numeric_indices_and_normalizes(client):
    payload = {"orders": [{"ref": "N1", "must_mask": [0, 63, 0], "must_keep": [8]}]}
    r = client.post("/api/trials", json=payload)
    assert r.status_code == 201, r.text
    a = r.json()["assignments"][0]
    assert a["required_mask"] == ["A1", "H8"]
    assert a["required_keep"] == ["A2"]


def test_plate_crud_conflict_and_404(client):
    r = client.post("/api/plates", json={"mask": ["A1", "A2"], "code": "B0001", "note": "t"})
    assert r.status_code == 201
    assert r.json()["code"] == "B0001" and r.json()["mask_cells"] == ["A1", "A2"]

    r = client.post("/api/plates", json={"mask": ["B1"], "code": "B0001"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "PLATE_CODE_CONFLICT"

    r = client.post("/api/plates", json={"mask": []})
    assert r.status_code == 422

    r = client.get("/api/plates/999")
    assert r.status_code == 404

    r = client.get("/api/trials/999")
    assert r.status_code == 404
    r = client.post("/api/trials/999/recompute", json={})
    assert r.status_code == 404
    r = client.post("/api/trials/1/new-plates/1/register", json={})
    assert r.status_code == 404


def test_full_demo_flow_register_old_replace_new(tmp_path):
    db = tmp_path / "flow.db"
    app = create_app(db_path=db, seed_demo=False)
    with TestClient(app) as client:
        # 预置两张旧版（等价于 Compose 的 SEED_DEMO）
        assert client.post("/api/plates", json={
            "code": "B0001", "mask": ["A1", "A2", "B1", "B2"],
            "note": "seed1"}).status_code == 201
        assert client.post("/api/plates", json={
            "code": "B0002", "mask": ["G7", "H7", "G8", "H8"],
            "note": "seed2"}).status_code == 201

        # 试算前记录旧版遮法，试算后必须原样不变
        before = client.get("/api/plates/1").json()

        r = client.post("/api/trials", json=DEMO_TRIAL_PAYLOAD)
        assert r.status_code == 201, r.text
        plan1 = r.json()
        assert plan1["new_plate_count"] == 2
        assert plan1["existing_plate_count"] == 2
        tid1 = plan1["trial_id"]
        d1 = next(a for a in plan1["assignments"] if a["order_ref"] == "D1")
        assert d1["mode"] == "old" and d1["plate_code"] == "B0001"

        after_trial = client.get("/api/plates/1").json()
        assert after_trial["mask_cells"] == before["mask_cells"]  # 试算不改旧版

        # 登记第 1 张建议新版 -> B0003
        r = client.post(f"/api/trials/{tid1}/new-plates/1/register", json={})
        assert r.status_code == 201, r.text
        p3 = r.json()
        assert p3["code"] == "B0003"
        assert p3["source_trial_id"] == tid1
        first_new_mask = plan1["new_plates"][0]["mask_cells"]
        assert p3["mask_cells"] == first_new_mask

        # 重算：新制版 2 -> 1，且有单改用 B0003
        r = client.post(f"/api/trials/{tid1}/recompute", json={})
        assert r.status_code == 201, r.text
        plan2 = r.json()
        assert plan2["parent_trial_id"] == tid1
        assert plan2["new_plate_count"] == 1
        assert any(
            a["mode"] == "old" and a["plate_code"] == "B0003" for a in plan2["assignments"]
        )
        tid2 = plan2["trial_id"]

        # 再登记当前方案唯一新版 -> B0004，再重算 -> 0
        slot = plan2["new_plates"][0]["no"]
        r = client.post(f"/api/trials/{tid2}/new-plates/{slot}/register", json={"note": "车间制好"})
        assert r.status_code == 201
        assert r.json()["code"] == "B0004"
        r = client.post(f"/api/trials/{tid2}/recompute", json={})
        assert r.status_code == 201
        plan3 = r.json()
        assert plan3["new_plate_count"] == 0
        assert all(a["mode"] in ("old", "direct") for a in plan3["assignments"])
        used = {a["plate_code"] for a in plan3["assignments"] if a["mode"] == "old"}
        assert used == {"B0001", "B0003", "B0004"}

        # 历史列表与详情
        history = client.get("/api/trials").json()
        assert [t["trial_id"] for t in history] == [plan3["trial_id"], tid2, tid1]
        detail = client.get(f"/api/trials/{tid1}").json()
        assert detail["new_plate_count"] == 2  # 历史方案不被重算改写

    # 模拟容器/进程重启：新 app 指向同一 SQLite 文件，台账与历史仍在
    app2 = create_app(db_path=db, seed_demo=False)
    with TestClient(app2) as client2:
        plates = client2.get("/api/plates").json()
        assert [p["code"] for p in plates] == ["B0001", "B0002", "B0003", "B0004"]
        trials = client2.get("/api/trials").json()
        assert len(trials) == 3
        final = client2.get(f"/api/trials/{plan3['trial_id']}").json()
        assert final["new_plate_count"] == 0
        health = client2.get("/api/health").json()
        assert health["plate_count"] == 4 and health["trial_count"] == 3


def test_seed_demo_app_starts_with_two_plates(tmp_path):
    app = create_app(db_path=tmp_path / "seed.db", seed_demo=True)
    with TestClient(app) as client:
        codes = {p["code"] for p in client.get("/api/plates").json()}
        assert codes == {"B0001", "B0002"}
    # 再次启动不重复播种
    app2 = create_app(db_path=tmp_path / "seed.db", seed_demo=True)
    with TestClient(app2) as client:
        codes = {p["code"] for p in client.get("/api/plates").json()}
        assert codes == {"B0001", "B0002"}
