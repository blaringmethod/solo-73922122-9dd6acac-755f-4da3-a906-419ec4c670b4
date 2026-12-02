"""FastAPI 合版试算服务。

启动（本地）::

    PLATE_DB_PATH=./data/plates.db SEED_DEMO=1 \
        .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000

Docker Compose 中使用同一命令（见 docker-compose.yml / Dockerfile）。

交互式文档：http://127.0.0.1:8000/docs
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .demo_data import SEED_PLATES
from .grid import GRID_SIZE, CELL_COUNT, cell_codes, parse_cell
from .schemas import (
    PlateCreate,
    PlateOut,
    RegisterSlotBody,
    TrialCreate,
    TrialOut,
    TrialSummaryOut,
)
from .solver import MAX_ORDERS, Order, Plate, build_plan
from .storage import PlateCodeConflict, Store

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "plates.db"

API_TAGS = [
    {"name": "trial", "description": "合版试算：提交印单、重算、查看历史"},
    {"name": "plate", "description": "遮盖版台账：登记车间已制好的旧版、查询"},
    {"name": "meta", "description": "健康检查与说明"},
]

_LANDING_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>8×8 遮盖版合版试算</title>
<style>
  body{{font-family:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
       margin:0;background:#f5f6f8;color:#1f2937;line-height:1.7}}
  .wrap{{max-width:860px;margin:0 auto;padding:48px 24px}}
  h1{{font-size:28px;margin:0 0 8px}}
  .sub{{color:#6b7280;margin-bottom:28px}}
  .card{{background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:20px 24px;margin:16px 0;
        box-shadow:0 1px 2px rgba(0,0,0,.04)}}
  a.btn{{display:inline-block;background:#2563eb;color:#fff;text-decoration:none;padding:10px 22px;
        border-radius:8px;margin-right:12px;font-weight:600}}
  a.ghost{{display:inline-block;border:1px solid #d1d5db;color:#374151;text-decoration:none;
        padding:10px 22px;border-radius:8px;font-weight:600;background:#fff}}
  code{{background:#eef2ff;padding:2px 6px;border-radius:4px;font-size:13px}}
  pre{{background:#0f172a;color:#e2e8f0;padding:14px 16px;border-radius:8px;overflow:auto;font-size:13px}}
  ul{{margin:8px 0}}
  .tag{{display:inline-block;background:#ecfdf5;color:#047857;border-radius:999px;padding:2px 10px;
        font-size:12px;margin-right:6px}}
</style>
</head>
<body>
<div class="wrap">
  <h1>8×8 纹样底版 · 遮盖版合版试算</h1>
  <div class="sub">FastAPI + SQLite + 子集 DP · 每次最多 14 份印单 · 目标：新制版数最少</div>
  <p>
    <a class="btn" href="/docs">打开 /docs 交互式演示（Swagger）</a>
    <a class="ghost" href="/redoc">ReDoc 文档</a>
    <a class="ghost" href="/openapi.json">OpenAPI JSON</a>
  </p>
  <div class="card">
    <strong>演示路径</strong>
    <ul>
      <li>在 <code>POST /api/trials</code> 点 “Try it out”，请求体已预填 7 份印单的合版场景，Execute 后可见 <b>new_plate_count = 2</b>，D1 复用预置旧版 <code>B0001</code>。</li>
      <li>用 <code>POST /api/trials/{{trial_id}}/new-plates/1/register</code> 把建议的第 1 张新版登记入账。</li>
      <li>调用 <code>POST /api/trials/{{trial_id}}/recompute</code>：新制版数降为 1，对应印单改用刚入账的版（旧版替代新做）。</li>
      <li>再登记第 1 张新版并重算：<code>new_plate_count = 0</code>，全部印单都走旧版。</li>
    </ul>
  </div>
  <div class="card">
    <strong>命令行一键演示</strong>
    <pre>python scripts/demo_flow.py http://127.0.0.1:8000</pre>
    或本地全新库启动：<code>SEED_DEMO=1 .venv/bin/python -m uvicorn app.main:app --port 8000</code>
  </div>
  <div class="card">
    <span class="tag">同格必遮+必留 → 422 退回</span>
    <span class="tag">旧版遮法只读不改</span>
    <span class="tag">重算只取当前已入账旧版</span>
  </div>
</div>
</body>
</html>
"""


