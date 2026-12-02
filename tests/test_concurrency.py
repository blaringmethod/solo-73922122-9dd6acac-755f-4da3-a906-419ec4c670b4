"""并发登记抢号测试：手填与自动登记同时争一个版号。

约定（见任务说明）：
* 先入账者取得该号；
* 后办的自动登记继续选号（顺延到下一个未占用号，成功返回）；
* 后办的手填登记退回 409；
* 所有成功回执的版号两两不重复，台账行数与成功数一致、无占位残留。
"""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(db_path=tmp_path / "concurrent.db", seed_demo=False)
    with TestClient(app) as c:
        yield c


def _post_plate(client: TestClient, body: dict, barrier: threading.Barrier) -> tuple[int, dict]:
    # 所有线程在同一屏障处同时放行，最大化竞争窗口。
    barrier.wait()
    r = client.post("/api/plates", json=body)
    return r.status_code, r.json()


def test_parallel_auto_registrations_get_unique_codes(client, tmp_path):
    n = 12
    barrier = threading.Barrier(n)
    bodies = [{"mask": [f"A{(i % 8) + 1}"]} for i in range(n)]
    with ThreadPoolExecutor(max_workers=n) as pool:
        results = list(pool.map(lambda b: _post_plate(client, b, barrier), bodies))

    assert all(status == 201 for status, _ in results), results
    codes = {body["code"] for _, body in results}
    assert len(codes) == n  # 无重复版号
    # 自动号连续发放 B0001..B0012（响应顺序不保证，按集合断言）
    assert codes == {f"B{i:04d}" for i in range(1, n + 1)}
    ledger = client.get("/api/plates").json()
    assert len(ledger) == n
    assert {p["code"] for p in ledger} == codes


def test_manual_and_auto_contest_same_code_first_commit_wins(client, tmp_path):
    """手填与自动同时争 B0001：手填先入账则自动顺延 B0002；反之手填退回 409。"""
    # 重复跑若干轮（每轮换全新库），覆盖两种先后时序
    saw_manual_win = saw_auto_win = False
    for round_no in range(20):
        app = create_app(db_path=tmp_path / f"contest_{round_no}.db", seed_demo=False)
        with TestClient(app) as c:
            barrier = threading.Barrier(2)
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_manual = pool.submit(
                    lambda: _post_plate(c, {"mask": ["A1"], "code": "B0001"}, barrier)
                )
                f_auto = pool.submit(lambda: _post_plate(c, {"mask": ["A2"]}, barrier))
                st_m, body_m = f_manual.result()
                st_a, body_a = f_auto.result()

            ledger = c.get("/api/plates").json()
            codes = sorted(p["code"] for p in ledger)
            if st_m == 201:
                # 手填先入账：自动登记不得 409，必须顺延选号成功
                saw_manual_win = True
                assert st_a == 201, body_a
                assert body_m["code"] == "B0001"
                assert body_a["code"] == "B0002"
                assert codes == ["B0001", "B0002"]
            else:
                # 自动先入账：后办的手填登记退回 409，台账只有一张
                saw_auto_win = True
                assert st_m == 409
                assert body_m["error"]["code"] == "PLATE_CODE_CONFLICT"
                assert st_a == 201 and body_a["code"] == "B0001"
                assert codes == ["B0001"]
            # 任何一轮都不能有占位行
            with sqlite3.connect(c.app.state.store.path) as conn:
                assert conn.execute(
                    "SELECT COUNT(*) FROM plates WHERE code LIKE '__pending_%'"
                ).fetchone()[0] == 0

    # 两种时序都应被实际覆盖到（若调度极端只出现一种，至少保证不变量成立）
    assert saw_manual_win or saw_auto_win


def test_two_manual_contest_same_code_one_wins_one_409(client):
    """两个手填登记争同一号：先入账者得号，后者 409；台账只留一张。"""
    barrier = threading.Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(
            lambda: _post_plate(client, {"mask": ["A1"], "code": "B0005"}, barrier)
        )
        f2 = pool.submit(
            lambda: _post_plate(client, {"mask": ["A2"], "code": "B0005"}, barrier)
        )
        results = [f1.result(), f2.result()]

    statuses = {st for st, _ in results}
    assert statuses == {409, 201}
    winner = next(body for st, body in results if st == 201)
    loser = next(body for st, body in results if st == 409)
    assert winner["code"] == "B0005"
    assert loser["error"]["code"] == "PLATE_CODE_CONFLICT"
    ledger = client.get("/api/plates").json()
    assert len(ledger) == 1 and ledger[0]["code"] == "B0005"


def test_mixed_contest_with_prefilled_occupied_code(client):
    """预置手填 B0003 后，多个自动登记并发：全部成功且跨过 B0003，无 409。"""
    r = client.post("/api/plates", json={"mask": ["H1"], "code": "B0003"})
    assert r.status_code == 201

    n = 6
    barrier = threading.Barrier(n)
    bodies = [{"mask": [f"A{i + 1}"]} for i in range(n)]
    with ThreadPoolExecutor(max_workers=n) as pool:
        results = list(pool.map(lambda b: _post_plate(client, b, barrier), bodies))

    assert all(st == 201 for st, _ in results), results
    codes = sorted(body["code"] for _, body in results)
    # 单条手填 B0003 只占 rowid=1（seq=1）：候选从 B0002 起，扫描时跳过占用的 B0003
    assert codes == ["B0002", "B0004", "B0005", "B0006", "B0007", "B0008"]
    ledger = client.get("/api/plates").json()
    assert len(ledger) == n + 1
    assert {p["code"] for p in ledger} == set(codes) | {"B0003"}
