"""/docs 与演示脚本共用的标准演示印单。

场景：7 份印单、8×8 底版；SQLite 中预置两张旧版 B0001/B0002。

* D1 的必遮格正好等于旧版 B0001 的遮法 → 首次试算即走旧版；
* D2–D4 构成横带组（新制版 N1 = A3..E3）；
* D5–D7 构成右下组（新制版 N2 = F6..H7）；
* 两组互相存在“此单必遮、彼单必留”的格（C3/D3/E3），不能合到同一张新版；
  因此首次试算的最少新制版数为 2。
* 依次把 N1、N2 登记入账后重算，对应印单改用已入账旧版，新制版数依次降为 1、0。
"""

from __future__ import annotations

SEED_PLATES = [
    {
        "code": "B0001",
        "mask": ["A1", "A2", "B1", "B2"],
        "note": "预置旧版：左上角 2×2 实遮块（演示数据）",
    },
    {
        "code": "B0002",
        "mask": ["G7", "H7", "G8", "H8"],
        "note": "预置旧版：右下角 2×2 实遮块（演示数据）",
    },
]

DEMO_TRIAL_PAYLOAD: dict = {
    "note": "工坊合版演示：7 份印单（最多 14 份/次）",
    "orders": [
        {
            "ref": "D1",
            "name": "批次甲·左上角块",
            "must_mask": ["A1", "A2", "B1", "B2"],
            "must_keep": ["C4", "D4"],
        },
        {
            "ref": "D2",
            "name": "批次乙·横带左段",
            "must_mask": ["A3", "B3", "C3"],
            "must_keep": ["A1"],
        },
        {
            "ref": "D3",
            "name": "批次丙·横带中段",
            "must_mask": ["C3", "D3", "E3"],
            "must_keep": ["B2"],
        },
        {
            "ref": "D4",
            "name": "批次丁·横带整条",
            "must_mask": ["A3", "B3", "C3", "D3", "E3"],
            "must_keep": ["F1"],
        },
        {
            "ref": "D5",
            "name": "批次戊·右下块上排",
            "must_mask": ["F6", "G6", "H6"],
            "must_keep": ["E3"],
        },
        {
            "ref": "D6",
            "name": "批次己·右下块下排",
            "must_mask": ["F7", "G7", "H7"],
            "must_keep": ["D3"],
        },
        {
            "ref": "D7",
            "name": "批次庚·右下整块",
            "must_mask": ["F6", "G6", "H6", "F7", "G7", "H7"],
            "must_keep": ["C3"],
        },
    ],
}

# 非法/边界演示载荷
CONFLICT_TRIAL_PAYLOAD: dict = {
    "note": "故意制造同格必遮又必留",
    "orders": [
        {"ref": "X1", "must_mask": ["A1", "B2"], "must_keep": ["B2", "C3"]},
    ],
}

TOO_MANY_ORDERS_PAYLOAD: dict = {
    "orders": [{"ref": f"O{i:02d}", "must_mask": ["A1"], "must_keep": []} for i in range(15)],
}
