"""求解器测试：标准场景、边界、以及与独立暴力枚举的随机对拍。"""

import random

import pytest

from app.demo_data import DEMO_TRIAL_PAYLOAD, SEED_PLATES
from app.grid import parse_cell
from app.main import _orders_from_payload
from app.solver import Order, Plate, build_plan, is_compatible

CELLS = 64


def _plates_from_seed():
    return [
        Plate(id=i + 1, code=s["code"], mask=frozenset(parse_cell(c) for c in s["mask"]), note=s.get("note", ""))
        for i, s in enumerate(SEED_PLATES)
    ]


def _demo_orders():
    return _orders_from_payload(DEMO_TRIAL_PAYLOAD["orders"])


def _mask_set(codes):
    return frozenset(parse_cell(c) for c in codes)


def test_canonical_demo_optimum_two_new_plates():
    plan = build_plan(_demo_orders(), _plates_from_seed())
    assert plan["new_plate_count"] == 2
    assert plan["optimal"] is True

    by_ref = {a["order_ref"]: a for a in plan["assignments"]}

    # D1 正好被 B0001 承接
    assert by_ref["D1"]["mode"] == "old"
    assert by_ref["D1"]["plate_code"] == "B0001"
    assert by_ref["D1"]["mask_cells"] == ["A1", "B1", "A2", "B2"]  # 行主序

    # 六单无兼容旧版，分到两张新版
    new_refs = {ref: a for ref, a in by_ref.items() if a["mode"] == "new"}
    assert set(new_refs) == {"D2", "D3", "D4", "D5", "D6", "D7"}

    plate_masks = {p["no"]: frozenset(p["mask_cells"]) for p in plan["new_plates"]}
    expected_a = frozenset(["A3", "B3", "C3", "D3", "E3"])
    expected_b = frozenset(["F6", "G6", "H6", "F7", "G7", "H7"])
    assert set(plate_masks.values()) == {expected_a, expected_b}

    # 每张新版的接单与遮法自洽
    for p in plan["new_plates"]:
        group_refs = {o["order_ref"] for o in p["orders"]}
        group_mask = _mask_set(p["mask_cells"])
        union_m, union_k = set(), set()
        for ref in group_refs:
            a = by_ref[ref]
            union_m |= _mask_set(a["required_mask"])
            union_k |= _mask_set(a["required_keep"])
        assert union_m == set(group_mask)
        assert not (union_m & union_k)

    # B0002 在本场景不被使用
    used_codes = {p["code"] for p in plan["old_plates_used"]}
    assert used_codes == {"B0001"}


def test_old_plate_with_extra_mask_cells_is_fine():
    order = Order(0, "O1", "", frozenset({parse_cell("A1")}), frozenset())
    plate = Plate(1, "B0001", frozenset({parse_cell("A1"), parse_cell("A2")}))
    assert is_compatible(order, plate)
    plan = build_plan([order], [plate])
    assert plan["new_plate_count"] == 0
    a = plan["assignments"][0]
    assert a["mode"] == "old" and a["plate_code"] == "B0001"
    assert a["mask_cells"] == ["A1", "A2"]


def test_old_plate_touching_keep_is_incompatible():
    order = Order(0, "O1", "", frozenset({parse_cell("A1")}), frozenset({parse_cell("A2")}))
    plate = Plate(1, "B0001", frozenset({parse_cell("A1"), parse_cell("A2")}))
    assert not is_compatible(order, plate)
    plan = build_plan([order], [plate])
    assert plan["new_plate_count"] == 1
    assert plan["new_plates"][0]["mask_cells"] == ["A1"]


def test_empty_must_mask_is_direct():
    order = Order(0, "O1", "", frozenset(), frozenset({parse_cell("A1")}))
    plan = build_plan([order], [])
    assert plan["new_plate_count"] == 0
    assert plan["direct_count"] == 1
    assert plan["assignments"][0]["mode"] == "direct"


def test_conflicting_orders_must_split():
    o1 = Order(0, "O1", "", frozenset({parse_cell("A1")}), frozenset())
    o2 = Order(1, "O2", "", frozenset({parse_cell("B1")}), frozenset({parse_cell("A1")}))
    plan = build_plan([o1, o2], [])
    assert plan["new_plate_count"] == 2


