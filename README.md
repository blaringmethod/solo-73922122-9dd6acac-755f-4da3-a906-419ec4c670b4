# 8×8 纹样底版 · 遮盖版合版试算服务

用 FastAPI 做的印花工坊合版试算：一次最多交 **14 份印单**，每份圈出**必遮格**与
**必留格**（8×8 共 64 格，坐标 `A1`–`H8`），其余格不限。同一格在同一份印单里既必遮
又必留时，**整次试算退回（HTTP 422，不落库）**。

每张遮盖版可接多单：版的遮格集合 `S` 接印单 `i`（必遮 `M_i`、必留 `K_i`）当且仅当

```
M_i ⊆ S  且  S ∩ K_i = ∅
```

SQLite 留存已制好的遮盖版；**试算对旧版遮法只读不改**。求解器返回**新制版数最少**
的排法，逐单列出所用旧版号或新制版遮格。试算途中登记制好的版后可重算，每次只取
调用时刻已入账的旧版，从而演示“用旧版替代新做”。

---

## 1. 快速开始（Docker Compose，交付推荐路径）

```bash
docker compose up --build
# 服务就绪后打开交互文档：
#   http://localhost:8000/docs
# 一键端到端演示（另开终端）：
python scripts/demo_flow.py http://127.0.0.1:8000
```

- Compose 把 SQLite 放在命名卷 `mask_plate_data`（容器内 `/app/data/plates.db`），
  容器重建后版台账与试算历史仍在；`SEED_DEMO=1` 首次启动自动预置两张演示旧版
  `B0001`（左上 2×2）、`B0002`（右下 2×2）。
- 想完整观看干净的 `新制版 2 → 1 → 0` 叙事：`docker compose down -v` 清卷后重新
  `up --build`，再跑演示脚本。
- 镜像内健康检查访问 `/api/health`；服务监听 `0.0.0.0:8000`。

> 本仓库的构建/自测沙箱内没有 Docker CLI 与 daemon（无 `/var/run/docker.sock`），
> 因此 Compose 栈未能在沙箱内实际启动；已用与容器相同的启动命令
> `python -m uvicorn app.main:app` 在本地 venv 中完成真实 HTTP 实测（见第 6 节），
> `docker-compose.yml` 已通过 YAML 解析与字段核对。在带 Docker 的交付环境执行上述
> 命令即可。

## 2. 本地开发运行（不用 Docker）

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
PLATE_DB_PATH=./data/plates.db SEED_DEMO=1 \
  .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# 另一个终端：
