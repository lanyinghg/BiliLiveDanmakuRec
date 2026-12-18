# BiliLiveDanmakuRec · 技术手册（架构 / 格式 / 功能 / 接手）

> 本文是详细技术手册：全景架构、归档格式、各页面功能、命令速查、全量文件/接口索引与接手说明。
> 基础介绍与常见问题见 [README.md](../README.md)。
> 更新日志：[UPDATE_LOG.md](./UPDATE_LOG.md)（索引）· [CHANGELOG.md](./CHANGELOG.md)（详细过程）。
> Bug 修复日志：[BUGFIX_LOG.md](./BUGFIX_LOG.md)。

---

## 目录

- [1. 全景架构](#1-全景架构) — 数据流、进程模型、**并发与锁**（改代码前必读 1.4）
- [2. 数据从哪来](#2-数据从哪来)
- [3. 归档格式（当前标准）](#3-归档格式当前标准)
- [4. 目录结构](#4-目录结构)
- [5. 功能与用法](#5-功能与用法) — 网页各页面、端点、主播名单/曾用名
- [6. 命令速查](#6-命令速查)
- [7. 变更记录](./UPDATE_LOG.md) — 已独立为更新日志
- [8. 已知限制与坑](./BUGFIX_LOG.md) — 已独立为 Bug 修复日志
- [9. 归档：已淘汰的做法](#9-归档已淘汰的做法)
- [10. 命名与目录约定](#10-命名与目录约定)
- [11. 全量文件与接口索引](#11-全量文件与接口索引)
- [12. 接手说明](#12-接手说明) — **首次部署**、起停、日常、**故障排查**、不要做的事

---

## 1. 全景架构

### 1.1 数据流

```
  ┌──────────────────────────── 采集层 ────────────────────────────┐
  │                                                                │
  │   B 站直播 WebSocket（实时弹幕流，brotli）                          │
  │                        │                                       │
  │                        ▼                                       │
  │             recorder/  controller + monitor + ws_recorder        │
  │             （按关注列表录制，写 recorder/data/ 里的 sqlite）        │
  └────────────────────────┼───────────────────────────────────────┘
                           │ 下播触发
                           ▼
                   archive_recorder.py
                   （读录制库 + 转新格式 + 自动增量索引）
                           │
                           ▼
  ┌──────────────────── 归档层  data/<uid>/<场次>/ ───────────────────┐
  │  events.parquet            事件 + 11 列场次元信息（自包含）           │
  │  records.extra.jsonl.gz    同一份数据的文本真值（可 grep / 可救）      │
  │  场次信息.json              场次元信息（与 parquet 冗余，便于人工查看）  │
  │  封面.jpg                  封面                                      │
  │  records.extra.jsonl       原件（录制端直出，攒够后移到 _archive）      │
  │  原始数据.msgpack.gz        原件（站点原包，同上）                     │
  └───────────────────────────────┬─────────────────────────────────────┘
                                  │ build_index.py
                                  ▼
  ┌──────────────────── 索引层  data/_index/ ────────────────────────┐
  │  events/channel=<uid>/year=<yyyy>/part-*.parquet   按频道+年份分区   │
  │  sessions.parquet                                  场次表           │
  │  actors/channel=<uid>.parquet                      每频道用户聚合    │
  │  danmakus.duckdb                                   视图定义（不存数据）│
  └───────────────────────────────┬─────────────────────────────────────┘
                                  │ webapp.py (DuckDB 查询)
                                  ▼
  ┌──────────────────── 展示层  web/ ──────────────────────────────────┐
  │  index.html + app.js + style.css     仿原站单页应用（hash 路由）     │
  │  #/  #/search  #/user  #/channel  #/live  #/rank  #/recorder  #/transfer │
  └────────────────────────────────────────────────────────────────────┘
```

### 1.2 单场次的文件关系

```
                      events.parquet  ──────┬──► build_index ──► 索引分区
                      20 列，自带元信息       │
                                             │
records.extra.jsonl.gz ──────────────────────┴──► 人工排查 / 重建 parquet
   文本真值，一行一条

records.extra.jsonl（原件）─── archive_originals.py ──► data/_archive/<uid>/<场次>/
原始数据.msgpack.gz（原件）──┘        保留原结构，只移动不删除
```

**为什么是两份而不是一份**：

| | parquet | jsonl.gz |
|---|---|---|
| 定位 | 查询副本（可丢弃、可重建） | 真值（人能读、能 grep、能改一行） |
| 体积 | 0.80 GB | 0.98 GB |
| 读取 | 聚合 30ms、单场 190ms | 单场 420ms |
| 损坏 | footer 坏则整文件报废 | 坏最后一行，前面全可读 |
| 重建 | 一条 SQL 从 jsonl.gz 重生成 | — |

### 1.3 进程模型

```
┌─────────────────────── recorder（录制端，独立目录） ───────────────────────┐
│                                                                        │
│  controller.py            规则：拉在播、下播判定、容量收敛、主动寻播        │
│      │ desired_state.json（期望录哪些房）                                │
│      ▼                                                                 │
│  monitor.py --worker      连接：每房一个 WS 线程，写 sqlite（WAL）        │
│      │ 下播 → subprocess archive_recorder.py --live-key X --apply       │
│      ▼                                                                 │
│  recorder/data/danmakus_local.sqlite3   录制库（热数据，可丢）      │
└────────────────────────────────────────────────────────────────────────┘

┌─────────────────── 根目录（归档端 + 站点） ──────────────────────────────┐
│  archive_recorder.py   sqlite → data/<uid>/<场次>/（含新格式）          │
│  build_index.py        归档 → _index（parquet 分区 + duckdb 视图）        │
│  webapp.py             只读：state.db（轻查询）+ _index（重查询）          │
└────────────────────────────────────────────────────────────────────────┘
```

三条铁律：

1. **录制库可以丢**，归档目录不能丢。归档完成即标记 `archived=1`，重跑幂等。
2. **parquet 可以丢**，jsonl.gz 不能丢。parquet 坏了从 jsonl.gz 一条命令重建。
3. **索引可以随时重建**，它只是 parquet 上的一个视图。重建期间查询 409 属正常。

### 1.4 并发与锁

这一节是踩过一次大坑之后定下来的规矩，改任何跟录制库/索引相关的代码前先读。

**谁可以写哪个库**

| 库 | 写者 | 读着 |
|---|---|---|
| `recorder/data/danmakus_local.sqlite3`（热库） | ① `monitor.py`（实时写事件）② `archive_recorder.py`（**只在最后**一次性写 `archived` 标记）③ 手动脚本：`recorder/backfill_gifts.py`、`recorder/fix_v2_ts.py`、网页「删除主播」——**全部走 `lib/rec_guard.py` 闸门**，有场次在录就拒绝 | 网页、私信机器人（都 `mode=ro`，索引 + 热库两边查）、归档读 events（WAL 下不挡写） |
| `data/state.db`（归档元数据） | `archive_recorder.py`、`webapp.py` 的写接口 | 网页、机器人、索引构建 |
| `data/_index/`（索引） | 只由 `build_index.py` 写 | `webapp.py`（DuckDB 只读） |
| `data/<uid>/<场次>/`（归档文件） | `archive_recorder.py`（原子写：先 `.part` 再 `os.replace`） | `build_index.py`、网页 |

**归档不删事件，所以录制库要有保留期**

`archive_recorder.py` 只在 `sessions.archived` 上打个 1，**事件本体一直留在 sqlite 里**——
留着是为了 `data/` 那份副本坏了还能重写。代价是它只增不减：2026-12-02 开始录制，
到 12-09 已经 909 万行 / 1.56 GB，其中 873 万行在 `data/` 里都有副本。

`Store.prune_archived_events(keep_days)` 按天清一遍：只删 `events`，
`sessions` 行保留（归档的容差判断看 `event_count` 列）、`gift_records` 保留（网页盲盒读它）。
清理过的场次写 `pruned_at`，`archive_recorder.py` 见到就跳过——**没有标记的话，
「event_count 还在、实际 0 行」会被判成「录制库更多」，重写时把好副本覆盖成空目录**。

worker 每 6 小时跑一次，天数由 `prune_days` 控制（默认 5）。分块删（200 场一块），
块之间 sleep 50ms，避开长事务。

**SQLite 的锁只有一个规矩：别开长事务**

WAL 模式下允许多读一写，但**一个未提交的写事务会独占整个库**，其他人写就是
`database is locked`。归档早期就栽在这：`rw.execute("UPDATE ... archived=1")` 写在
1500 场的循环里、`commit()` 放在循环外，等于整个归档期间都在锁库；进程再一卡，
锁了 6 小时，那 6 小时的弹幕全丢（CHANGELOG 0.7.19）。

现在的写法：

```python
marks = []                       # 循环里只收集
for ...: marks.append((live_id, len(ev), live_key))
rw.executemany("UPDATE ...", marks)   # 最后一次性
rw.commit()                      # 锁窗口：毫秒
```

**三道兜底，保证「锁住也不丢」**

```
写库失败 → 内存缓冲（3000 条/房间）
        → 装不下 → recorder/data/_spill/<live_key>.jsonl（flush + fsync）
        → 库恢复 → 每次写前回灌 2000 条（指纹去重，不会翻倍）
        → 超过 2GB 才真的丢，并明确打日志
```

配套：`close_session` 失败进 `_pending_close` 每 30 秒补；启动补归档延迟 60 秒
（等 controller 把还在播的房间重新下发，避免误标）。

**两把进程锁**

| 锁文件 | 谁抢 | 抢不到怎么办 |
|---|---|---|
| `data/.archive.lock` | `archive_recorder.py --apply` | 排队等 5 分钟，超时退出（监控的 10 分钟兜底会补）；锁 15 分钟没心跳判定卡死，强制接管 |
| `data/_index/.build.lock` | `build_index.py` | 立即退出并提示「已有另一个索引进程在跑」 |

索引自动触发走「错峰」：归档完成后若距上次索引不足 10 分钟，起一个
`build_index --delay 剩余秒数` 的后台进程（`.autoindex_pending` 保证只排一个）。

**四条不变量**（改代码时请守住）

1. 归档、重建索引随便跑，都不会让录制端长时间拿不到写锁
2. 就算被锁，弹幕也不丢（内存 → 落盘 → 回灌）
3. 归档标记写失败不影响网页正确性（合并去重用 `liveId` 兜底）
4. 手动脚本在录制中跑会被拦住

---

## 2. 数据从哪来

**当前**只有两种来源：

| 来源 | 工具 | 产物 | 覆盖内容 |
|---|---|---|---|
| 录制端实时 | `recorder/` | sqlite → `records.extra.jsonl` | 关注列表里所有在播场次 |
| 录播姬 XML | `import_recorder.py` | `records.extra.jsonl` | 第三方录制器补录（可选） |

**历史来源**（只影响存量数据，工具已停用）：站点 `/full` 下载的 `原始数据.msgpack.gz`、
原版客户端 outbox。存量原件仍然读得动，见 §9.1 / §9.2。

**关键**：同一场可能同时有 msgpack 和 jsonl，二者往往**互补而非包含**
（时间戳来源不同，内容不重叠）。合并规则见 §3.4。

---

## 3. 归档格式（当前标准）

### 3.1 events.parquet —— 20 列

| 组 | 列 | 类型 | 说明 |
|---|---|---|---|
| 事件 | `ts` | BIGINT | 服务器时间，**毫秒** |
| | `type` | SMALLINT | 0 弹幕 / 1 礼物 / 2 舰长 / 3 SC / 4 进场 / 5 表情 / 7 暂停 / 8 继续 / 11 录制开始 / 12 中断 |
| | `uid` | BIGINT | 发送者 UID |
| | `uname` | VARCHAR | 发送者昵称（发送时刻快照） |
| | `message` | VARCHAR | 文本；表情为 `[https://i0.hdslb.com/...]` |
| | `price` | DOUBLE | **总价（元）**，已含数量，不是单价 |
| | `cnt` | INTEGER | 本条数量 |
| | `emoji` | VARCHAR | 表情图床 URL（无则空串） |
| | `payload_kind` | SMALLINT | 原始 msgpack 的 payload 类型（0~11） |
| 元信息 | `live_key` | BIGINT | 场次键（48 位整数） |
| | `live_id` | VARCHAR | 场次 UUID |
| | `channel_uid` | BIGINT | 主播 UID |
| | `channel_name` | VARCHAR | 主播名快照 |
| | `title` | VARCHAR | 场次标题 |
| | `start_ts` / `stop_ts` | BIGINT | 开播 / 下播（毫秒） |
| | `total_income` | DOUBLE | 本场收益（元） |
| | `watch_count` | BIGINT | 观看人数 |
| | `max_online` | BIGINT | 峰值在线 |
| | `cover_url` | VARCHAR | 封面地址 |

**这 11 列元信息冗余进每一行**是刻意的：列存对重复值做字典编码，实测体积零增长
（1.53MB → 1.53MB），换来单个 parquet 文件自包含——代码全丢、原始包全删，
也能从它还原出 `sessions` / `channels` 两张表。

### 3.2 records.extra.jsonl.gz —— 文本真值

一行一条，字段与 parquet 一一对应：

```json
{"ts":1795177004903,"type":0,"uid":123,"uname":"某观众","message":"晚上好","price":0,"count":1,"emoji":"","payloadKind":1}
```

### 3.3 事件类型与 payload 对照（读原始 msgpack 时用）

原始包里的 `typ`（事件类型）与 `payloadKind`（载荷类型）是**两套枚举**：

| typ | 含义 | | payloadKind | payload 布局 |
|---|---|---|---|---|
| 0 | 弹幕 | | 0 | 无 |
| 1 | 礼物 | | 1 | `[message]` |
| 2 | 舰长 | | 2 | `[表情下标]`（1-based → emojis[i-1]） |
| 3 | 醒目留言 | | 3 | `[礼物名, 数量, 总价x1000, 盲盒名, 盲盒价x1000]` |
| 4 | 进场 | | 4 | `[舰长名, 数量, 价格x1000]` |
| 7 | 暂停 | | 5 | `[内容, 价格x1000]` |
| 8 | 继续 | | 6 / 7 | 标题 / 分区变更 |
| 11 | 录制开始 | | 8 / 9 / 10 | 警告 / 录制开始 / 中断 |
| 12 | 录制中断 | | 11 | `[数量]` |

记录是 6 元组：`[delta, typ, actorIdx, uploader, payloadKind, payload]`，
`ts = start_ts + 累加 delta`，`actorIdx` 为 1-based，`0` = 匿名。

### 3.4 双源合并规则（重要）

一场同时有 jsonl 和 msgpack 时，**必须取并集**，按 `(ts, type, uid, message)` 去重。
实测 729 场双源场次里两者重复率只有 0.45%——典型互补，不是谁包含谁。

历史事故：2026-12-06 首轮全量转换按「有 jsonl 就用 jsonl」处理，导致 729 场丢失
96 万条。判定依据是「条数 / 类型分布 / 金额 / 逐条哈希」四项与源文件比对。

### 3.5 金额与时间口径

- `price` 一律**总价（元）**：`payload[2] / 1000`，含数量，不要再乘 `cnt`
- 校验方式：单场 `Σprice == live.totalIncome`，差 0.00 才算对
- `ts` 一律**毫秒**；录制库 `server_start` 是**秒**，`ended_at` 是**毫秒**（用 `<1e11` 判别）

---

## 4. 目录结构

```
<项目根目录>\
├─ data\                          主数据（唯一主库，不是备份）
│  ├─ state.db                    场次/主播/进度（sqlite，控制面）
│  ├─ <uid>\<日期 标题>\           场次目录（见 §3.1）
│  ├─ _index\                     列式索引（可随时重建）
│  │  ├─ events\channel=X\year=Y\part-*.parquet
│  │  ├─ sessions.parquet
│  │  ├─ actors\channel=X.parquet
│  │  └─ danmakus.duckdb          视图定义
│  └─ _archive\<uid>\<场次>\       原始包归档（msgpack / jsonl），保留原结构
├─ recorder\                      录制端
│  ├─ data\danmakus_local.sqlite3 录制库（WAL）
│  ├─ config.json                 cookie / 并发 / 寻播规则
│  └─ controller.py monitor.py ...
├─ lib\                           公共库
│  ├─ paths.py                    全部路径常量（换机器只改这里）
│  └─ event.py                    msgpack 解码（decode_full / read_raw / CHANNEL_INFO）
├─ web\                           index.html / app.js / style.css
├─ docs\                          分主题文档与变更记录
├─ _unused\                       已停用的旧脚本（只有开发目录有，可分发包没有）
├─ requirements.txt              pip 依赖清单
└─ *.py / *.bat                   入口脚本（见 §11.2）
```

整个目录可以放在任意路径：`lib/paths.py` 用 `__file__` 推算根目录，没有硬编码路径。

---

## 5. 功能与用法

### 5.1 老流程图：站点备份（已停用）

很久以前的数据是从弹幕站点的 `/full` 接口全量下载（`danmakus_backup.py`）。站点停服后
这条路彻底失效，相关脚本已停用、**不在本仓库里**，也不再维护。
现在的数据来源只有录制端（§5.2）。

存量数据仍然读得动：`data/_archive/` 里的 msgpack / jsonl 原件可以继续解码
（`lib/event.py`），只是不参与查询和索引。

### 5.2 录制（当前主要数据来源）

```bat
启动后台.vbs          # 推荐：网页 + 录制端一起起（无窗口）
:: 有窗口调试（看日志用）：
cd recorder && python controller.py
cd recorder && python monitor.py --worker
```

| 文件 | 职责 |
|---|---|
| `recorder/controller.py` | 规则进程：拉在播、下播判定、容量收敛、主动寻播；写 `desired_state.json` |
| `recorder/monitor.py` | 连接进程：每房一个 WS 线程，写 sqlite；下播时 fork 归档 |
| `recorder/ws_recorder.py` | 单房间 WS：认证 / 心跳 / 断线重连 |
| `recorder/proto.py` | 封包解包与五类事件归一化 |
| `recorder/store.py` | sqlite 写入（WAL，事务） |

检查与维护：

```bash
python recorder/check_cookie.py          # cookie 是否还有效
python recorder/watch_zombies.py         # 清理「DB 里还在录、B 站已下播」的僵尸场次
```

### 5.3 归档（录制库 → 归档目录）

**自动**：monitor 每次下播都会 spawn `archive_recorder.py --live-key X --apply`。

**手动 / 批量**：

```bash
python archive_recorder.py                 # 预演，只列将归档的场次
python archive_recorder.py --apply         # 批量归档
python archive_recorder.py --live-key 25694923_1796460233 --apply   # 指定一场
```

每次归档产出（**自动生成新格式**）：

```
events.parquet / records.extra.jsonl.gz / records.extra.jsonl / 场次信息.json / 封面.jpg
```

写入后立即校验「jsonl 条数 == parquet 行数」，不一致命名 `.failed` 并记日志，
不影响归档本身。

### 5.4 索引

```bash
python build_index.py --root data                  # 全量重建（约 4 分钟）
python build_index.py --root data --incremental    # 只补新增场次（日常用）
python build_index.py --root data --with-actors    # 额外生成每频道用户聚合
python finish_index.py --views-only                  # 只重建 duckdb 视图（改视图定义时用）
```

页面：`维护菜单.bat → 2 重建索引`。

产物与查询特性：

- `events` 按 `channel / year` 分区，分区内按 `(live_key, ts)` **排序**——单场查询靠
  row group 的 min/max 能裁到 1 个块（实测 11ms）
- `danmakus.duckdb` 只有视图，不存数据；重建 = 删了重建，不怕
- 视图：`events` / `sessions` / `v_events`（join 场次信息）/ `actors`

### 5.5 网页

```bat
启动网页.bat         # http://127.0.0.1:8787
维护菜单.bat → 1 重启网页         # 改了后端代码后用这个
```

| 路由 | 内容 |
|---|---|
| `#/` | 直播间卡片流，按主播/时间/关键词筛；左上「＋ 添加主播」「搜索主播」 |
| `#/search?q=` | 全文搜索，支持 `奶绿 珍珠 -无糖`（空格 AND，`-` 排除） |
| `#/user/<uid>` | 查人：跨全部直播间的互动 + 盲盒盈亏 |
| `#/channel/<uid>` | 主播页：场次列表 + 排行（没有事件文件的场次，封面左上角标红「无数据」）；「合并场次」可多选合并（§5.15） |
| `#/live/<id>` | 场次详情：弹幕流 + **数据来源切换** + 来源对比；「改信息」「分割」（§5.14 / §5.15） |
| `#/recorder` | 录制端状态、启停、**主动寻播进度**（四个来源各一块，倒计时 + 上一轮抓到的房间） |
| `#/channels` | 主播名单管理（手动加入、曾用名） |
| `#/replay` | **回放补档**：从 B 站空间「系列」里的回放生成可导入的 XML；「一键导入」直接进库（§5.13b） |
| `#/transfer` | 导入 / 导出（录播姬 XML、场次打包；回放包可一键导入） |
| `#/compare` | 两源对照：库里这一场 vs 待导入的 XML，逐条摆开、可手工配对 |
| `#/settings` | 参数设置（Cookie、并发、寻播规则） |

**主动寻播进度**（`#/recorder` 页「主动寻播」卡片）：

四个来源各一小块，每块写着「倒计时 N 秒后 搜索关键词「弹唱」」和上一轮的结果
（本次获取到几个房间号、哪几个被加进录制）。数据来自 `controller_state.json` 的
`disc_sched`，规则层每轮（15 秒）写一次：

| 来源 | 下一次要做什么 |
|---|---|
| `search` | 搜索关键词「…」（`disc_search_kw` 逐个轮） |
| `area_latest` | 查看分区「…」最新开播（`disc_area_latest_areas`） |
| `area_rec` | 查看分区「…」推荐直播（`disc_area_rec_areas`） |
| `rec` | 查看推荐流第 N 页（`disc_rec_pages`） |

- **每轮只跑一个来源**，其余到期的会显示「排队中」而不是 `0 秒`（`0 秒` 容易被误认为卡住）。
- 倒计时由前端按本地时间每秒递减，每 5 秒跟后端对一次表。
- 上一轮结果里 `started=0` 很常见：候选基本都录过了（`_recorded_rooms` 会排除录过的房间）。
- 没有空位（`discover_below` 之上）/ 寻播关闭 / 规则层没起来时，卡片头部会标出来。

**24 小时常驻监控**（`#/recorder` 页顶部）：

在「24 小时常驻监控」卡片里输入主播 UID 或房间号即可加入名单。名单保存在
`recorder/data/watch_list.json`，**与关注关系、寻播名单完全独立**：

- 不需要关注该主播，添加时也不要求对方正在播；**没开播也保持房间 WS 长连接监听**，离线期间的弹幕/礼物/进场也会写库
- **一场直播只记一条场次**：下播/掉线时收到的弹幕接在上一场后面，不另建「未开播」场次；
  开播时如果上一场是占位或开播时间有误差，就地纠正时间，仍然是同一场（见 `store.open_session`）
- 名单常驻（`source="watch"`），移出名单才停止监控
- 名额收敛时优先级高于关注和寻播；不受寻播黑名单影响，也不会被闲置超时踢掉
- 名单只填 UID 也能用：房间号按 UID 从本地库反查；B站按 UID 查状态的接口被风控（-412）时，
  自动改用 `room_init` 按房间号兜底判断开播，并有在播粘性——不会因为接口抖动在
  「在播/未开播」间反复切场次、产生碎片记录
- 网页那张卡片显示的开播状态也有同样的兜底：批量接口被风控时改为采信控制端的结论
  （它就是在录的那个进程），必要时才用 `room_init` 单房查（结果缓存 20 秒），
  所以不会出现「明明在录、页面却显示未开播」
- 增删名单由 controller 按文件 mtime 热载，下一轮规则轮询（默认 15 秒）生效，**不用重启录制端**
- 改 `controller.py` 这类规则代码时，直接结束 controller 进程即可：worker 会用新代码自动拉起，WS 连接不断

**网页导入自动识别主播**（`#/transfer` 页）：

选文件夹 / 压缩包导入时，**文件夹里不带「主播信息」也能认出主播**：

- 从三处取房间号与主播名：XML 的 `metadata`（v3）或 `RecordInfo` 属性（v2）、
  目录名 `房间号-主播名`、数据文件自带元信息；取到房间号后按 `缓存 → 录制库 → 备份库 → B站接口`
  的顺序补出 UID（复用 `room2uid.py`），主播名也一并回填
- 探测结果里显示房间号、主播名和 `UID: 来源` 徽标；`B站接口` 表示本机库里没有、按房间号现查。
  隐私房 / 已封房间取不到 UID 会明确提示，需到「主播管理」手动补
- 解析失败的房间号在一次探测内会缓存，不会反复打接口拖慢预览；探测阶段没解析出的，
  写盘前会再试一次本地库
- 认出的场次照常归到 `data/<uid>/<场次>/`，与手动导入结果一致

**场次页的「数据来源」**：

```
数据来源 [自动][parquet][互动数据.json][msgpack][jsonl]   parquet · 218ms   [对比来源]
```

- 徽标显示**本次实际读的是哪个格式**和耗时（`缓存` = 命中内存）
- 「对比来源」把这场所有格式各读一遍，列出条数 / 弹幕 / 进场 / **缺 N 条**：
  与并集不一致的行标红，一眼看出哪份格式残缺

后端对应：

```bash
GET /api/live/<id>?src=auto|parquet|json|msgpack|extra    # 指定来源，响应带 src/srcMs/srcRaw
GET /api/live/<id>/sources                                # 所有来源 + 并集基准
```

### 5.6 查询工具

```bash
python query.py --root data --kw "哈哈" --limit 50    # 命令行全文搜索
python query.py --root data --uid 21048761            # 查某人
python room2uid.py 21452505                             # 房间号 → 主播 UID
python add.py 12345                                     # 备份过程中动态加主播
python pending.py                                       # 还有多少场没下载（给循环用）
python dedupe_session.py --live-id <id>                # 看某场有多少重复（预演）
python dedupe_session.py --live-id <id> --apply         # 去重（重写该场 jsonl.gz + parquet）
python dedupe_session.py --channel 3493290622060700 --apply   # 整个主播批量去重
python resync_parquet.py                                # 看哪些场 parquet 比合并后的数据少
python resync_parquet.py --apply                        # 用完整数据重写 parquet + gz
python restore_channels.py --apply                      # 补回「有数据没列表」的主播
python verify_trash.py                                  # 删临时文件前必跑：每条事件是否都在索引里
```

> **重复只有一条路**：断流重连会让同一毫秒同一用户的相同内容堆好几条，处理它用场次页的
> 「去重」（`dedupe_session.py`）——真删行、重写该场 parquet 和索引。
> 网页上原来的「删除单条弹幕」已于 2026-12-09 移除（墓碑机制一并拆掉，见 CHANGELOG 0.7.29）。

### 5.7 数据治理

| 场景 | 工具 |
|---|---|
| 体检：哪些场次原包真的解不开 | `python check_integrity.py` |
| 原始包搬进 `_archive` | `python archive_originals.py` → `--apply` |
| 清理索引暂存垃圾 | `python cleanup_staging.py` → `--apply` |
| 历史 msgpack 里的礼物回填录制库 | `python recorder/backfill_gifts.py` |
| 盲盒盈亏统计 | `python recorder/blind_stats.py --top-users 20` |

### 5.8 私信机器人（已独立成 D:/msgbot）

本仓库不再包含私信机器人的代码。2026-12-11 拆分：`bili_msg_bot.py`、`msgbot/`、
`启动私信机器人.bat` 已移除，旧文件留档在 `D:/msgbot/_legacy/`。

新项目 `D:/msgbot` 只读本仓库的两处数据：

| 读什么 | 路径 |
|---|---|
| 索引 + 场次元数据 + 表情目录 | `data/_index/danmakus.duckdb`、`data/state.db`、`data/_emoji_catalog.json` |
| 热库（未归档 / 正在播） | `recorder/data/danmakus_local.sqlite3` |

查询层（`Queries`、热冷分流、`live_id` 的 uuid5 推导）跟着搬到
`D:/msgbot/pmbot/query_core.py`，与原实现逐行一致；改动它只影响机器人，不动网页。
启动方式、指令表、排错见 `D:/msgbot/README.md`。

> 注意：`build_index.py --incremental` 重建期间会独占 `danmakus.duckdb`，
> 这期间机器人查不了索引（会提示「索引被占用，稍等再试」），网页同样受影响。

### 5.9 日常维护

```bat
维护菜单.bat → 4 日常维护
```

三步：

1. `archive_recorder.py --apply` —— 归档新场次（**自动产出新格式**）
2. `build_index.py --incremental` —— 增量进索引
3. `emoji_catalog.py --offline --client --global --merge` —— 刷新表情目录

> 它**不会**把原件移到 `_archive`。要连这一步一起做，在第 2 步后加：
> `python -u archive_originals.py --apply`

第 2 步内置**内存闸**：可用内存 < 1500 MB 就直接跳过并打印 `[SKIP]`。
在 88 路录制时硬跑全量重建，duckdb 会 OOM；旧分区被移走、新分区只写了一半，索引就残废了。
现在 `build_index.py` 自己也会在开始时检查内存（`free_memory_mb()`），不足就返回 1，不留半成品。

### 5.10 XML 弹幕导入数据库工作流程（录播姬 XML → 本地备份）

适用场景：拿到录播姬导出的 `.xml` 弹幕（可能是 zip 压缩包，也可能是一个按主播分目录的文件夹），
要把里面的弹幕 / 礼物 / 舰长 / SC 补进 `data/<uid>/<场次>/`，并让网页和搜索能查到。
两种格式都支持：v2 `<BililiveRecorderRecordInfo .../>` 与 v3 `<metadata>...</metadata>`。

**匿名副本会被自动合并**：有些 XML 把同一条互动写成两行——一行 uid=0、昵称是
「真名首字+***」，另一行才是真实用户：

```
00:47:25  弹幕  笙***      《售卖一只六六》   uid=0
00:47:25  弹幕  笙雾浅莜    《售卖一只六六》
00:47:49  礼物  Aster小某   流星雨 ¥29.90
00:47:50  礼物  A***       流星雨 ¥29.90     ← 这一行会被丢掉
```

规则（`lib/import_pack.collapse_masked_dupes`）：类型相同、内容相同、**时间差 ≤ 3 秒**、
掩码名首字与实名首字相同 → 认为是同一个事件，丢掉匿名那条。礼物连击两边都是一条一行的，
**一对一配对**（同数量），不会把连击的第二条吃掉。只在导入时生效，不改历史数据。

窗口定 3 秒是量出来的（14,000 行真实数据）：匿名行与实名孪生的时间差，3,200 对在 1 秒内、
208 对在 1~2 秒、41 对在 2~3 秒，3 秒以上只有 38 对且基本是不同事件（同一人 171 秒后
又说了一句同样的短句）。**1 秒窗口会漏掉那 249 对**，导入后就是 249 条重复。

**导入实名数据时，旧的匿名副本会被替换掉**（`merge_rows`）：库里已有 `星*** 「哈哈」`，
这次导入 `星野 「哈哈」`（首字相同、内容相同、5 秒内）→ 结果只留实名那一行，不是两条并存。
反过来（库里有实名、导入的又是匿名）则直接跳过匿名行。礼物照旧按累计值取大。

这条是 2026-12-09 踩出来的：那几场的匿名数据是当年导入的匿名数据集，后来补实名时没有这条
规则，结果同一句话留了两份（11-15 那场 887 行里 814 条是匿名），只能手工清。

**第三方 XML 的整体时间偏移会自动纠正**

弹幕去重是 `(ts, type, uid, message)` **精确相等**，没有容差。自己的录播姬写出来的 XML
带 `timestamp` 属性（或 `p` 的第 5 段 = B 站服务器时间），和库里天然对得上；第三方导出的
XML 往往两者都没有，只能退化成「`live_start_time` + 相对秒」，于是**整场时间轴被平移
1~3 秒**——一条都对不上，导入一次就翻倍（2026-12-09 实测：2,004 条变 4,009 条）。

`detect_ts_offset()` 在合并前处理：拿「同类型 + 同 uid + 同内容」的行试配，统计
`旧 ts - 新 ts` 的众数；样本 ≥8 对、众数占比 ≥75% 才认定是整体偏移，把新数据整体平移
后再走原来的精确匹配。偏移不集中（真·随机抖动）或参照太少就返回 0，不碰时间戳。

| 场景 | 检测结果 | 合并后新增 |
|---|---|---|
| 不带偏移（两边一致） | 0 | 0 |
| 整体 +1 / +2 / -3 秒 | 对应负偏移 | 0 |
| 随机 ±3 秒抖动 | 0（拒绝调整） | 照实新增 |
| 只有 1 条参照 | 0（样本不足） | 照实新增 |

礼物 / 舰长 / SC 不吃时间轴对齐这一套（它们的 ts 本来就是相对时间），走的是另一套配对：

**礼物的对应规则（数量绝不能算错）**

| 环节 | 规则 |
|---|---|
| 配对键 | `类型 + uid + 礼物名`，**数量不参与**（带上数量就永远配不上不同来源的同一次连击） |
| 窗口 | 数量相同 ±5 秒（相对时间本身有 1~3 秒漂移）；**数量不同只认 ±1.5 秒**（只有真正同一次连击才合并，两串独立的各记各的） |
| 优先 | 先挑「数量相同」的那条（最可能是同一行），配不到再按时间最近 |
| 数量 | 配上了但数量不同 → **取较大者**（连击的累计值，6 覆盖 4），price 跟着取大 |
| 禁止 | 不累加（4+6=10 ❌）、不截断成小的（4 ❌）、不取交集（3 ❌） |

示例：来源 1 在 3 秒内记了 4 个，来源 2 记了 6 个（同一个人、同一种礼物）——
合并结果就是 **6 个**，1 行，`count=6`、`price` 按 6 个算。

为什么不能累加：`count` 是**连击的累计值**，不是增量。真实数据里 977 条礼物行有 926 条
`count=1`（逐条记），51 条是合并过的（`10`、`5`、`100`…，一次记成一条），两种记法都存在，
所以只能按「同一次连击 = 取最大」来对齐。相隔超过窗口（5 秒）才认为是另外一串连击，
各记各的。

**导入前先对照（`#/compare`）**

把「库里这一场」和「要导入的 XML」按时间轴摆成两列，一眼看出哪些配上了、哪些只有一边有。
最快的入口是**导入页**：`导入导出` → 读取（探测）之后，每个识别出的场次行尾有「对照」小按钮，
底部「开始导入」右边还有「两源对照」——点一下直接跳到对照页并自动填好 live_id 与路径/token。

也可以直接打开 `#/compare`，手动选一场（或填 live_id），再填**待导入数据的位置**：
本机绝对路径（XML 文件或目录，推荐）或 `导入导出` 页上传后拿到的 token。

- 顶部统计：偏移、两边行数、配对 / **匿名副本** / 仅库里 / 仅 XML / 数量取大 / 手工配对
- 绿色＝精确配对，**紫色＝匿名副本**（一边实名、一边 `星***`），黄色＝礼物数量不一致（取大），
  红色＝只有一边
- 右上角筛选：全部 / 只看匿名副本 / 只看未配对 / 只看礼物类
- 点一条只有 A 的行、再点一条只有 B 的行 → 手工配成一对；点「配对」标签可拆开重配
- 「复制手工配对」导出 JSON（含两边原始行），方便核对

**匿名副本怎么认**：同类型、同内容、名字首字相同、时间差 ≤ 5 秒，一边是打码名（`uid=0`）
另一边是实名。

它的来历不是「XML 把一条写成两行」——**当年导入的是一份匿名数据集**（uid 全 0、名字打码），
后来才补进实名数据，同一条事件就同时留下了两份。这几场没有录制库备份，所以只能靠这条规则
把两份对起来：哪条匿名弹幕，对应哪条实名。

显示规则：**一行只出现一次**。如果这条实名在 XML 里也有实名行（已经「配对」），匿名那行会挂到
同一个格子的下半部分（紫色小字）；如果只有匿名那行，就单独显示一行、标「匿名副本」。

页面**只读**，不写任何数据；配对口径与真实导入一致（`_cmp_pair` / `merge_rows`）。

**回档（撤销一次导入）的规矩**

导入会往**已有场次**里合并，所以「这次导入了什么」不能只看 `sessions.updated_at`：

- ✅ 先比 `live_id`：库里导入前没有这条 → 才是这次新建的，可以整场删；
- ✅ 已有的场次只做「剔除这次新增的行」，场次本身不动；
- ❌ 不要因为「刚更新过」就整场删掉——2026-12-09 就这么误删过 12 场的实名数据
  （没有录制端备份，等于不可再生，事后只能从 `_backups` 里一行行并回来，见 CHANGELOG 0.7.35）。

删之前还要确认**有没有第二份数据源**（录制库 / `_backups` / 原始 XML）。没有第二份，
就不要物理删除。

**怎么找出「这次新增的行」**（2026-12-10 误导入实战验证过）

1. 用导入前后的 `records` 差值当目标条数：`sessions.records` 是现值，
   `_backups/sessions_fix_*/sessions.parquet` 是当天早些时候的快照（`records/danmaku/enter` 都有）。
   差值就是这样新增的条数（这次 780 → 836，正好 +56）。
2. 按类型拆开看差值落在哪一类：这次进场、礼物都没变，56 条全是弹幕 —— 那就只动弹幕。
3. 用「这批数据的特征」定位具体行：匿名 XML 导进来的必然是 `uid=0 + 打码名（箜***）`，
   把这类行挑出来，再跟 XML 的 `(ts, 内容)` 逐条对，**能全部命中的**才是这次插进来的
   （这次 56/56 全命中）。对不上就说明还有别的来源混进来，停下来别删。
4. 落盘流程：备份目录 → 过滤掉这些行 → `archive_recorder.write_new_format()` 重写
   `events.parquet` + `records.extra.jsonl.gz` → 改 `sessions.records/danmakus` 和
   `场次信息.json` 的 `stats` → `import_pack._queue_reindex(root, [live_id])` 后跑
   `build_index.py --incremental`（**队列放 live_id，不是 live_key**）。
5. 验三个数：目录行数、`sessions.records`、索引 `select count(*) ... where live_key=?`，
   三者对得上才算回完。

**第 0 步：准备**

1. 把 XML 解压到**项目目录内**的临时目录，例如 `<项目根目录>\_xml_import_20261206`，
   不要直接读 Downloads 里的压缩包（脚本只认目录/文件）。
2. 确认 `gift_prices.json` 存在；缺失时礼物价格会退回按名字查表，可能不准。
3. 建议先关掉网页（`启动网页.bat` 的窗口）。录制端不用停——导入只写 `data/`。
4. 编译检查：`python -m py_compile import_recorder.py build_index.py`。

**第 1 步：预演（只看报告，不写库）**

```bat
cd /d <项目根目录>
python -u import_recorder.py "<项目根目录>\_xml_import_20261206" --all > "_xml_import_20261206\dryrun.log" 2>&1
```

看日志里这几项：

| 检查点 | 正常表现 |
|---|---|
| `解析 ... → N 条` / `有效 N 个` | 有效数 = 总数 − 0KB − 无内容 − 解析失败 |
| `✗ error:` | 必须为 0；有就是 XML 格式解析出错 |
| `✗ none:` | 是文件里真的没有弹幕/礼物/SC，不算错误 |
| `归并成 N 场` | 同房间且相邻文件间隔 ≤ `--gap-min`（默认 20 分钟）才会合并 |
| `uid解析失败.txt` | 不应新产生；有就是 room_id 没换成 uid，这些场会被跳过 |
| `＋ 将新建` / `匹配 →` | 新建场次 vs 匹配已有场次，人工扫一眼标题和时间 |
| `疑似异常` | 只是「同 uid 重复发同一句 ≥3 次」的启发式提示，**不是导入错误** |

**第 2 步：正式写入**

```bat
python -u import_recorder.py "<项目根目录>\_xml_import_20261206" --all --apply > "_xml_import_20261206\apply.log" 2>&1
```

产物：

- 新建场次：`data/<uid>/<日期 标题>/场次信息.json` + `records.extra.jsonl`
- 匹配已有场次：往原场次追加 `records.extra.jsonl`
- 同时更新 `data/state.db` 的 `sessions` / `channels`

关键规则：

- **去重指纹**：`(uid, ts, message[:60])`。`xxx (1).xml`、`xxx (2).xml` 这类重复副本
  会在解析后先去重，预演的「可补 N 条」通常会大于最终「已写入 M 条」，差额就是重复副本。
- **场次匹配**：按 uid + 时间重叠选**重叠最多**的已有场次，重叠需 > 60 秒；
  同一场直播被断流切成多个 XML 分组时，多个分组会匹配到同一个 live_key，这是正常的。
- **1 小时窗口**（2026-12-11）：认「同一场」的时间差上限从 5 分钟放到 1 小时 ——
  回放标题只写到「19点场」，开播却可能是 19:59:59，按整点估出来的 `live_start_time`
  会差近 1 小时。整点估出来的时间只往后放（真实开播必然在这小时内），往前留 5 分钟；
  1 小时内有两场分不清（差 <15 分钟）就按新建处理并在页面上标黄字。
- **时间戳**：弹幕优先用 v3 `timestamp` 属性 → `p` 第 5 段服务器毫秒 → `开播时间 + 相对偏移`；
  礼物 / 舰长 / SC 只有相对偏移时用 `开播时间 + 偏移`。
- **异常检测**：忽略 `uid=0`（录播姬没写 uid 的匿名占位），避免把不同用户的同一表情判成刷屏。

**第 3 步：重建索引（不重建则网页搜索查不到）**

```bat
python -u build_index.py --root data --with-actors
```

> 全量重建前建议把 `data/_index/_staging` 移到别处备份，避免沿用旧的 staging JSONL。
> 若发现某场索引条数恰好翻倍，检查 `data/_index/events/**/part-*.parquet`
> 是否有**早于本次重建时间**的旧分片残留，移走后重建。

重建完成后：

```bat
维护菜单.bat → 1 重启网页
```

**第 4 步：验收清单**

```bat
:: 1) 日志里不能有解析失败 / 写入失败 / uid 失败
findstr /C:"✗ error:" /C:"✗ 填充失败" /C:"✗ 新建失败" /C:"↺ 跳过" "_xml_import_20261206\apply.log"

:: 2) 抽查几个场次：state.db 的 records 应等于 records.extra.jsonl 行数
python -c "import sqlite3; c=sqlite3.connect('data/state.db'); print(c.execute(\"select live_key,records from sessions where live_key=133315157219077\").fetchone())"
```

还要确认：

- `uid解析失败.txt` 没有新增内容；
- 新建场次的 `records.extra.jsonl` 里**没有**重复指纹（可用 `(uid, ts, message[:60])` 统计）；
- `data/_index` 重建日志末尾的「索引完成」条数合理，且抽查场次的事件数 > 0；
- 网页刷新后能看到新弹幕。

**已知限制**

- `gethistory` / 站点 API 的数据与本流程无关；这里只处理本地 XML。
- XML 里没有 uid 的弹幕记为 `uid=0`，按 `(uid=0, ts, 内容)` 去重；同秒同内容的匿名弹幕只能留一条。
- 同一用户在**同一毫秒**发的两条完全相同文本会被当作重复去掉（极少见）。
- `import_recorder.py` 在解析后**先去重再入库**，避免同一批 XML 里的重复副本被写进去。
- `build_index.py` 索引单场时会把 `events.parquet` 与 `records.extra.jsonl` **合并**，
  不是只看 parquet——有 extra 的场次强制走慢路径，否则补录的会漏掉。

完整记录见 `docs/CHANGELOG.md` 的 0.7.8 节。

### 5.11 主播名单管理（网页端，含曾用名）

网页右上角「其他 → 主播管理」（`#/channels`）可以手动加入主播，**不要求先有场次信息**；
主播频道页（`#/channel/<uid>`）标题旁有「+ 曾用名」，可以补历史昵称。

**加入名单**

- UID 必填，只能是数字，范围 `1 ~ 999999999999999999`（ `<10^18`，16 位 UID 可用）；
  昵称、直播间号可留空；昵称最多 80 字，直播间号只能是数字。
- 写入 `data/state.db` 的 `channels` 表，新条目 `status='manual'`；
  已存在的条目**只补空字段**，不覆盖已有的名字 / 房间号 / 状态，只把早期占位
  `status='new'` 改成 `manual`。
- 加入名单只写 `channels` 表，**不会**改变录制名单——录制始终以 B 站关注列表为准
  （`controller` 每轮拉「关注 ∩ 在播」），名单只影响页面显示与查询。
  `channels.wanted` 是早期备份脚本的遗留字段，页面上已经不再用它做任何标记。
- 列表会显示没有场次的主播，字段是 `UID / 房间号 / 场次数 / 状态`；
  「移出名单」只对**零场次**条目开放，有场次的主播请到频道页走完整删除流程（会一并清数据）。
- 此操作**只写名单，不拉场次接口**，所以完全无场次也能加。

**添加曾用名**

- 在频道页点「+ 曾用名」，输入历史昵称即可；不能为空，也不能是纯数字 UID，最多 60 字。
- 写到 `state.db` 的 `channels.name_former`（JSON 数组，主播列表字段），
  同时往 `data/<uid>/主播信息.json` 的 `names` 里补一条（两处保持同一份数据）。
- **不会改 `currentName`**，也不会碰 `channels.name`、场次文件和索引。
  输入的名字若等于当前名，直接提示「这就是当前名，不用加曾用名」。
- 页面按「`!= 当前名`」筛选展示曾用名，避免把当前名当曾用名。

**删除曾用名**

- 频道页的曾用名是一个个可点的小块，点一下就删（带二次确认）。
- 删的是 `channels.name_former` 数组里的那一项 **和** `主播信息.json` 的 `names` 里同名条目，
  其它字段原样保留；不动当前昵称、不动任何场次文件。
- 当前名不允许当曾用名删（会 400 提示「要改请用『改昵称』」），不存在的名字返回
  `removed: false`（幂等）。
- 为什么需要这个功能：早期从站点备份生成的 `主播信息.json`，只要某一场接口返回的
  `uName` 跟这个 uid 对不上（上游串了房间号），就会把它当成「曾用名」永久记下来，
  而那个名字往往属于**另一个主播**。这类脏数据只能人工分辨，所以给了删除入口。

**接口（只允许本机）**

| 接口 | 请求体 | 返回要点 |
|---|---|---|
| `POST /api/channels/manual` | `{"uid":3493120748554589,"name":"...","room_id":0,"wanted":true}`；也支持 `uids` 逗号/空格分隔批量（一次最多 200 个） | `items[].created` 区分新建/更新，`errors[]` 收集单条失败 |
| `POST /api/channels/remove` | `{"uid":...}` | 有场次时返回 `ok:false` 并提示去频道页删 |
| `POST /api/channel/alias` | `{"uid":...,"name":"..."}` | `added` 是否新增、`already` 是否已存在、`names` 当前曾用名列表 |
| `POST /api/channel/alias/delete` | `{"uid":...,"name":"..."}` | `removed` 是否有删掉、`names` 剩下的曾用名；删当前名返回 400 |

> 旧版把 UID 上限写成 `10^12`，导致 16 位 UID（如 `3493120748554589`）报
> 「没识别到数字 UID」；已放宽到 `10^18`。前端入口和 `/api/add` 统一走同一校验。
> 改过网页代码后需 `维护菜单.bat → 1 重启网页` 才会生效。

### 5.12 主播主页：头像 / B站外链 / 改昵称

频道页（`#/channel/<uid>`）头部三件套：

**头像**

- 先渲染昵称首字占位，页面立刻可见；再异步请求 `/api/avatar?uid=&room=`，
  拿到地址后叠一张 `<img class="object-cover">` 盖上。接口被风控 / 断网时只是没有图，
  **不会拖慢或卡住页面**。
- 图走 `biliImg()`：`referrerPolicy=no-referrer` 直连 `hdslb.com`，失败自动回退
  `/api/img` 服务端代理（带 B站 Referer），两次都失败才撤图露出首字。
- 头像本身是链接，点一下在新标签页打开 `space.bilibili.com/<uid>`。

**外链入口**

- 「B站主页 ↗」→ `https://space.bilibili.com/<uid>`；
- 「直播间 ↗」→ `https://live.bilibili.com/<room_id>`（没有房间号时不显示）；
- 都是 `target=_blank rel="noopener noreferrer"`，不会把本站顶掉。

**改昵称（直接改库里的名字，没有覆盖层）**

- 标题旁「改昵称」，把 **`channels.name` 这一列**换成新名——没有 `name_custom`、
  没有 `custom: true` 标记、没有「已改名」徽标，改完就是这个名字本身。
- 同时把同一份名字写进 `data/<uid>/主播信息.json`（`currentName` + `names`），
  让归档包里那份「主播信息」和库一致；两边都是真名，不是“网页视图”。
- 旧名自动进「曾用名」（`channels.name_former` JSON 数组，主播列表上的字段）。
- **场次信息.json 一个字都不改**：每场「当时叫什么」保持原样。
- 生效范围：频道页、主播列表、按新名搜索、场次详情/搜索/排行里显示的频道名、
  录制端列表、私信机器人认人——全部都 `JOIN channels.name`，改一列全站跟着变。
- 名字为空 / 是 uid 占位的主播：频道页按钮变成「补名字」（提示里直接说现在显示的是 uid）；
  启动时 `Db.backfill_names()` 还会拿「最新一场的 uName」自动补一遍，只补空、不覆盖。
- 「恢复原名」= 把名字改回**最新一场用的名字**（`baseName`），改错了用这个，曾用名保留。
- 网页重启、录制端重启、`维护菜单.bat → 2 重建索引` 都不会丢：`build_index.py` 完全不碰 `channels`
  表（只写 `sessions.parquet` / `events` 分片）；`archive_recorder.py` 也只在本列为空 /
  是 uid 时才回填，人改过的名字不会被后面的归档冲掉。
- **网页以外的脚本也走同一份名字**：`lib/channel_names.py` 是只读出口
  （`display()` 取当前名、`match()` 按当前名/曾用名找人），私信机器人、导入识别
  （`lib/rec_src.py` 按目录名认人）、`room2uid.room_of_uid()` 都已接上。
- **哪些地方刻意不跟**：`场次信息.json`、DuckDB 的 `sessions.channel_name`、导出包
  （`pack_export`）保持归档当时的名字。它们是档案，不是“当前视图”。
- 录制端新抓、还没归档、列表里没有的主播，改名时自动补一条 `channels` 行
  （`status='manual'`、`wanted=0`，只是让它在列表和搜索里可见，不改变录制名单）。
- 校验：空名 / 纯数字拒绝（纯数字会和 UID 兜底混淆），最长 40 字，控制字符会被压掉。
- 批量补名：`python _fill_missing_names.py [--dry] [--limit N]`——把名字为空/是 digit
  的主播从 B站 查真名后一次写进库（和网页改名同一条路径）。本次跑了 38 个，补上 37 个
  （`1992279553` 查不到，留给人手补）。

**接口（只允许本机）**

| 接口 | 请求 | 返回要点 |
|---|---|---|
| `GET /api/avatar?uid=<uid>&room=<room_id>` | room 可省 | `face` / `uname` / `via`（live_user / card / room）/ `cached`；拉失败 `face` 为空串 |
| `POST /api/channel/rename` | `{"uid":...,"name":"新名","fallback":"原名","room_id":0}` | `changed` 是否真的变了；`prev` 记着原来的名字；直接更新 `channels.name` |
| `POST /api/channel/rename` | `{"uid":...,"reset":true}` | 把名字改回最新一场用的名字（`name` 返回新值） |

> 头像结果缓存 `data/_faces.json`，有效期 12 小时；拉失败只内存记 5 分钟，
> 避免每次开页面都等超时。这两个文件都可随时删除，删了自动重建。

### 5.13 表情库：名称 ↔ 图床 URL（对照/导入都靠它）

同一条表情在三种来源里写法不同，字面比对永远对不上：

| 来源 | `message` | `emoji` 列 |
|---|---|---|
| 原站 msgpack | `[https://i0.hdslb.com/bfs/garb/xxx.png]` | 空 |
| 录制端 / 原版客户端 | `[星幕回响_点赞]` | 图床 URL |
| 录播姬 XML | `[星幕回响_点赞]` | 空 |

`lib/emoji_map.py` 把它们**折算成同一个键「归一后的图床 URL」**（https、去 query、去
`@xxx.png` 后缀），折算不出来的才退回原文——宁可配不上，也不配错图。

**裸名字（房间专属表情）单独处理**：这类表情在弹幕里没有方括号（`贴`、`啾`、`喝`），
和普通词（`花`、`妙`）分不开，所以默认不折算。但很多房间表情**恰好和通用表情同一张图**，
"本房间图 ≠ 全局图"这个判断不成立，于是 `[URL] ↔ 贴` 永远配不上 —— 手工配对过也没用
（2026-12-10 用户反馈「配了一场，第二场还是识别不出」就是这个）。

现在多一条依据：`data/_emoji_sources/learned.json` 里 **手工配对/面板抓取确认过的房间名字**，
裸名命中就直接折算（`emoji_map.explicit_names`，按 mtime 热加载）。范围仍限本直播间，
别的主播发同一个裸名不受影响。查图走
`data/_emoji_catalog.json`（`emoji_catalog.py` 构建），按「本直播间 → 全局唯一」两级查，
标了 ambiguous 的同名表情不走全局兜底（`[哭]`、`[打call]` 这类同名不同图）。

**名字会换图（2026-12-11）**：主播改表情包后，同一个名字指向新的 URL。只存「最新一张」的话，
看老弹幕、做两源对照时会拿新图去配老弹幕。所以 `learned.json` 里存了区间：

```json
"history": {"<uid>": {"<name>": [[0, 1796885637039, "…/old.png"],
                                 [1796885637039, 0, "…/new.png"]]}}
```

- `to=0` 表示「还在用」；`emoji_catalog.py` 只读 learned 不写，重建目录不会丢。
- 读取：`emoji_map.lookup_at(names, uid, ts)`，对照的 `_cmp_keys` 和搜索的 `enrich_emoji`
  都按每行的 `ts` 取当时那张图。
- 记录：`emoji_sweep.py` 增量扫新场次（每次导入后 + 站点后台每 15 分钟一轮），
  对照时抓到面板变化也会立刻踢一次；要一次性回填历史用 `emoji_history_backfill.py`。
- 噪音：同一张图有 `/bfs/live/` 和 `/bfs/garb/` 两个桶，比历史按**文件名**比（`img_key`）；
  短于 60 秒的来回切并掉（`collapse`）。全库现状：138 个主播 / 181 个名字 / 1,168 个切换点。

两个调用点，保证「对照看到的」和「导入后落库的」口径一致：

- 两源对照 `webapp.Handler._cmp_pair()` —— 精确配对、匿名副本配对都用折算键；
- 导入合并 `import_pack.merge_rows(old, new, channel_uid)` —— 弹幕去重键同样折算。

**现场补表情**：对照时如果这场有「有名字、目录里查不到图」的表情，当场抓一次该直播间的
表情面板（`GetEmoticons`，同一个房间 6 小时内只抓一次）。房间专属的按 uid 落库，
通用/装扮的按全局落库；抓不到就静默跳过，不影响对照本身。

**手工配对 = 教学**：对照页点一条「仅库里」+ 一条「仅 XML」配成一对后，只要一边是图、
一边是名字，就会把这对写进表情库，下次自动认得。作用域按这两条规则（用户确认过）：

| 弹幕里的写法 | 例子 | 记到哪 |
|---|---|---|
| 有方括号 | `[星音表情包_打call]` `[UPOWER_<uid>_惊]` | **全局**（通用 / 充电 / 装扮收藏集） |
| 没有方括号 | `打call` | **只对这个主播生效**（房间专属表情） |

落盘位置 `data/_emoji_sources/learned.json`：

```json
{"version":1, "global":{"名": "url"}, "rooms":{"<uid>":{"名":"url"}},
 "rooms_meta":{"<uid>": 1796835696}, "log":[{"at":..., "src":"compare-manual"|"room-api", ...}]}
```

写完立刻覆盖进 `_emoji_catalog.json`（网页按 mtime 热加载，不用重启）；
`emoji_catalog.py --merge` 会把它当**最高优先级**来源重放，重建目录不会把手艺配的对冲掉。
`rooms_meta` 只是「这个房间上次现场抓面板的时间」，删掉就是允许立刻重抓。

### 5.13b 回放补档（`#/replay`）

当年没录到、但 B 站还留着回放的场次，从这里把弹幕抠出来转成能导入的 XML。

```
输主播名/uid → 展开回放（空间「系列」翻页）→ 勾选 → 生成 XML → 下载 / 一键导入
```

| 环节 | 说明 |
|---|---|
| 时间来源 | `records.extra` → `events.parquet` → `互动数据.json` → `原始数据.msgpack` 依次兜底；全没有才按「开播 + 分P 累加」估，页面标 `⚠ 时间估算` |
| uid 来源 | crc32 反查本站归档观众（`build_dict(uid, with_fans=False)`），**不依赖粉丝牌库** |
| 三类状态 | `已归档` / `有记录·无数据`（时间准、没弹幕）/ `未归档`（库里没这场，时间按标题整点估） |
| 一键导入 | 生成结果「一键导入」→ `#/transfer?auto=<包名>`，服务端按包名直读磁盘（`{replay}`，正则校验），不经浏览器上传 |
| crc 占位 | 查不到的人写 `uid=0` + `UID=xxxxxxxx（crc码）`；**这是自锁的**，只能等新数据带来他的 uid，`crc_sweep.py` 每次导入后自动重扫 |
| 切页/刷新恢复 | 上次输入、回放列表、筛选、勾选、手改开播时间、生成结果、正在跑的任务都存 `localStorage['dk-replay-state']`；切主页再回来、甚至刷新页面，进度接着显示并继续轮询（任务在服务端后台线程里，离页不停） |

脚本：`replay_import_web.py`（生成/回填）、`crc_sweep.py`（占位回填）、`fix_replay_uid.py`（重拉回放按文本修正）。

**生成是后台任务（2026-12-16 改）**：每场要拉「分P 列表 + 每P 的弹幕 XML」，
几十场串行要几十秒~几分钟。以前 `POST /api/replay/build` 同步等，前端只会一直
「生成中…」，看起来像点了没反应；用户再点一次还会起第二份任务抢 B 站接口，两边都更慢。现在：

- `POST /api/replay/build` → 立刻返回 `{ok, job, total}`（同一批场次已经在跑时返回 `already` + 原任务号，不会起第二份）；
- `GET /api/replay/job?id=<job>` → `{done_n, total, current, done, ok, result, elapsed}`，前端每 1.5 秒轮询，页面显示 `生成中 12/76（16%）· 当场标题`；
- 完成时 `result` 就是原来 build 的返回（`files/total/zip/preview/...`），前端直接 `drawResult`；
- 任务表保留 30 分钟，同主播不同批次的场次仍可各自起任务。

### 5.13d 整场时间偏移（`#/live/<id>` 的「时间偏移」）

回放只给到「19点场」这种小时信息时，导进来的整场时间会偏（实测差 59 分钟）。
查到真实开播时间后，用它把这一场整体挪过去 —— **弹幕之间的相对间隔不变**。

- 单位可选秒 / 分钟 / 小时，正数往后、负数往前，另有 `±1 分 / ±10 分 / ±1 小时` 快捷键；
- 「同时把开播 / 结束时间一起挪」默认勾上，它会连目录名里的时间一起改（docs/05 §1）；
- 「预演」走 `dry_run`，只回报「N 条：起 → 止；开播 起 → 止」，不写任何东西；
- 落盘顺序：`records.extra.jsonl.gz` + `events.parquet`（`write_new_format` 原子重写）
  → `场次信息.json` 的 `startDate/stopDate` 与 `shiftedBy` → 目录改名 → `state.db`
  → 剔旧分区并增量重建索引。

后端的 `POST /api/live/<live_id>/shift` 限制了 `|seconds| ≤ 12 小时`；正在录的场次拒改（409）。

### 5.13c 删除整场（`#/live/<id>` 的「删除」）

场次详情页标题右边有「改信息 / 分割 / **删除**」。删除是**可恢复**的：

1. 弹窗要求把这一场的 `live_id` 原样打进去（防手滑），确认按钮才可点；
2. 目录整体移到 `data/_backups/session_delete_<时间>/<uid>/`；
3. `state.db` 删场次行、重算主播场次数；录制库删该 `live_key` 的 sessions/events；
4. 索引里剔掉这一场（`sessions.parquet` + 事件分区），再起一次增量索引。

顺序是「先删库和索引、最后移目录」，中途失败目录还在，可以直接重试。
**正在录的场次删不了**：会先发停止指令并返回 409，等 30 秒确认停了再点一次。
要恢复就把它从 `_backups` 搬回 `data/<uid>/<原目录名>`，再重建索引。

### 5.14 改场次信息（真落盘，不是只改显示）

入口：场次页标题右边的 **「改信息」**。可改 **标题 / 开播时间 / 结束时间 / 封面地址**。

保存时四处一起写，缺一处就会出现「刷新又变回去」：

| 位置 | 作用 |
|---|---|
| `data/<uid>/<场次>/场次信息.json` | **索引的场次行只认它**（`build_index.session_row`） |
| `events.parquet` 的元信息列 | parquet 里冗余存了 title/起止/封面，`场次信息.json` 丢了靠它兜底，导出也用它 |
| `state.db.sessions` | 场次页、主播页列表、排序都读这里 |
| `_index`（场次表 + 该场 events 分区） | 搜索、统计；保存后自动 `build_index --incremental` |

几条约束：

- **改开播时间会连带改目录名**：目录名就是 `YYYY-MM-DD HH-MM-SS 标题`，时间变了不改名，
  `sessions.folder` 和磁盘就对不上（docs/05 §1 的老规矩），导入导出按目录名推时间也会错。
  只改标题**不动**目录名（路径已经写进 `sessions.folder` 和导出清单，跟着变会让人找不到）。
  改名失败（文件被占用/目标已存在）会降级成「只改数据、目录名不变」，并在提示里说明。
- **正在录的场次不让改**（HTTP 409）：录制端还在往里写，改了会和它抢。
- **主播昵称不在这里改**：那是全局的 `channels.name`，走主播页的「改昵称」，
  改完列表/搜索/私信机器人都生效（见 §5.12）。
- **弹幕数、收益不让手改**：统计值，改了和 events 对不上。
- 封面地址只在**本地没有 `封面.jpg`** 时生效；想换本地封面直接替换文件（页面优先读本地）。

和「墓碑机制」的区别：那个是前端记一个删除标记、只影响显示；这里是改写真实文件并重建索引，
导出、别人导入回去、搜索结果都是新值。

### 5.15 合并场次 / 分割场次（网页上直接做）

两个入口都在网页上，**都真落盘**（改写 events.parquet + 场次信息.json + state.db，再重建索引），
都是**先预览再确认**，都不会动正在录的场次（HTTP 409）。

**合并**：主播页工具栏「合并场次」→ 点卡片选中（≥2 场，同一主播）→「合并」。
默认并到**最早开播**的那场，保留它的 `live_id` 和目录名。

- 事件按类型去重（`import_pack.merge_rows`）：弹幕 `(ts,uid,内容)` 精确，表情先折算成同一张图；
  礼物/舰长/SC 同类型+同 uid+同内容 ±5 秒**一对一**，数量不同只认 ±1.5 秒，两边数量取大。
- 其余目录整场移到 `data/_backups/web_merge_<时间>/`，`sessions` 行删掉，
  索引里也一并剔除（`_index_forget`：场次表 + 该频道该年的 events 分区）。
- 时间窗 `start = min(各场开播)`、`stop = max(各场结束, 最后一条事件)`；
  开播时间变了会把基准场目录名改成新时间（改不了就保留原名，返回值里会写）。
- 预演里能看到「N 条 → M 条（去重 K 条）」、时间范围和会被移走的目录。

**分割**：场次页标题旁「分割」→ 选一个切点（自动列出 ≥20 分钟的互动中断，也可以手动指定时间）
→「预览」看前后条数 →「确认切分」。

- 前半留在原场次（`live_id` / 目录不变），`stop` 收到前半最后一条事件；
- 后半新建目录（`YYYY-MM-DD HH-MM-SS 标题`）+ 新 `live_id`（`uuid5("split:<原id>:<起>")`），
  `场次信息.json` 里记 `splitFrom`，原场次记 `splitAt` / `splitTo`；
- **条数守恒**：前后两半相加 == 原来的条数（这是验收线，丢了就是 bug）；
- 原目录改写前整份拷到 `data/_backups/web_split_<时间>/`；后半写失败会把前半从备份还原，
  不留「切了一半」的状态。

两个动作结束后都只重建**相关场次**的索引（`_queue_reindex` + `build_index --incremental`）。

### 5.16 录制端重启后的恢复（不清零、秒级接回）

录制端（worker）是独立进程，但它重启时 `_live` 是空的。以前只能等规则层
（controller）把期望状态一轮轮补齐，页面上就是 **0 → 6 → 12** 慢慢涨，
120 个房间要两三分钟，尾巴上的房间空了 3 分半（2026-12-10 22:01 实测）。

现在 worker 启动会先读 `recorder_state.json` 的**上次在录快照**（30 分钟内有效）：

- `follow` / `watch` 优先、间隔 0.15 秒逐个 `_start_room`，**不等规则层**；
- 快照里的 `live_key` / `server_start` 都是原值，`open_session` 会接回同一条场次记录，
  不会把一场直播拆成两段；
- **180 秒保护期**：这期间 `_reconcile` 不会因为「期望状态里没有」停掉刚接回的房间，
  `_enforce_capacity` 也不按上限收敛 —— 规则层刚起来时它的列表还不全，不设保护会接了又停。

实测：手动 stop → start，**117 个房间 21.7 秒接回**（原来 2~3 分钟）；
期间 `sessions` 没有新建/关闭，同房间没有两条 `recording`，过保护期后仍是 118。

**看门狗**：网页每 30 秒检查一次，录制端不在就拉起（`_recorder_watchdog`）。
用户点过「停止录制」会写 `recorder/data/.recorder_stopped`，看门狗和网页启动都尊重它，
不会「停了又自己起来」。

**关于「不跟着网页死」**：worker 启动时加了 `CREATE_BREAKAWAY_FROM_JOB`，但这台机器的
宿主 Job 不允许脱离（实测 `WinError 5`），会自动退回普通模式并在日志里写明。
真正让它不受任何会话影响，要用 `启动后台.vbs` 启动（双击，脱离 agent 的进程组）。

### 5.17 手动重连一个房间（僵死连接）

现象：房间里显示在录，但弹幕一条不涨。原因是 WS 线程静默死掉（对端不关、心跳不回），
而 worker 的 `_live` 里还留着这条记录 —— 之后 controller 再下发「开播」，`_start_room`
看到 `_live` 有它就直接跳过，于是一直挂着一条死连接。

处理：`POST /api/recorder/reconnect` `{"room_id": 32562724}`（或往 `stop_rooms.jsonl`
追加 `{"reconnect":true,"room_id":…}`）。worker 2 秒内：

1. `_reconnect_room()` 把旧记录从 `_live` 摘掉、停掉线程（**不 close_session**，
   场次不会拆）；
2. 用原来的 `server_start` 重开，`open_session` 接回同一条 `recording` 记录；
3. 带 `seed_history=1`，连上先补最近约 10 条历史弹幕（B站 `gethistory` 只给这么多）；
4. 带 `priority=1`，**跳过全局 10 秒/房间 的鉴权排队**（只给手动重连开这个口子，
   批量调用会撞 -352）。

为什么要 priority：鉴权是全局每 10 秒放行一个，重启后 116 个房间排队要十几分钟，
手动重连排到队尾就等于没重连。

实测（Aukiu room 32562724，22:32）：`[重连]` → `历史弹幕补拉 10 条` → `connected`，
3 秒内恢复，事件数从 54 涨到 63，无重复。

### 5.18 手动停止某个直播间的录制

「直播」页每个正在录的房间右侧有 **「停止录制」**：确认后立即结束这一场并归档，
并把该 `room_id` 记进 `recorder/data/no_record.json`——**之后它再开播也不会录**，
直到在列表下方「已手动停止」里点「恢复录制」。

和「拉黑」的区别：

| | 粒度 | 影响 |
|---|---|---|
| 停止录制 | 单个 `room_id` | 当前这场结束并归档；这个直播间不再开录（重启也有效） |
| 拉黑 | `uid` | 该主播以后的**寻播**候选全部跳过（关注/监控仍可录） |

实现：

- 名单文件 `recorder/data/no_record.json`（webapp 写、worker 启动时读回）；
- 点停止时 webapp 同时追加一条即时指令 `{"exclude":true,"room_id":…}` 到 `stop_rooms.jsonl`，
  worker 2 秒内 `_stop_room()`（close_session + 触发归档）；
- 拒绝开录走 `_start_room` 的黑名单分支，日志按房间 10 分钟一条，不会刷屏；
- 「恢复录制」删名单 + 发 `{"clear":true}`，不用重启录制端。

> 停止后这一场会照常归档，可以在场次页正常查看/导出/删除；如果不想要数据，
> 等归档完成后再删那一场即可（录制中是不能删的）。

### 5.19 录制优先级与多名单（监控/寻播固定首尾，中间自由排序）

> 这里的「名单」是**录制目标名单**（要录谁），和 §5.11 的主播名单/曾用名（检索用）不是一回事。

规则层（`controller.py`）不再写死五档顺序：**24 小时常驻监控 `watch` 恒定最高**、
**自动寻播 `discover` 恒定最低**，中间层——任意数量的自定义名单和**各账号关注**
`follow:<账号uid>`（账号唯一标识就是 B 站数字 UID；设置页账号列表勾了「参与关注录制」才参与，
新账号默认不勾，只当扩容账号）——在录制页「录制优先级（高 → 低）」面板用 ↑↓ 自由排序，
结果存 `recorder/config.json` 的 `priority_order`（高 → 低，改动即时保存）。
名额不够时从最低优先级砍起。旧的 `priority`/`fill`/`follow` token 兼容保留。

名单文件在 `recorder/lists/<名单名>.txt`，**一行一个 uid**（`#` 开头/空行忽略）：

```txt
3546934885222789
3493290622060700
```

**名单名 = 文件名（去 `.txt`）= `priority_order` 的 token = 规则层的 source**，全系统只有
这一个名字：在录制页点「＋ 增加名单」输入名字即建，卡片头部或优先级面板可改名（同步改文件、
顺序和间隔键），删除即删文件；controller 运行时自动发现新名单，不用重启。
24h 常驻监控名单是 `recorder/lists/watch.txt`。当前实际配置：
`priority_order = ['优先录制', 'gs', 'follow:default']`。

| 来源 | 什么时候录 | 开播状态查询 |
|---|---|---|
| `watch` 24 小时常驻监控 | **永远**进期望状态，未开播也保持长连接 | 每轮（`live_status` + `room_init` 兜底） |
| 自定义名单（数量不限） | 在播就录，谁优先由 `priority_order` 决定 | 默认 60 秒，统一批量查询 |
| `follow:<账号uid>` 各账号关注 | 该账号勾了「参与关注录制」且启用、有 Cookie 时，关注在播就录 | 每轮轮流爬一个账号 |
| `discover` 自动寻播 | 补到 `discover_below` 就停，给上面留空位 | 默认 60 秒，-412 时退避 |

要点：

- **批量在播查询**：同一轮所有来源的 uid 去重合并后，按 **50 个/请求**调
  `get_status_info_by_uids`（免登录接口），共用 30 秒节流；整批返回空（多半是 -412）时
  沿用上轮结论并退避到 2×间隔（最高 120 秒），不会因一次风控把在录房间全判下播。
  1000 个主播 = 20 批，5 线程并发。
- **名额收敛**（`_trim_capacity`）按 `priority_order` 从低往高砍：寻播最先、监控最后。
- **名额卡片**按来源分色：监控橙、各名单按名字稳定哈希取色、关注绿、寻播紫；
  **只显示已创建的名单**，不出现的幽灵名单不占位。
- **名单热载**：网页增删/改名后 controller 下一轮自动识别，不用重启任何进程。
- **从名单删掉**正在录的房间 → 下一轮直接停（`已移出XX名单`），不会像「取关」那样
  因为「接口说还在播」被留下来。名单文件读失败时不会误停（只有读成功才认「已移除」）。
- 网页名单卡片默认收起为一行标题，点标题展开；加主播输入框带搜索联想（按主播名/UID）。
- 多账号房间分配与账号负载见 §0.7.69（CHANGELOG），名额卡片显示每个账号的「在录/上限」。


### 5.20 主播页「拉黑主播」（不用手打 uid）

主播详情页（`#/channel/<uid>`）右上角「删除主播」左边多了一个 **拉黑主播** 按钮：
拿当前页的 uid 直接进寻播黑名单，不用再去设置页手输 uid。已拉黑的主播按钮显示
「已拉黑 · 取消」，再点一下就是取消拉黑。

拉黑一次做四件事（都在 `POST /api/recorder/blacklist` 里）：

1. uid 追加进 `recorder/config.json` 的 `discover_black_uids`（现在走原子写，
   不会再出现 controller 读到半截 JSON）；
2. 从 **24h 监控 / 优先录制 / 补位** 三张名单里摘掉（`dropped_lists` 会回给前端）——
   常驻监控在规则层是「寻播黑名单的例外」，只拉黑不摘名单**会点了没反应**；
3. 从 `no_record.json`（手动停止名单）摘掉该 uid 的房间，黑名单接管，避免以后
   「取消拉黑了怎么还不录」；
4. 往 `stop_rooms.jsonl` 追加一条，worker 2 秒内停掉正在录的这场。

取消拉黑则只把 uid 移出黑名单，并给 worker 发 `{"clear":true}` 解掉内存里的
uid/房间限制（否则要等录制端重启才放开）。名单不会自动加回、历史数据完全不动。

`GET /api/channel/<uid>` 多了 `black` 字段，按钮状态就是靠它。


### 5.21 下播之后多久才停（判定链与三个卡点）

一场播完到真正 `closed`，要过三道关，任何一处慢都会表现成「下播好几分钟还在录」：

| 环节 | 在哪 | 默认耗时 |
|---|---|---|
| 接口报下播 | `room_init` / 批量 `live_status` | **B 站自己延迟 1~2 分钟**（改不了） |
| 内容事件宽限 | `controller._recent_content()` | `CONTENT_GRACE_SEC` = **60 秒** |
| 静默复查 | `monitor._confirm_stop()` | `RECHECK_SEC` = **60 秒**（这 60 秒里还有事件就继续录） |

也就是说，**最快**是「接口一报下播 + 数据库里已静默 60 秒」→ 再等 60 秒复查 → 收尾，
合计约 2 分钟。想再快只能不等接口、纯静默判停，那样冷清直播间会被误停，不做。

2026-12-13 修掉的两个真问题（当时代码里是 3 分钟宽限 + 60 秒结论有效期）：

- **宽限 3 分钟**：接口 23:14 就说下播了，`_recent_content(180)` 还要白等到最后一条
  内容事件过了 3 分钟才敢判，等于判定被推迟两分钟。已改成和 monitor 复查一致的 60 秒。
- **room_init 结论 60 秒就过期**：23:18 判下播并停掉，23:19 在播列表又说在播 →
  controller 重新下发开播 → 收尾的场次被 `open_session` 接回去（`status` 改回 recording、
  `ended_at` 清空）→ 归档失败 → 抖到 23:26 才真正 closed。
  现在结论是 `(时间, live_status, live_key)` 三元组，**绑在同一场上**：同场一直有效，
  换了新场（server_start 变）立刻失效，实测 `_probe_dead()` 六种情况全对。
- 顺带把 `_recheck_rooms` 的每轮预算 6→10，并让**静默够久的房间排最前面**：
  以前只按「上次确认时间」轮转，房间一多，刚下播的要排两三分钟才被查到。

排查口诀：看 `controller.log` 的 `[状态兜底]` 和 `monitor.log` 的 `[下播复查]`，
两条时间差就是「接口延迟 + 宽限」，`[下播复查] ... 已静默 Ns` 里的 N 就是真实静默。
寻播房还有个独立规则：`discover_idle_timeout`（默认 180 秒无互动就断开），别和下播判定混了。

### 5.22 优先录制通道：接口 -412 时靠「关注在播」旁路

2026-12-15 现场：Aukiu 22:11 开播，22:36 才开始录——中间 25 分钟一直显示「未开播」，
也没走优先通道。链路上有三个问题叠在一起：

1. **批量状态接口整段 -412**：`get_status_info_by_uids` 22:11~22:36 每次都返回空，
   `_list_live` 只能沿用旧结论（「名单 2 个、在播 0 个」）——优先名单在没有数据时
   等于空名单，**优先通道形同虚设**。
2. **-412 退避写死到 600 秒**：一次风控要等 10 分钟才再查，故障被放大。
3. **关注通道也救不了他**：他同时是关注主播，关注那边能看到他在播，但 `max_rooms=100`，
   当时关注在播 104~109 人，收敛把他砍掉了；等 22:36 别人下播腾出名额才启动。

现在的做法（`controller._list_live`）：

- `priority` 名单查状态时**同时看 `_follow_live()`**（关注在播接口是另一条数据源，
  不打同一个风控）。批量接口 -412 或说下播、但关注在播说他在播 → 按在播处理；
  批量接口明确说下播（轮播/迟到）时**不覆盖**关注在播的信号，免得反复横跳。
- -412 退避上限 600 → 120 秒，别一挂就是十分钟。
- 识别到之后 `source` 就是 `priority`（`SRC_RANK` 3 > `follow` 2），名额不够时
  砍的是关注/寻播/补位，不会砍他。

网页那边（`webapp._plist_live_truth`）同步修了两处：不再按 `source==kind` 过滤
（还在关注列表里的优先主播，`desired` 里 source 是 follow），改为按 uid 查
全量期望状态 + `recorder_state.json` 心跳；`_watch_status` 缓存按 uid 记、
接口空数据时沿用旧结论，不再清空。

排查口诀：`controller.log` 里连续几行 `[优先录制] 状态接口无数据（疑似 -412）`
就是走这个旁路的时候；此时 `[优先录制] 名单 N 个，在播 M 个` 里应该能看到名单里的人。


---

## 6. 命令速查

```bash
# 录制
启动后台.vbs                     # 推荐：无窗口，网页 + 录制一起起，关窗口不影响
停止后台.bat                     # 停掉上面三个进程
启动网页.bat                     # 只起本地站点（只看历史不录制）
维护菜单.bat                     # 1 重启网页 / 2 重建索引 / 3 体检 / 4 日常维护 / 5 清理垃圾

# 归档
python archive_recorder.py                          # 预演：列出待归档场次和去重条数
python archive_recorder.py --apply                  # 执行
python archive_recorder.py --unarchived-only --apply  # 只补「结束了但没归档」的
python archive_recorder.py --live-key <room_startTs> --apply   # 单场（下播自动触发用的就是它）
python archive_originals.py --apply                 # 原件搬进 _archive（只搬不删）

# 索引（默认 --root data，一般不用写）
python build_index.py --incremental                 # 日常增量，吃 .reindex_queue
python build_index.py --with-actors                 # 全量 + 每频道用户表
python build_index.py --consolidate --apply         # 合并分区（收 .dropped 之前先跑）
python finish_index.py --views-only                 # 只重建 danmakus.duckdb 视图

# 网页
启动网页.bat / 维护菜单.bat → 1 重启网页                          # http://127.0.0.1:8787

# 体检
python healthcheck.py                               # 库/索引/目录/孤儿场次
python check_integrity.py                           # 场次四处一致 + 索引对账
python _audit_sessions.py                           # 场次身份验收

# 名单 / 曾用名（只允许本机 POST，详见 §5.11）
#   POST /api/channels/manual        {"uid":...,"name":"...","room_id":0,"wanted":true}
#   POST /api/channels/remove        {"uid":...}
#   POST /api/channel/alias          {"uid":...,"name":"..."}
#   POST /api/channel/alias/delete   {"uid":...,"name":"..."}

# XML 弹幕导入（详见 §5.10）
python -u import_recorder.py "<xml目录>" --all            # 预演
python -u import_recorder.py "<xml目录>" --all --apply    # 写入
```


## 7. 变更记录

> 已独立：[更新日志（索引）](./UPDATE_LOG.md) · [详细变更 CHANGELOG](./CHANGELOG.md)

## 8. 已知限制与坑

> 已独立：[Bug 修复日志](./BUGFIX_LOG.md)

## 9. 归档：已淘汰的做法

> 以下内容保留备查。它们**不再是标准路径**，新代码不要沿用。

### 9.1 `原始数据.msgpack` 作为查询主格式

站点 `/full` 原包，位置索引 + delta 时间 + actor 字典，体积最小（1.29MB / 10 万条）。
**淘汰原因**：二进制无自同步，一字节错位整场报废（334 场已损）；必须整体解码才能查；
schema 位置刚性，加字段即不兼容。现在只作**原件归档**（`data/_archive/`），
不再参与查询与索引。

### 9.2 未压缩的 `records.extra.jsonl` 作为长期存档

每行带完整 key，11 万条 17.96MB，是 gz 的 5.9 倍。现在保留仅为「原件」，
长期存档一律用 `records.extra.jsonl.gz`。

### 9.3 单源优先的读取策略

`build_index.load_records()` 曾写「有 jsonl 就用 jsonl，因为读得快」，导致双源场次
丢 msgpack 那一半。**已改为取并集**。看到旧代码里
`if os.path.exists(xp): return recs` 这种提前返回要警惕。

### 9.4 `_index/_staging*` 中转 JSONL

旧版建索引先把每场写成 staging jsonl，再读回来合成 parquet。现已直接从归档 parquet
汇总。staging 目录只作兼容残留，可用 `cleanup_staging.py` 清理。

### 9.5 `互动数据.json` / `弹幕数据.xml` / `观众榜单.xml`

站点备份时代的导出产物（`danmakus_backup.py` 生成）。现库内 0 个文件。
读取端仍保留 `互动数据.json` 分支作为兼容，但新流程不再生成。

### 9.6 停用的脚本都去哪了

开发目录里有一批停用的一次性脚本、旧图形界面、旧客户端归档、源站下载链，收在 `_unused/`
（按用途分子目录，每个子目录有 `README.md` 说明原用途和恢复方式）。**本仓库不含这个目录。**

- 恢复方式：把文件移回根目录即可（多数脚本按 `__file__` 算路径，放在子目录里直接跑会找不到 `data/`）
- 这些脚本对运行**零依赖**，删掉不影响任何功能
- `finish_index.py` 不在里面，`--views-only` 日常有用

### 9.7 站点时代的参数

`--compact`、`--no-enter`、`--keep-extra`、`--proxy` 多出口轮换、catalog 目录抓取
等多用于从站点拉取。录制端不产生这些需求，保留但不必再配。

---

---

## 10. 命名与目录约定

| 概念 | 名字 | 说明 |
|---|---|---|
| 项目 | **BiliLiveDanmakuRec** | 页面标题/侧栏品牌/文档标题都用它；本地工作目录仍叫 `D:\Danmakus`（防路径变动，不改名） |
| 主数据目录 | `data/` | **不是备份**，是唯一主库 |
| 索引 | `data/_index/` | 派生物，可随时删、随时重建 |
| 原件归档 | `data/_archive/` | msgpack / jsonl 原件，按原结构存放 |
| 公共库 | `lib/` | `paths.py` 是路径唯一来源；`event.py` 负责 msgpack 解码 |
| 停用功能 | `_unused/` | 只在开发目录，不参与运行 |

**`danmakus` 这个词只保留在历史文件名里**（`danmakus.duckdb`、`danmakus_local.sqlite3`），
它们表示「出身」，不再表示依赖原站。

### 10.1 换机器 / 换路径

不需要改代码：`lib/paths.py` 用 `__file__` 推出项目根，所有路径都从 `DATA` 派生。
把整个目录拷到新位置、装好依赖、跑 `python healthcheck.py`，就能确认路径全部正确。

唯一需要手工处理的是 `recorder/config.json` 里的 Cookie（登录态跟账号走，不跟目录走），
换机器后跑一次 `python bili_login.py` 重新扫码即可。

---

## 11. 全量文件与接口索引

### 11.1 目录树

```
<项目根目录>\
├─ data\                     主数据（唯一主库）
│  ├─ state.db               场次/主播/进度（sqlite，控制面）
│  ├─ <uid>\
│  │  ├─ 主播信息.json         主播当前名 / 曾用名（网页改名直接编辑它，见 §5.12）
│  │  └─ <日期 标题>\         场次目录（events.parquet + records.extra.jsonl.gz + 场次信息.json + 封面.jpg）
│  ├─ _index\                列索引（可重建）
│  │  ├─ events\channel=X\year=Y\part-*.parquet
│  │  ├─ sessions.parquet
│  │  ├─ actors\channel=X.parquet
│  │  └─ danmakus.duckdb     视图定义（不存数据）
│  ├─ _archive\              原始包归档（msgpack / jsonl），保留原结构 + _manifest.jsonl
│  ├─ _emoji_catalog.json    表情名 → 图床 URL（emoji_catalog.py 构建）
│  ├─ _emoji_sources\        构建素材 + learned.json（手工配对/现场补的表情，合并时最高优先级）
│  └─ 主播列表.csv
├─ recorder\                 录制端
│  ├─ controller.py          规则进程
│  ├─ monitor.py             连接进程（--worker）
│  ├─ ws_recorder.py         单房间 WS
│  ├─ proto.py / bili_api.py / wbi.py / store.py
│  ├─ config.json            cookie / 并发 / 寻播
│  └─ data\
│     ├─ danmakus_local.sqlite3   录制库
│     ├─ desired_state.json       controller → monitor 的期望状态
│     ├─ recorder_state.json      monitor → controller 的实录状态
│     ├─ controller.pid / monitor.heartbeat
│     └─ monitor.log / controller.log
├─ lib\                      公共库
│  ├─ paths.py               全部路径常量
│  └─ event.py               msgpack 解码
├─ web\                      前端
│  ├─ index.html             SPA 骨架
│  ├─ app.js                 路由 + 全部页面（138KB）
│  └─ style.css / site.css   样式
├─ docs\                     分主题文档
├─ _unused\                  停用旧脚本（仅开发目录）
└─ *.py / *.bat              入口脚本
```

### 11.2 根目录脚本

| 文件 | 作用 | 命令行 | 被谁调用 |
|---|---|---|---|
| `webapp.py` | 本地站点（HTTP + DuckDB 查询） | `--root` `--port`(8787) `--host` `--no-browser` | 启动网页.bat / 维护菜单.bat → 1 重启网页 |
| `build_index.py` | 构建列式索引 | `--root` `--incremental` `--only-channel` `--with-actors` `--skip-events` `--consolidate [--apply]` `--keep-staging` `--clean-staging` | 维护菜单.bat → 4 日常维护 / 维护菜单.bat → 2 重建索引 |
| `finish_index.py` | 补完索引（场次表/actors/视图） | `--root` `--with-actors` `--views-only` | 手动 |
| `archive_recorder.py` | 录制库 → 归档目录（**直接产出新格式**） | `--apply` `--live-key` `--include-recording` | 维护菜单.bat → 4 日常维护 / monitor 下播 |
| `archive_originals.py` | 原件搬进 `_archive/` | `--apply` | 手动 |
| `emoji_catalog.py` | 表情名 → URL 目录（合并时重放 `_emoji_sources/learned.json`，手工配对不会被冲掉） | `--offline` `--client` `--global` `--merge` `--rooms` `--all` `--refresh-packs` `--report` `--clean` | 维护菜单.bat → 4 日常维护 |
| `query.py` | 命令行查询 | `--root` `--live` `--user` `--channel` `--uid` `--text` `--since` `--until` `--type` `--enter` `--limit` `--format` `--out` | 手动 |
| `check_integrity.py` | 体检原始包可解性 | 无参数 | 手动 |
| `room2uid.py` | 房间号 → 主播 UID | `rooms` `--dir` `--recursive` `--no-api` `--json` `--stats` | archive_recorder 内部 |
| `bili_login.py` | 扫码登录 + Cookie 续期 | 供 webapp / monitor import | — |
| `dedupe_session.py` | **场次去重**：同毫秒+同类型+同 uid+同内容的记录只留一条 | `--live-id` `--channel` `--limit` `--apply` | 场次页「去重」按钮 / 手动 |
| `verify_trash.py` | **删前校验**：临时目录每条事件是否都在索引里（指纹级集合包含） | 无参数 | 手动 |
| `resync_parquet.py` | 用完整数据重写 parquet + gz（只增不减） | `--apply` `--live-id` `--limit` | 手动 |
| `restore_channels.py` | 补回「有场次但 channels 缺行」的主播（wanted=0，只恢复显示） | `--apply` | 手动 |
| `healthcheck.py` | 体检：环境 / 索引对账 / 抽样 / 空间 / 幽灵频道 | `--quick` `--sample N` | 维护菜单.bat → 3 体检 |
| `cleanup_staging.py` | 清索引暂存垃圾 | `--apply` `--batch` | 手动 |
| `recycle_old.py` | 清旧索引/迁移副本（白名单） | `--apply` | 手动 |

**维护 / 一次性脚本**（都要手动跑，不参与自动流程）

| 文件 | 作用 |
|---|---|
| `import_recorder.py` | 导入录播姬 XML（现役；`import_xml.py` 是更早的版本，留着参考） |
| `_audit_sessions.py` | 场次身份五处一致性体检（state.db / 目录 / parquet / 索引 / 主播信息） |
| `_resync_index.py` | 索引与场次 parquet 对齐，修「改写过的场次被写重」 |
| `_resync_sessions.py` | 用 `state.db` 重建 `sessions.parquet`（增量构建只增不删） |
| `_fill_missing_names.py` | 从 B 站补回缺失的主播名（`channels.name` 为空或只有 uid 的） |
| `_merge_fragments.py` | 把「同一场被切碎」的导入场次合回一场 |
| `_split_long_sessions.py` | 把「跨天被并成一场」的按互动密度切开 |
| `_rollback_import.py` / `_rollback_batch.py` | 回滚历史导入事故（礼物重复 / 批量误导入）。救场用，平时别碰 |
| `cleanup_all.py` / `cleanup_junk.py` | 清可重建的临时目录（`维护菜单.bat → 5 清理垃圾` 调 `cleanup_all.py`），不碰场次数据 |

**入口脚本**（双击用）

| 文件 | 干什么 | 有窗口 |
|---|---|---|
| `启动后台.vbs` | 隐藏启动网页 + 录制端（只调 `start_backend.py`，失败会弹返回码） | 无 |
| `停止后台.bat` | 停 worker → controller → 网页（只调 `stop_backend.py`，清单由 Python 输出） | 有 |
| `start_backend.py` | 真正的启动逻辑：查端口 → 起 webapp（无窗口）→ 等端口真的起来再报成功 | `--port` `--dry-run` |
| `stop_backend.py` | 真正的停止逻辑：pid 文件 + 8787 端口定位，逐个 `taskkill /F /T`，最后确认端口空 | `--dry-run` `--pause` |
| `启动网页.bat` | 只起本地站点（8787，只看历史不录制） | 有 |
| `维护菜单.bat` | 统一维护入口：1 重启网页 / 2 重建索引 / 3 体检 / 4 日常维护 / 5 清理垃圾 | 有 |
| `D:/msgbot/启动后台.vbs` | 私信机器人（独立项目，不在此仓库） | 无 |

### 11.3 `lib/`

| 模块 | 内容 |
|---|---|
| `paths.py` | `ROOT` `DATA` `INDEX` `ARCHIVE` `MIGRATE` `STATE_DB` `REC_DIR` `REC_DB` `REC_CACHE`。**改目录名只改这里** |
| `event.py` | `decode_full()` 原始 msgpack → 事件列表；`read_raw()` 读 `.msgpack(.gz/.xz)`；`CHANNEL_INFO` `TYPE_NAMES` |
| `channel_names.py` | 网页「改昵称/曾用名」的只读出口：`display()` `match()` `overrides()` `for_uid()`，缺列时静默降级；机器人/导入识别/`room2uid` 都走它 |
| `emoji_map.py` | 表情归一：`canon()` / `canon_batch()` 把 `[名字]`、`[upower_[包名_名]]`、`[图床URL]`、`emoji` 列折算成同一个键；`lookup()` 名称→图；`learn_items()` / `learn_pairs()` 把手工配对、现场抓的面板写进 `_emoji_sources/learned.json` 并覆盖目录。详见 §5.13 |

### 11.4 `web/`

| 文件 | 内容 |
|---|---|
| `index.html` | SPA 骨架（Tailwind CDN + 挂载点），标题「BiliLiveDanmakuRec」 |
| `app.js` | hash 路由：`#/` `#/search` `#/user/<uid>` `#/channel/<uid>` `#/live/<id>` `#/rank` `#/recorder` `#/transfer` `#/settings` `#/blind` `#/channels`；含扫码登录弹窗、数据来源切换、对比来源表、主播名单管理与「+ 曾用名」 |
| `style.css` | 组件样式（含 `img.emj` 表情尺寸） |
| `site.css` | 页面级样式 |

### 11.5 `recorder/`

| 文件 | 职责 |
|---|---|
| `controller.py` | 规则：拉在播、下播判定、容量收敛、主动寻播；写 `desired_state.json` |
| `monitor.py` | 连接：每房一个 WS 线程，写 sqlite；下播 fork 归档；`--worker` 时只对齐 controller 期望 |
| `ws_recorder.py` | 单房间 WS：认证、心跳（定时器驱动）、断线重连 |
| `proto.py` | 封包/解包/五类事件归一化 |
| `bili_api.py` | 设备指纹、WBI 签名、弹幕鉴权、关注列表、在播状态（`live_now()` 按 `data.count` 翻全，不再卡 100 人） |
| `wbi.py` | WBI 签名（2023 起 getDanmuInfo 需要） |
| `store.py` | sqlite 写入（WAL） |
| `watch_zombies.py` | 清理「DB 还在录、B 站已下播」的僵尸场次 |
| `check_cookie.py` | 检查 cookie 有效性 |
| `blind_stats.py` / `backfill_gifts.py` / `watch_blindbox.py` / `fix_v2_ts.py` | 盲盒统计 / 礼物回填 / 样本抓取 / 修未来时间戳 |
| `启动后台.vbs` `重启后台录制端` `python recorder/watch_zombies.py --loop 180` | 入口 |

### 11.6 `_unused/`（只在开发目录，本仓库没有）

开发过程中的一次性脚本、旧图形界面、旧客户端归档、源站下载链，在开发目录里按用途分子
目录存放，每个子目录带 `README.md` 说明原用途和恢复方式。**不参与运行，也不被任何在跑的代码 import**，
所以分发包直接不带它。

### 11.7 HTTP 接口（webapp.py，默认 127.0.0.1:8787）

**页面数据**

| 接口 | 说明 |
|---|---|
| `GET /api/status` | 总览：场次数、事件数、索引是否就绪 |
| `GET /api/overview` | 首页卡片流 |
| `GET /api/stats` | 统计汇总 |
| `GET /api/channels` | 主播列表，含 `room_id / status / wanted / paused`，零场次条目也返回 |
| `GET /api/channel/<uid>` | 主播详情 + 场次列表 |
| `GET /api/channel_progress` | 该主播的场次/待下统计（旧备份流程遗留，页面已不再用） |
| `GET /api/live/<id>` | 单场事件，`?limit=&src=auto\|parquet\|json\|msgpack\|extra`，响应带 `src/srcMs/srcRaw` |
| `GET /api/live/<id>/sources` | 各来源条数 + 并集基准 + 每来源「缺 N 条」 |
| `GET /api/live/<id>/top` | 本场礼物/SC 排行 |
| `GET /api/export/<id>?fmt=&type=&src=` | 导出这一场。**生成**（按 `type` 过滤）：`jsonl` / `jsonlgz` / `csv`（带 BOM）/ `txt` / `xml`（录播姬 v3）/ `parquet`。**原始格式**：`orig_jsonlgz` / `orig_parquet` 直接发归档里的合并结果（按设计这两份永远存在）；`orig_msgpack` **一律按合并事件重新生成** —— `_archive` 里的源 msgpack 在双源场次中只是子集（实测 380 vs 412、976 vs 1133），发出去等于交付残缺数据 |
| `GET /api/live/<id>/cover` | 封面（走 `/api/img` 代理绕防盗链） |
| `GET /api/user/<uid>` | 查人：跨场互动聚合 |
| `GET /api/user/<uid>/blind` | 该用户盲盒盈亏 |
| `GET /api/search` | 全文搜索（需要索引）。`?q=&types=&channel=&uname=&exact=1`；`channel` 认主播 uid **也认直播间房间号**（自动换算），命中数在 `hits`，索引那批的条数在 `idxCount`（翻页 offset 用它）。单字且没有 `channel/uname` 时返回 `note` 而不查（全库扫一遍要 7~14 s） |
| `GET /api/search_danmaku` | 弹幕搜索（分页）。参数同上 + `offset/limit`，**过滤条件必须带全**，否则「加载更多」会翻出别的直播间 |
| `GET /api/blind` | 盲盒总览 |
| `GET /api/progress` | 归档总量与索引状态（旧备份流程遗留字段，页面已不再用） |
| `GET /api/health` | 健康检查 |

**录制端控制**

| 接口 | 说明 |
|---|---|
| `GET /api/recorder` | 录制端状态（读 `recorder_state.json`，>60s 视为过期）。含 `discover`：四个寻播来源的 `next_in / next_item / items_n / last{cands,started,rooms}` |
| `GET /api/recorder/live/<live_key>` | 单场实时进度 |
| `POST /api/recorder/start` \| `stop` | 启停录制 |
| `POST /api/recorder/blacklist` | 拉黑房间 |
| `GET /api/watch` | 常驻监控名单 + 各目标实时开播状态 |
| `POST /api/watch/add` | 加入常驻监控：`{"value":"123","kind":"uid"\|"room"}`（房间号会自动解析 UID） |
| `POST /api/watch/remove` | 移出常驻监控：`{"uid":123}` |
| `GET /api/config` \| `POST /api/config` | 读写 `recorder/config.json` |

**登录**

| 接口 | 说明 |
|---|---|
| `POST /api/login/qrcode/start` | 生成二维码（返回 data URL） |
| `POST /api/login/qrcode/poll` | 轮询扫码状态，成功后写 cookie + refresh_token |
| `POST /api/login/refresh` | 立即续期 |

**写操作**

| 接口 | 说明 |
|---|---|
| `POST /api/channel/delete` | 删除主播（含场次数据） |
| `POST /api/channel_action` | 加白/暂停/优先级 |
| `POST /api/add` | 添加主播（旧入口，UID 上限同为 `10^18`） |
| `POST /api/channels/manual` | 手动加入主播名单，不要求有场次；支持 `uid/uids`、`name`、`room_id`、`wanted` |
| `POST /api/channels/remove` | 把**零场次**主播移出名单；有场次的拒绝 |
| `POST /api/channel/alias` | 添加曾用名，写 `channels.name_former`，不改当前名 |
| `POST /api/channel/alias/delete` | 删除曾用名：`{"uid":...,"name":"..."}`。同时摘 `channels.name_former` 和 `主播信息.json` 的 `names`；当前名拒绝（400），不存在返回 `removed:false` |
| `POST /api/channel/rename` | 改当前昵称：直接写 `channels.name`（顺带 `主播信息.json` 的 `currentName`）；`reset:true` 恢复成最新一场用的名字 |
| `GET /api/lists` | 三份名单一次给全（watch/priority/fill）+ 当前查询间隔 |
| `GET /api/list?kind=priority` | 单份名单：目标、在播/在录状态 |
| `POST /api/list/add?list=priority` | 加名单：`{"value":"123","kind":"uid"}`（kind 可为 uid/room） |
| `POST /api/list/remove?list=fill` | 移出名单：`{"uid":123}`；在录的下一轮停 |
| `POST /api/recorder/room/stop` | 手动停止某个直播间：`{"room_id":...}`。停当前这场并归档，记入 `no_record.json`，之后不再开录（重启仍有效） |
| `POST /api/recorder/room/resume` | 解除手动停止：`{"room_id":...}`，删名单并立刻放行 |
| `POST /api/recorder/reconnect` | 手动重连一个房间：`{"room_id":...}`。不改场次、只换 WS 连接，顺带补 10 条历史弹幕，跳过鉴权排队。只允许本机 |
| `POST /api/sessions/merge` | 合并场次：`{"live_ids":[...],"target":liveId?,"dry_run":true?}`。同主播、非录制中；按类型去重后写基准场，其余目录移到 `_backups/web_merge_*` 并从索引剔除。只允许本机 |
| `GET /api/live/<liveId>/split-points` | 切分候选：按 ≥20 分钟的互动中断给出 `{at_ts,gap_ms,before_n,after_n}`（最多 8 个） |
| `POST /api/live/<liveId>/split` | 切分：`{"at_ts":毫秒,"title":?,"dry_run":true?}`。前半留原场次，后半新建目录+live_id；条数守恒 |
| `POST /api/live/<liveId>/meta` | 改场次元信息：`{"title","start_ts","stop_ts","cover_url"}`（部分字段）。写 json + parquet + state.db 并重建索引；录制中的场次 409。只允许本机 |
| `POST /api/live/<liveId>/dedupe` | 整场去重：同毫秒+同类型+同 uid+同 uname+同内容 只留一条，直接改归档文件。只允许本机 |
| `POST /api/compare/run` | 两源对照：`{"live_id":..., "path":"本机 XML/目录 " \| "token":...}`，返回 `a/b` 行（第 8 位是 `emoji` 列）、`pairs`、`only_a/only_b`、`a_emoji/b_emoji`（折算出的表情图）、`emoji_fetched`（现场补了几个）、`emoji_missing`。详见 §5.13 |
| `POST /api/emoji/learn` | 把手工配对记进表情库：`{"uid":..., "pairs":[{"a":行,"b":行}]}` 或 `{"items":[{"name","url","bracketed"}]}`；返回 `learned`（含 `scope: global\|room`）+ `note`。只允许本机 |
| `GET /api/avatar?uid=&room=` | 主播头像（`Master/info` → `x/web-interface/card` → `getInfoByRoom` 三级兜底，内存 + `_faces.json` 双层缓存） |
| `GET /api/img?url=` | 图床代理 |

### 11.8 数据库结构

**`data/state.db`（控制面，权威）**

| 表 | 字段 |
|---|---|
| `channels` | `uid` `name`（当前昵称，网页改名直接改它）`room_id` `total_lives` `status` `last_error` `updated_at` `wanted` `paused` `priority` `name_former`（曾用名 JSON），见 §5.12 |
| `sessions` | `live_key` `live_id` `channel_uid` `title` `start_ts` `stop_ts` `danmakus` `total_income` `watch_count` `max_online` `cover_url` `versions` `merged_id` `status` `attempts` `error` `folder` `records` `bytes` `updated_at` `retry_round` `anomaly` |
| `runs` | `id` `started_at` `pid` `phase` `args` `only_uid` `workers` `mode` |

**`recorder/data/danmakus_local.sqlite3`（录制库，可丢）**

| 表 | 字段 |
|---|---|
| `sessions` | `live_key` `room_id` `uid` `uname` `title` `server_start` `started_at` `ended_at` `status` `event_count` `archived` `cover_url` `source` `archive_live_id` |
| `events` | `id` `live_key` `ts` `type` `uid` `uname` `message` `price` `cnt` `emoji` |
| `gift_records` | `id` `live_key` `room_id` `ts` `uid` `uname` `gift_id` `gift_name` `num` `gift_value_coin` `paid_value_coin` `is_blind` `source` `created_at` |
| `emoticons` | `url` `name` `count` `first_seen` `last_seen` |

**`data/_index/danmakus.duckdb`（视图，不含数据）**

| 视图 | 定义 |
|---|---|
| `events` | `read_parquet('events/channel=*/year=*/part-*.parquet', hive_partitioning=true)` |
| `sessions` | `read_parquet('sessions.parquet')` |
| `v_events` | `events` LEFT JOIN `sessions` USING `live_key`（补 channel_name / title / start_ts） |
| `actors` | 每频道用户聚合（可选，缺失不影响主流程） |

### 11.9 单场目录的文件

| 文件 | 必需 | 说明 |
|---|---|---|
| `events.parquet` | 是 | 20 列：9 事件列 + 11 元信息列（见 §3.1） |
| `records.extra.jsonl.gz` | 是 | 文本真值，一行一条 |
| `场次信息.json` | 否 | 元信息，人可读；缺失时索引从 parquet 反推 |
| `封面.jpg` | 否 | 封面 |
| `records.extra.jsonl` | 否 | 原件，攒够后由 `archive_originals.py` 移入 `_archive` |
| `原始数据.msgpack*` | 否 | 原件，同上 |
| `异常标记.json` | 否 | 异常场次标记 |

### 11.10 私信机器人指令（已移出本仓库）

私信机器人现在在 `D:/msgbot`，指令与权限说明以那边的 `README.md` 为准。本仓库只提供它读的数据，
不再维护指令实现。搬运前的指令集（`/user` `/sessions` `/danmaku` `/search` `/blind`
`/follow` `/whitelist` `/help`）记录在 `docs/README-历史笔记-2026-12-05.md` §12；
新项目在此基础上加了粉丝牌侧 `/medals` `/fans` `/sname`，并把粉丝牌与弹幕合并进 `/user`
（`/profile`、`/medal` 已合并，老指令仍会转发）；`/blind` 未随迁。

---

## 12. 接手说明

### 12.0 首次部署（新机器）

1. **Python 3.11+**（实测 3.13），装依赖：
   ```bat
   pip install -r requirements.txt
   ```
2. **建录制配置**：把 `recorder/config.example.json` 复制一份改名 `recorder/config.json`。
   （这个文件不进 git，因为扫码后 Cookie 会写进去。）
3. **扫码登录**：`python bili_login.py`。没有 Cookie 时录制端连不上弹幕服务器，
   网页仍能看已有数据。
4. **（可选）接私信机器人**：它已经独立成 `D:/msgbot`，见那边的 `README.md`；
   需要填的是 `D:/msgbot/data/config.json` 里的 `sources.danmakus` 与 `admin_uid`。
5. **确认路径**：`python healthcheck.py`。它会打印解析出来的数据目录、索引条数、缺失文件。
   路径全靠 `lib/paths.py` 从 `__file__` 推，拷到任何盘符都不用改代码。
6. **建索引**（如果是把 `data/` 的历史场次一起搬过来的）：`维护菜单.bat` 选 2（重建索引），约 4~7 分钟。

> 这个仓库里**只有代码**：`data/`、`recorder/data/`、各种 Cookie 和日志都在 `.gitignore` 里。
> 数据要单独拷（`data/` 是全部历史，`recorder/data/` 是录制库），两者都可以不带，空目录也能跑。

`recorder/config.json` 里值得先看一眼的项：

| 键 | 意义 |
|---|---|
| `cookie` | 登录态，扫码后自动写入 |
| `max_rooms` | 最多同时录几个房间（默认按机器和带宽调，别一上来给太大） |
| `discover*` | 主动寻播：开关、关键词、低于多少房间才补、启动预热 |
| `follow_wait_timeout` | 关注房排队时，压住寻播最多多少秒（默认 120） |
| `reconcile_start_limit` | 每轮对齐最多开几个房间（默认 6，约 3 个/秒；建连撞 `-352` 就调小） |
| `prune_days` | 已归档事件在录制库里再留几天（默认 5，`0` = 永不清理，见 [BUGFIX_LOG.md](./BUGFIX_LOG.md)） |

### 12.1 日常起停

两种起法，随便挑一个，**不要同时开两个**：

| 方式 | 命令 | 有窗口吗 | 适合 |
|---|---|---|---|
| 后台（推荐） | 双击 `启动后台.vbs` | **没有** | 长期挂机，窗口列表干净；网页 + 录制端一起起 |
| 只看看历史 | `启动网页.bat` | 有 | 不录制，只查询 |

```bat
启动后台.vbs            :: 隐藏启动网页 + 录制端，关掉任何窗口都不影响
停止后台.bat            :: 停掉这三个进程（worker → controller → 网页）
维护菜单.bat            :: 重启网页 / 重建索引 / 体检 / 日常维护 / 清理垃圾
```

**为什么以前关窗口会把录制关掉**：旧的前台启动 bat 里的录制端是那个 cmd 窗口的子进程，
窗口一关（或点右上角 ×），进程收到 CTRL_CLOSE 就退出了；而 controller 是 worker 用
`DETACHED_PROCESS` 拉起的独立进程，所以它反而活着，看着像“控制器还在、录制没了”。

`启动后台.vbs` 用 `WScript.Shell.Run(cmd, 0, False)` 隐藏启动，不依附任何窗口；
网页起来后再由它把 worker 以 `DETACHED_PROCESS` 拉起，两者都不挂在窗口上。

跑起来之后确认三件事：

1. 网页 `#/recorder` 里「正在录制」有房间、数字在涨
2. `recorder/data/monitor.log` 里有 `connected`，没有连续 `database is locked`
3. `python healthcheck.py` 全绿（检查库、索引、目录结构、孤儿场次）

后台模式的日志：`data/_logs/webapp.out.log`（网页）、`recorder/data/monitor.log`（录制）。

### 12.2 每天其实不用管

下播会自动归档（`_stop_room` → `archive_recorder --live-key`），归档完自动增量索引
（10 分钟错峰），索引完网页立刻能搜到。**「维护菜单.bat → 4 日常维护」只是兜底**：手动补一批
历史归档 + 重建索引 + 刷新表情表，跑不跑都行，但跑之前最好确认录制端不忙（脚本里有闸门）。

值得每天瞄一眼的只有两个：

- 网页首页页脚：`有数据 N 场` 是否在涨；主播页里红色「无数据」的场次是否异常增多
- `recorder/data/monitor.log` 尾部：有没有成片的 `写库失败`

### 12.3 周期性维护

| 频率 | 做什么 | 命令 |
|---|---|---|
| 每周 | 回收合并后的旧分片（`.dropped`）和 staging 残留 | `维护菜单.bat → 5 清理垃圾` |
| 每周 | 体检：场次四处一致、索引条数与归档对账 | `python check_integrity.py` / `python _audit_sessions.py` |
| 每月 | 看 `data/_index` 体积；超过 2GB 考虑 `build_index --consolidate --apply` 合并分区 | — |
| 不确定时 | 全量重建索引（先停网页，避免文件占用） | `维护菜单.bat → 2 重建索引` |

### 12.4 故障排查：先看现象

| 现象 | 先看 | 处理 |
|---|---|---|
| 网页能开，搜不到新场次 | `data/_index/.reindex_queue` 有没有积压；`.build.lock` 是否残留 | 手动 `python build_index.py --incremental` |
| 网页打不开 | `netstat -ano \| findstr :8787`，端口被旧进程占着 | `taskkill /F /PID <pid>` 后重开 |
| 录制端「正在录制」不动 | `recorder/data/monitor.log`：`connected` 有没有、有无 `-352`/`鉴权` | `停止后台.bat` → `启动后台.vbs` |
| 日志成片 `database is locked` | 是否有归档/维护脚本在跑（`data/.archive.lock` 是否存在） | 等它结束；持续不消就查 `_spill/` 是否在长 |
| 主播页同一场出现两次 | 合并去重是否退化（应走 `liveId`） | 见 CHANGELOG 0.7.20 边界三 |
| 下播很久没归档 | 录制库 `status` 是否还 `recording`、`.archive.lock` 是否被卡死进程占着 | 直接 `python archive_recorder.py --unarchived-only --apply` |
| 索引只剩几百个频道 | 是不是两个索引进程并发跑过（`events_old_*` 目录存在） | 见 CHANGELOG 0.7.17「并发索引事故」 |

### 12.5 不要做的事

- **不要在录制中跑会写录制库的脚本**：`backfill_gifts.py`、`fix_v2_ts.py`、网页「删除主播」。
  闸门会拦，`--force` 能强闯，但强闯就是拿那几小时的弹幕赌。
- **不要手改 `data/state.db`**：主播名、曾用名、归档标记都有对应接口，手改会跟
  `主播信息.json`、索引里的 `sessions.parquet` 脱钩。
- **不要删 `data/<uid>/<场次>/` 里的 `records.extra.jsonl.gz` 或 `events.parquet`**：
  前者是真值，删了 parquet 也重建不出来。
- **不要在另一个索引进程还在跑时再起一个**（锁会拦住，但别 `--force` 绕过）。

### 12.6 改代码的规矩

| 改了 | 必须重启 |
|---|---|
| `webapp.py` / `web/*` | 网页进程（`维护菜单.bat → 1 重启网页`）；前端改完 Ctrl+F5 |
| `recorder/controller.py` | 只重启控制器（不影响正在录的连接，`重启后台录制端`） |
| `recorder/monitor.py`、`store.py`、`ws_recorder.py` | 整个录制端（会断开重连所有房间，每房缺 1~2 秒；场次会接回同一条记录，不拆场） |
| `archive_recorder.py`、`build_index.py` | 不用重启，它们是独立进程，每次都是新的 |

改完至少跑一遍：`python healthcheck.py` + 网页 `#/recorder` 看一眼 + 归档预演
（`python archive_recorder.py` 不带 `--apply` 应该是「待归档 0」）。

新变更写进 `docs/CHANGELOG.md`，并在 `docs/UPDATE_LOG.md` 的索引表补一行；纯 bug 修复再记入 `docs/BUGFIX_LOG.md`。
根目录 `README.md` 只保留基础功能介绍与 FAQ，不再写更新日志或 bug 修复流水账。

---

*最后更新：2026-12-18 · 文档拆分：基础介绍与 FAQ 留在根目录 README，技术手册在本文件，更新日志与 Bug 修复日志已独立*