def test_compatible_orders_merge_into_one():
    o1 = Order(0, "O1", "", frozenset({parse_cell("A1")}), frozenset({parse_cell("B2")}))
    o2 = Order(1, "O2", "", frozenset({parse_cell("A2")}), frozenset({parse_cell("B3")}))
    plan = build_plan([o1, o2], [])
    assert plan["new_plate_count"] == 1
    assert plan["new_plates"][0]["mask_cells"] == ["A1", "A2"]
    assert {o["order_ref"] for o in plan["new_plates"][0]["orders"]} == {"O1", "O2"}


def test_fourteen_orders_boundary_runs():
    orders = [
        Order(i, f"O{i}", "", frozenset({i % CELLS}), frozenset())
        for i in range(14)
    ]
    plan = build_plan(orders, [])
    # 每行/格互不冲突且 M 各异；全部可合一张（并集 14 格，K 全空）
    assert plan["new_plate_count"] == 1
    assert plan["new_plates"][0]["mask_cell_count"] == 14


# ---------- 独立暴力对拍 ----------

def _all_partitions(items):
    items = list(items)

    def rec(i, blocks):
        if i == len(items):
            yield tuple(frozenset(b) for b in blocks)
            return
        x = items[i]
        for b in range(len(blocks)):
            blocks[b].add(x)
            yield from rec(i + 1, blocks)
            blocks[b].discard(x)
        blocks.append({x})
        yield from rec(i + 1, blocks)
        blocks.pop()

    yield from rec(0, [])


def _group_feasible(group, orders):
    um, uk = set(), set()
    for i in group:
        um |= orders[i].must_mask
        uk |= orders[i].must_keep
    return not (um & uk)


def _brute_min_new(orders, plates):
    """枚举“哪些单走旧版”的所有子集 + 剩余单的所有划分，求最少新组数。"""
    n = len(orders)
    eligible = [any(is_compatible(o, p) for p in plates) for o in orders]
    best = n
    for old_mask in range(1 << n):
        if any(((old_mask >> i) & 1) and not eligible[i] for i in range(n)):
            continue
        remaining = [i for i in range(n) if not ((old_mask >> i) & 1)]
        if not remaining:
            best = 0
            continue
        for partition in _all_partitions(remaining):
            if all(_group_feasible(g, orders) for g in partition):
                best = min(best, len(partition))
    return best


@pytest.mark.parametrize("seed", range(60))
def test_solver_matches_brute_force_random(seed):
    rng = random.Random(seed)
    n = rng.randint(1, 8)
    cell_pool = list(range(8))  # 小格池制造大量跨单冲突
    orders = []
    for i in range(n):
        m = frozenset(rng.sample(cell_pool, rng.randint(1, 3)))
        k_pool = [c for c in cell_pool if c not in m]
        k = frozenset(rng.sample(k_pool, rng.randint(0, 2))) if k_pool else frozenset()
        orders.append(Order(i, f"R{seed}-{i}", "", m, k))

    plates = []
    for pid in range(rng.randint(0, 3)):
        mask = frozenset(rng.sample(range(CELLS), rng.randint(1, 10)))
        plates.append(Plate(pid + 1, f"P{pid+1:04d}", mask))

    plan = build_plan(orders, plates)
    expected = _brute_min_new(orders, plates)
    assert plan["new_plate_count"] == expected, f"seed={seed}: solver {plan['new_plate_count']} != brute {expected}"

    # 结构自洽：每份单恰好一个排法；新组均可行；新版遮格=组内 M 并集
    assert len(plan["assignments"]) == n
    covered = []
    for p in plan["new_plates"]:
        group_idx = [o["order_index"] for o in p["orders"]]
        covered.extend(group_idx)
        assert _group_feasible(frozenset(group_idx), orders)
        union_m = set().union(*(orders[i].must_mask for i in group_idx))
        assert set(parse_cell(c) for c in p["mask_cells"]) == union_m
    new_assigned = [a["order_index"] for a in plan["assignments"] if a["mode"] == "new"]
    assert sorted(new_assigned) == sorted(covered)
