"""SQLite 持久化：已制好的遮盖版与历次试算记录。

设计约束
--------
* ``plates`` 表只增不改不删：试算全程只读旧版遮法，任何接口都不会 UPDATE 遮格；
  车间新制好的版通过 ``POST /api/plates`` 或“登记建议新版”追加入账。
* 每次试算/重算都重新打开连接读取当前已入账的版，因此“试算途中登记的版”在下一次
  取数时即作为旧版参与求解。
* 版号分配：手填版号冲突直接 409，不留记录、不消耗自增序列；自动版号在单个
  ``BEGIN IMMEDIATE`` 写事务内，从原本要发的 B 系列号（同 AUTOINCREMENT rowid
  语义）起取第一个未被占用的号，手填的靠后版号只会被顺延跳过，不会把自动领号
  卡死。写锁串行化并发登记，先入账者得号。
* 数据库路径由 ``PLATE_DB_PATH`` 或应用工厂参数指定；Docker Compose 挂卷到
  ``/app/data/plates.db``。旧版本 SQLite 库（含表结构与既有数据）可直接打开使用，
  启动时仅清理旧实现可能残留的 ``__pending_`` 占位行。
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from .grid import cell_codes, parse_cells


class PlateCodeConflict(Exception):
    """版号已存在。"""


# 自动版号统一为 B 系列：B + 至少 4 位数字（B0001、B0002 …，超出后自然变 B10000）。
_AUTO_PREFIX = "B"
_AUTO_MIN_WIDTH = 4
# 旧实现遗留的临时占位码前缀（正常事务不会残留，这里仅用于启动时清理）。
_PENDING_PREFIX = "__pending_"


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
        # 注意：PRAGMA journal_mode 会隐式提交当前事务，因此建表 DDL 与占位行清理
        # 必须分两个连接/事务，避免 DDL 被随后的隐式提交边界影响。
        with self.connect() as conn:
            conn.executescript(_SCHEMA)
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
        with self.connect() as conn:
            # 清理旧实现“先插占位码再改正式码”可能残留的孤儿行（正常事务不会产生）。
            conn.execute(f"DELETE FROM plates WHERE code LIKE '{_PENDING_PREFIX}%'")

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

    @staticmethod
    def _format_auto_code(seq: int) -> str:
        """B 系列自动版号：B0001、B0002 …（序号超过 4 位时自然加宽，如 B10000）。"""
        return f"{_AUTO_PREFIX}{seq:0{_AUTO_MIN_WIDTH}d}"

    def _next_auto_code(self, conn: sqlite3.Connection) -> str:
        """在已持有写锁的事务内，从“原本要发的 B 系列号”起取第一个未被占用的号。

        起点保持与旧实现相同的语义——本连接即将分配的 AUTOINCREMENT rowid，即
        ``max(sqlite_sequence.seq + 1, 现存最大 rowid + 1)``；之后逐个跳过台账里
        已被手填占用的 B 系列号。这样手填的靠后版号只会让自动号顺延，不会再把
        自动领号卡死在 409。
        """
        row = conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = 'plates'"
        ).fetchone()
        seq_next = (row[0] + 1) if row and row[0] is not None else 1
        max_row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM plates").fetchone()[0]
        candidate = max(seq_next, int(max_row) + 1)
        taken = {r[0] for r in conn.execute("SELECT code FROM plates")}
        while self._format_auto_code(candidate) in taken:
            candidate += 1
        return self._format_auto_code(candidate)

    def create_plate(
        self,
        mask_values: list[object] | list[int],
        code: str | None = None,
        note: str = "",
        source_trial_id: int | None = None,
    ) -> PlateRecord:
        """追加一张已制好的版。``mask_values`` 可为坐标字符串/索引混合列表。

        编号与并发规则
        --------------
        * 显式 ``code``（手填登记）：与台账现有版号冲突时抛
          :class:`PlateCodeConflict`（接口层转 HTTP 409），事务整体回滚——
          台账不留新记录，也不消耗自动编号序列。
        * 不传 ``code``（自动领号，两条登记入口共用）：在单个
          ``BEGIN IMMEDIATE`` 写事务内，从原本要发的 B 系列号起选第一个
          未被占用的号；手填的靠后版号只会被跳过。
        * SQLite 写锁把并发登记串行化：同一号先入账者得号；后来的自动登记
          继续选下一个未占用号，后来的手填登记退回 409。
        """
        indices = tuple(parse_cells(mask_values))  # type: ignore[arg-type]
        cells = tuple(cell_codes(indices))
        mask_json = json.dumps(list(indices), separators=(",", ":"))
        cells_json = json.dumps(list(cells), ensure_ascii=False, separators=(",", ":"))

        with self.connect() as conn:
            # 立即取得 RESERVED 写锁，使并发登记在库层面串行化，避免同号竞争。
            conn.execute("BEGIN IMMEDIATE")
            attempts = 0
            while True:
                final_code = code if code is not None else self._next_auto_code(conn)
                try:
                    cursor = conn.execute(
                        "INSERT INTO plates (code, mask_json, cells_json, note, source_trial_id)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (final_code, mask_json, cells_json, note, source_trial_id),
                    )
                    break
                except sqlite3.IntegrityError as exc:
                    if code is not None:
                        # 手填撞号：退回 409，回滚整个事务（无残留行、序列不前进）。
                        raise PlateCodeConflict(f"版号 {final_code!r} 已存在") from exc
                    # 写锁内本不应发生竞争；保留重试以应对极端时序，自动号顺延即可。
                    attempts += 1
                    if attempts > 5:  # pragma: no cover - 纯防御
                        raise PlateCodeConflict(f"自动版号连续冲突，放弃分配（{final_code}）") from exc
            plate_id = int(cursor.lastrowid)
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