def _orders_from_payload(payload_orders: list[Any]) -> list[Order]:
    orders: list[Order] = []
    for i, raw in enumerate(payload_orders):
        # raw 为已通过 Pydantic 校验的 OrderIn（或 dict）；这里统一取属性/键。
        get = (lambda k: getattr(raw, k, None)) if not isinstance(raw, dict) else (lambda k: raw.get(k))
        ref = get("ref") or f"订单{i + 1:02d}"
        name = get("name") or ""
        mask_codes = get("must_mask") or []
        keep_codes = get("must_keep") or []
        orders.append(
            Order(
                index=i,
                ref=str(ref),
                name=str(name or ""),
                must_mask=frozenset(parse_cell(c) for c in mask_codes),
                must_keep=frozenset(parse_cell(c) for c in keep_codes),
            )
        )
    return orders


def _plates_from_store(store: Store) -> list[Plate]:
    return [
        Plate(id=p.id, code=p.code, mask=frozenset(p.mask), note=p.note)
        for p in store.list_plates()
    ]


def _trial_out(record: Any, note: str | None) -> TrialOut:
    result = record.result
    return TrialOut(
        trial_id=record.id,
        parent_trial_id=record.parent_trial_id,
        created_at=record.created_at,
        note=note,
        order_count=record.order_count,
        **result,
    )


