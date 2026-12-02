#!/usr/bin/env python3
"""合版试算端到端演示脚本（纯标准库，无需安装依赖）。

用法::

    python scripts/demo_flow.py [BASE_URL]

默认 BASE_URL=http://127.0.0.1:8000 （即 Docker Compose 映射的端口）。

演示内容：
  1. 健康检查与旧版台账；
  2. 提交 7 份印单的标准合版场景，打印每份印单的旧版号/新制版遮格；
  3. 逐张把试算建议的新制版登记入账，并重算，展示“旧版替代新做”：
     新制版数 2 -> 1 -> 0；
  4. 退回场景：同格必遮+必留、超过 14 单、非法格坐标均返回 422；
  5. 拉取版台账与试算历史，确认 SQLite 留存。

注意：完整的 2->1->0 叙事需要干净的演示库（Compose 首次启动即干净；
重复演示可 ``docker compose down -v`` 清卷后重启）。若库中已存在演示版，
脚本会直接展示“全部走旧版”的结果并继续完成校验演示。
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.demo_data import (  # noqa: E402
    CONFLICT_TRIAL_PAYLOAD,
    DEMO_TRIAL_PAYLOAD,
    SEED_PLATES,
    TOO_MANY_ORDERS_PAYLOAD,
)

BASE_URL = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else os.environ.get(
    "BASE_URL", "http://127.0.0.1:8000"
)
TIMEOUT = 15
failures: list[str] = []


def call(method: str, path: str, body: object | None = None) -> tuple[int, object]:
    url = f"{BASE_URL}{path}"
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return exc.code, {"raw": raw}


def section(title: str) -> None:
    print("\n" + "=" * 72)
    print(f"  {title}")
    print("=" * 72)


def check(condition: bool, label: str) -> None:
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {label}")
    if not condition:
        failures.append(label)


def print_plan(plan: dict, title: str) -> None:
    print(f"\n-- {title} --")
    print(
        f"试算 #{plan.get('trial_id')}（父试算 {plan.get('parent_trial_id')}）："
        f"新制版 {plan.get('new_plate_count')} 张；"
        f"旧版承接 {plan.get('old_plate_served_count')} 单；"
        f"直印 {plan.get('direct_count')} 单；库内旧版 {plan.get('existing_plate_count')} 张"
    )
    print(f"结论：{plan.get('summary')}")
    print("\n每份印单的排法：")
    for a in plan.get("assignments", []):
        if a["mode"] == "old":
            extra = f"；兼容旧版候选 {', '.join(a.get('compatible_plate_codes', []))}"
            print(
                f"  {a['order_ref']:>3} [{a['mode']}] -> 旧版 {a['plate_code']}"
                f"  遮格 {','.join(a['mask_cells'])}{extra}"
            )
        elif a["mode"] == "new":
            print(
                f"  {a['order_ref']:>3} [{a['mode']}] -> 新制版 #{a['new_plate_no']}"
                f"  遮格 {','.join(a['mask_cells'])}"
            )
        else:
            print(f"  {a['order_ref']:>3} [{a['mode']}] -> 无需遮盖版（直印）")
    if plan.get("new_plates"):
        print("\n本次新制版明细：")
        for p in plan["new_plates"]:
            refs = ", ".join(o["order_ref"] or f"#{o['order_index']+1}" for o in p["orders"])
            print(f"  新版 #{p['no']}：{p['mask_cell_count']} 格 [{', '.join(p['mask_cells'])}]  接单：{refs}")
    if plan.get("old_plates_used"):
        print("\n用到的旧版：")
        for p in plan["old_plates_used"]:
            refs = ", ".join(o["order_ref"] or f"#{o['order_index']+1}" for o in p["serves"])
            print(f"  {p['code']}（id={p['plate_id']}）：[{', '.join(p['mask_cells'])}]  接单：{refs}")


def main() -> int:
    print(f"演示目标：{BASE_URL}")

    status, health = call("GET", "/api/health")
    check(status == 200 and health.get("status") == "ok", f"健康检查 200（实际 {status}）")
    if status != 200:
        print("服务不可用，请先启动：docker compose up --build 或运行 scripts/demo.sh")
        return 2
    print(f"健康信息：{json.dumps(health, ensure_ascii=False)}")

    section("步骤 0：确保演示旧版 B0001/B0002 已入账（种子）")
    status, plates = call("GET", "/api/plates")
    codes = {p["code"] for p in plates if isinstance(p, dict)}
    print(f"当前台账版号：{sorted(codes)}")
    for seed in SEED_PLATES:
        if seed["code"] not in codes:
            st, body = call("POST", "/api/plates", {"code": seed["code"], "mask": seed["mask"], "note": seed["note"]})
            print(f"登记种子旧版 {seed['code']} -> HTTP {st} {body.get('code') or body.get('mask_cells') or ''}")
            check(st in (201, 409), f"种子旧版 {seed['code']} 入账（HTTP {st}）")
        else:
            check(True, f"种子旧版 {seed['code']} 已存在")

    section("步骤 1：提交 7 份印单合版试算（请求体已在 /docs 预填同一载荷）")
    status, plan0 = call("POST", "/api/trials", DEMO_TRIAL_PAYLOAD)
    check(status == 201, f"首次试算创建成功（HTTP {status}）")
    if status != 201:
        print(json.dumps(plan0, ensure_ascii=False, indent=2))
        return 1
    print_plan(plan0, "首次试算（取数时刻的旧版）")
    check(plan0["new_plate_count"] == 2 or plan0["new_plate_count"] == 0,
          f"首次新制版数为 2（干净库）或 0（库中已有演示版），实际 {plan0['new_plate_count']}")
    d1 = next((a for a in plan0["assignments"] if a["order_ref"] == "D1"), None)
    if plan0["new_plate_count"] == 2:
        check(d1 is not None and d1["mode"] == "old" and d1["plate_code"] == "B0001",
              "D1 的必遮格与预置旧版 B0001 完全一致，首次试算即复用旧版")

    section("步骤 2：试算途中逐张登记建议新版 -> 重算，旧版替代新做")
    plan = plan0
    step = 0
    while plan.get("new_plate_count", 0) > 0 and step < 5:
        step += 1
        slot = plan["new_plates"][0]["no"]
        before = plan["new_plate_count"]
        print(f"\n[第 {step} 轮] 把试算 #{plan['trial_id']} 建议的新制版 #{slot} 登记为已制版 …")
        st, plate = call("POST", f"/api/trials/{plan['trial_id']}/new-plates/{slot}/register", {})
        check(st == 201, f"建议新版 #{slot} 登记入账（HTTP {st}，版号 {plate.get('code')}）")
        print(f"  入账版：{plate.get('code')} 遮格 [{', '.join(plate.get('mask_cells', []))}]")

        st, plan = call("POST", f"/api/trials/{plan['trial_id']}/recompute", {})
        check(st == 201, f"重算成功（HTTP {st}）")
        after = plan["new_plate_count"]
        print_plan(plan, f"第 {step} 次重算（现在该版已是旧版）")
        check(after == before - 1, f"新制版数 {before} -> {after}（恰好减少 1）")
        check(
            any(a["mode"] == "old" and a.get("plate_code") == plate.get("code") for a in plan["assignments"]),
            f"重算后有印单改用刚入账的旧版 {plate.get('code')}",
        )

    check(plan["new_plate_count"] == 0, f"最终新制版数为 0，实际 {plan['new_plate_count']}")
    check(all(a["mode"] in ("old", "direct") for a in plan["assignments"]),
          "最终每份印单都使用旧版或直印，不再需要新制版")

    section("步骤 3：退回类校验（不应产生试算记录）")
    st, body = call("POST", "/api/trials", CONFLICT_TRIAL_PAYLOAD)
    text = json.dumps(body, ensure_ascii=False)
    check(st == 422 and "既必遮又必留" in text, f"同格必遮+必留被退回（HTTP {st}）")
    print(f"  响应：{text[:300]}")

    st, body = call("POST", "/api/trials", TOO_MANY_ORDERS_PAYLOAD)
    check(st == 422, f"15 份印单超过上限 14 被拒绝（HTTP {st}）")

    bad_cell = {"orders": [{"ref": "BAD", "must_mask": ["Z9"], "must_keep": []}]}
    st, body = call("POST", "/api/trials", bad_cell)
    check(st == 422, f"非法格坐标 Z9 被拒绝（HTTP {st}）")

    st, body = call("POST", "/api/plates", {"mask": ["A1"], "code": "B0001"})
    check(st == 409, f"重复版号 B0001 返回 409（HTTP {st}）")

    section("步骤 4：SQLite 留存核对")
    st, plates = call("GET", "/api/plates")
    check(st == 200 and len(plates) >= 2, f"版台账共 {len(plates)} 张（GET /api/plates）")
    for p in plates:
        print(f"  {p['code']:>7}  id={p['id']:<3}  [{', '.join(p['mask_cells'])}]  {p.get('note', '')}")
    st, trials = call("GET", "/api/trials")
    check(st == 200 and len(trials) >= 2, f"试算历史共 {len(trials)} 条（GET /api/trials）")
    for t in trials[:6]:
        print(f"  trial #{t['trial_id']} parent={t['parent_trial_id']} "
              f"orders={t['order_count']} new={t['new_plate_count']} @ {t['created_at']}")

    section("演示结论")
    if failures:
        print(f"存在 {len(failures)} 项失败：")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("全部演示断言通过。可打开 /docs 手动复现，或用 docker compose 重新起干净卷再看 2->1->0。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
