"""8×8 纹样底版的格坐标工具。

坐标约定（与车间纸面圈格习惯一致）：

* 列：``A``–``H``，从左到右；
* 行：``1``–``8``，从上到下；
* 格坐标字符串如 ``"A1"``、``"h8"``（大小写均可）。

内部计算统一使用 0..63 的行主序索引：``index = row * 8 + col``。
API 入参还兼容整数索引（0..63）与 ``[row, col]``（0 基）两种写法。
"""

from __future__ import annotations

import re
from collections.abc import Iterable

GRID_SIZE = 8
CELL_COUNT = GRID_SIZE * GRID_SIZE

_CELL_RE = re.compile(r"^([A-Ha-h])([1-8])$")


def parse_cell(value: object) -> int:
    """把多种格坐标写法解析为 0..63 的行主序索引；非法时抛 ``ValueError``。"""
    if isinstance(value, bool):
        raise ValueError(f"格坐标不能是布尔值: {value!r}")
    if isinstance(value, int):
        if 0 <= value < CELL_COUNT:
            return value
        raise ValueError(f"格索引超出 0..{CELL_COUNT - 1}: {value!r}")
    if isinstance(value, str):
        match = _CELL_RE.match(value.strip())
        if match:
            col = ord(match.group(1).upper()) - ord("A")
            row = int(match.group(2)) - 1
            return row * GRID_SIZE + col
        raise ValueError(f"无法识别的格坐标 {value!r}，应为 A1–H8 形式")
    if isinstance(value, (list, tuple)) and len(value) == 2:
        row, col = value
        if isinstance(row, int) and not isinstance(row, bool) and isinstance(col, int) and not isinstance(col, bool):
            if 0 <= row < GRID_SIZE and 0 <= col < GRID_SIZE:
                return row * GRID_SIZE + col
            raise ValueError(f"[行,列] 坐标越界（均须在 0..7）: {value!r}")
    raise ValueError(
        f"无法识别的格坐标 {value!r}：支持 'A1'–'H8'、0–63 整数索引或 [行,列](0 基)"
    )


def cell_code(index: int) -> str:
    """把 0..63 索引转回 ``"A1"`` 形式。"""
    row, col = divmod(index, GRID_SIZE)
    return f"{chr(ord('A') + col)}{row + 1}"


def parse_cells(values: Iterable[object]) -> list[int]:
    """解析一组格坐标，去重并按行主序排序。"""
    return sorted({parse_cell(v) for v in values})


def cell_codes(indices: Iterable[int]) -> list[str]:
    """把一组索引转为排序后的坐标字符串列表。"""
    return [cell_code(i) for i in sorted(indices)]


def bits_of(indices: Iterable[int]) -> int:
    """把格索引集合转成 64 位整数位掩码（第 i 位对应第 i 格）。"""
    mask = 0
    for i in indices:
        mask |= 1 << i
    return mask