def create_app(db_path: str | Path | None = None, seed_demo: bool | None = None) -> FastAPI:
    """应用工厂。``db_path`` 供测试注入临时 SQLite；默认取环境变量或项目 data/。"""
    if db_path is None:
        db_path = os.environ.get("PLATE_DB_PATH") or str(DEFAULT_DB_PATH)
    if seed_demo is None:
        seed_demo = os.environ.get("SEED_DEMO", "").strip().lower() in {"1", "true", "yes", "on"}

    app = FastAPI(
        title="8×8 遮盖版合版试算服务",
        version=__version__,
        description=(
            "面向印花工坊的合版试算：一次最多 14 份印单，每份圈出必遮/必留格；"
            "同格既遮又留退回本次试算。SQLite 留存已制遮盖版，试算只读旧版；"
            "用子集 DP 返回**新制版数最少**的排法，并支持试算途中登记新制好的版后重算，"
            "演示“用旧版替代新做”。坐标约定 A1–H8（列 A–H、行 1–8）。"
        ),
        tags_metadata=API_TAGS,
    )
    store = Store(db_path)
    app.state.store = store

    if seed_demo:
        existing_codes = {p.code for p in store.list_plates()}
        for spec in SEED_PLATES:
            if spec["code"] not in existing_codes:
                store.create_plate(
                    spec["mask"],
                    code=spec["code"],
                    note=spec["note"],
                )

    # ---------- 异常处理 ----------

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail
        if isinstance(detail, dict) and "error" in detail:
            content = detail
        else:
            content = {"error": {"code": "HTTP_ERROR", "message": str(detail)}}
        return JSONResponse(status_code=exc.status_code, content=content)

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = []
        for err in exc.errors():
            msg = err.get("msg", "")
            if msg.startswith("Value error, "):
                msg = msg[len("Value error, ") :]
            errors.append(
                {
                    "loc": [str(x) for x in err.get("loc", [])],
                    "msg": msg,
                    "type": err.get("type", "value_error"),
                }
            )
        messages = [e["msg"] for e in errors if e["msg"]]
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "TRIAL_VALIDATION_FAILED",
                    "message": "试算请求未通过校验：" + "；".join(messages[:3]),
                    "details": errors,
                }
            },
        )

    @app.exception_handler(PlateCodeConflict)
    async def _plate_code_conflict_handler(request: Request, exc: PlateCodeConflict) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"error": {"code": "PLATE_CODE_CONFLICT", "message": str(exc)}},
        )

    # ---------- 元信息 ----------

    @app.get("/", include_in_schema=False)
    def landing() -> HTMLResponse:
        return HTMLResponse(_LANDING_HTML.format())

    @app.get("/api/health", tags=["meta"], response_model=None)
    def health(request: Request) -> dict[str, Any]:
        store: Store = request.app.state.store
        return {
            "status": "ok",
            "service": "mask-plate-combinator",
            "version": __version__,
            "grid_size": GRID_SIZE,
            "cell_count": CELL_COUNT,
            "max_orders_per_trial": MAX_ORDERS,
            "plate_count": len(store.list_plates()),
            "trial_count": len(store.list_trials(limit=10000)),
        }

    # ---------- 遮盖版台账 ----------

    @app.get("/api/plates", tags=["plate"], response_model=list[PlateOut], summary="列出全部已入账遮盖版")
    def list_plates(request: Request) -> list[PlateOut]:
        store: Store = request.app.state.store
        return [
            PlateOut(
                id=p.id,
                code=p.code,
                mask_cells=cell_codes(p.mask),
                note=p.note,
                source_trial_id=p.source_trial_id,
                created_at=p.created_at,
            )
            for p in store.list_plates()
        ]

    @app.post(
        "/api/plates",
        tags=["plate"],
        response_model=PlateOut,
        status_code=201,
        summary="登记一张车间已制好的遮盖版",
    )
    def register_plate(body: PlateCreate, request: Request) -> PlateOut:
        store: Store = request.app.state.store
        record = store.create_plate(
            body.mask,
            code=body.code,
            note=body.note or "",
        )
        return PlateOut(
            id=record.id,
            code=record.code,
            mask_cells=record.cells,
            note=record.note,
            source_trial_id=record.source_trial_id,
            created_at=record.created_at,
        )

    @app.get(
        "/api/plates/{plate_id}",
        tags=["plate"],
        response_model=PlateOut,
        summary="查询单张遮盖版",
    )
    def get_plate(plate_id: int, request: Request) -> PlateOut:
        store: Store = request.app.state.store
        record = store.get_plate(plate_id)
        if record is None:
            raise StarletteHTTPException(
                status_code=404, detail={"error": {"code": "PLATE_NOT_FOUND", "message": f"版 #{plate_id} 不存在"}}
            )
        return PlateOut(
            id=record.id,
            code=record.code,
            mask_cells=record.cells,
            note=record.note,
            source_trial_id=record.source_trial_id,
            created_at=record.created_at,
        )

    # ---------- 试算 ----------

    def _run_trial(store: Store, payload: dict, note: str | None, parent_id: int | None) -> TrialOut:
        orders = _orders_from_payload(payload["orders"])
        plates = _plates_from_store(store)  # 每次取数都读当前已入账旧版
        plan = build_plan(orders, plates)
        record = store.create_trial(
            payload=payload,
            result=plan,
            new_plate_count=plan["new_plate_count"],
            parent_trial_id=parent_id,
        )
        return _trial_out(record, note)

    @app.post(
        "/api/trials",
        tags=["trial"],
        response_model=TrialOut,
        status_code=201,
        summary="提交一次合版试算（1–14 份印单）",
    )
    def create_trial(body: TrialCreate, request: Request) -> TrialOut:
        store: Store = request.app.state.store
        payload = body.model_dump(mode="json")
        return _run_trial(store, payload, body.note, parent_id=None)

    @app.get(
        "/api/trials",
        tags=["trial"],
        response_model=list[TrialSummaryOut],
        summary="列出历次试算（新→旧）",
    )
    def list_trials(request: Request) -> list[TrialSummaryOut]:
        store: Store = request.app.state.store
        return [
            TrialSummaryOut(
                trial_id=t.id,
                parent_trial_id=t.parent_trial_id,
                created_at=t.created_at,
                order_count=t.order_count,
                new_plate_count=t.new_plate_count,
                summary=t.result.get("summary") if isinstance(t.result, dict) else None,
            )
            for t in store.list_trials()
        ]

    @app.get(
        "/api/trials/{trial_id}",
        tags=["trial"],
        response_model=TrialOut,
        summary="查看某次试算的完整排法",
    )
    def get_trial(trial_id: int, request: Request) -> TrialOut:
        store: Store = request.app.state.store
        record = store.get_trial(trial_id)
        if record is None:
            raise StarletteHTTPException(
                status_code=404,
                detail={"error": {"code": "TRIAL_NOT_FOUND", "message": f"试算 #{trial_id} 不存在"}},
            )
        note = record.payload.get("note") if isinstance(record.payload, dict) else None
        return _trial_out(record, note)

    @app.post(
        "/api/trials/{trial_id}/recompute",
        tags=["trial"],
        response_model=TrialOut,
        status_code=201,
        summary="用当前已入账旧版重算同一批印单（试算途中登记新版后调用）",
    )
    def recompute_trial(trial_id: int, request: Request) -> TrialOut:
        store: Store = request.app.state.store
        record = store.get_trial(trial_id)
        if record is None:
            raise StarletteHTTPException(
                status_code=404,
                detail={"error": {"code": "TRIAL_NOT_FOUND", "message": f"试算 #{trial_id} 不存在，无法重算"}},
            )
        payload = record.payload
        if not isinstance(payload, dict) or "orders" not in payload:
            raise StarletteHTTPException(
                status_code=500,
                detail={"error": {"code": "TRIAL_PAYLOAD_BROKEN", "message": "历史试算载荷无法解析"}},
            )
        note = payload.get("note")
        return _run_trial(store, payload, note, parent_id=trial_id)

    @app.post(
        "/api/trials/{trial_id}/new-plates/{slot}/register",
        tags=["plate", "trial"],
        response_model=PlateOut,
        status_code=201,
        summary="把某次试算建议的第 slot 张新制版登记为已制旧版",
    )
    def register_suggested_plate(
        trial_id: int,
        slot: int,
        request: Request,
        body: RegisterSlotBody | None = None,
    ) -> PlateOut:
        store: Store = request.app.state.store
        record = store.get_trial(trial_id)
        if record is None:
            raise StarletteHTTPException(
                status_code=404,
                detail={"error": {"code": "TRIAL_NOT_FOUND", "message": f"试算 #{trial_id} 不存在"}},
            )
        new_plates = record.result.get("new_plates", []) if isinstance(record.result, dict) else []
        target = next((p for p in new_plates if p.get("no") == slot), None)
        if target is None:
            raise StarletteHTTPException(
                status_code=404,
                detail={
                    "error": {
                        "code": "NEW_PLATE_SLOT_NOT_FOUND",
                        "message": f"试算 #{trial_id} 没有第 {slot} 张新制版（本次方案共 {len(new_plates)} 张）",
                    }
                },
            )
        body = body or RegisterSlotBody()
        plate_record = store.create_plate(
            target["mask_cells"],
            code=body.code,
            note=body.note or f"由试算 #{trial_id} 建议的新制版 #{slot} 制好入账",
            source_trial_id=trial_id,
        )
        return PlateOut(
            id=plate_record.id,
            code=plate_record.code,
            mask_cells=plate_record.cells,
            note=plate_record.note,
            source_trial_id=plate_record.source_trial_id,
            created_at=plate_record.created_at,
        )

    return app


# uvicorn app.main:app
app = create_app()


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), reload=False)
