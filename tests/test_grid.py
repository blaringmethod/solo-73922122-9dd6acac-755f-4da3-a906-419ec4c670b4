"""grid 坐标工具测试。"""

import pytest

from app.grid import CELL_COUNT, cell_code, cell_codes, parse_cell, parse_cells


def test_parse_standard_codes():
    assert parse_cell("A1") == 0
    assert parse_cell("a1") == 0
    assert parse_cell("B1") == 1
    assert parse_cell("A2") == 8
    assert parse_cell("H8") == 63
    assert parse_cell("h8") == 63


def test_parse_integer_index_and_pair():
    assert parse_cell(0) == 0
    assert parse_cell(63) == 63
    assert parse_cell([0, 0]) == 0
    assert parse_cell([7, 7]) == 63
    assert parse_cell((2, 3)) == 2 * 8 + 3


@pytest.mark.parametrize("bad", ["I1", "Z9", "A9", "H0", "x", "", 64, -1, [8, 0], [0, 8], True, None, {"a": 1}])
def test_parse_invalid(bad):
    with pytest.raises(ValueError):
        parse_cell(bad)


def test_roundtrip_and_sorting():
    assert cell_code(0) == "A1"
    assert cell_code(63) == "H8"
    assert cell_codes([63, 0, 8, 1]) == ["A1", "B1", "A2", "H8"]
    assert parse_cells(["H8", "A1", "A1", 0]) == [0, 63]
    assert CELL_COUNT == 64