.venv/bin/python scripts/demo_flow.py http://127.0.0.1:8000
# 或直接用脚本（自动建临时库、起停服务）：
bash scripts/demo.sh
```

测试与静态检查：

```bash
.venv/bin/python -m pytest          # 107 个用例
.venv/bin/python -m pyflakes app tests scripts
```

## 3. 在 /docs 里手动演示

1. 打开 <http://localhost:8000/docs>，展开 `POST /api/trials` → **Try it out**。
   请求体已预填 7 份印单的标准合版场景（`TrialCreate.example`），直接 Execute：
   - 返回 `new_plate_count = 2`；
   - `D1` 的必遮格正好等于预置旧版 `B0001` 的遮法 → `assignments` 中
     `D1.mode = "old", plate_code = "B0001"`；
   - `D2–D4` 合做新制版 #1（遮格 `A3..E3`），`D5–D7` 合做新制版 #2
     （遮格 `F6..H7`）；两组因 `C3/D3/E3` 存在“此单必遮、彼单必留”而不能合并。
2. 用返回的 `trial_id` 调
   `POST /api/trials/{trial_id}/new-plates/1/register`（body 填 `{}`），
   把建议的第 1 张新版登记为已制版（自动编号 `B0003`）。
3. 调 `POST /api/trials/{trial_id}/recompute`：新制版数 **2 → 1**，
   `D2/D3/D4` 改用刚入账的 `B0003`。
4. 对新试算（返回里的新 `trial_id`）再登记其 `new_plates[0].no` 并重算：
   新制版数 **1 → 0**，7 份单全部由 `B0001/B0003/B0004` 承接。
5. 也可直接 `POST /api/plates` 登记任意实际制好的版（`{ "mask": ["A1", ...], "code": "B0009" }`），
   之后任何重算/新试算都会把它当旧版。**版号规则**：
   - 不传 `code` 走自动领号：从原本要发的 B 系列号（`B0001`、`B0002` …，与自增 rowid
     同语义）起，取**第一个未被占用**的号；手填过的靠后版号（如 `B0005`）只会被顺延
     跳过（`B0003`、`B0004`、`B0006`…），不会再把自动领号卡死在 409。
   - 传入已存在的 `code` 仍返回 409：整笔事务回滚，台账不留新记录，也不消耗自动号序列。
   - 并发登记同一个号时，SQLite 写锁串行化：先入账者得号；后办的自动登记顺延选下一个
     空闲号，后办的手填登记退回 409。
   - 登记回执即 `PlateOut`：含实发 `code`（版号）、`id` 与完整 `mask_cells`（遮格）；
     重算只取调用时刻已入账的版，选中该版时版号与遮格与回执完全一致。

退回演示：把某单的 `must_mask` 与 `must_keep` 写成同一格（如都含 `B2`）→ 422；
`orders` 给 15 份 → 422；坐标写 `Z9` → 422；重复版号 → 409。

## 4. API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查、版/试算计数 |
| GET | `/api/plates` | 全部已入账遮盖版（含完整遮格） |
| POST | `/api/plates` | 登记车间新制好的版（`mask` 坐标列表，可选 `code/note`）；不传 `code` 自动领第一个空闲 B 系列号，占用号顺延 |
| GET | `/api/plates/{id}` | 查询单张版 |
| POST | `/api/trials` | 提交试算（1–14 单），即时求解并留档 |
| GET | `/api/trials` | 试算历史（新→旧，含父试算链） |
| GET | `/api/trials/{id}` | 某次试算的完整排法（历史方案不被重算改写） |
| POST | `/api/trials/{id}/recompute` | 用**当前**已入账旧版重算同一批单，生成新试算（`parent_trial_id` 指回） |
| POST | `/api/trials/{id}/new-plates/{slot}/register` | 把该方案建议的第 `slot` 张新版登记入账 |

坐标入参兼容三种写法：`"A1"`（推荐，大小写均可）、`0–63` 整数索引、`[row, col]`
（0 基）；响应统一输出行主序的 `A1–H8` 坐标。

### 排法响应关键字段

```json
{
  "trial_id": 1, "new_plate_count": 2,
  "old_plate_served_count": 1, "direct_count": 0,
  "assignments": [
    {"order_ref": "D1", "mode": "old", "plate_code": "B0001",
     "mask_cells": ["A1", "B1", "A2", "B2"],
     "compatible_plate_codes": ["B0001"]},
    {"order_ref": "D2", "mode": "new", "new_plate_no": 1,
     "mask_cells": ["A3", "B3", "C3", "D3", "E3"]}
  ],
  "new_plates": [{"no": 1, "mask_cells": ["A3","B3","C3","D3","E3"], "orders": [...]}],
  "old_plates_used": [{"code": "B0001", "mask_cells": [...], "serves": [...]}]
}
```

`mode` 取值：`old`（复用已入账旧版）、`new`（使用本次方案的新制版）、
`direct`（该单无必遮格，无需遮盖版，直接用底版）。

## 5. 实现内容与算法

```
app/
  grid.py        8×8 坐标解析/序列化（A1–H8 ↔ 0..63 行主序索引、位掩码）
  schemas.py     Pydantic v2 模型：入参校验、同单必遮/必留冲突退回、/docs 示例与响应模型
  solver.py      核心求解：旧版兼容判定 + 子集 DP 最少分组
  storage.py     SQLite（plates / trials 两表），短连接、WAL、只追加；单写事务内自动选号，手填冲突 409
  demo_data.py   /docs 与演示脚本共用的 7 单场景与两张种子旧版
  main.py        FastAPI 应用工厂、全部路由、统一 422/404/409 错误信封、中文首页
