"""SQLite 持久化：已制好的遮盖版与历次试算记录。

设计约束
--------
* ``plates`` 表只增不改不删：试算全程只读旧版遮法，任何接口都不会 UPDATE 遮格；
  车间新制好的版通过 ``POST /api/plates`` 或“登记建议新版”追加入账。
* 每次试算/重算都重新打开连接读取当前已入账的版，因此“试算途中登记的版”在下一次
  取数时即作为旧版参与求解。
* 数据库路径由 ``PLATE_DB_PATH`` 或应用工厂参数指定；Docker Compose 挂卷到
  ``/app/data/plates.db``。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from .grid import cell_codes, parse_cells


class PlateCodeConflict(Exception):
    """版号已存在。"""


@dataclass(frozen=True)
class PlateRecord:
    id: int
    code: str
    mask: tuple[int, ...]
    cells: tuple[str, ...]
    note: str
    source_trial_id: int | None
    created_at: str


@dataclass(frozen=True)
class TrialRecord:
    id: int
    parent_trial_id: int | None
    created_at: str
    order_count: int
    payload: dict
    result: dict
    new_plate_count: int


_SCHEMA = """
CREATE TABLE IF NOT EXISTS plates (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    code              TEXT NOT NULL UNIQUE,
    mask_json         TEXT NOT NULL,          -- 排序后的格索引 JSON 数组
    cells_json        TEXT NOT NULL,          -- 排序后的 A1 形式坐标 JSON 数组
    note              TEXT NOT NULL DEFAULT '',
    source_trial_id   INTEGER,
    created_at        TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS trials (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_trial_id   INTEGER,
    created_at        TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    order_count       INTEGER NOT NULL,
    payload_json      TEXT NOT NULL,
    result_json       TEXT NOT NULL,
    new_plate_count   INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trials_parent ON trials(parent_trial_id);
"""


class Store:
    """SQLite 数据访问对象；每个请求开一个短连接，线程安全由 SQLite 事务保证。"""

    def __init__(self, db_path: str | Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(_SCHEMA)
            conn.execute("PRAGMA journal_mode = WAL")

    # ---------- plates ----------

    @staticmethod
    def _plate_row(row: sqlite3.Row) -> PlateRecord:
        return PlateRecord(
            id=row["id"],
            code=row["code"],
            mask=tuple(json.loads(row["mask_json"])),
            cells=tuple(json.loads(row["cells_json"])),
            note=row["note"] or "",
            source_trial_id=row["source_trial_id"],
            created_at=row["created_at"],
        )

    def list_plates(self) -> list[PlateRecord]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM plates ORDER BY id").fetchall()
        return [self._plate_row(r) for r in rows]

    def get_plate(self, plate_id: int) -> PlateRecord | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM plates WHERE id = ?", (plate_id,)).fetchone()
        return self._plate_row(row) if row else None

    def create_plate(
        self,
        mask_values: list[object] | list[int],
        code: str | None = None,
        note: str = "",
        source_trial_id: int | None = None,
    ) -> PlateRecord:
        """追加一张已制好的版。``mask_values`` 可为坐标字符串/索引混合列表。"""
        indices = tuple(parse_cells(mask_values))  # type: ignore[arg-type]
        cells = tuple(cell_codes(indices))
        mask_json = json.dumps(list(indices), separators=(",", ":"))
        cells_json = json.dumps(list(cells), ensure_ascii=False, separators=(",", ":"))

        with self.connect() as conn:
            # 先用唯一占位码拿到自增 id，再落正式版号；显式版号冲突时回滚并报错。
            cursor = conn.execute(
                "INSERT INTO plates (code, mask_json, cells_json, note, source_trial_id)"
                " VALUES (?, ?, ?, ?, ?)",
                (f"__pending_{uuid.uuid4().hex}", mask_json, cells_json, note, source_trial_id),
            )
            plate_id = int(cursor.lastrowid)
            final_code = code or f"B{plate_id:04d}"
            try:
                conn.execute("UPDATE plates SET code = ? WHERE id = ?", (final_code, plate_id))
            except sqlite3.IntegrityError as exc:
                raise PlateCodeConflict(f"版号 {final_code!r} 已存在") from exc
        record = self.get_plate(plate_id)
        assert record is not None
        return record

    # ---------- trials ----------

    @staticmethod
    def _trial_row(row: sqlite3.Row) -> TrialRecord:
        return TrialRecord(
            id=row["id"],
            parent_trial_id=row["parent_trial_id"],
            created_at=row["created_at"],
            order_count=row["order_count"],
            payload=json.loads(row["payload_json"]),
            result=json.loads(row["result_json"]),
            new_plate_count=row["new_plate_count"],
        )

    def create_trial(
        self,
        payload: dict,
        result: dict,
        new_plate_count: int,
        parent_trial_id: int | None = None,
    ) -> TrialRecord:
        with self.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO trials (parent_trial_id, order_count, payload_json, result_json,"
                " new_plate_count) VALUES (?, ?, ?, ?, ?)",
                (
                    parent_trial_id,
                    len(payload.get("orders", [])),
                    json.dumps(payload, ensure_ascii=False),
                    json.dumps(result, ensure_ascii=False),
                    new_plate_count,
                ),
            )
            trial_id = int(cursor.lastrowid)
        record = self.get_trial(trial_id)
        assert record is not None
        return record

    def get_trial(self, trial_id: int) -> TrialRecord | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM trials WHERE id = ?", (trial_id,)).fetchone()
        return self._trial_row(row) if row else None

    def list_trials(self, limit: int = 100) -> list[TrialRecord]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM trials ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._trial_row(r) for r in rows]
