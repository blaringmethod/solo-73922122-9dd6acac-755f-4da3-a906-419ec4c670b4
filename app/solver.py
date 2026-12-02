"""合版试算求解器。

模型
----
每张 8×8 遮盖版有一个固定遮格集合 ``S``。印单 ``i`` 给出必遮集合 ``M_i`` 与
必留集合 ``K_i``（同单内不相交，由 API 层校验）。版 ``S`` 能接印单 ``i`` 当且仅当::

    M_i ⊆ S 且 S ∩ K_i = ∅

一张版可以接任意多单（题目明确“每张遮盖版可接多单”，无容量限制）。

策略
----
1. 对每份印单，在**取数时刻已入账**的旧版中找兼容版。只要存在兼容旧版，该单
   就可以零新增成本走旧版；把它移出“需要新制版”的集合不会使剩余单子的最少分组
   数增加（可行分组的任意子集仍可行），所以“能走旧版就全部走旧版”是全局最优的。
2. 没有兼容旧版、且确有必遮格的印单，需要分组共用新制版。一组单子 ``G`` 能共用
   一张新版，当且仅当::

       (∪_{i∈G} M_i) ∩ (∪_{i∈G} K_i) = ∅

   此时新版遮格取 ``∪ M_i``（最小遮法；多遮任何格都没有收益，反而可能碰到必留格）。
3. 印单数 ≤ 14，用子集 DP 求把剩余单子划分为最少可行组的方案；同组数下以
   “所有新版遮格总数（并集大小之和）最小”为次要目标，结果确定且更省料。

复杂度：子集预处理 O(2^m)，DP 枚举子集转移 O(3^m)，``m ≤ 14``（约 480 万次）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .grid import cell_codes

MAX_ORDERS = 14
ALGORITHM_NAME = "subset-dp-min-partition-v1"


@dataclass(frozen=True)
class Order:
    """一份印单的约束（格集合为 0..63 索引）。"""

    index: int
    ref: str
    name: str
    must_mask: frozenset[int]
    must_keep: frozenset[int]


@dataclass(frozen=True)
class Plate:
    """一张已入账的遮盖版（旧版），遮法固定，试算只读不改。"""

    id: int
    code: str
    mask: frozenset[int]
    note: str = ""


def is_compatible(order: Order, plate: Plate) -> bool:
    """旧版能否接该单：遮住全部必遮格，且遮法不碰任何必留格。"""
    return order.must_mask <= plate.mask and not (plate.mask & order.must_keep)


def _order_brief(order: Order) -> dict:
    return {"order_index": order.index, "order_ref": order.ref, "order_name": order.name}


def _minimum_groups(orders: Sequence[Order], remaining: Sequence[int]) -> list[list[int]]:
    """把 ``remaining``（全局订单下标）划分为最少个可行组，返回每组的全局下标列表。"""
    m = len(remaining)
    if m == 0:
        return []

    size = 1 << m
    union_mask_bits = [0] * size
    union_keep_bits = [0] * size
    feasible = [False] * size

    for sub in range(1, size):
        lsb = sub & -sub
        local_j = lsb.bit_length() - 1
        prev = sub ^ lsb
        order = orders[remaining[local_j]]
        um = union_mask_bits[prev]
        uk = union_keep_bits[prev]
        for cell in order.must_mask:
            um |= 1 << cell
        for cell in order.must_keep:
            uk |= 1 << cell
        union_mask_bits[sub] = um
        union_keep_bits[sub] = uk
        feasible[sub] = (um & uk) == 0

    full = size - 1
    # dp[state] = (最少组数, 这些组的新版遮格总数)；None 表示不可达
    dp: list[tuple[int, int] | None] = [None] * size
    parent: list[tuple[int, int] | None] = [None] * size
    dp[0] = (0, 0)

    for state in range(size):
        current = dp[state]
        if current is None:
            continue
        groups_so_far, cells_so_far = current
        rest = full ^ state
        sub = rest
        while sub:
            if feasible[sub]:
                candidate = (
                    groups_so_far + 1,
                    cells_so_far + union_mask_bits[sub].bit_count(),
                )
                nxt = state | sub
                best = dp[nxt]
                if best is None or candidate < best:
                    dp[nxt] = candidate
                    parent[nxt] = (state, sub)
            sub = (sub - 1) & rest

    if dp[full] is None or parent[full] is None:  # 理论上不会发生（单组单子自身合法）
        raise RuntimeError("子集 DP 未能求出分组方案")

    groups_reversed: list[list[int]] = []
    cursor = full
    while cursor:
        prev_state, group_sub = parent[cursor]  # type: ignore[misc]
        group = [remaining[j] for j in range(m) if group_sub & (1 << j)]
        groups_reversed.append(group)
        cursor = prev_state
    groups_reversed.reverse()
    return groups_reversed


def build_plan(orders: Sequence[Order], plates: Sequence[Plate]) -> dict:
    """对一批印单和当前已入账旧版计算最优排法，返回 JSON 友好的结果字典。"""
    n = len(orders)
    assignments: list[dict | None] = [None] * n
    # plate_id -> {"plate": Plate, "serves": [Order, ...]}
    old_used: dict[int, dict] = {}
    old_served_count = 0
    direct_count = 0
    remaining: list[int] = []

    for order in orders:
        # 没有任何必遮格：无需遮盖版，直接用底版即可（必留格天然全部保留）。
        if not order.must_mask:
            direct_count += 1
            assignments[order.index] = {
                "order_index": order.index,
                "order_ref": order.ref,
                "order_name": order.name,
                "mode": "direct",
                "plate_id": None,
                "plate_code": None,
                "mask_cells": [],
                "required_mask": cell_codes(order.must_mask),
                "required_keep": cell_codes(order.must_keep),
                "new_plate_no": None,
                "compatible_plate_codes": [],
                "detail": "该单无必遮格，无需遮盖版，可直接使用底版印刷",
            }
            continue

        compatible = [plate for plate in plates if is_compatible(order, plate)]
        if compatible:
            # 推荐“额外多遮格数最少”的旧版；并列时遮法更小、id 更小者优先，结果确定。
            best = min(
                compatible,
                key=lambda p: (len(p.mask - order.must_mask), len(p.mask), p.id),
            )
            old_served_count += 1
            entry = old_used.get(best.id)
            if entry is None:
                entry = {"plate": best, "serves": []}
                old_used[best.id] = entry
            entry["serves"].append(order)
            assignments[order.index] = {
                "order_index": order.index,
                "order_ref": order.ref,
                "order_name": order.name,
                "mode": "old",
                "plate_id": best.id,
                "plate_code": best.code,
                "mask_cells": cell_codes(best.mask),
                "required_mask": cell_codes(order.must_mask),
                "required_keep": cell_codes(order.must_keep),
                "new_plate_no": None,
                "compatible_plate_codes": [p.code for p in sorted(compatible, key=lambda p: p.id)],
                "detail": f"旧版 {best.code} 覆盖全部必遮格，且遮法不触碰必留格",
            }
        else:
            remaining.append(order.index)

    groups = _minimum_groups(orders, remaining)

    new_plates: list[dict] = []
    for plate_no, group_indices in enumerate(groups, start=1):
        union_mask: set[int] = set()
        union_keep: set[int] = set()
        for gi in group_indices:
            union_mask |= orders[gi].must_mask
            union_keep |= orders[gi].must_keep
        # 可行性由 DP 保证；这里再断言一次，防止建模错误。
        if union_mask & union_keep:
            raise RuntimeError(f"新制版 {plate_no} 的分组存在必遮/必留冲突")

        mask_cells = cell_codes(union_mask)
        new_plates.append(
            {
                "no": plate_no,
                "mask_cells": mask_cells,
                "mask_cell_count": len(mask_cells),
                "orders": [_order_brief(orders[gi]) for gi in group_indices],
            }
        )
        for gi in group_indices:
            order = orders[gi]
            assignments[gi] = {
                "order_index": order.index,
                "order_ref": order.ref,
                "order_name": order.name,
                "mode": "new",
                "plate_id": None,
                "plate_code": None,
                "mask_cells": mask_cells,
                "required_mask": cell_codes(order.must_mask),
                "required_keep": cell_codes(order.must_keep),
                "new_plate_no": plate_no,
                "compatible_plate_codes": [],
                "detail": f"与同组 {len(group_indices)} 份印单合做新制版 #{plate_no}，遮格 {len(mask_cells)} 个",
            }

    old_plates_used = []
    for plate_id in sorted(old_used):
        entry = old_used[plate_id]
        plate: Plate = entry["plate"]
        serves: list[Order] = entry["serves"]
        old_plates_used.append(
            {
                "plate_id": plate.id,
                "code": plate.code,
                "mask_cells": cell_codes(plate.mask),
                "note": plate.note,
                "serves": [_order_brief(o) for o in sorted(serves, key=lambda o: o.index)],
            }
        )

    new_count = len(new_plates)
    if new_count == 0 and old_served_count == 0 and direct_count == n and n > 0:
        summary = "全部印单均无必遮格，无需制作或使用遮盖版"
    elif new_count == 0:
        summary = f"无需新制版：{old_served_count} 份印单可由已入账旧版承接，{direct_count} 份直印"
    else:
        summary = (
            f"最少需新制 {new_count} 张遮盖版；{old_served_count} 份印单复用旧版，"
            f"{direct_count} 份直印"
        )

    return {
        "new_plate_count": new_count,
        "old_plate_served_count": old_served_count,
        "direct_count": direct_count,
        "existing_plate_count": len(plates),
        "assignments": assignments,
        "new_plates": new_plates,
        "old_plates_used": old_plates_used,
        "optimal": True,
        "algorithm": ALGORITHM_NAME,
        "max_orders_per_trial": MAX_ORDERS,
        "summary": summary,
    }