tests/           grid 单测、solver 单测（含 60 组随机实例与独立暴力分区对拍）、API 全流程
scripts/demo_flow.py  纯标准库端到端演示（断言 2→1→0 与各类退回）
scripts/demo.sh       本地全新临时库一键起停演示
Dockerfile / docker-compose.yml / .dockerignore / requirements*.txt / pyproject.toml
```

**最优性论证**

1. 旧版可无限承接多单且无容量约束。一份单只要存在任一兼容旧版，零新增成本即可
   出清；把它从“待分组集合”中移除不会让剩余单子的最少可行分组数增加（可行组的
   任意子集仍可行）。因此所有有兼容旧版的单全部走旧版是全局最优的，推荐旧版按
   “额外多遮格最少 → 遮法更小 → id 更小”确定性选择，并返回全部兼容版号供核对。
2. 剩余 `m ≤ 14` 份单做子集 DP：预处理每个子集的必遮/必留并集与可行性
   `(∪M) ∩ (∪K) = ∅`；`dp[mask]` 以 `(组数, 新版遮格总数)` 为字典序代价，枚举
   未分配子集作为下一张版，复杂度 `O(3^m)`（14 单约 480 万次），重建分组。
   同组数下取遮格总数更小的方案，省料且结果确定。
3. 新制版遮格取组内必遮并集（最小遮法）：多遮无益，且可能碰到组内必留格。
4. 持久化层对 `plates` 只有 `INSERT/SELECT`，没有任何更新遮格的路径；每次试算与
   重算都新开 SQLite 连接读取当前台账，满足“试算不改旧版、只用取数时已入账旧版、
   途中可登记新版”。
5. **版号分配（修复后）**：登记在单个 `BEGIN IMMEDIATE` 写事务内完成，写锁把并发
   请求串行化。手填 `code` 与现有版号冲突时整笔回滚并返回 409——无残留行、自增序列
   不前进（即不消耗自动号）；不传 `code` 时，从“原本要发的 B 系列号”
   （`max(sqlite_sequence.seq+1, 现存最大 rowid+1)`，与旧实现的候选起点同语义）起，
   扫描台账取第一个未被占用的号，因此手填的靠后版号只会被顺延跳过。旧实现“先插
   `__pending_` 占位行再 UPDATE 正式版号”的两段式写法已移除（这是撞号后 rowid 被
   永久卡在同一号、重启也无法恢复的根因）；启动时会顺手清理历史上可能残留的
   `__pending_` 孤儿行，已被旧实现卡死的库打开即自愈。

## 6. 实测结果（本次交付前在沙箱内执行）

- `python -m pytest`：**107 passed**（原 93 个用例全绿，新增 14 个：
  `tests/test_numbering.py` 10 个、`tests/test_concurrency.py` 4 个）。覆盖坐标校验、
  标准场景、边界、60 个随机小实例与独立暴力枚举的最优值对拍、API 校验/404/409、
  完整 2→1→0 流程、跨“进程重启”SQLite 持久化、种子幂等，以及本次修复的编号规则与
  并发抢号不变量。
- `pyflakes app tests scripts`：无告警；`compileall` 通过；`docker-compose.yml`
  YAML 解析与关键字段核对通过。
- **编号修复专项（真实 uvicorn + HTTP，临时库）**：
  - 手填靠后版号 `B0005` 后连续自动登记：依次发 `B0002/B0003/B0004/B0006/B0007/B0008`，
    正确跨过占用号，两条登记入口均不再出现 409（修复前同一位置持续 409、重启无效，
    已先在旧代码上复现）。
  - 手填撞号 `B0005` → 409，且登记前后 `GET /api/plates` 台账完全一致（无新记录、
    无 `__pending_` 占位行）；随后自动登记仍正常顺延。
  - 模拟旧实现卡死现场（`sqlite_sequence.seq=4`、最大 rowid=5 且 `B0005` 被手填、
    残留 `__pending_` 行）：用新代码打开后占位行被清理，自动登记恢复并发出
    `B0006/B0007`，既有版号与版 ID 原样保留。
  - 按试算建议登记的回执含实发版号与遮格；重算后选中该版时 `plate_code` 与
    `mask_cells` 与回执完全一致；建议入口手填撞号同样 409 且不留记录。
  - 并发：手填与自动同时争同一号跑 10 轮（两种先后时序均出现）——先入账者得号，
    后办的自动登记顺延成功、后办的手填登记 409；另跑 16 路并发自动登记，
    16 个回执全部 201 且版号两两不重复。
- 真实 uvicorn（`python -m uvicorn app.main:app`，全新临时 SQLite + `SEED_DEMO=1`）
  上运行 `scripts/demo_flow.py`：**全部断言 PASS，退出码 0**，标准 `2→1→0` 叙事不变：
  - 首次试算：`new_plate_count = 2`，`D1 -> 旧版 B0001 [A1,B1,A2,B2]`；
    新版 #1 `[A3,B3,C3,D3,E3]` 接 D2/D3/D4；新版 #2 `[F6,G6,H6,F7,G7,H7]` 接 D5/D6/D7。
  - 登记新版 #1 为 `B0003` 后重算（试算 #2，parent=1）：`new_plate_count = 1`，
    D2/D3/D4 全部改走 `B0003`。
  - 登记其新版为 `B0004` 后重算（试算 #3，parent=2）：`new_plate_count = 0`，
    7 单分别由 `B0001/B0003/B0004` 承接。
  - 同格冲突 → 422（文案含“同一格既必遮又必留（B2）…本次试算退回”）；
    15 单 → 422；`Z9` → 422；重复版号 `B0001` → 409。
  - `GET /api/plates` 4 张、`GET /api/trials` 3 条父子链记录，时间戳正常。
- **原 SQLite 库兼容**：复制仓库自带的 `data/plates.db`（旧表结构、0 行）用新代码
  直接打开，健康检查正常、首发自动号仍为 `B0001`，手填/自动跨号规则生效；原始库
  文件本身保持未改动。
- 真实 HTTP 下 `GET /docs` → 200 且页面含 Swagger UI；`GET /openapi.json` →
  200，7 个路径；`TrialCreate` schema 含预填 example（7 单场景）；首页 `/` →
  200 中文导航页。
- API 测试中专门断言：试算/重算前后旧版 `B0001` 的遮格完全不变；用同一 SQLite
  文件新建 app（模拟容器重启）后台账与试算仍在。

## 7. 余项与已知边界

- **沙箱无 Docker**：本环境没有 docker CLI/daemon/socket，未能实际执行
  `docker compose up --build`；Dockerfile 依赖版本与本地已验证的环境完全一致
  （fastapi 0.115.6 / uvicorn 0.34.0 / pydantic 2.10.4），启动命令与本地实测命令同形
  （本地实测 Python 3.11，镜像内为 Python 3.12，均在 `requires-python >=3.11` 范围内）。
  交付环境若有 Docker，按第 1 节即可起栈；若构建期无法访问 PyPI，需先配置镜像源或
  预置基础镜像。
- 服务目前**无鉴权/多租户**，定位为工坊内网合版试算工具；如需对外应加认证与
  访问控制。
- SQLite 为单机库，适合单工坊低并发；登记路径用 `BEGIN IMMEDIATE` 单写事务串行化，
  已在 16 线程并发下验证版号唯一、无死锁、无 409 误伤，但未做更高压力的压测。
- 自动版号固定为 B 系列 `B` + 至少 4 位数字（超过 9999 自然加宽为 `B10000`）；手填
  版号不受命名限制（仍受 `code` 字符 pattern 约束），非 B 系列手填号不参与自动选号
  扫描，互不影响。
- 业务约定补充：若某单**没有任何必遮格**，系统判定 `mode=direct`（无需遮盖版、
  直接用底版，必留格自然全保留），不计新制版；若工坊规定“每单必须挂一张版”，
  可在提交校验中要求 `must_mask` 非空（一行 Pydantic 约束即可）。
- 旧版推荐是“任一兼容版即可”的确定性选择；接口同时返回
  `compatible_plate_codes` 全量候选，人工可在响应基础上改派（当前不提供改派
  写接口，排法以试算结果为准并留档）。
- 演示脚本的完整 `2→1→0` 叙事依赖干净演示库；重复运行前 `docker compose down -v`
  或使用新的 `PLATE_DB_PATH`。
- FastAPI 自带的 `/docs`（Swagger UI）默认从 jsDelivr CDN 加载 swagger-ui 资源；
  若车间内网完全离线，可把 `swagger-ui-dist` 静态资源放入 `app/static/` 并通过
  `get_swagger_ui_html(..., swagger_js_url=...)` 挂载本地路径，接口本身不依赖任何
  前端资源。
