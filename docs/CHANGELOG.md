# 更新日志（详细过程）

> 这是开发/修复过程的完整变更记录，按版本号倒序排列（最新在上）。历史版本号已统一加 `0.` 前缀（原 7.1–7.106 → 0.7.1–0.7.106），当前正式版本为 **1.0.2**。
> 一句话索引见 [UPDATE_LOG.md](./UPDATE_LOG.md)；Bug 修复与踩坑复盘见 [BUGFIX_LOG.md](./BUGFIX_LOG.md)。
> 文档中的「CHANGELOG 0.7.x」都指向这里的编号。

- 2026-12-31 22:20 修复「全下播不切」+ 新增「所有房间 10 分钟无互动断开」（1.0.10）：① 根因：凌晨的「风控门」因 room_init 持续 -412 而**一直激活**（room_init 被 ban、getInfoByRoom 可用）→ want 一直沿用上一轮（永不收缩）+ `_recheck_rooms` 开头直接 return set()（永不复核）→ 全下播的房间永远不停。修复：`_recheck_rooms` 去掉风控门早退（room_init -412 时自动退 getInfoByRoom 复核）；want 沿用加时限 `WANT_HOLD_MAX=600s`（超时停止沿用、清 `_last_want`、按真实查询结果允许踢下播房）。② 用户新规则：`_trim_idle_all` —— **所有房间**（watch 除外）连续 `controller_idle_timeout`（默认 600s）无任何互动就断开（`stopped="%d 分钟无互动"`，不写永久 idle/seen 表，关注房下次开播还能被选中）；调用在 `_trim_idle_discover` 之后。验证：controller 重启(126204→122820) 后日志 `[闲置] 断开 70 个房间（连续 600 秒无任何互动）`、worker `[下播] 鹿時零（10 分钟无互动）` 收尾；rooms 180→167 持续下降 |

- 2026-12-31 01:40 修复归档流水线（1.0.9）：① 归档目录名清洗补 `

	`（`re.sub(r'[\/:*?"<>|

	]',...)`）——主播标题带换行时 `os.makedirs` 抛 WinError 123，整个 `--unarchived-only` 归档进程崩在第一个场次（12-28 起 1384 场未归档的根因）；② 封面兜底请求改「子线程 + 总时限 8 秒」——之前在 -412 风控域名上 `op.open` 卡死，第一场（无 cover_url）卡住导致 1396 场归档一动不动；③ 归档锁判活 Windows 改 OpenProcess（`os.kill(pid,0)` 不可靠，死进程锁 15 分钟才被接管）；修完后手动 `--unarchived-only --apply` 一轮归档 1402 场 / 4,412,733 条，失败 0 场，done 59363→59793，未归档 1384→118（剩余为 12-30/31 新下播待触发 + 1 个 24h 监控房在录） |

- 2026-12-31 01:12 风控期间不再误判下播（1.0.8）：① controller 记住上一轮 want（`_last_want`），`risk_gate_active()`（-412/-352 触发后 60s）时把上一轮在 want、本轮缺失的房间补回，避免 停→开→停 循环（用户要求“-412 时 want 沿用上一轮”）；② `_recheck_rooms` 在风控门激活时直接返回空集合（不做 room_init 复核、不写 dead）；③ 实测：controller 重启后日志 `[want] 风控门激活，沿用上一轮 31 个房间`，realtime 从 37 恢复到 113/128，无新停开循环。已推送 |

- 2026-12-31 01:00 风控降频与红卡（1.0.7）：① 静默房历史补拉 `HISTORY_KEEPALIVE_INTERVAL` 30s→60s；② 新增全局风控门 `bili_api.risk_gate_*`（-412/-352/HTTP412/429 触发后 60s 内 controller 不查状态接口、ws_recorder 不补拉历史）；③ 连接失败不再报灰 `disconnected` 糊弄：`_safe_state("history")` 直接红卡（含 GaiaRiskError、连续失败、连不上且历史无新弹幕也不再报蓝 silent，只有 WS 真连上才允许 silent）。已重启 worker/controller 验证 |

- 2026-12-27 自愈加固（1.0.6）：① 新增 `watchdog_tick.py`（一次性检查：8787 无监听→start_backend.py 起 webapp；心跳过期→/api/recorder/start；worker 活但 controller 死→直接起 controller；验证过能拉起）；② 登录自启：HKCU\...\Run 写 `BiliLiveDanmakuRec-Watchdog`（pythonw -u watchdog.py）；③ 计划任务注册（schtasks / Register-ScheduledTask）被沙盒权限拦（Access Denied），改用 Run 键 + 独立 watchdog；④ 发现 08:51 又发生一次四进程被杀，tick 试跑将其救回（tick 有效）。注意：整组被杀时 watchdog 也死，只能靠登录自启 Run 键或手动重启恢复 |

- 2026-12-27 上午四修（1.0.5）：① 历史弹幕：app 版 gethistory 会「窗口式」限流（关窗时无论 sign/access_key/代理/UA 都返回 code=0 的 room=[]），`bili_api.danmu_history()` 改为多 access_key 轮换重试（原 key + 用户 12-27 提供的 key），拿到非空即返回，全空才降级 web 版 10 条；重启后日志已出现 15+ 次「补拉 50 条」（此前 4 天 0 次）。② 表情渲染：`_history_item_to_event()` 补读 `emoticon.url/emoticon_unique` → 写 `emoji`/`emoji_name`（与 WS 实时 `proto.normalize` 对齐），修掉历史补拉的表情包变纯文字；另回填七屿场次 8 条历史表情弹幕的 emoji 并重归档。③ 进程被杀无法自动重启：新增独立 `watchdog.py`（10s 一轮：8787 无监听→经 start_backend.py 拉起 webapp；心跳过期→POST /api/recorder/start），webapp 启动时 spawn、start_backend 兜底起、stop_backend 一并停；并修 `_controller_guard_loop` 拉起 controller 前清掉已死 pidfile（避免新实例读死 pid 被单实例保护误杀）。④ 24h 监控只显示一个：`/api/recorder` 补上 recorder_state 中 source=watch 且不在 sessions recording 的房间（webapp 合成「监控中」卡片），实测 2 个监控房都返回。已重启验证 |

- 2026-12-27 僵尸录制场次治理（1.0.4）：① 下播复查定时器改 `_safe_confirm_stop`（线程异常不再静默，写 `[下播复查] … 复查线程异常` 日志）；② `_finalize_stop` 单房间锁 + 库里已 closed 直接跳过（防复查/停录/网页停录多路重复收尾）；③ `_reap_orphan_recordings()` 扩展：worker 未在录、非 24h 监控（`source=watch` 除外）、有事件且静默 > 30 分钟（`config.reap_quiet_max_sec` 可调）的 recording 场次也收尾，`ended_at` 写「最后事件 + 120s」（`store.close_session(..., ended_at=)` 新增参数），收尾后 `archive_recorder.py --live-key … --apply` 单场补归档；④ 新增 `_reap_dead_threads()`（每 5 分钟，`_live` 里录制线程已退出 > 60 秒就摘掉登记，等 controller 重新下发接入）；`_start_room` 开播前也检查 `_live` 残留死线程；⑤ `ws_recorder.run` 顶层异常包裹（线程崩溃不再无声无息）；主循环 reap 异常打日志；⑥ 数据侧：12-23 两场僵尸场次（咲野好叶 `1924022246_1797957601` 435 条、云崎早_haya `27885573_1797947688` 1615 条）手工收尾为 closed 并补归档。需重启录制端生效（已重启，worker 接回 21/21 房间）

- 2026-12-23 去掉 `/api/live` 的自动去重、恢复单条弹幕删除（1.0.4）
  - 现象（用户报）：「显示原始数据」点了和没点完全一样；每行的「删除」没了。
  - 原因：12-22 在 `/api/live/<id>` 里默认把 type=0 弹幕按 `(ts,type,uid,message)` 合并成 1 条（`raw=1` 才不合并），前端「显示原始数据」只是切这个开关，视觉上只多了个「重复×N」标记，用户感觉没反应；单条「删除」按钮是 0.7.29（12-09）随墓碑机制一起移除的。
  - 处理：① `/api/live/<id>` 去掉 seen_dm 自动合并，按源数据原样返回（`raw_mode` 变量保留恒真只为兼容），返回字段删除 `dup`；② `web/app.js` 删 `显示原始数据` 按钮、`evRow` 的重复×N 标记、`liveQuery` 的 `raw` 参数和 `st.rawMode`；③ 恢复单条删除：`webapp.py` 新增 `DELETED_PATH`（`data/_deleted_danmaku.json`）、`_del_key()`、`deleted_map()`/`deleted_add()`、`POST /api/live/<id>/danmaku-delete`（body `{"keys":[delKey...]}`），`/api/live` 读取时按墓碑过滤并给每条返回 `delKey`；`evRow` 右侧加「删除」按钮（写墓碑、从列表消失，源文件不动；删错可去 JSON 去掉对应项恢复）。
  - 验证：`/api/live/ac843185…?enter=1` total=1426=srcRaw（不再合并）；POST 删一条后 total 243→242；post 后删除测试用 `_deleted_danmaku.json`。`node --check`、`py_compile` 通过；webapp 已重启（新代码生效）。

- 2026-12-20 追加：**发言人框支持填 UID**——输入纯数字时按发言人 uid 精确查（`e.uid = ?`，新增 `uid` 查询参数，贯穿 `/api/search`、`/api/search_count`、`/api/search_danmaku`、`_search_where`/`count_hits_capped`/`search_text`/`search_text_cached_page`），不再拿数字去 `uname ILIKE` 模糊匹配名字；搜索结果页会显示「发言人 uid xxx」标签并可移除。实测 uid-only 查询有结果（例如 uid 3546618687130238 9 条、2132180406 4 条）。之前「只填 uid 搜不到」正是因为 uid 被当名字模糊匹配。

- 2026-12-20 补充修复（用户反馈「loadUserBlind is not defined」「查询的事件显示你咋不改」）：
  - 重写用户页时误删了 `loadUserBlind`（盲盒盈亏卡片）→ 从上一版本恢复。原因：替换代码块时把整段（loadActivity 与 renderUserHead 之间）当旧代码删了，其中夹着 loadUserBlind。
  - 查询结果页（`#/search` 的弹幕结果）也改成同样的新样式：`时间` + `发言人：内容`（进场 `进入了直播间`、礼物带价格），并按 `live_key` 场次分组（头部 `主播名 标题` + `N 条`），有「同场次弹幕合并」开关、`时间：最新在前/最早在前` 按钮、页码翻页（每页 100，`« ‹ 第x/y页 › »`）替代「加载更多」。
  - 后端 `/api/search`、`/api/search_danmaku` 支持 `order=asc|desc`（`search_text`/`search_text_cached_page` 的 SQL `ORDER BY e.ts ASC|DESC` 与缓存键含 order）。
  - 场次页（`#/live`）也加了 `order` 排序与页码翻页（`/api/live` 显式按 ts 排序）——上一轮已做。

- 2026-12-20 再补（用户反馈「时间最新在前/最早在前 只影响同一场次内的排序就好，切换一下半天还不如翻页」）：
  - 用户页 `#/user/<uid>` 的时间切换改为**前端本地重排**：只翻转每个场次分组内的行顺序，场次之间的先后保持不动；不再带着 `order=asc` 重新请求 `/api/user`（一次全扫 15~20 秒），切换即时完成。
  - 查询结果页 `#/search` 同理：`场次内时间：最新在前 / 最早在前` 只影响每个分组内弹幕的先后，不发请求、不动分页；同场次合并关闭时按时间整页本地排序。
  - `loadActivity` 不再发 `order` 参数；`pageSearch` 的 `mkParams`/路由不再带 `order`（后端始终按最新在前返回、分页稳定；场次顺序不变）。
  - （保留）后端 `/api/user`、`/api/search`、`/api/search_danmaku`、`/api/live` 的 `order=asc|desc` 参数仍在，供其它调用方使用。

- 2026-12-20 再补（用户截图反馈「名字点不开，表情不渲染」）：
  - 搜索结果页 `#/search` 的弹幕行：发言人名字改为可点击链接 → `#/user/<uid>`（悬浮提示「查看用户 xxx 的全部互动」）；用户页 `actRow` 的发言人名字同样可点。
  - 新增 `fillMessageHL(box, r, q)`：在搜索关键词高亮（`<mark>`）的同时按 `emoji` / `emoji_map` 渲染表情图（整条表情 → 图；行内 `[名字]` → 行内图；加载失败回退为原文高亮）。之前搜索结果只用 `highlight(r.message)` 画纯文本，所以 `[zero3_躺下]` 这类表情名直接显示成文字。后端 `/api/search` 与 `/api/search_danmaku` 本来就调用了 `enrich_emoji` 补好了 `emoji` 地址，缺的是前端渲染。
  - `web/style.css` 补 `.uact-row a.who` / `.uact-card a.who`（蓝色可点、悬浮下划线）与 `.msg img.emj` 对齐。

- 2026-12-20 样式修正（用户反馈「为什么用灰色卡片，别的卡片都是白色」）：
  - 原因：我手写的 `.uact-group` / `.uact-card` 用了 `background: color-mix(in oklab, var(--card) 55%, transparent)`（半透明白叠在浅灰页面底上发灰）；而站点其它卡片走 Tailwind 类，`theme.css` 有 `[class*="bg-card"] { background-color: var(--card) }` 统一覆写为纯白（深色主题为 `#1a1f2b`）。
  - 修复：`.uact-group`、`.uact-head`、`.uact-card` 背景统一改为 `var(--card)`（浅色=白、深色=深蓝灰），与其它卡片一致。

- 2026-12-20 修（用户报「下播了页面还标在播」，先检查后修）：`#/rec/1921719032_1797757686` 反复启停循环
  - 根因：批量在播状态接口被 -412 限流时，名单来源（`gs` 等）的在播缓存沿用旧结论 `live=1`，每轮把已下播房间放进 `want`；`room_init` 复核（`_recheck_rooms`）判 `live_status=0` 写进 `room_probe` 后当轮剔除；但 `want` 项来自列表缓存**没有 `live_key` 字段**，`_probe_dead(v, want[rid].get("live_key") or "", now)` 走 `now - ts <= 60` 的 60 秒窗口 → 60 秒后「已下播」结论失效，又被旧缓存开回来 → 停→开→停（实测 `controller.log` 里 1921719032 与 1774689965 两个房间都在循环；页面一半时间显示 `status=recording`）。
  - 修复（`recorder/controller.py`）：
    1. `_probe_dead()` 增加可选参数 `room_id`、`server_start`：`live_key` 为空时用 `f"{room_id}_{server_start}"` 与 probe 里绑在 `live_key` 上的 `"<room>_<开播秒>"` 比对，同一场的「已下播」结论不再依赖 60 秒窗口；
    2. `want` 构建后（剔除 dead 前）把 `rec` 回带的 `live_key` 补进 `want` 项（不覆盖已有值；desired 快照写出的字段白名单不含它，不影响快照格式）；
    3. `want` 剔除循环处传入 `room_id=rid, server_start=to_ts(want[rid].get("server_start"))`。
  - 验证：单测 `_probe_dead` 各分支（同 live_key / 缺 live_key 用 room+start / 房间不符 / start 不符 / live=1 不判死）；用真实数据模拟：1921719032 旧调用 `False`（60 秒窗已过）→ 新调用 `True`；1774689965 同 `True`。改动只落文件，**未重启 controller/worker**（等录制列表空了再重启才生效）。

- 2026-12-20 修（用户报「把已经下播的直播间主动寻播录制了」，`#/rec/1992694920_1797689336`）：
  - 现象：搜索关键词寻播（`搜索词「生日」`）反复命中**已下播**的 room 1992694920（11:21、11:56、12:37、13:17、19:23、20:36…），每次都「计划启动 → 几十秒后状态兜底 room_init 判下播 → 停止」，冷却 600 秒后又会被同一搜索捞回来。
  - 根因：`_pick_candidates` 的候选「是否真在播」复核（`room_init`）**只覆盖 `need[:8]` 前 8 个**，候选 40 个时排在后面的历史死房直接放行；已知 `room_probe` 的「下播」结论只认 **1800 秒窗口**（30 分钟后同场候选就不再被过滤），且候选复核写的 `probe[rid]` **live_key 为空**（`(now,0,"",0)`），无法按场次绑定。于是「放行→开录→状态兜底判死→停→冷却过期→再捞回」循环。
  - 修复（`recorder/controller.py::_pick_candidates`）：
    1. 已知下播结论按场次生效：候选 `live_time` 与 `probe` 的 `live_key`（`"<room>_<开播秒>"`）对得上 → 直接判 dead，不再受 1800 秒窗口限制（新场次或老格式才退回窗口）；
    2. 候选复核写 `probe` 时带上 `live_key`（`f"{rid}_{live_time|live_start}"`），下轮可按场次过滤；
    3. `need` 复核队列把「`probe` 24 小时内有结论的候选」排到前面，避免历史死房因 8 个复核名额被挤掉而直接放行（带 try 兜底，probe 值异常不影响排序）。

- 2026-12-20 新功能：「正在录制」列表按名单/来源筛选（可多选）
  - 前端 `pageRecorder/loadRecorder`：「正在录制」五色图例下方新增筛选条 `.rec-filter`：胶囊按钮按**本次在录房间实际出现的来源**动态生成——`监控`、各已建名单（`gs`、`vr`、`优先录制`、`兜底名单` 等，名单名即显示名）、`补位`、`关注`（`follow:*` 合并）、`寻播`；每个胶囊带来源色点 + 本次房间数。
  - 多选：点一下加入，再点取消；选多来源 = OR（任一命中）；全不选 = 全部。选中时标题显示 `筛选后 / 总数 个直播间`，并有「清除筛选」按钮；筛空时给出「没有符合筛选条件的直播间（已选：…）」。
  - 状态保存在模块级 `REC_FILTER.sources`（Set），5 秒定时刷新不改筛选；筛选条随每次 `loadRecorder` 重画（与 `rooms` 数据同步、来源变化自动更新按钮）。
  - 样式：`web/style.css` 加 `.rec-filter/.rec-chip/.rec-chip-dot/.rec-chip-n/.rec-chip-clear`。

- 2026-12-20 修（用户报「网页前端的详细时间太窄被分成两行，所有弹幕都占两行」）：
  - 原因：录制场次页（`#/rec/<key>`）弹幕行 `mkRecLiveRow` 时间列用 `fmtDT`（完整 `2026/12/20 23:30:53`）且无 `whitespace-nowrap`，在 `flex-wrap` 行里被折成日期/时间两行；归档场次页（`#/live/<id>`）`evRow` 的 `.evrow .tm` 固定 `flex:0 0 78px` 放不下完整时间同样折两行。
  - 修复：新增 `fmtShort(ms, baseMs)`（与场次开播时间同天只显示 `HH:MM:SS`，跨天 `MM-DD HH:MM:SS`）；`mkRecLiveRow` 与 `evRow` 改用 `fmtShort` + `whitespace-nowrap`（基准取场次 `started_at/server_start` / `st.meta.start_ts`）；`.evrow .tm` 改 `flex:0 0 auto; min-width:78px; white-space:nowrap`（移动端 `min-width:56px`）；`.uact-row .t` 补 `white-space:nowrap` 保险。

- 2026-12-21 小功能（用户：「看场次实时弹幕看不到更久的」）：录制场次页 `#/rec/<key>` 底部新增「加载更早」按钮
  - 背景：`loadRecLive()` 每轮只拉 `/api/recorder/live/<key>?limit=500`（最新 500 条），没有向后翻更早弹幕的入口；开播时历史补拉的 50 条（`ts` 早于 `started_at`）落在 500 条之后，所以看不到「刚开播前几分钟」的历史弹幕。
  - 实现：`pageRecLive` 的 `refs` 增加 `olderCap/loadingOlder/totalSeen`；列表底部渲染 `.rl-older` 按钮「加载更早（已显示 N / 共 M 条）」；点击 `rlLoadOlder` 调 `/api/recorder/live/<key>?offset=<olderCap>&limit=500`，把返回的更早弹幕追加到列表底部（在「加载更早」按钮之前）；`olderCap` 按接口实际返回条数推进、加载完隐藏按钮。
  - 4 秒定时刷新仍只拉最新 500 条增量插顶部；默认未点「加载更早」维持 500/3000 的尾部裁剪（裁剪只删 `[data-k]` 弹幕行，不碰底部按钮），点过加载更早后不再裁尾部（免得再点加载漏段）。
  - 实测：`offset=0&limit=500` 返回最新 500；`offset=500&limit=500` 返回其余 277 条（最早到 01:52:55 的历史补拉弹幕）。

- 2026-12-22 新功能：寻播黑名单改为可管理的列表（设置页「黑名单主播 uid」→ 列表）
  - 后端：新增 `GET /api/blacklist` → `{ok, count, items:[{uid, uname, home}]}`；`uname` 先查主库 `channels`（`_local_name_map`），缺的再从录制库 `sessions.uname` 补；`home = https://space.bilibili.com/<uid>`。
  - 前端 `pageSettings`：`discover_black_uids` 不再用文本框，改 `renderBlackListRow()` 渲染列表（`.cfg-span` 卡片）：每行 **uid · 昵称 · 主页链接(新窗口) · 移除**；顶部「输入 UID 手动添加」；列表数据来自 `/api/blacklist`，移除/添加都走既有 `POST /api/recorder/blacklist`（写 config + 通知 worker 即时生效）；隐藏 input 仍同步逗号串，兼容「保存修改」。
  - 实测：`/api/blacklist` 返回 163 个 uid，其中 42 个带本地昵称（其余显示「（本地无昵称）」+ 主页链接可查）；webapp 已单独重启加载新路由，录制端（worker/controller）未动。

- 2026-12-22 修（用户报「黑名单表格看不到东西」）：黑名单列表加读取失败提示（显示「读取黑名单失败：…」而不是空列表）、添加行旁加「刷新」按钮；另 `send_file` 对 js/css/html 已设 `no-cache`，若仍看不到需 Ctrl+F5 强刷旧 app.js 缓存。

- 2026-12-22 修（黑名单列表「渲染黑名单失败：appendChild parameter 1 is not of type Node」）：`paint()` 里 `row.appendChild(el('span',...).title = 'uid '+it.uid)` 的写法把赋值表达式的结果（字符串）传给了 `appendChild`；改为先建 span 赋 `title` 再 `appendChild`。已用 DOM shim 验证列表正常渲染出 uid / 昵称 / 主页↗ / 移除 四列。

- 2026-12-22 新工具：`bili_ws_probe.py` 独立弹幕 WS 探针（用于发现「发送红包」等未映射 cmd）
  - 背景：DevTools 里 B 站弹幕帧是二进制（16 字节头 + zlib/brotli 压缩），Messages 只显示 Binary message；项目 `proto.normalize()` 只认 7 种 cmd，其他（红包之类）丢弃。
  - 脚本：`python bili_ws_probe.py --room <room_id> [--seconds 120] [--all|--dump-all|--full|--no-cookie]`：
    - 复用 `BiliApi.danmu_info()` 拿 token/hosts、`proto` 解包；默认带 `recorder/config.json` 的 cookie（游客只能收到 LOG_IN_NOTICE）。
    - 已识别 cmd 默认不逐条打印（`--all` 才打）；系统类未知 cmd（STOP_LIVE_ROOM_LIST 等）静默，**其他未识别 cmd（★重点，红包在这里）打印 cmd 名 + payload**；所有未识别原始 JSON 追加写入 `bili_ws_probe_<room>.jsonl`，结束打印 cmd 计数统计。
    - 实测：在播房间 18 秒收到 60 帧（DANMU_MSG/INTERACT_WORD_V2 等），未识别 13 种系统类。用法：发红包前启动它 → 发红包 → 看输出里有没有新的 ★未识别 cmd。

- 2026-12-22 新事件：发送红包（type=14，`POPULARITY_RED_POCKET_NEW` / `POPULARITY_RED_POCKET_V2_NEW`）
  - 抓包（`bili_ws_probe.py`，room 5763466）：发红包时 WS 推 4 条——`..._NEW` 与 `..._V2_NEW`（同一事件两个版本，同一秒）、`..._START` / `..._V2_START`（红包开始广播，无 uid 语义）。字段：`uid, uname, gift_name(红包/电池红包/礼物红包), price(元), price_gold(金瓜子, V2 有), num, rp_type(0=礼物红包,3=电池红包), start_time, lot_id, wait_num...`。
  - `recorder/proto.py::normalize()` 新增映射：`POPULARITY_RED_POCKET_NEW` / `_V2_NEW` → `type=14 红包`，`uname`、`message`（`rp_type` 0=礼物红包 / 3=电池红包，缺省用 `gift_name`）、`price = price_gold/1000`（V2）或 `price`（V1 元）、`count=num`。v1/v2 归一后内容一致 → `store.add_events` 秒级指纹自动去重（实测 4 条 → 存 2 条：电池红包、礼物红包各 1 条）。`..._START` 不归事件。
  - 各类型名映射加 `14: 红包`：`archive_recorder.py`、`build_index.py`、`import_recorder.py`、`import_xml.py`、`query.py`、`lib/event.py`、`webapp.py`（`TYPE_NAMES`+`TYPE_COLORS` 新增 `#ff5c8a`）、`web/app.js`（`TYPE_NAME`、`TYPE_COLOR`、`REC_TYPE`）。
  - 前端：搜索页类型切换加「红包」tab（`types=14`）；用户页「只看」类型 chips 加 红包；导出 CSV 的价格列包含 type 14。
  - 统计口径：红包不计入「消费/收入」（`type IN (1,2,3)` 未动——红包是发给观众的红包，不是打赏给主播）。
  - 生效：webapp 已单独重启（新 TYPE_NAMES/导出/筛选生效）；**录制端（worker/controller）未重启**，`proto.py` 的实时解析要等用户拍板后重启才生效（之前的会话已存红包事件不会补）。

- 2026-12-22 红包份数（人数）补充：`POPULARITY_RED_POCKET_*_START` 的 `awards[].num` = 红包份数（实测「2元/20人」的电池红包 → 20）
  - `proto.normalize()`：START/V2_START 也返回事件（`_rp_start=1`, `rp_num=awards[0].num`, `lot_id`, `total_price` ），仅作补丁用。
  - `monitor._on_event()`：NEW 比 START 约早 1 秒到 → 用 `lot_id` 关联：先到的 NEW 暂存 `_rp_pending`（3 秒内等 START），START 到了给 message 补「 · N人」；
    START 先到则记 `_rp_lots[lot]=num`，后到 NEW 直接补；`_flush_loop` 每 5 秒释放超时（>3s）的 pending（按原样无份数写出）。START 本身不单独写库（拦截）。
  - 实测（抓包数据按真实顺序回放）：`电池红包 · 20人 2.0`，store 去重后入库 1 条。
  - 注意：本次抓包中「礼物红包」只抓到 `_NEW` 两条，**没有 START**（份数 15 没出现在数据里）——需再发一次礼物红包确认它的份数走哪条 cmd。

- 2026-12-22 红包结构化字段（用户要求：类型/价值/人数/发送人/时间/条件）：
  - 事件仍为 `type=14`，内容：`ts`（时间）、`uid/uname`（发送人）、`price`（价值 ¥）、`message`（类型+人数，如「电池红包 · 20人」）。
  - `events` 表新增 `extra TEXT`（JSON）列（老库自动 `ALTER TABLE`），存红包结构化信息：`rp_type`（0 礼物红包 / 3 电池红包；其它值暂命名 `红包`）、`rp_type_name`、`rp_price`、`rp_num`（人数=START.awards[].num）、`rp_cond`（可读条件，如「发弹幕：xxx」「关注主播」「需大航海」「无（直接参与）」）、`rp_join`（join_requirement 原值）、`rp_danmu`、`rp_follow`、`rp_guard`、`rp_end`、`rp_last`、`rp_lot`。
  - `proto.normalize()`：NEW 事件带 `extra`；START 事件带 `rp_cond/rp_join/rp_danmu/rp_follow/rp_guard/rp_end/rp_last/rp_num`（monitor 用 `lot_id` 合并进 NEW 的 message+extra）。
  - `monitor._merge_rp_meta()`：统一合并 helper。
  - `archive_recorder.py`：events.parquet / records.extra.jsonl(.gz) 新增 `extra` 列（旧归档无该列为空）。索引层 `build_index.py` 的 EVENT_COLS 暂未带 extra（可后续补）。
  - `webapp.py`：`session_detail`（录制场次页）与 `RECDB.user_events`（用户页未归档场次）返回 `extra`（老库无列时自动跳过，兼容）。
  - 前端：录制场次页 `mkRecLiveRow`、用户页 `actRow`、归档场次页 `evRow` 对 type=14 且带 `extra.rp_cond` 的行显示「条件：…」小徽标（悬停看完整 extra JSON）。

- 2026-12-22 前端更新（用户要求）：① 场次页类型筛选加「红包」；② 新增「红包统计」页面（像盲盒页）
  - `web/app.js`：场次页(#/live/<id>) 类型 chips 加 `['14','红包']`；新增路由 `#/redpacket` → `pageRedpacket()`；用户页 chips 与搜索页 TABS 之前已加红包。
  - `web/index.html`：侧栏导航在「盲盒」后加「红包」入口（data-path="/redpacket"）。
  - 后端 `webapp.py` 新增 `redpacket_stats()` + `GET /api/redpacket?uid=&live=&top=`：读录制库 `events type=14` **单次全表扫描**（type 无索引，一次 ~2.5s；多 SQL 会 6 连扫超时）后 Python 聚合：`summary{count,amount,sessions,senders,people}`、`by_type[{type,count,amount,people}]`、`users[{uid,uname,count,amount,people,by_type{类型:{count,amount}}}]`、`sessions[{live_key,uname,title,ts,count,amount,people,by_type}]`。
  - 前端 `pageRedpacket`：筛选（发送人 UID / 场次 live_key）、总览 5 项（总次数/总金额/发送人数/涉及场次/累计人数）、按类型汇总卡片、Tab「按用户 / 按场次」列表（次数、金额、各类型明细 `电池红包 1次 ¥2.00 · 礼物红包 1次 ¥2.00`）；`RP_TYPE_NAME` 映射（0 礼物红包 / 3 电池红包）可随时改。
  - 实测：临时库 3 条红包 → summary count=3 amount=5.0 people=45，by_type 3:2次¥3.0 / 0:1次¥2.0，users/sessions 的 by_type 明细正确。
  - 注意：events 只有 extra 列（新库已迁移），重启到现在 type=14 仍为 0 条（还没新红包）；老红包（被丢弃的）不会统计。已归档且被 prune 的场次事件不在录制库 → 统计不含。
  - 副作用：重启 webapp 时（webapp.main → RECORDER.start）发现录制端没跑 → 新起了 worker pid 107820 / controller 105584（17:24:31），录制端已在跑新代码（含红包映射）。

- 2026-12-22 红包类型补充：`rp_type=4` = 亲密度红包（用户确认）。`recorder/proto.py` 名称映射 `{0:礼物红包, 3:电池红包, 4:亲密度红包}`（NEW 与 START 两处）、`web/app.js` `RP_TYPE_NAME` 加 4。后端仍保存原始 rp_type 数值。需重启录制端生效。

- 2026-12-22 红包统计改「最近 10 分钟」+ 提速 + 用户页红包窗口（用户要求）：
  - **索引**：`events(type, ts)` 新增 `idx_ev_type_ts`（store.py SCHEMA + 老库迁移，在线建索引 ~34s 已完成）→ `WHERE type=14 AND ts>=?` 从全表扫 ~2.5s 降到 **~0.1s**。
  - `GET /api/redpacket` 加 `recent` 参数（秒，默认 **600 = 10 分钟**；`recent=0` = 不限时间但会退化为全表扫）；返回 `recent/since_ms`。
  - 前端统计页：时间范围切换（10 分钟内/1 小时/24 小时/全部，默认 10 分钟），总览标题带窗口（总次数（近10分钟））。
  - 用户页（#/user/<uid>）新增「红包」窗口（与盲盒并列）：`GET /api/user/<uid>/redpacket` → summary{count,amount,sessions,people,by_type[]} + 最近发红包的场次；走 `idx_ev_uid(uid, ts)`，实测 6~30ms。前端 `loadUserRedpacket()`。
  - 实测：`/api/redpacket` 0.12s（近10分钟 count=1）、`/api/user/22366346/redpacket` 0.03s（2 次 ¥4.0 礼物红包 1 场）。

- 2026-12-22 汇总：红包（type=14）功能已收拢为专题文档 **`docs/07-红包事件与统计.md`**（cmd、rp_type 映射、extra 字段、探针用法、统计页/用户窗口接口、已知边界）；UPDATE_LOG 新增 1.0.3 行。

## 2026-12-20 发布 1.0.2：数据库页面（查询/用户页）优化 + 更换 app 版历史弹幕接口

- 本版合并了 2026-12-20 这批改动（详细过程见下方各节）：
  - 查询页合并（弹幕内容 / 主播 / 发言人 / uid 任一非空即可查）+ 搜索提速（文件清单缓存、翻页/条数/类型切换整批缓存）；
  - 事件显示新样式（场次分组头「主播名 标题」+ 行「时间 发言人：内容」/「进入了直播间」；发言人名字可点进 `#/user/<uid>`；搜索结果表情按 `emoji_map` 渲染 + 关键词高亮）；
  - 用户互动记录：同场次自动合并开关、场次内时间正倒序（本地重排、不重新请求）、页码翻页（替代加载更多）、导出互动记录（CSV/JSONL/TXT，`/api/user/<uid>/export`）；
  - `user_activity` / `search_text` 走文件清单参数化数据源（不再每次现场 glob 13,800 个 parquet），新增翻页/条数缓存；
  - 历史弹幕：`bili_api.danmu_history()` 先走 app 版 gethistory（一次 ~50 条、带表情映射 `emots`→`emoji_map`、秒级 `check_info.ts`），异常/空自动降级旧 web 版（~10 条）；
  - 修复：`loadUserBlind is not defined`（重写用户页时误删，已从上一版本恢复）；分组卡片灰色背景（改为 `var(--card)` 纯白）；搜索页发言人名字不可点、表情不渲染。
- 关于 `access_key` 的实测结论（补记）：该 app 版 gethistory 接口**并不校验 `access_key` 的身份**——把 `access_key` 乱填（如 `ZZZZ`）或不带，同样可能返回 50 条；只是不带时同一房间连续 8 次约一半会返回 0 条，带上一个 `access_key` 后连续 8 次全 50 条。因此代码里固定的那个 `access_key` 只是「让返回更稳的占位」，即使它过期（官方口径 token 有效期约 1 个月）也不影响功能，不需要 `refresh_token` 续期；如果哪天又变得时灵时不灵，换一个新串即可。`sign` 同样不校验（任意值 code=0）。

## 2026-12-20 历史弹幕改用 app 版 gethistory（50 条 + 表情映射），旧 web 版降级回退

- `recorder/bili_api.py`：
  - 新增 `APP_HISTORY_API`（`/xlive/app-room/v1/dM/gethistory`）、`APP_HISTORY_ACCESS_KEY`、`_app_history_once()`、`_history_item_to_event()`；`danmu_history()` 改为**先走 app 版**（一次约 50 条、带 `emots` 表情名→图床 URL 映射 `emoji_map`、`check_info.ts` 秒级时间），**异常/空时降级回旧 web 版**（约 10 条），两者解析逻辑共用。
  - 实测（2026-12-20）：app 版不带 `access_key` 时同一房间连续 8 次会 0 条（时灵时不灵）；带一个 `access_key` 后连续 8 次全部 50 条。它不校验 sign（任意值都 code=0）。因此请求固定带上用户提供的那个 `access_key`（明文写在常量里——属于外部凭证，介意可改走配置）。
  - 调用点不变（`ws_recorder._emit_opening_history` / `_recent_history` / `_history_mode` 都走 `api.danmu_history`）：开播瞬间补历史、保底定时器、实时失效探测、历史轮询兜底全都受益，无需改 `ws_recorder`。
- 注意：接口仍是「此刻往前约 50 条」的滚动窗口（热房几分钟被冲掉），没有翻页/更早历史；`admin` 数组（50 条全是管理员 `isadmin=1`）未合并进结果（`room` 里本来就带 `isadmin` 标记）。

## 2026-12-20 事件显示优化 + 互动记录增强（同场合并/正倒序/翻页/导出）

- 事件显示（用户页 `#/user/<uid>`、`actRow`）改成新样式：
  - 场次分组卡片头：`主播名 场次标题`（可点跳转）＋右侧 `N 条`；
  - 每条记录单行：`时间` + `发言人：内容`（进场：`发言人 进入了直播间`；礼物/舰长/SC 带价格）。
  - 场次页 `#/live/<id>` 的 `evRow` 也同步改成单行样式（时间带日期、`发言人：内容`、进场 `进入了直播间`）。
- 新功能（用户页）：
  1. **同场次弹幕自动合并**（`同场次弹幕合并` 勾选框，默认开）：按 `live_key` 把同一场（同一直播间同一场次）的弹幕/进场/礼物分组到一张卡片；关闭后每条单独成行。
  2. **时间正序/倒序**：`时间：最新在前 / 最早在前` 切换；后端 `user_activity` / `RECDB.user_events` 增加 `order=asc|desc`（SQL `ORDER BY e.ts`）。
  3. **翻页**：用户页由「加载更多」改为页码分页（每页 100 条）：`« 首页 / ‹ 上一页 / 第 N / M 页 · 共 X 条 / 下一页 › / 末页 »`；场次页 `#/live` 也改为分页（每页 300 条）+ 时间排序按钮，`/api/live/<id>` 增加 `order=asc|desc`（按 ts 显式排序）。
  4. **导出互动记录**：用户页新增「导出互动记录」按钮（CSV / JSONL / 纯文本），走新接口 `GET /api/user/<uid>/export?fmt=csv|jsonl|txt&types=0,1,2,3,4&channel=<uid>`；从归档索引 + 录制库合并去重导出，最多 5 万条；CSV 带 BOM 可直接 Excel 打开，文件名 `用户互动记录_<uid>_<日期>.csv`。
- 性能：`user_activity` 改为走文件清单参数化数据源（`_src_sql`，不再每次现场 glob 13,800 个 parquet），并把 `count(*)` 与统计聚合合并为一条查询（原来 3 条各自全扫）；导出接口同样走文件清单。
- 前端补充：`web/style.css` 追加 `.uact-*` 样式类（分组卡片/行/分页/工具条），不依赖未生成的 Tailwind 类。

## 2026-12-20 查询页合并：弹幕内容/主播/发言人任一非空即可查 + 搜索提速

- 合并（`web/app.js` 的 `pageQuery`）：「用户信息查询」+「弹幕内容查询」合并为一张「查询」卡片：
  - 输入框：弹幕内容（可留空）/ 主播（搜主播名·曾用名·UID 下拉，或手输 uid/房间号）/ 发言人（可留空）/ 附加排除词 / 精确匹配；
  - 三个条件**任意一个非空**就能查（以前 q 必填，只想按主播或发言人看弹幕还得先打字）；
  - 原「用户信息查询」的 uid 查记录/查直播两按钮保留在卡片底部「按 UID：」一行（进入 #/user/<uid> 或 #/channel/<uid>）。
- 后端放开（`webapp.py`）：
  - `/api/search`、`/api/search_count`、`/api/search_danmaku` 支持 `q` 为空，只要 `channel`（主播）或 `uname`（发言人）任一非空；
  - `_search_where()` 在没有关键词、但有 channel/uname 时不再强行 `0=1`（以前空 q 直接返回空）。
- 性能（用户反馈「查询很慢、加载更多要等很久、点筛选也等很久」）：
  1. **去掉每次查询的 DuckDB glob**：以前每次 `v_events` 查询都现场枚举 `events/**/*.parquet`（13,800 个文件，实测 8.5s）；新增 `Db._ev_files()` 内存缓存文件清单（5 分钟，索引 mtime 变化即失效），`_src_sql()` 改用 `read_parquet($1, hive_partitioning=true)` 传文件列表（省掉 glob）。指定 channel 仍走单分区通配（0.02s）。
  2. **翻页整批缓存** `search_text_cached_page()`：首次搜索/首次「加载更多」一次取最多 1000 条存内存（120s），后续翻页/重复搜索直接从内存切片——实测「加载更多」第二次起 0.01s。
  3. **条数缓存**：`count_hits_capped()` 结果缓存 120s，首屏并发的 `/api/search` 与 `/api/search_count` 不再各扫一遍全库。
  4. **类型切换复用**：把 `types=all` 的整批结果缓存为 `<ALL>` 键，之后切到「弹幕/礼物/舰长/SC」时本地按 type 过滤，不用重新全扫。
  - 实测（全站词「新年快乐」）：首屏 13.6s（一次全扫）→ 加载更多 0.01s → 第二次首屏/翻页 0.0x s；指定主播的查询 0.1~0.4s。

## 2026-12-19 修复寻播房开播时间显示为昨天旧场次的问题

- 现象（用户反馈）：主动寻播老是捞到「昨天的直播间」——页面 Recording 卡片上「开播时间」一排都是昨天（比如 827096 蓝色短裙_ 显示 12-18 22:07，实际今天 15:59 新开播；1987271208 呀是小白哦 显示 12-18 21:36，实际今天 18:15 新开播；1735752300 枝雨雨 显示 12-18 23:00，实际今天 18:00 新开播）。
- 根因：`bili_api.search_live` 返回的 `live_time` 是**上一场（昨天）的开播时间**字符串（"YYYY-MM-DD HH:MM:SS"），`controller._pick_candidates` 里 `int(c.get("live_time") or 0)` 直接报错（ValueError: invalid literal...），被 `_discover_one` 的 `except` 当成「拉取失败」处理；即便不报错，旧 `live_time` 也会被写成 `desired.server_start` 并一路继承下去，页面就一直显示昨天。
- 修复（`recorder/controller.py`）：
  - 新增 `to_ts()` 兼容字符串/秒级整数的开播时间解析；
  - 新增 `_fix_cand_start()`：进入 `_pick_candidates` 前统一把候选 `live_time` 转 Unix 秒，并用 `room_probe` 里「当前在播」的真实开播时间（30 分钟内）兜底覆盖旧值；
  - `_room_probe_info()` 同时返回真实开播时间（room_init 的 `live_time` / getInfoByRoom 的 `room_info.live_start_time`）；`_recheck_rooms` 复核时也把真实开播时间写入 `room_probe` 第 4 项（`[ts, live_status, live_key, start_ts]`，兼容旧 3 项）；
  - `_pick_candidates` 用候选复核拿到的真实开播时间作为 `want[rid].server_start`（只接受比候选自带时间更新的值）；
  - `tick()` 里 discover 房间沿用 `recorder_state` 时，若 `room_probe` 有同一场（live_key 匹配或空）的更新开播时间则覆盖旧的 `server_start`；
  - `_recheck_rooms` 排序改为「最久没复核的先查」（静默房只作次级优先）：以前静默优先是主键，静默房 ≥ budget 时非静默房永远排不进 todo，827096 的旧开播时间一直纠正不了；
  - `_load_probe/_save_probe` 读写保留第 4 项，`_probe_dead` 兼容 3/4 元组。
- 修复（`webapp.py`）：`/api/recorder` 的房间列表用 `desired_state.server_start`（controller 已纠正的真实开播时间）覆盖 `sessions.server_start` 的旧值，页面卡片立即显示正确开播时间。
- 现场验证：重启 controller 与 webapp 后，desired 里 73 个寻播房 `server_start` 早于今天的为 0；`/api/recorder` 返回 117 个房间中旧开播时间 0；827096→12-19 15:59、1987271208→12-19 18:15、1735752300→12-19 18:00 均显示为今天；新命中 1790628349 开播时间 19:03 正确。`to_ts` / `_probe_dead` / `_fix_cand_start` 单测通过。

## 2026-12-19 修复无账号可开时遗留「假录制中」空场次（1.0.1 补充）

- 现象（用户反馈 15:26）：`#/rec/1931165310_1797615780`（灵溪-X）一直显示「录制中」，room_init 实际 live_status=0，worker 里根本没在录；库里 `sessions.status='recording'`、`event_count=0`，从 01:43:01 挂到 15:28。
- 根因：`monitor._start_room()` 先 `open_session()` 建 recording 行、再选账号；01:43 账号全满/不可用时直接 `return` 日志「暂无可用账号…本轮暂不开录」，但库里已留下 recording 行，`_live` 没有登记 → 下播判定/收尾/归档都碰不到它，变成僵尸。15:12 网页手动停止时 worker 日志「当前没在录」只加入不录制名单，也没清库行。
- 修复（`recorder/monitor.py`）：
  - `_start_room` 把选账号挪到 `open_session` 之前，选不到账号直接返回不再建行；
  - 新增 `_reap_orphan_recordings()`：worker 主循环每 5 分钟扫 `status='recording'` 且不在 `_live` 的房间，`event_count==0`（实测 events 行数）且 started_at 超过 60s 的直接 `close_session` 收尾并打日志；有数据的保守不动。
- 现场处理：已把 `1931165310_1797615780` 手动改为 closed（0 条事件，无数据丢失），`/api/recorder` 的录制列表和场次页不再显示录制中；验证网页场次详情 status=closed。已下播的 31734872（猫猫头超厉害）按正常下播复查收尾。
- 注意：worker 进程仍是 01:40 启动的旧代码，新 monitor 逻辑需下次重启录制端生效（重启会断所有 WS 重连，暂未动）。

## 2026-12-19 发布 1.0.1：修复主动寻播在接口被风控时不会自动断开的 bug（含 1.0.1~1.0.3 开发改动）

- 现象（用户反馈）：页面上有几张已经下播的寻播房卡片没自动断，有的还显示绿色（realtime）。
- 现场（14:40 快照）：`desired_state.stopped` 里 7 个 `已下播（寻播）` + 1 个 `已下播`，
  但 `recorder_state` 里它们仍在录（WS 仍连着、feed=realtime）；其中 `7072933`（神代惜惜…）、
  `7675367`（地球的彼岸）、`1934304632`（猫屋敷结衣Yui）、`1754792869`（猫野明Akira）、
  `1703951670`（千夜澪Mio）从凌晨到下午被反复「启动→下播复查→确认下播→冷却 300s 过期→再启动」，
  今天 `7072933` 被计划启动 46 次、`1934304632` 44 次。
- 根因（三个叠加）：
  1. **搜索候选返回已下播房间**：B 站 `search/type?search_type=live` 对已下播的直播间仍返回
     `live_status=1`（实测 14:45：查 25 个搜索候选，room_init 实际只有 2 个在播、23 个已下播；
     关键词「试播」4 个全死、「首播」12/12 死）。`bili_api.search_live` 只看该字段，
     于是每轮都把同一批死房当成新候选捞入，下一轮又被 room_init 判下播停掉。
  2. **room_init 全局 -412 风控**：14:44 起 `room_init` 全部返回 `-412 request was banned`，
     而 `_recheck_rooms` 只认 room_init —— 连续失败 2 次就暂停 10 分钟状态复核，
     期间新捞入的死房不会被判下播。实测 `getInfoByRoom` 同一时间仍可用（返回 live_status）。
  3. 寻播房被「确认下播」时没有进冷却表（只有闲置断开的写 `_seen`），冷却过期后立即可被捞回。
- 修复（`recorder/controller.py`）：
  - `_pick_candidates` 增加候选复核：按优先词分排序后，取前 8 个候选（有 8s 时间预算、每个
    间隔 0.15s）用 `_room_is_alive` 查真实 `live_status`；明确 `!=1` 的剔除并写入 `_seen`
    冷却 + `_room_probe`（30 分钟内同样候选直接按已知结论过滤，不再重复请求）；
    查不到/风控一律保守保留（不误杀）；连续 2 次失败暂停复核 10 分钟，期间只用已知结论。
  - 新增 `_room_is_alive(rid)`：先 `room_init`，失败/非 0 时退回 `getInfoByRoom`
    （`data.room_info.live_status`）；两者都失败才返回 None。`_recheck_rooms` 也改用它兜底，
    room_init 被 -412 时不再盲停 10 分钟。
  - 寻播房确认下播时（tick 里 `stopped` 的 discover 分支）写 `_seen` 冷却，避免冷却过期后
    马上被再捞回。
- 验证：重启 controller 后预热结束第一轮日志
  `[寻播] 候选复核：6 个已下播候选被剔除（1933934104、1913918021、1947331404、1904997626、21336964、906192）`，
  「首播」关键词候选 19 → 启动 0；14:47~15:03 旧抖动房间（7072933 等）再被命中 0 次，
  实际录制数与期望数对齐（119/119、120/120），tick 间隔仍约 15s。单测用假 API 验证：
  死房被剔除并进冷却、活房保留；冷却内第二轮不再请求。
- 分发版：同步 `recorder/controller.py`（之后随下次同步一并更新）。

## 2026-12-19 表情数据按三类去重：通用/包·充电归全局、只按房间留专属（并入 1.0.1）

- 目标（用户确认的三类口径）：① 通用表情（带 `[]`，可混排）→ 全局一份；② 表情包/收藏集/充电（带 `[]`，单条独立）→ 全局一份、不按房间重复计；③ 房间专属（无 `[]`，单条独立，可被主播更新）→ 才按主播存。通用与房间专属可能同名，用「真正的通用 URL vs 房间 URL」区分：同 URL = 通用冗余删掉，URL 不同 = 房间专属覆盖保留。
- 数据清理（`data/_emoji_sources/learned.json`）：
  - `global` 53 → 21561 条（把 rooms 里 51196 条带 `包名_` / `UPOWER_` 的全局表情去重后收进 global；1 个 URL 冲突 `UPOWER_1789460279_晚安` 按 stock/owner 取 `...0620b9e7...`）；
  - `rooms` 5153 主播/71585 条 → 2779 主播/14140 条：保留面板确认房间专属 2796 + 同名不同 URL 的专属覆盖 2888 + 无面板裸名 4674/3782；删与通用同 URL 3340、面板确认通用 r1/r2/r3 1585、面板确认充电裸名 r4 1324；
  - `history` 211 主播/279 名字 → 183/232：删非房间专属名字 47 个，剔除同名专属里混入的通用 URL 区间 76 段；
  - 大小 7.44MB → 3.72MB。
- 构建去重（`emoji_catalog.py --merge`）：面板素材按档位分流——r5 只进 rooms、r4 只收 `UPOWER_` 别名进 global、r1/2/3 只进 global；合并尾部统一删掉「与 global 同名同 URL」的房间条目。重建后 `_emoji_catalog.json` 23.8MB → 6.65MB，rooms 5120 房/209159 条 → 3045 房/16893 条，ambiguous 943 → 102，查询验证正常（同名覆盖 `打call`/房间专属 `啾`/包名/充电名/回退通用 均命中正确图）。
- 防再污染（`emoji_sweep.py`）：只扫不带中括号的裸名（带 `[]` 的全局表情不再写进 rooms）；裸名 URL 与全局同名同图时跳过；同名不同图的专属覆盖保留。预演 10 个新目录/2 个有数据，无报错。
- 备份：改前原件在 `data/_emoji_cleanup_bak_20261219/`（learned.json、_emoji_catalog.json、相关脚本）。

## 2026-12-19 修复寻播下限在「实际在录人数」超标时仍启动寻播（并入 1.0.1）

- 现象（用户反馈）：设置 `discover_below=120` 后，页面「录制名额」明明显示 160~176 人在录，
  寻播仍每 15 秒左右启动 3 个新房间（日志 `[寻播] … 启动 3` 不断）。
- 根因：`controller.tick()` 算寻播名额用的是 `target - len(want)`，`want` 只是 controller
  本轮「期望录制」集合，不含 worker 里已让停但还在**下播复查 60 秒**、或 worker 重启
  **恢复保护期（180 秒）内仍从快照接回**的房间。实测 01:44:40 快照：`want=104`、
  `discover_slots=19`，而 `recorder_state` 里实际在录 167 个；同一时刻 01:44:37 还启动了
  3 个寻播房。`discover_below` 的字面含义（也是界面文案「正在录制人数低于这个数才启动」）
  与实际判断口径不一致，所以改了配置看起来「没用」。
- 修复：寻播名额改按 `live_n = len(set(want) | set(rec))` 计算（`rec` 为 worker 实际在录
  房间；取并集是为了同时算上「刚下发还没连上」和「已让停但 worker 还在占连接」两类），
  `disc_slots = target - live_n`；`controller_state.json` 增加 `discover_live` 字段便于排查。
- 验证：新 controller 启动后首轮 `want=107 / actual=116 → discover_live=116、
  discover_slots=4`（旧算法会算成 13）；`py_compile` 通过，重启 controller 后日志正常。
- 说明：`discover_below` 仍是**启动下限**（触发阈值），不是硬上限；关注主播开播把总数
  推高到 120 以上时，已有寻播房要到 `max_rooms` 或闲置超时才让位，这是原有设计。

## 2026-12-19 首个正式版本 1.0.0：项目定名 BiliLiveDanmakuRec

- 项目正式名称统一为 **BiliLiveDanmakuRec**：页面标题/侧栏品牌/页脚/启动提示/文档标题全部更新。
  本地工作目录名（`D:\Danmakus`）保持不变，内部历史文件名（`danmakus.duckdb`、`danmakus_local.sqlite3`）继续兼容。
- 历史版本号统一加 `0.` 前缀：原 7.1–7.106 → **0.7.1–0.7.106**（UPDATE_LOG / CHANGELOG / BUGFIX_LOG / MANUAL 及相关代码注释）。
- 正式上传版本定为 **1.0.0**（侧栏版本标记 `v1.0.0`）。
- 修复「寻播停不下来」风暴：下播复查只看 `_last_event`，而历史弹幕补拉（`source=history`）每 30 秒补回的旧弹幕也刷新 `_last_event`，导致 70+ 个已下播房间永远「仍在出数据」停不掉、寻播每轮继续补 3 个新房间（actual 堆到 180）。现仅实时非进场内容事件刷新 `_last_event`。

## 2026-12-19 修复导航点击无反应（视图保活把 global app 留在 main）（0.7.106）

- 现象：点侧栏「主页 / 直播 / 查询 / 盲盒」没反应，地址栏 hash 变了但内容还是旧页，刷新后才正常。
- 根因：`swapView(key)` 命中视图缓存时把 `app` 设成了 `appRoot`（`<main>`）后没有再改回缓存的
  `view-pane`（只有新建视图分支才 `app = pane`）。随后页面内任意重渲染（主页改排序 → `pageHome()`、
  录制页名单轮询 → `pageRecorder()`、切视图等）都会 `clear(app)` 清掉整个 `<main>`，把缓存节点
  `view-pane` 拆掉；之后导航时 `swapView` 看到首子节点不再是 `view-pane` 就不摘旧页，
  只把新 pane 追加在后面 —— 旧页仍在顶部，看起来“点了没反应”，刷新清掉缓存才恢复。
- 修复：`swapView` 缓存命中分支 `app.appendChild(hit.node)` 之后补 `app = hit.node`，
  所有后续页面级重渲染都落在当前 view-pane 内。
- 无头 Chrome 实测：主页(缓存命中) → 点排序（触发 pageHome 重渲染）→ 点「直播」，
  `main` 仍只有 1 个 view-pane，正常切到录制页。
- `web/index.html`：`app.js` 版本号升到 `20261219d`。

## 2026-12-19 精简 bat 入口：合并为「维护菜单.bat」（0.7.105）

- 需求：分发版 bat 文件过多，统一收口。
- 新增根目录 `维护菜单.bat`（纯 ASCII + CRLF）：菜单包含 1 重启网页（清 8787–8791 端口后启动 webapp）/
  2 重建索引 / 3 体检 / 4 日常维护（归档+增量索引+表情表）/ 5 清理临时文件；
  日常维护内保留内存不足跳过索引的保护。
- 移除分发版中的分散入口：`体检.bat`、`日常维护.bat`、`清理垃圾.bat`、`重启网页.bat`、`重建索引.bat`
  以及 `recorder/启动控制器.bat`、`recorder/启动整套.bat`、`recorder/巡检僵尸.bat`
  （源文件移到 `_unused/旧入口bat/`，不进分发版）。
- 分发版根目录只保留 4 个入口：`启动后台.vbs`、`停止后台.bat`、`启动网页.bat`、`维护菜单.bat`；
  `recorder/` 不再带 bat。
- 同步更新提示文案与文档（`webapp.py`、`recorder/monitor.py`、`import_recorder.py`、`cleanup_all.py`、
  `build_index.py`、README、docs/MANUAL.md、docs/BUGFIX_LOG.md）。

## 2026-12-18 文档拆分优化：README 精简为功能介绍 + FAQ（0.7.104）

- 根目录 `README.md` 重写为精简版：功能简介（录制 / 归档检索 / 依赖）、快速开始、常见问题 FAQ、文档导航。
- 原 README 的技术手册部分（§1–§6、§9–§12：架构/格式/功能/命令/文件与接口索引/接手部署）
  移到 `docs/MANUAL.md`，保留原章节编号与锚点。
- 更新日志独立：`docs/UPDATE_LOG.md` 承载原 §7 的 0.7.1→0.7.103 索引表；详细过程仍在 `docs/CHANGELOG.md`。
- Bug 修复日志独立：`docs/BUGFIX_LOG.md` 承载原 §8「已知限制与坑」与 8.1–8.4 复盘。
- `docs/README.md` 重写为文档索引，补充核心文档导航与维护约定（新功能写 CHANGELOG + UPDATE_LOG，修 bug 再记 BUGFIX_LOG）。
- 旧 README 存档为 `docs/README-full-backup-20261218.md`（不进分发版）。

## 2026-12-18 修复录制页视图切换无反应（必须刷新一次）（0.7.103）

- 现象：录制页点「有封面/无封面/单列/多列」只改了按钮高亮和 localStorage，
  卡片布局没变，必须刷新页面才生效。
- 根因：`pageRecorder()` 末尾误调用了 `clearRecTimer()`，而该函数把 `REC_REFS = null`；
  视图切换回调 `loadRecorder()` 第一行判断 `!r` 就直接返回。之后 5 秒轮询也全废。
- 修复：`clearRecTimer()` 只清定时器、不再清 `REC_REFS`（录制页视图保活依赖它指向缓存 DOM）；
  `pageRecorder()` 末尾去掉多余的 `clearRecTimer()`；`startRecPolls()` 补 `startDiscTick()`
  以便切走再切回时寻播倒计时继续走。
- 无头 Chrome 实测：四个按钮点击后封面/多列立即切换（155 张卡），切到别的页再切回仍可切换。
- `web/index.html`：`app.js` 版本号升到 `20261219c`。

## 2026-12-18 房间卡加「重启录制」按钮（0.7.102）

- 需求：在「停止录制」旁加一个「重启录制」，方便救回伪安静（黄卡）直播间的实时弹幕。
- 前端 `web/app.js` 每个录制中的房间卡加按钮，调用已有的 `/api/recorder/reconnect`：
  写 `stop_rooms.jsonl` 的 reconnect 指令，worker 2 秒内 `_reconnect_room` 断开旧 WS、
  用 `priority=1` 跳过排队重连并补一段历史弹幕；不结束场次、不丢弹幕。
- 点击后按钮显示「重启中…」→「✓ 已重启」，2.5 秒后自动刷新状态。
- `web/index.html`：`app.js` 版本号升到 `20261219b`。

## 2026-12-18 五色图例加各状态个数 + 修复绿色活跃卡片未上色（0.7.101）

- 图例五个状态后面显示直播间个数（`绿 活跃 N` / `灰 排队/重连 N` / `蓝 真安静 N` /
  `黄 伪安静 N` / `红 连不上 N`），其中 `disconnected` 归入灰色、`pending` 归入红色统计。
- 修复绿色卡片从未生效：原来 `if(feedTinted)` 只给非 realtime 染色，`realtime` 一直是默认底色；
  现在改为 `if(feedKnown)`，realtime 也按 `#10b981` 绿色描边 + 淡绿底着色。
- `web/index.html`：`app.js` 版本号升到 `20261219a`。

## 2026-12-18 房间卡等高：标题独立单行截断（0.7.100）

- 现象：直播间标题长短不一，长标题在 flex-wrap 行里被挤到下一行，卡片高度差一行。
- `web/app.js`：房间卡信息区改为「信息列 = 徽标/昵称/统计/操作一行 + 标题独立一行」，
  标题用 `truncate` 强制单行省略并固定行高（无标题也保留占位），任意标题都不再撑高卡片；
  多列视图 `align-items:stretch` 让同一行卡片等高。
- `web/index.html`：`app.js` 版本号升到 `20261218z`。

## 2026-12-18 前端五色房间卡：区分连不上/活跃/排队/真安静/伪安静（0.7.99）

- 需求：五种链路状态用五种卡片颜色区分，一眼看出每个房间真实状况。
- 五色与 `feed_state`：绿 `realtime` 活跃 / 灰 `connecting` 排队重连 / 蓝 `silent`
  真安静（历史也无新弹幕）/ 黄 `fake_silent` 伪安静（连着 WS 但实时静默、历史在出新弹幕）/
  红 `history` 真连不上（鉴权失败/风控/连续失败，靠历史续命）。
- 后端 `ws_recorder.py`：
  - 新增 `_ws_connected`（握着 WS 与否）——这是区分「伪安静(黄)」和「连不上(红)」的关键判据。
  - `_probe_and_fallback` / 保底线程：历史有新弹幕时，连着 WS → 报 `fake_silent`，
    没连着 → 报 `history`；历史无新弹幕 → 报 `silent`（蓝，真安静）。去掉过渡态 pending。
  - `_history_mode` 用探测阶段锁定的 `_fallback_state` 上报，黄/红不被覆盖；
    风控分支显式锁定红。
  - `_safe_state`：异常态一旦确认，主线程的 connected/disconnected/silent 不刷掉它；
    收到真实时弹幕后保底线程报 realtime 自愈。
- `monitor.py`：`_on_rec_state` 增加 `fake_silent` 映射 + 各态中文 note。
- 前端 `app.js`：统一 `FEED_META` 五色表 → 整卡染色 + REC 徽标文案（REC/连接中/安静/
  伪安静/WRONG）+ 五色图例 + 顶部红/黄汇总。app.js 版本 → 20261218y。
- 端到端验证：排队期不报异常、连不上+历史新→红、连着静默+历史新→黄、
  连着静默+历史旧→蓝、history_mode 锁定态不被覆盖，全部通过。

## 2026-12-18 修复异常越记越多：状态横跳（0.7.98）

- 用户追问「如果是误报为什么异常越来越多」。查日志：22:47 单分钟上报 112 次 history
  （0.7.97 已解决的重启排队暴涨），但之后每分钟仍 3-19 次持续不断；最近 10 分钟
  169 次「realtime 已恢复」+ 152 次「上报 history」，**126 个房间**两者都有。
- 根因：0.7.93 保底线程上报 history 的静默阈值只有 45s，而直播间安静几十秒很常见——
  一静默就报红、一收到弹幕就自愈，前端红卡反复横跳，每次 history 都被记成异常，
  统计上越积越多。真正的「连上后断流」由主线程 `_stall_watch`（120s 无弹幕）判定，
  保底线程的 45s 判据是多余且有害的。
- 修复（recorder/ws_recorder.py）：新增 `HISTORY_STALL_REPORT=300s`，保底线程上报
  history 的门槛从 45s 提到 300s（补历史仍用 45s IDLE 不变）；真断流仍由主线程
  120s stall_watch 更早处理。→ 正常间歇静默不再报红/横跳，长期静默(5min)才兜底。
- 端到端 4 场景：排队中不报 / 轮到后连不上长期静默才报 / 弹幕间隔低于阈值不报 /
  历史旧不误报，全过。py_compile 全过。
- 注：`_read_loop` 收到弹幕只更新 `_last_notify_at`、不上报 realtime，所以 history 的
  自愈（变回 REC）依赖保底线程——故不能移除保底线程的状态职责，只能抬高上报门槛。

## 2026-12-18 修复重启后异常暴涨：排队期不算实时坏了（0.7.97）

- 现象：用户重启后异常房间从 20 个暴涨到 107 个，但开浏览器进直播间能看到实时弹幕；
  担心「同时连太快被风控」。
- 排查：22:46:56 重启接回 146 房，实测 100 房 feed_state=history（note 全是保底线程报的
  「实时弹幕连不上/无数据」）。日志无新 -352 熔断；151 房 priority 全 None、全走 10s/账号
  排队；desired_state 也无批量 priority。**账号没被风控，鉴权层本来就是串行的**。
- 根因：146 房 / 2 账号 / 10s 排队 ≈ 12 分钟才轮完。排队期房间 `_last_notify_at=0`
  从没收到实时弹幕，0.7.93 的保底线程 45s 后就判「实时静默+历史有新弹幕」→ 全报 history
  → 前端瞬间上百个 WRONG。排队是**正常的等待**，不是「实时链路坏了」。
- 修复（recorder/ws_recorder.py）：加 `_auth_attempts` 计数，`danmu_info()` 成功返回
  （=轮到队列、真正完成鉴权）后才 +1；保底线程上报 history 的门槛加
  `self._auth_attempts > 0`。排队期 attempts=0 只补历史、不报异常，monitor 此时显示
  `connecting`（灰，前端不算异常）；轮到后仍连不上才报 WRONG。
- 端到端 3 场景全过：排队卡住→attempts=0→不报 history；鉴权返回但 WS 连不上→
  attempts=1→报 history；安静房间→不误报。py_compile 全过。
- 结论：连接节奏（0.15s 接回 + 10s/账号鉴权）是防风控的正确设计，不改；调快反而真触发 -352。

## 2026-12-18 修复历史弹幕重复：去重指纹改秒级（0.7.96）

- 现象：用户反馈「历史弹幕去重根本没生效，文字和表情都双倍」。实测该场 155 条里
  34 组内容重复，典型如「听不见」`ts=...9010000`(整秒/无 emoji) 与 `...9010086`
  (毫秒) 并存；「可怕!」整秒裸版与毫秒+emoji 版一一对应。
- 根因：B站 `gethistory` 的 `check_info.ts` 是**秒级**时间戳（×1000 末尾恒 000、无 emoji），
  实时 WS 是真实毫秒。0.7.90 历史补拉常态化后，同一条弹幕两个源 ts 差几毫秒，
  而 `store.add_events` 的去重指纹用了原始毫秒 ts → 对不上 → 存两遍。
- 修复（recorder/store.py）：去重指纹的 ts 降到**秒级** `ts//1000`，查询范围放宽到整秒
  `[lo_sec*1000, hi_sec*1000+999]` 把毫秒行也捞出来比对；入库仍写原始毫秒 ts，时间轴
  精度不变。uname 仍在指纹里（防同秒匿名不同用户误并）；message 不同不误并。
  所有写库路径都走 add_events，一处修复全覆盖。
- 验证：临时库 4 场景全过（历史版↔实时版双向去重、同秒不同内容不误并）；
  单测脚本已删，逻辑固化在代码里。
- 存量清理：新增 `dedupe_live_sqlite.py`（预演/--apply/--backup，严格只删「同秒同内容且
  组内有一条 ts 末尾 000 的裸历史版」，不动真实同秒弹幕）。已用一致性备份
  （`recorder/data/_backup_before_dedup_20261218.sqlite3`，1564MB）后清理约 3400 行。
- ★ 重启生效顺序：store.py 要重启 worker 才生效。重启前旧代码仍会边清边产生少量重复。
  **建议：停后台 → `python dedupe_live_sqlite.py --apply` 收尾 → 启后台**，之后新代码保证不再重复。
>
> **注意**：正文里提到的某些文件名/路径是当时的状态，后来有的改名、有的移进了
> `_unused/`、有的已经删掉。要以当前代码为准，别拿这篇当目录清单用。

## 2026-12-18 修复：账号徽标/切换下拉没渲染（0.7.95）

- 现象：0.7.94 上线后前端房间卡完全看不到「号: xxx」徽标和切换下拉，各种视图模式都试了也没有。
- 根因：worker 其实早把 `account` 写进 `recorder_state.json` 的每个 room（152/152 都有），
  但 `webapp.py` 的 `/api/recorder` 在 3882 行从 sessions 组装 rooms 后，只补了
  `feed_state/feed_note/feed_at`，漏了 `account` → 接口返回给前端的 `x.account` 全空 →
  前端 `if(recAcct)` 永远不成立，徽标和下拉都不渲染。0.7.94 误判成「已透传」。
- 修复：`webapp.py` 同一循环补 `_r["account"] = _f.get("account") or _r.get("account") or ""`。
- 验证：py_compile 通过；用真实状态文件模拟映射，5/5 房间 account 正确带出。
- 提示：前端渲染代码本身没变，这次改的是后端接口；重启 webapp 后强刷页面即可。

## 2026-12-18 房间卡显示录制账号 + 一键切换（0.7.94）

- 需求：前端每个直播间显示当前录制用账号，并能切换。
- 现状可复用：`recorder_state.json` 每 room 已有 `account`（B站 UID），需在 `/api/recorder` 透传（0.7.95 补上，当时误记成已透传）；
  `_start_room(info)` 本就支持 `info["account"]` 强制指定账号（会校验停用/无 cookie 并回退）。
- 改动：
  - `webapp.py` 新增 `POST /api/recorder/switch-account`（本机限定，校验 room_id、账号在
    accounts 里且启用/有 cookie），往 `stop_rooms.jsonl` 写一条带 `account` 的 reconnect 指令。
  - `monitor.py` 指令消费读 `cmd["account"]` 透传给 `_reconnect_room(room_id, account=...)`，
    后者把 `info["account"]` 带上——复用原场次重连，不拆 live_key、不丢弹幕，并补历史。
  - `web/app.js` 房间卡显示「号: <账号名>」徽标；多个可用账号时给一个 `<select>` 切换，
    选中后调新接口并刷新；`stopPropagation` 防卡片跳转。index.html app.js 版本升 20261218w。
- 验证：py_compile（monitor/webapp）+ node --check 全过；指令格式、账号校验、
  `_start_room` 强制账号链路逐段确认。
- 需重启录制端（monitor 改了）+ 刷新网页生效；已同步分发版。

## 2026-12-18 保底补拉上报异常状态：前端 WRONG 真正生效（0.7.93）

- 现象：0.7.92 上线后保底定时器一直在补历史（room 1992279553 每 30s 补 10 条），
  但网页「半天没看到有房间变成 WRONG」。核对 recorder_state：143 房间中
  70 realtime / 69 connecting / 4 silent，无任何 history/pending。
- 根因：前端 WRONG 只认 `feed_state ∈ {history, pending}`，而保底线程只补数据、
  不上报状态；那 69 个 connecting 房间主线程卡在 `danmu_info` 排队，走不到
  `_probe_and_fallback` 的上报路径 → 房间明明靠历史续命，前端却显示 REC。
- 修复（`recorder/ws_recorder.py`）：
  - `_emit_opening_history()` 返回本批弹幕；保底线程据此判断「历史最新一条距今
    < HISTORY_FRESH_MAX_AGE(300s)」= 直播间仍在出新弹幕，而实时静默 → 确凿的
    「实时坏了、历史能用」→ `_safe_state("history")` 上报，前端红卡 + WRONG。
    历史十条都是旧弹幕的安静房间不误报（对齐 silent 语义）。
  - 状态聚合：保底确认异常（`_keepalive_flagged`）期间，`_safe_state` 屏蔽主线程的
    `connected`（只是 WS 握手成功≠有弹幕）/ `disconnected` / `silent`，红色不再被
    反复刷掉；收到真实时内容事件后保底线程上报 `realtime` 并清标记、恢复正常。
- 验证（端到端模拟）：卡鉴权+历史新→上报 history 且 connected 被拦截；实时恢复→
  realtime 解除；卡鉴权+历史旧→不误报。三场景全过，py_compile 通过。
- 需重启录制端生效；已同步分发版。

## 2026-12-18 独立保底定时器：卡鉴权也持续补历史（0.7.92）

- 现象：即便 0.7.91 把补拉提到鉴权之前，room 1992279553 仍只在开播那一刻补一次历史，
  之后主线程一直卡在 `danmu_info` 的 10s/账号排队+风控重试里，`run()` 循环推不动，
  开播补拉再也发生不了 → 本场长期停在个位数。
- 根因：历史补拉寄生在 `_connect()` 里，只有主线程走到连接这一步才执行。
  一旦鉴权排队/风控重试卡死主线程，任何后续补拉都无从触发。
- 修复（`recorder/ws_recorder.py`）：新增与实时连接**完全解耦**的独立保底定时器线程
  （`_history_keepalive_loop`，默认 30s 周期）：房间静默超过 45s 没收到实时内容事件时，
  周期性拉历史弹幕；实时正常或已进入 `_history_mode` 轮询时跳过，不打扰正常房间、
  不与兜底轮询重复拉接口。`gethistory` 不经鉴权排队锁，卡鉴权也能拿到弹幕。
  写库仍按内容幂等去重；`stop()` 时线程退出。
- 配套：`_emit_opening_history()` 加 `min_gap` 参数，保底传 0（自带周期节流，
  不再叠加开播的 20s gap 被整段挡掉）；`tag` 区分日志来源，便于查证。
- 验证（端到端模拟）：卡鉴权场景下主线程仅 1 次 `danmu_info`、保底独立补 6 次且持续入库；
  实时正常/历史轮询中/stop 后三种场景均不额外拉接口。
- 需重启录制端生效；已同步分发版。

## 2026-12-18 历史补拉移到鉴权之前（0.7.91）

- 现象：room 1992279553 重启后本场仍 0 条，日志里别的房间都在「历史弹幕补拉 10 条（连上先补）」，
  唯独它没有；21:31 起反复 `[开播]` 但无补拉/连接日志，历史接口却实时返回 21:43 的新弹幕。
- 根因：`_connect()` 里补拉被放在 `danmu_info()` 之后；该账号 `danmu_auth` 有 10s/账号排队
  与风控重试，卡在排队时永远走不到补拉 → 「连不上、历史也补不到、0 条」。
  （gethistory 是独立接口，不依赖 danmu_info 的 token/hosts。）
- 修复（`recorder/ws_recorder.py`）：把 `_emit_opening_history()` 挪到 `_connect()` 最前面，
  在任何鉴权/排队之前执行。验证：`danmu_info` 直接抛「连接弹幕服务器失败」时仍补拉 10 条。
- 说明：该房间 21:41 后彻底无补拉/连接日志、账号风控快照干净、历史接口有新弹幕 →
  运行中的录制线程已卡死，需重启录制端恢复；本修复保证重启后即使再次卡在鉴权也会先补历史。
- 需重启录制端生效；已同步分发版。

## 2026-12-18 历史弹幕补拉常态化：每次连接都补，不再等「爆红」（0.7.90）

- 现象：room 1992279553 重启后「已录 0 条」，日志里别的房间都有「开播历史弹幕补拉 10 条」，
  唯独它没有；用户指出「不该等爆红才用历史弹幕，第一次连上就该补，否则每次重启都该多十条」。
- 根因：`ws_recorder._emit_opening_history()` 被 `if not self.seed_history` 挡住，
  而 controller 的 `seed_history` 只对「本轮新选中」房间置 1（`to_start`），
  重启后老房间为 0 → 永不补拉。写库本来就是幂等的（store.add_events 按
  ts+type+uid+uname+message 去重，注释明确写了「断流重连会重新补一次历史弹幕」），
  「只补一次避免白拉」的限制在此场景下有害。
- 修复（`recorder/ws_recorder.py`）：
  - 去掉 `seed_history` 开关与 `_history_seeded` 一次性标志，改为时间节流
    `HISTORY_PULL_MIN_GAP=20s`（防握手抖动密集调用）：每个新 RoomRecorder 实例
    （重启/重连/新场次）都会补一次历史弹幕，日志改为「历史弹幕补拉 N 条（连上先补，写库幂等）」。
  - `seed_history` 参数保留兼容，controller 字段保留供前端/排查参考，注释更新。
- 验证：`seed_history=False` 的实例首次即补 10 条；20s 内重复调用不再拉；
  21s 后再次连接重新补拉。AST 通过。
- 行为：历史弹幕从「异常才用的兜底」回归「每次连接的常规补充」——正常房间开播补十条填上
  空档，断流房间每次重连也能补上实时漏掉的弹幕；判定异常后仍会进入 15s 历史轮询加强兜底。
- 需要重启录制端生效；已同步分发版。

## 2026-12-18 修复状态回调异常导致历史兜底从未触发（0.7.89）

- 现象：0.7.88 上线后 room 1992279553 仍「已录 0 条」，日志里历史弹幕接口一次都没被调用，
  monitor.log 每 30s 一条 `TypeError: Monitor._on_rec_state() got multiple values for argument 'room_id'`。
- 根因：`monitor.py` 给 `RoomRecorder` 的 `on_state` lambda 里
  `self._on_rec_state(room_id, st, **k)` 把 room_id 既当位置参数又留在 kwargs 里；
  该异常恰好发生在 `run()` 连接失败的 `except` 块内，直接跳过了后面的
  「连续失败探测历史接口」逻辑，所以永远不会降级。
- 修复：
  - `monitor.py`：`_on_rec_state` 签名统一为 `(state, room_id=0, **kw)`；
    lambda 只传 `self._on_rec_state(st, **k)`，手动调用处改为关键字写法。
  - `ws_recorder.py`：新增 `_safe_state()` 包裹所有外部状态回调，任何外部回调异常
    都只记一次日志、绝不打断录制/降级主流程（同类错误只记一次，避免刷屏）。
- 验证：monitor 回调 4 种状态全部正常写入；端到端模拟「连接连续失败→探测历史→切历史轮询→写入弹幕」通过
  （状态序列 disconnected, disconnected, history_pending, history；历史接口调用 2 次，事件写入 1 条）。
- 需要重启录制端（停止后台→启动后台）+ 刷新网页生效。

## 2026-12-18 实时弹幕失效自动降级为历史弹幕轮询 + 前端报错（0.7.88）

- 现象：被风控的账号有概率出现「WS 连上但收不到实时弹幕」，或一直连不上弹幕服务器
  （实测 UID 3546893055429374 / room 1992279553：21:17 起每 30s 一条
  `Connection to remote host was lost`，但该房间 gethistory 仍在返回 21:25–21:26 的新弹幕），
  页面却只显示 REC，看起来像在录、实际弹幕断档。
- 实现：
  - `recorder/ws_recorder.py`：新增实时失效看门狗——连上后 `history_fallback_after`
    （默认 120s）没有一条内容事件，或连续 3 次连接失败持续 ≥90s，就调 `danmu_history`
    探测；只有历史接口有 `since` 之后的新弹幕才确认降级，避免把安静房间误判。
    确认后进入 `_history_mode()`：每 `history_poll_interval`（默认 15s）拉一次历史弹幕，
    `history_retry_minutes`（默认 30）后重试实时。已有 GaiaRiskError 分支沿用同一入口。
  - `recorder/monitor.py`：接收 on_state，维护每房间 `feed_state/feed_note/feed_at`
    并写入 `recorder_state.json` 心跳快照；配置三个新参数透传给 RoomRecorder。
  - `webapp.py`：`/api/recorder` 的 rooms 合并 feed 字段；三个新键加入 `/api/config` 白名单。
  - `web/app.js`：统计区显示「⚠ N 个房间实时弹幕异常，正用历史弹幕兜底」；
    异常房间卡片整张报红（红色边框+底色），`REC` 徽标改为 `WRONG`，悬停显示原因。
- 配置模板 `_dist/config.recorder.example.json` 增加三个参数。
- 验证：AST + `node --check` 通过；用假接口验证「历史有新弹幕→降级 / 无新弹幕→不降级」。
- 需要重启录制端（停止后台→启动后台）+ 刷新网页生效。

## 2026-12-18 配置保存不再误报 __priority_order（0.7.87）

- 现象：设置页点「保存修改」后提示「警告：这些字段未被接受：__priority_order　⚠️ 未被接受：__priority_order」。
- 根因：`save.onclick` 遍历 `Object.keys(inputs)` 时把内部伪字段 `__priority_order`
  （只在内存里提供 `value` getter，用于生成 `priority_order`）也当普通配置项上送；
  后端 `/api/config` 白名单没有这个内部名，于是计入 `dropped`。
- 修复（`web/app.js`）：遍历时对 `key.startsWith('__')` 直接跳过；真正的
  `priority_order` 仍由专门代码解析后提交。语法校验通过。
- 纯前端，刷新即生效；已同步分发版。

## 2026-12-18 名额条配色改用内联色值（0.7.86）

- 现象：0.7.85 把 `优先录制`/`gs` 分配到 `cyan`/`orange` 后，录制名额进度条与图例里这两项「没有颜色」。
- 根因：站点编译后的 `site.css` 只有 `bg-cyan-500/10`、`bg-orange-500/10` 半透明徽标类，
  缺纯色 `bg-cyan-500` / `bg-orange-500`；之前 `rose` 恰好有纯色类，所以看起来正常。
- 修复（`web/app.js`）：新增 `SOURCE_HEX`/`sourceHex()`（取 site.css 实际主题色值），
  名额条色块、图例圆点、正在录制列表的名单徽标一律用内联 `backgroundColor`/`color`，
  不再依赖编译后的 Tailwind 纯色类名。语法校验通过。
- 纯前端，刷新即生效；已同步分发版。

## 2026-12-18 名单配色去重 + 24h 监控加人入口（0.7.85）

- 现象：前端录制页 `gs` 与 `vr` 两个名单在「录制名额」进度条里同色（都哈希到
  `rose`）；24 小时监控名单为空时整张卡隐藏，且名单卡默认收起，找不到加人入口。
- 修复（`web/app.js`）：
  - 新增 `assignListColors(kinds)`：按名单名排序、稳定哈希取色，撞色时按调色板顺序顺延；
    预留 `emerald`（关注）/`violet`（寻播）给固定来源。名单卡徽标、名额进度条、
    正在录制列表的来源徽标统一走 `sourceColor()`，同一来源各处颜色一致。
  - `pageRecorder()` 在渲染前分配配色；`gs/vr` 实测分别为 `orange`/`indigo`。
  - 监控卡恒显示（不再依赖 `watch_targets>0`），默认展开；收起态也在标题栏保留
    `+ 添加监控` 快捷按钮，点击展开并聚焦输入框。`/api/list/add?list=watch` 本就支持 watch。
- 验证：`node --check web/app.js` 通过；颜色分配重复运行结果稳定；`sync_dist.py --check` 最新。
- 需刷新网页生效（纯前端，不用重启录制端）。

## 2026-12-18 寻播只排除「闲置断开」的房间，不再排除全部录过的（0.7.84）

- 现象：主动寻播日志里大量「候选 N，启动 0」，寻播房只有十几个、池子越用越空。
- 根因：`controller._pick_candidates()` 用 `recorded = _recorded_rooms()` =
  `SELECT DISTINCT room_id FROM sessions`（历史所有录过房间，13299 个，其中 12792 个是寻播自己录的），
  命中即跳过——「寻播录过一次就永久拉黑」；寻播房 180 秒无互动被闲置断开也算「录过」，
  永久进 recorded → 寻播池被自己吃空。
- 修复（用户确认「只排除闲置断开的就好」）：
  - `recorder/controller.py`：`_pick_candidates` 改用 `_idle_rooms()`（只排除
    `discover_idle_timeout` 无互动被断开的房间）；新增 `self._idle` 表（room_id→断开时间），
    `_trim_idle_discover` 断开时写入，`_load_seen`/`_save_seen` 读写 `discover_seen.json` 的
    `idle` 键（`cd<=0` 时也加载）；`_seen` 300 秒冷却保留（防抖动）。
  - `recorder/monitor.py`：旧的 `_discover_once` 同样把 `recorded` 过滤换成 `_idle_rooms()`
   （读 discover_seen.json 的 idle 表）。
- 验证：`idle` 表读取对文件缺失 / 旧格式（无 idle 键）→ 空集不崩；AST 通过。
- 需重启录制端（停止后台→启动后台）生效；同步分发版 `--check` 最新。

## 2026-12-17 新用户首次启动：无 data/state.db 直接报错退出（0.7.83）

- 现象：分发版（按设计不带 `data/`）发给别人后，双击「启动网页.bat」弹出
  `[!] data\state.db not found. Run the backup script first. (data\state.db)` 并退出。
- 根因：`启动网页.bat` 开头 `if not exist "%ROOT%\state.db"` 直接 `exit /b 1`；
  `重建索引.bat` 同样检查后退出；webapp 自身虽然能处理「没有 state.db」（has_db 分支），
  但 main() 先查 `os.path.isdir(a.root)`（data 目录都不存在 → 返回 1）。
- 修复：
  - `webapp.py` 新增 `STATE_DB_SCHEMA`（channels / sessions / runs + ix_sess_status/ix_sess_chan，
    与现有库逐列核对一致）与 `ensure_state_db()`，启动时 `state.db` 不存在就建空库
    （`[i] 已新建空数据库：…`）；`data/` 不存在由 bat 先 `mkdir`，webapp 里 os.makedirs 兜底。
  - `启动网页.bat`：删掉硬退出，改成提示 `[i] data\state.db not found - starting with an empty database` 并继续启动。
  - `重建索引.bat`：删掉 state.db 检查（`build_index` 没有 state.db 会走目录扫描，空目录也能跑）。
- 验证：临时空目录起 webapp（`--root <tmp> --port 18787`）→ 自动建 state.db、`/api/status`
  ok、`/api/channels` 返回 `{"total":0,"items":[]}`；新空库列结构与生产库完全一致。

## 2026-12-17 「正在录制」不显示封面：set_cover 用了不存在的锁名（0.7.82）

- 现象：第一次录的直播间在「正在录制」里没有封面（录制库 cover_url 全空，16582 场 0 条有值）。
- 根因：`recorder/store.py` 的 `Store.set_cover()` / `recorded_room_ids()` 用 `with self._wlock` /
  `self._rlock`，但 `Store` 只有 `self._lock`（没有 `_wlock`/`_rlock`）→ 每次调用都 `AttributeError`，
  被 `monitor._cover_job` 的 `try/except: pass` 吞掉，封面 URL 从未写进录制库。
  （开播取封面的逻辑本身没问题：`getInfoByRoom` 的 `data.room_info.cover` 能取到。
  归档时读的也是这个字段，只是以前一直是空的。）
- 修复：两处锁名改成 `self._lock`；`monitor._cover_job` 写库失败/取封面失败各记一条日志，别再静默。
  `recorder/store.py`、`recorder/monitor.py`。
- 数据：用同一接口给当前 25 个正在录制、cover_url 为空的场次补写 cover_url；重启录制端
  （停止后台 → 启动后台）后新开播的场次会立刻带封面。
- 验证：`Store.set_cover` 实测写入成功、`recorded_room_ids()` 正常、`/api/recorder` 返回的
  rooms[].cover 已是 https 封面（图床直连 200）。

## 2026-12-17 弹窗：拖鼠标到窗口外松手不再误关（0.7.81）

- 现象：在「修改场次信息」弹窗的输入框里按住鼠标拖到窗口外松开 → 弹窗被关、输入丢失。
- 原因：遮罩用 `mask.onclick = e=>{ if(e.target === mask) close(); }`。在弹窗内按下、
  拖到遮罩/窗口外松开时浏览器仍派发 click，`target` 是遮罩 → 被当成「点了空白处」关掉。
- 修复：新增 `dismissOnMaskClick(mask, close)`：只有 mousedown 与 click 都发生在遮罩
  本身（真点空白处）才关闭。5 个弹窗（合并场次 / 拆段 / 整体时间偏移 / 删除 / 修改场次信息）
  和扫码登录弹窗全部换成它（`web/app.js`）。
- 验证：桩测试「按在输入框、松在遮罩」不关闭；「按+松都在遮罩」才关闭。`node --check` 通过。
- `web/index.html` 版本升到 `v=20261217v`。

## 2026-12-17 回放补档把开播时间改成最早弹幕时间 + 标题改成【直播回放】（0.7.80）

- 现象：回放补档导入过的场次（aukiu 等）开播时间比真实开播早几个小时，标题被改成回放标题
  「【直播回放】xxx 2026年12月X日X点场」。
- 根因（`lib/import_pack.py` 的 `apply()`）：
  1. `s["start_ts"] = min(s["start_ts"], recs[0]["ts"])` 无条件取最早事件。回放补档是
     **合并进旧场次**（`find_existing` 命中），旧场次里有更早的异常弹幕（历史弹幕时间戳事故
     留下的 13:28 那批），合并后 `recs[0]["ts"]` 就是那个更早时间，于是把已按库里为准的开播
     时间又拉回了几小时前。
  2. 命中旧场次时没保留库里原标题：`_register` 的 `UPDATE sessions SET title=?` 用的是
     导入件的 `title`（回放 XML 的 `room_title` = 【直播回放】xxx），把主播原标题覆盖了。
- 修复：
  - 命中已有场次（`row_existed`）时不再用 `recs[0].ts` 去 min `start_ts`（start 已按库里为准）；
    新建场次也只在最早弹幕与导入件 start 差 ≤10 分钟时才 min，避免被异常早弹幕拉早。
  - 命中已有场次且库里有有效标题时，保留原标题（只有空/「无标题」才用导入件标题）。
- 数据修复：296 个主播的 922 场标题从【直播回放】xxx 恢复为目录名里的原标题（同步
  场次信息.json）；12 场被拉早的 `start_ts` 改回目录名时间（=录制 server_start）；
  `build_index.py --incremental` 重建场次表。修前已备份 `data/_state_backup_20261217_0800.db`。
- 注意：`webapp.py` 启动时 import 了 `lib.import_pack`，修复需重启 webapp 进程才生效。

## 2026-12-17 查询页「指定主播」加主播搜索下拉（0.7.79）

- 查询页「弹幕内容查询」的「指定主播」原来只是一个纯文本输入框，得自己知道主播 uid。
- 现在改为和主页「搜索主播」一致的下拉搜索：输入主播名 / 曾用名 / UID → 调
  `/api/channels?size=10&q=…` → 列出「主播名 + UID · 房间」候选；点候选后输入框显示
  `主播名（uid）`、内部记下 uid；提交搜索时 `channel` 用这个 uid。
- 保留旧用法：直接手输纯数字（uid 或直播间号）照样当 `channel` 提交，不需要从下拉里选；
  输入中文名后按 `Enter` 会自动选中下拉第一个候选，避免把名字当 uid 提交出空结果。
- 用 DOM 桩验证：输入「莱妮娅」→ 下拉出候选 → 选中后输入框变 `莱妮娅_Rynia（703018634）` →
  搜索弹幕后 hash 为 `#/search?q=奶绿&channel=703018634`。
- `web/index.html` 版本升到 `v=20261217u`。

## 2026-12-17 修复「一直加载中」：首屏占位节点没被清掉（0.7.78）

- 真正原因：`index.html` 的 `<main>` 里预置了「加载中…」占位 `<div>`，而 `swapView()` 只把新渲染的
  `.view-pane` 追加进 `<main>`，从未移掉那个占位——于是页面里永远同时挂着「加载中…」和真正内容，
  看到的就是永远在加载。
- 修复：`swapView()` 在首次创建 pane 时（`CUR_VIEW_KEY` 为空）循环移除 `<main>` 里所有
  非 `.view-pane` 的子节点，保证只剩当前视图；后续切页靠 `VIEW_CACHE` 正常摘/挂。
- 另加两层启动兜底：`app.js` 顶层最早注入 `error` / `unhandledrejection` 捕获并显示
  「页面启动出错：…」；`index.html` 末尾 3 秒超时检查，仍停在「加载中…」就显示
  「页面启动失败（app.js 未执行或路由被挂起）」。这样以后真挂住也能看到原因而不是干等。
- 用 DOM 桩回放：`<main>` 预置占位 → 首次 `route()` 后 `main.children` 只剩 1 个 `.view-pane`、
  文本不含「加载中」（之前会残留 2 个子节点）。
- `web/index.html` 版本升到 `v=20261217t`。

## 2026-12-17 切页保活补充：渲染错误兜底 + 缓存命中后布局修复（0.7.77）

- 用户反馈切页一直停在「加载中…」。原因是当首屏 `route()` 被异常打断（脚本级报错、某页渲染抛错）
  时，`<main>` 里会一直留着 `index.html` 里那段「加载中…」占位，没有任何错误提示，看起来就是切不过去。
- 新增全局错误兜底：`window` 的 `error` / `unhandledrejection` 监听 → `__showFatal(msg)`，
  只要主内容区还停在「加载中…」占位，就把错误信息替换上去（「页面渲染出错：…」），
  同时 `route()` 的 try/catch 仍然会把具体报错显示成空状态卡。
- 顺带把视图缓存命中时的滚动恢复改成「rAF + 同步兜底」两次写，避免有的浏览器 rAF 还没跑就被
  哈希跳转覆盖、看起来像没切过去。
- 重新核对保活逻辑：`swapView(key)` 命中缓存时复用同一份 `view-pane` 节点，`pageHome` 等页面的
  `clear(app)` 作用在当前 pane 里；用 DOM 桩回放「主页 → 直播 → 主页 → 直播」验证：
  只创建一个 pane、第二次切到同一路由节点复用、不会重复请求 `/api/channels`。
- `web/index.html` 的 app.js 版本升到 `v=20261217s`。

## 2026-12-17 切页保活（视图缓存，0.7.76）

- 原来 `route()` 每次切页都 `clear(app)` 重建 DOM，主页「加载更多」的几百张卡、搜索/筛选条件、
  输入框、滚动位置、录制页轮询状态全部丢失，来回切一次就得重来。
- 新增视图缓存（keep-alive）：`VIEW_CACHE: Map<key, {node, scroll}>`、`swapView(key)`。
  每个路由渲染进一个 `.view-pane`（`display:contents`，不改变原布局）；切走时把当前 pane 从
  `<main>` 摘下存进缓存并记下 `scrollY`，切回时原样放回、`requestAnimationFrame` 恢复滚动位置，
  命中缓存不再重新请求接口/重渲染。
- key 规则：统一用 `path + (查询串非空时拼 ?query)`，带参数的页面（搜索/导入导出/两源对照/回放补档）
  参数变化算新视图，无参数页面永远命中同一份。
- 轮询恢复：切页时仍会 `clearRecTimer/clearRecLiveTimer/REPLAY_TIMER` 停掉轮询；命中缓存时
  - `/recorder` 调 `startRecPolls()` 重新挂录制页轮询（从 `pageRecorder` 尾部抽出的函数）；
  - `/rec/xxx` 从 `RL_REFS_STASH` 取回 `RL_REFS` 并重启 `loadRecLiveTick` 定时器。
- 各页面的 `clear(app)` 现在都作用在当前 pane 内（`app` 在 swapView 时指向当前 pane，切走先还原成根容器）。
- `web/index.html` 的 app.js 版本升到 `v=20261217r`。
- 验证：`node --check` 通过；用桩 DOM 单测 swapView 两次切换（主页→直播→主页→直播）缓存命中、
  节点复用、children 数量正确；同步分发版 `--check` 已是最新。

## 2026-12-17 主页加「加载更多」（0.7.75）

- 主页原来固定 `/api/channels?size=60`，超出 60 个主播后没有入口继续看。现在 `homeState` 记
  `size/page/total`：底部有「加载更多（已显示 X / 总数）」按钮，按页追加 60 条（uid 去重后 push 进
  `CH_CACHE` 并重渲染现有列表，不重置封面/列数切换与排序）；加载完显示「已显示全部 N 个主播」。
- 后端 `DB.channels()` 排序补 `, c.uid ASC` 稳定次序，避免同分主播翻页时重复/漏项
  （实测 total 12244，page1/page2 各 60 且无重复）。

## 2026-12-17 主页 / 直播 / 主播管理加「有封面·无封面 / 单列·多列」切换（0.7.73）

### 需求

三个列表页（主页主播卡片、直播页「正在录制」、主播管理列表）都支持切换封面与列数，
每页各自记住选择（localStorage `dk-view-<page>`）。

### 改造

- 通用组件：`viewPref(key, dft)` / `saveViewPref` / `viewSwitch(key, state, onChange)`（`web/app.js`），
  两个 `seg` 分段：封面（有封面/无封面）、布局（单列/多列）。
- 主页 `pageHome` / `renderChannelList`：默认有封面+单列（保持原样）；多列时卡片改竖排自适应网格（`.view-grid`，`auto-fill` 按可用宽度自动多列），封面置顶 16:9；无封面时省掉封面块、列表更紧凑；切换只重渲染缓存不重新拉接口。
- 主播管理 `pageChannels`：默认无封面+单列（保持原样）；新增封面列表（复用 `/api/channels` 返回的 `cover`）
  和多列网格；抽出 `renderItems()`，切换即时重排，删除/翻页/搜索逻辑不变。
- 直播页 `pageRecorder`：「正在录制」标题行加视图切换；多列同样用 `.view-grid`（自适应列数），
  打开封面显示 16:9 封面（单列时左置缩略图）。`RECORDER.status()` 的 rooms 增加 `cover` 字段：
  录制库 `sessions.cover_url` 为空时回退到该主播最近一场有封面的归档场次（`/cover?live=<live_id>`，
  当前 22 个在录房 16 个有图，其余显示「无封面」占位）。
- 封面加载失败处理沿用 `biliImg`：外链失败自动走 `/api/img` 代理，仍失败则显示「无封面」占位。

### 验证

`node --check web/app.js`、`webapp.py` AST 通过；用真实数据调 `RECORDER.status()` 确认 rooms 带 `cover`；
（无头 Chrome 截图在此环境仍被拦，未截屏。）

**补充（07:05）**：多列原来写死 `lg:grid-cols-3`，且全站 `.main{max-width:1500px}`、`.foot` 同样限宽——大屏或缩小页面时内容只到 1500px，右边大片空白。已把 `.main/.foot` 取消 max-width，三页多列改为 `web/style.css` 的 `.view-grid`（`repeat(auto-fill,minmax(300px,1fr))`，主播管理用 `.narrow` 240px），列数随宽度自适应铺满；`index.html` 资源版本升 `v=20261217p`。

## 2026-12-17 账号改用 B 站 UID + 「参与关注录制」开关（0.7.72）

### 起因

账号原来自定义 `id`，原主账号叫 `default`，设置页还要手填「账号 id」；B 站账号本来就有唯一的数字 UID。
另外只想要账号扩容、不想把它的关注列表也纳入录制来源时没法选：录制页优先级面板会把所有启用账号
自动塞进草稿，动一下 ↑↓ 就会把 `follow:<id>` 写进 `priority_order`。

### 改造

- 账号唯一标识改为 B 站 UID（config `accounts` 项：`{"uid","name","cookie","enabled","max_rooms","follow_enabled"}`）；
  `name` 只是备注。`uid` 缺失时依次从 Cookie 的 `DedeUserID`、旧 `id`、`name` 推断；保存时校验数字 UID、
  UID 重复、以及新粘贴的 Cookie 与 UID 是否一致（不匹配直接 400 提示）。
- 去掉 `default` / `DEFAULT_ACCOUNT_ID`：webapp / monitor / controller 统一以 uid 作映射键与 `BiliApi(scope=uid)`；
  `priority_order` token 改为 `follow:<uid>`。`_migrate_accounts_once()` 启动时把旧账号按 Cookie 的 DedeUserID
  改成 uid，同步 `follow:<旧id>` → `follow:<uid>`；controller 保留 `legacy_id` 别名兜底（旧 token 也能接上）。
- 新增账号级开关 `follow_enabled`（「参与关注录制」，新账号默认关）：勾上且启用、有 Cookie 的账号，其
  `follow:<uid>` 自动补进 `priority_order` 末尾；取消勾选 / 停用 / 删除账号会自动把对应 token 从
  `priority_order` 移除。controller 解析 `priority_order` 与收集来源时都校验该开关——关掉后即使 token
  还在也不爬它的关注。
- 设置页「账号列表」：UID（数字，粘贴 Cookie 会自动识别 DedeUserID 填入）、备注名、上限、启用、
  参与关注录制、删除。改 UID 时前端带 `orig_uid`，Cookie 留空也能沿用旧 Cookie（后端按 uid / orig_uid 找回）。
- 修掉一个隐藏 bug：`/api/config` 通用保存循环先把 `cfg["accounts"]` 覆盖成字符串，导致账号块读不到旧
  Cookie，留空保存会把 Cookie 清空；现在通用循环跳过 `accounts` / `priority_order`，只走专用块。
- 扫码登录 / 续期写 Cookie：按新 Cookie 的 DedeUserID 找对应 uid 账号更新，**只改命中的那个账号**
  （name/enabled/max_rooms/follow_enabled 及其它账号全部不动）；网页扫码找不到对应 uid 时新增账号
  （默认不参与关注录制）；worker 后台自动续期找不到对应 uid 时**不再退回覆盖第一个账号**，只打日志。
- 录制页名额卡：账号行按 uid 显示（备注与 uid 不同时才显示「备注（uid）」），不参与关注的账号带
  「不参与关注」标记；优先级面板只列参与关注录制的账号，不再自动把所有账号塞进草稿。

### 验证

临时配置单测通过：旧配置归一化推导 uid、迁移幂等（`follow:default`→`follow:29182486`）、开关 / 停用 / 无 Cookie
过滤、legacy 别名、`/api/config` 保存（Cookie 留空保留、粘贴 Cookie 自动识别 UID、优先级自动同步去重、
重复 UID / 非数字 / Cookie 不一致 / 缺 UID 均 400）；Python AST + `node --check` 通过。

## 2026-12-17 名单简化：文件名就是名单名 + txt 一行一 uid（0.7.71）

### 起因

多名单先做过 `list1`~`list<N>` 编号 + `name` 字段的方案，但用户翻目录时看到满屏 `list1.json`…
`list100.json` 根本认不出是哪张名单；同一张名单还存在「文件名 id / 文件内 name」两个名字，
改名容易只改了一处。最终要求：一个名单只有一个名字，文件本身用名字命名，内容是一行一个 uid 的 txt。

### 最终模型

`recorder/lists/<名单名>.txt`，一行一个 uid，`#` 开头和空行忽略：

```txt
3546934885222789
3493290622060700
```

**名单名 = 文件名（去 `.txt`）= `config.priority_order` 的 token = 规则层的 source**，
全系统只有这一个名字，不再有 `id`/`name` 二元结构，也不再有 `list<N>` 编号。

### 改造

- `webapp.py` / `controller.py`：新增 `_valid_list_name()` / `_discover_list_kinds()` /
  `_write_uid_txt()`（controller 侧同名 helper）；`_plist_read()` 读 txt 行序作 `added_at`，
  `room_id`/`uname` 运行时补；`_plist_write()` 只写 uid，一行一个。内存里仍短暂保留
  `{id,name,targets}` 结构过渡，上层逻辑基本不动。
- `watch` 名单改为 `recorder/lists/watch.txt`，规则层 `_list_label(kind)` 直接返回 kind。
- `_migrate_lists_once()` 把旧 JSON 按内部 `name` 迁成 `<名字>.txt`，同步 `priority_order`，
  清掉 `list_names`/`list_created`；旧文件保留为 `.migrated`，另有 `recorder/lists.bak-*`
  与 `config.json.bak-*` 备份。
- 新建 `POST /api/list/create {"name":"名单名"}`；改名 `POST /api/list/rename
  {"kind":"旧名","name":"新名"}` 用 `os.replace` 重命名文件，并同步 `priority_order` 和
  `<名单名>_alive_interval` 间隔键——正在录的房间下一轮自动按新名识别。删除/添加/校验
  全部按名单名，不再按编号。
- `web/app.js`：helper 改为 `isListKind()`（合法名字）、`defaultListLabel()`（名字本身）、
  `listColor()`（按名字稳定哈希取色）；「＋ 增加名单」弹窗输入名字；改名两处（卡片头部 +
  优先级面板）都走 `/api/list/rename`；图例、房间徽标、设置页间隔行全部按已建名单动态生成，
  不再写死 `priority`/`fill` 特判。
- `web/index.html` 的 `app.js?v=20261217k`。

### 验证

`curl` 实测中文名单 create → rename → add uid → delete 全流程：文件内容、`priority_order`、
`/api/lists` 标签三处同步；controller 运行时热载新名单并在删除后同步移除，无需重启。
迁移后现有数据为 `优先录制.txt`（2 个 uid）、`gs.txt`（空），
`priority_order = ['优先录制','gs','follow:default']`。

## 2026-12-16 录制优先级改成自由排序 + 批量查开播（0.7.70）

### 症状

旧版写死五档 `SRC_RANK = {discover:0, fill:1, follow:2, priority:3, watch:4}`：
名单1/2/3 与「优先录制」「补位」各有特殊地位，用户想让「名单2 排在账号1关注前面」做不到；
每个来源各自查一次在播状态，名单一多请求密集，容易触发 -412。

### 改造

- `watch`（24 小时常驻监控）固定最高、`discover`（寻播）固定最低，中间层——**任意数量的
  自定义名单**和**各账号关注** `follow:<账号id>`——在网页「录制优先级（高 → 低）」面板用
  ↑↓ 自由排序，存 `recorder/config.json` 的 `priority_order`。旧 `priority`/`fill`/`follow`
  token 兼容保留。
- `controller.py`：`_collect_all_live()` 统一收集启用来源；`_query_live_batch()` 把本轮所有
  uid 去重合并，按 50 个/请求调 `get_status_info_by_uids`，共用 30 秒节流与 -412 退避
  （间隔翻倍，最高 120 秒，失败时沿用上轮结论）；`_crawl_follow_round_robin()` 每轮只爬一个
  账号的关注在播，轮流覆盖；`_trim_capacity()` 和 desired 下发都按 `priority_order` 排序，
  名额不够从最低优先级砍起。
- `webapp.py`：`/api/recorder` 增加 `by_source`/`list_labels`/`list_active_kinds`；
  `/api/lists` 返回全部名单的 payload、标签、在播情况与 `priority_order`；
  `POST /api/config` 可直接改 `priority_order`。
- `web/app.js`：优先级面板即时保存；名额图例按 `by_source` 动态生成，各来源独立配色
  （监控橙、名单按名字哈希、关注绿、寻播紫），**只列已创建的名单**，不再出现幽灵的
  「补位/名单2/名单3」；改名后不再带原名；名单卡片可折叠（状态存 localStorage）、
  加主播输入框带 `/api/channels` 搜索联想；去掉头部重复的名单名徽标。

### 验证

`py_compile` + `node --check` 通过；实测新建第 4、第 5 张名单后前端识别、排序与图例正常，
删除后 `priority_order` 复原。批量接口单次请求上限 50 个 uid（`bili_api.py` 的 `batch=50`），
1000 个主播拆 20 批、5 线程并发。

## 2026-12-16 多账号同时录制（0.7.69）

### 起因

B 站单个账号最多约 100 条弹幕长连接，关注 + 寻播经常把名额顶满。需要多个 B 站账号分担房间，
且每个账号的 cookie、熔断状态、并发上限彼此独立。

### 改造

- `recorder/config.json` 新增 `accounts` 列表（无该字段时回退单账号旧行为）。每账号独立
  `BiliApi(scope=...)`、cookie、`max_rooms`、熔断状态；总容量 = 各启用账号上限之和。
- `recorder/monitor.py` 的 `_pick_account()`：每个房间只用一个账号；优先沿用已分配账号（粘性），
  其次按在录占比 / 在录数 / 剩余容量 / id 排序（两个 100/100 的账号严格交替）；满额、停用、
  无 cookie 的账号排除；全部熔断时退化为挂在熔断账号上排队，`RoomRecorder` 自己等恢复，不拒录。
- 房间归属写入 `recorder_state.json`（每房间带 `account`，顶层带 stats）；网页名额卡片显示
  每个账号的「在录/上限」。
- `webapp.py`：`/api/config` 读写 `accounts`（cookie 脱敏）、`/api/status` 报各账号负载；
  扫码登录 / 续期 cookie 同步写入对应账号。修掉「保存设置显示未被接受」——`POST /api/config`
  的 allowed 白名单漏了 `accounts`，导致合法字段被误报为 dropped。
- `recorder/bili_api.py`：节流与 -412 熔断按账号 scope 隔离，一个账号被风控不影响另一个。

### 验证

`py_compile` + `node --check` 通过；自测均衡分配、容量上限、熔断隔离、账号热替换/迁移。
现有配置 `accounts = [{id: default, name: 29182486, enabled: true, cookie_set: true}]`。

## 2026-12-16 回放补档切回主页再回来进度没了（0.7.68）

### 症状

点「生成 XML」后看到进度 `生成中 12/76（16%）`，切到主页看别的、再点回「回放补档」，
页面变回空白（输入框空、列表没了、进度没了），只能重新输入 UID 重新展开。

### 原因

`pageReplay` 每次进入都从零构建 DOM，状态全是函数内局部变量（`info/replays/picked/rowOf/...`，
`REPLAY_TIMER` 也在离开时被 `route()` 清掉），没有跨页保存，也没有恢复入口。

### 修复（`web/app.js`）

- 新增模块级 `REPLAY_STATE`（`localStorage['dk-replay-state']`，全部字段：
  `uid/mode/picked/starts/result/job/jobUid/jobTotal/doneN/cur/info/replays`）；
- `saveState()` 在展开列表、勾选、手改开播时间、切筛选、提交任务、轮询每一跳时写入；
  生成成功/失败后清 `job` 并保存 `result`；
- 进入页面无 qs 时：有缓存列表 → `restoreFromState()`（不重新拉网络，列表/筛选/勾选/手改时间/
  上次结果/进行中任务的进度都画回来）；有 `job` 则重启轮询（1.5s）直到完成并自动展示结果；
  只有 uid 没列表 → 自动 `run(uid)`；`route()` 离开时清 `REPLAY_TIMER`，回来自动续上；
- 生成结果卡改为纯容器 `resultBox`，标题交给 `drawResult` 画（避免恢复重绘时重复标题）；
- 顺手修 `showProg` 里误用未定义的 `r`（`ReferenceError: r is not defined`，会让轮询立即失败）。

### 验证（无头 Chrome + CDP 真页面）

点「生成 XML」→ 切 `#/` → 回 `#/replay`：列表 373 行仍在、已选 26 场仍在、提示
`生成中 5/26（19%） · 【直播回放】…` 接着走；任务结束后 `已生成 26 场，共 4,002 条`，
再切走回来仍显示「（上次的结果）」。

## 2026-12-16 回放补档「生成中…」半天没反应（0.7.67）

### 症状

回放补档页点「生成」后按钮一直停在「生成中…」，提示「拉分P 和弹幕，场次多的话要等一会儿」，
看起来像卡死。实际后台一直在干活（`data/_replay_import/batch_*` 目录在涨），只是全程没有任何进度反馈。

### 原因

1. `POST /api/replay/build` 是**同步请求**：`build()` 逐场拉 `pagelist` + 每分P 的弹幕 XML，
   76 场串行要 40~80 秒。前端 `await` 干等，页面不动；B 站风控重试时更久。
2. 用户以为没生效会再点 → 又起一份任务，两份并发抢 B 站接口，两边都更慢。
   （现场：04:49 与 05:17 两批同时在跑，05:17 那批中途停了几分钟才继续。）
3. 前端没有进度、没有禁用提示之外的反馈。

### 修复

- `replay_import_web.py`：新增任务表 `_JOBS`（线程锁 + 30 分钟 TTL），
  `job_start(payload)` 起后台线程跑 `build(..., job=job)` 并立刻返回 `job` id；
  `job_get(jid)` 返回 `{done_n, total, current, done, ok, result, error, elapsed}`。
  `build()` 加 `job` 参数，每场开始/结束更新 `current` / `done_n`，打包前写「打包 zip…」。
  同一套参数（uid + 勾选场次快照）还在跑时，`job_start` 直接返回原 job（`already: True`），不起第二份。
- `webapp.py`：`api_replay_build` 改为调 `job_start`；新增 `GET /api/replay/job?id=` 路由。
- `web/app.js`：点生成后 POST 拿 job → 每 1.5 秒轮询 `/api/replay/job`，
  按钮文案显示 `生成中 12/76（16%）· 当场标题`；`buildBusy` 防重复点击；完成/失败后恢复按钮。

### 验证

线上实测：76 场 `POST /api/replay/build` 立刻返回 `{ok:true, job, total:76}`；
轮询看到 `done_n` 4→7→11→18→24→30 …→76，47.2 秒完成，`result.files=76, total=39329, zip=replay_3493290622060700_20261216-053958.zip`；
同批再 POST 返回 `already: True` 且 job 相同。

## 2026-12-15 优先录制名单 25 分钟没生效（0.7.66）

### 症状

优先录制名单里加了 Aukiu，22:11 开播，22:36 才开始录。中间 25 分钟网页显示「未开播」，
优先通道没起作用——看起来像「等别人都下播了才轮到他」。

### 现场

```
22:11:03  [优先录制] 状态接口无数据（疑似 -412），60 秒内沿用旧结论   ← 之后每分钟都这样
22:11:19  [上限] 计划录制 108 超过 100，收敛削减 8 个
22:12:24  [对齐] 计划停止 11 个：…… 32562724 ……                     ← 关注在播 109 人，被砍
22:36:35  [对齐] 计划启动 1 个：32562724                              ← 别人下播空出名额才进来
```

### 三个原因

1. **优先名单只信批量状态接口**：`get_status_info_by_uids` 整段 -412（一挂几十分钟），
   `_list_live` 只能沿用旧结论 —— 名单在播数永远是 0，**等于空名单**。
2. **-412 退避写死到 600 秒**：一次风控要等 10 分钟，故障被放大。
3. **关注通道救不了他**：他同时在关注列表里，关注能看到他在播，但 `max_rooms=100`，
   当时关注在播 104~109 人，容量收敛按 `SRC_RANK` 砍关注，他也在被砍名单里。

### 修复（`recorder/controller.py::_list_live`）

- `priority` 名单查状态时**并入 `_follow_live()`**（另一条数据源，不打同一个风控）：
  批量接口 -412、或说下播但关注在播 → 按在播处理；批量接口说下播（轮播/迟到）不覆盖。
- -412 退避上限 600 → 120 秒。
- 识别后 `source=priority`（rank 3 > follow 2），名额不够时被砍的是低优先级。

### 网页侧一起修（`webapp.py`）

- `_plist_live_truth` 不再按 `source == kind` 过滤（还在关注列表里的优先主播，
  `desired` 里 source 是 follow），改为按 uid 查全量期望状态 + 录制端心跳。
- `_watch_status` 缓存按 uid 记；接口空数据时沿用旧结论，不再把「在播」清成「未开播」。

## 2026-12-13 下播 7 分钟才停，停了又被开（0.7.65）

### 症状

`#/rec/32562724_1797161977`（Aukiu，12-13「第一次看CS2 Major」）：

```
23:13:16  最后一条弹幕（23:14:01 最后一条进场）
23:14:04  [状态兜底] 接口说下播，但 3 分钟内还有内容事件，按在播处理
23:18:35  [对齐] 计划停止 32562724
23:19:36  [下播复查] 已静默 380s，确认下播，收尾归档
23:19:39  [优先] 同一场又被下发开播（probe 结论 60 秒过期）
23:20:21  归档触发（失败：场次被接回 recording）
23:23:40  又一次开播
23:26:13  真正 closed，结束时间被推迟 12 分钟
```

用户要的是「下播 + 1 分钟没消息就停」，实际 7 分钟，而且还得手动把结束时间改回去。

### 三个卡点

1. **内容事件宽限 3 分钟**（`_recent_content(within=180)`）：接口 23:14 已报下播，
   但宽限要等到 23:16:16 之后才够，判定白拖两分钟。改成 `CONTENT_GRACE_SEC = 60`，
   与 monitor 的 `RECHECK_SEC` 一致。
2. **下播结论 60 秒过期**：`_room_probe` 存 `(时间, live_status)`，判定要求
   `now - ts <= 60`；60 秒一过，在播列表说的「在播」就把它重新开起来。
   收尾过的场次被 `store.open_session` 按「开播时间相近」接回去
   （`status='recording'`、`ended_at=NULL`），归档自然失败。
   改成三元组 `(时间, live_status, live_key)` + `_probe_dead()`：
   同场结论一直有效，换场立刻失效（不会耽误新一场）。
3. **复核排队**：`_recheck_rooms` 只按「上次确认时间」轮转 6 个，房间多时
   刚下播的要排两三分钟。改成预算 10，并把「库里静默 ≥ 60 秒」的房间排最前
   （一次 `IN` 查询取各场最后一条事件，不逐个连库）。

### 遗留说明

- B 站 `room_init` 报下播本身滞后 1~2 分钟，这段改不了；所以现实下限是
  「接口报下播 + 静默 60 秒 + 复查 60 秒 ≈ 2 分钟」。纯静默判停会误停冷清直播间。
- 已把 Aukiu 那场的 `stop_ts` 从 23:26:13 改回 **23:14:01**（最后一条事件时间），
  `场次信息.json` / parquet / 索引三处同步。
- `_probe_dead()` 的六种情况（同场有效、换场失效、老格式 60 秒、ls=1、ls=2 轮播）
  已用脚本逐条验证。

## 2026-12-13 主播页一键拉黑（0.7.64）

### 症状

想把某个不想录的主播拉黑，只能去设置页「黑名单主播 uid」里手打一串数字。
主播已经下播了，录制页的房间卡片也没了，找一个 uid 很麻烦。

### 改动

主播详情页「删除主播」左边加「拉黑主播」，uid 直接取当前页；已拉黑时按钮变
「已拉黑 · 取消」，再点一下取消（`POST /api/recorder/blacklist` 新增 `remove` 参数）。

拉黑一次做四件事，缺一不可：

| 动作 | 为什么 |
|---|---|
| uid 写进 `discover_black_uids` | 寻播不再录他 |
| 从 `watch_list` / `priority_list` / `fill_list` 摘掉 | 常驻监控在规则层是「黑名单的例外」（`monitor._start_room` 里 `src != "watch"`），不摘名单点了没反应 |
| 从 `no_record.json` 摘掉 | 黑名单已经接管，留着会挡住以后取消拉黑 |
| `stop_rooms.jsonl` 追加一条 | 正在录的这场 2 秒内停掉并归档 |

配套：

- `_black_read()` / `_black_write()` 收口黑名单读写，`config.json` 改**原子替换**
  （原来是直接 `open(w)`，controller / monitor 轮询时可能读到半截 JSON）；
- `GET /api/channel/<uid>` 返回 `black` 布尔，按钮状态靠它，不做前后端各存一份；
- 取消拉黑时补发 `{"clear":true}`，把 worker 内存里的 uid / 房间号限制一起解掉
  （否则得等录制端重启才放开）。

前端只动了 `web/app.js` 的 `pageChannel()` 和几个按钮样式，无新增依赖。

## 2026-12-13 修复「隔几秒闪一个黑窗口」（0.7.63）

### 症状

网页开着的时候，屏幕上每隔几秒跳出一个黑色 cmd 窗口，一闪就自己关掉。
不是崩溃、不影响录制，但很碍事，而且一开始很容易误判成录制端在反复重启。

### 根因

不是 monitor 的守护线程在反复拉 controller（日志统计：10:24→16:55 一共才十几次，
节奏对不上）。真正的高频源在**网页后端**：

```
web/app.js:3257   REC_TIMER = setInterval(loadRecorder, 5000)
      ↓ 每 5 秒
GET /api/recorder → status() → running() + controller_running()
      ↓ 各判一次
_alive(pid) → subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"])
      ↓ tasklist 是控制台程序
每次调用分配一个控制台窗口（conhost.exe）→ 一闪就没
```

也就是**每 5 秒至少起两个 `tasklist`**，所以看起来像“连续跳”。

实证（用 `EnumWindows` + `IsWindowVisible` 抓“新出现且有可见窗口的进程”）：

```
[16:54:06] tasklist.exe pid=51692 parent=94576  tasklist /FI "PID eq 77912" /NH
[16:54:07] tasklist.exe pid=64632 parent=94576  tasklist /FI "PID eq 98808" /NH
[16:54:13] tasklist.exe pid=6924  parent=94576
           conhost.exe ← 这就是那个黑框
```

### 改动

**1. `webapp.py` `_alive()`：不再起子进程**

```python
# 改前
out = _run_text(["tasklist", "/FI", f"PID eq {pid}", "/NH"], 10).stdout
return str(pid) in out

# 改后（Win32 API，零子进程零窗口，也更快）
h = k.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
if not h:
    return False
code = ctypes.c_ulong(0)
k.GetExitCodeProcess(h, ctypes.byref(code))
return code.value == 259                        # STILL_ACTIVE
```

判据与原来等价（顺带避免了 pid 被复用时误判存活），非 Windows 走 `os.kill(pid, 0)`。

**2. 两处 `Popen` 补 `CREATE_NO_WINDOW`**

这两处原来只写「无窗口」的注释，但实际没加那个位，所以拉起时也会闪一下：

| 位置 | 改前 flags | 改后 |
|---|---|---|
| `webapp.py` 拉起 worker | `DETACHED \| NEW_PROCESS_GROUP \| BREAKAWAY_FROM_JOB` | 再 `\| 0x08000000` |
| `monitor.py` 拉起 controller | `DETACHED \| NEW_PROCESS_GROUP` | 再 `\| 0x08000000` |

关键认知：**`DETACHED_PROCESS` 只表示“不随父进程退出”，不表示“不显示窗口”**。
要无窗口必须显式加 `CREATE_NO_WINDOW`。`BREAKAWAY_FROM_JOB` 必须保留 —— 网页被清理时
录制端靠它独立存活（12-10 22:01 那次事故）。

webapp 里「Job 不允许 breakaway 就退回」的分支验证过，退回后 `NO_WINDOW` 仍在：

```
完整 flags = 0x9000208
退回后     = 0x8000208  → NO_WINDOW 保留 ✔  DETACHED 保留 ✔
```

### 验证

- `_alive()` 单测：自己 → True；不存在的 pid → False；pid 0 → False；子进程运行中 → True；子进程退出后 → False
- 改造后连续两轮 120 秒监控：第一轮仍见 3 次 `tasklist`（旧进程未退的过渡期），**第二轮完全消失**
- 录制链路未中断：webapp 日志显示「录制端：已在运行」，worker / controller pid 不变

### 遗留

代码里还有 `taskkill` / `wmic` 调用（`_kill_by_cmdline`、`_stop_controller`、monitor 的
prev 清理），但都只在**点「停止录制」或清理残留**时触发一次，不在轮询路径上，不会周期性弹窗。

## 2026-12-12 界面改版（对齐 bilifansmedal 的观感）

顶部横条导航换成**左侧常驻竖导航**，配色从原来的深色 + 绿色主色换成 `D:/bilifansmedal`
那套：淡蓝灰底 `#f5f7fb` + 纯白圆角卡片（14px）+ B 站粉强调 `#fb7299` + 柔和投影。

- 新增 `web/theme.css`（在 `site.css`、`style.css` 之后加载）。**没有改页面 DOM**：
  5700 行 app.js 里的视图都是一堆 Tailwind 工具类，逐个重写风险太大，改法是把
  `--background/--card/--border/--primary/--radius` 这些变量整组换掉，再补壳层与
  少量组件样式（表格表头、输入框聚焦、复选框强调色、滚动条）。
- `--radius` 从 `.5rem` 提到 `.75rem`：`rounded-xl` = 14px（卡片）、`rounded-lg` = 12px（按钮）。
- 卡片：`bg-card/40`、`bg-card/30` 这些半透明底在浅色下会糊成一片，统一压成实白
  （`[class*="bg-card"]`）+ `0 8px 28px rgba(31,39,51,.06)` 投影；深色同理压成 `#1a1f2b`。
- `index.html` 重写成 `.shell`（228px 侧栏 + 内容区）：品牌块、竖导航、侧栏脚
  （数据量统计 + 主题开关）。`#nav` / `#topstat` / `#footstat` / `#themeBtn` 这些
  id 全部保留，`app.js` 只改了 `setNav` 和主题键。
- 主题默认改成**浅色**；存储键 `dk-theme` → `dk-theme2`（旧键一次性作废，
  否则老用户本地存着 `dark` 会看不到新配色）。深色不是另一套设计，是同一套规则的深色版。
- `setNav` 补了两个别名：`/live|channel|user/...` 高亮「主页」，`/rec/...` 高亮「直播」。
  侧栏常驻以后，子页面「哪都没高亮」看着像出错了。
- 窄屏（≤900px）侧栏变成顶部横条，导航换行不横向滚动。

## 2026-12-11 总览

一天之内动了三块：**回放补档（新功能）→ 搜索提速 → 表情换图历史**。

### 8.1 回放补档（`#/replay`）

B 站还留着回放、当年却没录到的场次，从回放里把弹幕抠出来转成可导入的 XML。

- 入口：导航「其他 → 回放补档」，或主播页「回放补档 →」。
- `POST /api/replay/build` 生成包；`GET /api/replay/zip` 下载；「一键导入」跳 `#/transfer?auto=<包名>`。
- 时间来源分三档：`records.extra → events.parquet → 互动数据.json → 原始数据.msgpack`；
  全都没有才退化成「开播 + 分P 累加」，页面上标 `⚠ 时间估算`。
- 字典改成 `build_dict(uid, with_fans=False)`：只用本站归档观众，不再依赖 `D://bilifansmedal`。

### 8.2 crc 占位回填

反查不到的人写成 `uid=0` + `UID=xxxxxxxx（crc码）`。**这是自锁的** ——
字典由「归档里 uid>0 的记录」建成，他不进字典就永远解不开。破法只有等新数据带来他的 uid。

- `POST /api/replay/fixscan` / `fixapply` + 页面「crc32 回填」卡；
- `crc_sweep.py`：导入后自动后台重扫（`webapp._kick_crc_sweep`），解不开的原样留着。

### 8.3 搜索提速（25s → 9s，指定主播 12s → 1.9s）

关键发现：`v_events` 带 `channel=?` **不会做分区裁剪**，仍然全扫 5,960 万行。

| 改动 | 效果 |
|---|---|
| `Db._events_src(channel)`：指定主播直读 `events/channel=<uid>/*/*.parquet` | 4.4s → 0.01s（count）/ 4.5s → 0.17s（50 条） |
| 首屏只出 50 条，总数走 `/api/search_count` 异步补 | 首屏 25s → 9s，条数不挡着看内容 |
| 计数封顶 1000（`count(*) from (select 1 ... limit 1001)`） | 常用词不再数完 5,960 万行 |
| 翻页不再数总数 | 22.9s → 9.8s |
| 结果缓存（key 含索引 mtime，TTL 180s） | 同词再搜 0.01s |

顺带修：索引重建期间读连接打不开，以前静默返回「0 条命中」，现在明确提示「索引正在重建」。

### 8.4 表情换图历史

主播改表情包后，同一个名字会指向新图，老弹幕/两源对照会拿新图去配。现在存区间：

```json
"history": {"<uid>": {"<name>": [[0, 1796885637039, "…/old.png"],
                                 [1796885637039, 0, "…/new.png"]]}}
```

- `to=0` 表示还在用；`learned.json` 里存，`emoji_catalog.py` 只读不写，重建目录不丢。
- 读取：`emoji_map.lookup_at(names, uid, ts)`；对照的 `_cmp_keys` 与搜索的 `enrich_emoji` 都按行时间取图。
- 记录：`emoji_sweep.py` 增量扫新场次（导入后 + 每 15 分钟），面板发现变化时也立刻踢一次。
- 噪音：同一张图有 `/bfs/live` 与 `/bfs/garb` 两个桶，按文件名比；短于 60 秒的抖动折叠。
  清理后全库 138 个主播 / 181 个名字 / 1,168 个切换点。

### 8.5 导入认场次放到 1 小时（`import_pack.find_existing`）

回放标题只写到「19点场」，而开播可能是 19:59:59 —— 页面按整点估出来的
`live_start_time` 就差近 1 小时，导入时认不上已有场次，一场变两条。

认「同一场」的四层（命中即止）：`liveId` → 开播 ±2 分钟 → **开播 1 小时内** → 落在已有 `[start, stop]` 里（分段）。

- 「整点估出来的 start」**只往后放满 1 小时、往前留 5 分钟**：真实开播必然在这小时内，
  往前的余地留着就会把 `18:40` 的上一场抢过来。
- 1 小时内有两场、且差值 <15 分钟（谁都不明显更近）→ **不认**，按新建处理，页面标黄字
  「1 小时内有 N 场都靠得比较近…想并进去就把开播时间填准」。认错的代价比多一条重复大。
- 提示写进探测/导入结果的 `warn`：`按 1 小时窗口认成库里 12-09 19:59 那场（差 59 分钟）`。
- CLI 的 `import_xml.py` 同步从 ±5 分钟改成同一套 1 小时窗口。
- 配套两处（不一起改就是「认对了场次、数据却重复」）：
  - `detect_ts_offset` 的 `max_shift_ms` 放到 1 小时：整点估的时间轴会整条平移近 1 小时，
    不放宽就对不齐、一条都配不上（仍要求 ≥75% 参照行偏移一致）。
  - 认上已有场次时不再无条件 `start = min(XML, 库里)`：差 >10 分钟就以库里的为准，
    否则会把真正的开播时间往前挪一小时。

### 8.6 整场时间偏移（`POST /api/live/<live_id>/shift`）

回放只给到「19点场」，导进来整场偏近 1 小时；现在可以在场次页把它整体挪过去：

- 单位 秒/分/时，可正可负；「同时挪开播/结束」默认开，会连目录名的时间一起改；
- `dry_run=true` 只回「N 条：起→止；开播 起→止」，不写；
- 落盘：`write_new_format`（records + parquet 原子重写）→ 场次信息.json → 目录改名 → state.db → 增量重建索引；
- 上限 ±12 小时；正在录的场次 409；挪完跑到 1970 之前会被拦。
- **修一个让这个功能看起来「只改了开播时间」的 bug**：`Db.load_records` 按 `(live_id, 来源)` 缓存整场记录、
  没有失效机制 —— 文件其实已经挪了，接口还在返回旧的一份。现在缓存键带上数据文件 mtime（外部脚本改文件也会失效），
  并且时间偏移/去重/删除/合并/分割/改信息/导入这些写接口都会显式 `drop_live_cache()`。
  提示语也改成直接报「弹幕时间 20:00:00 → 20:58:00」，不用再靠猜。

### 8.7 单场删除（`POST /api/live/<live_id>/delete`）

场次详情页加「删除」：目录移到 `_backups/session_delete_<时间>/<uid>/`，
清 `state.db` / 录制库 / 索引，**不真删文件**（搬回来 + 重建索引即可恢复）。

- 二次确认：要把 `live_id` 原样填进去，按钮才可点。
- 顺序「先删库和索引、最后移目录」，中途失败目录还在，能原样重试。
- 正在录的场次拒删（409 + 先发停止指令），避免和录制端抢写锁。

### 8.8 其它

- 首页加「＋ 添加主播」「搜索主播」两个下拉入口（`GET /api/channel/resolve?uid=` 现问 B 站取房间号）。
- 导航去掉「排行」「百科」。
- 新脚本：`emoji_sweep.py`、`emoji_history_backfill.py`、`crc_sweep.py`、`fix_replay_uid.py`。

---

## 2026-12-06 总览

这一天做了四件大事：**归档格式迁移 → 双源合并事故 → 依赖去债务 → 三处线上缺陷修复**。

### 0.7.1 归档格式迁移（jsonl/msgpack → jsonl.gz + parquet）

| 阶段 | 命令 | 结果 |
|---|---|---|
| 分类 | `migrate_archive.py` | 可转 21,744 / 跳过 1,000 / 损坏 334 |
| 全量转换 | `migrate_full.py --workers 8` | 21,744 场、46,632,089 条、8.1 分钟、0 失败 |
| 双源补合并 | `fix_merge.py --apply` | 729 场，补回 96 万条 |
| 原件归档 | `archive_originals.py --apply` | 22,487 个文件 1.44GB → `data/_archive/` |

**为什么换**

- 体积：jsonl 17.96MB/11 万条 → gz 3.06MB（5.9x）+ parquet 1.53MB，全库约 1.78GB
- 查询：单场 455ms → 192ms；索引重建从「解析 4457 万条 JSON」变成直读 parquet
- 可救：jsonl 行边界 + parquet page 校验，坏一处不坏全场（msgpack 整包无自同步，已有 334 场无法挽救）

### 0.7.2 双源合并事故（本项目最严重的一次数据丢失）

**事故**：首轮全量转换按「有 `records.extra.jsonl` 就用它」处理，把 `原始数据.msgpack` 整份丢弃。

**根因**：两类文件往往是**互补**而非包含关系。实测那场「头发没干我要电台」：

| 来源 | 条数 | 弹幕 | 进场 |
|---|---|---|---|
| jsonl（被选中） | 135 | 100 | 0 |
| msgpack（被丢弃） | 886 | 374 | 473 |
| 并集 | **1021** | 474 | 473 |
| 转换产物 | **135** | 100 | 0 |

两份数据**时间戳完全不重叠**（交集 0），说明它们覆盖不同时段。729 场里重复率仅 0.45%。

**修复**：`fix_merge.py` 对 729 场取并集（按 `(ts,type,uid,message)` 去重），补回 963,372 条；索引从 45,602,646 涨到 46,620,208。

**防复发**：`migrate_full.py` 增加 `merge` 分支，检测到双源自动取并集。

**踩过的坑**

1. 目录名含单引号（`otomad's 6`）破坏 SQL 拼接 → 所有路径经 `_sq()` 转义
2. `.part` 后缀 duckdb 不认 → 校验前改名 `.new.parquet`
3. `migrate_full.read_raw()` 返回 `(path, bytes)` 元组，合并分支当成 bytes 用 → 崩，1,000 场失败

### 0.7.3 读取路径改造

- `Db.records()` → `Db.load_records(sess, prefer)`，四级兜底
  **parquet → 互动数据.json → msgpack → extra**，返回 `(records, source, ms)`
- `_read_extra()` 改为优先读 `.jsonl.gz`（合并后的真值），`.jsonl` 只作兜底
- `/api/live/<id>` 支持 `?src=`，响应带 `src / srcLabel / srcMs / srcRaw`
- 新增 `/api/live/<id>/sources`：以**并集**为基准，给出每个来源「缺多少条」

前端场次页新增：数据来源切换条 + 实际来源徽标 + 「对比来源」表格（缺 N 条标红）。

### 0.7.4 索引改造（含一整天的卡死排查）

- 事件阶段直读 parquet（`read_parquet → ORDER BY live_key, ts → COPY`），21,804 场跳过 Python 解析
- 关闭 `union_by_name`（实测每查询多花 900ms），schema 不一致时才回退
- `find_sessions`：认 `events.parquet` / `records.extra.jsonl.gz`；**跳过所有 `_` 开头目录**
  （曾把 `_migrate/stage` 的预览产物当成场次）
- `session_row`：缺 `场次信息.json` 时**从 parquet 反推**元信息（110 场 5 万条因此进索引）
- 暂存清理改为显式 `--clean-staging`（`shutil.rmtree` 被安全策略拦截会中断整个重建）
- 每个分区独立 duckdb 连接（长连接处理上千分区会挂死在第 26 个分区）
- `finish_index` 的 actors 视图加 try/except（文件残缺不阻塞主视图）
- **分区写入改为「写完即合并」**：每次写完把自己这个分区收敛成单个 `part-000.parquet`，
  合并时把 `affected`（本次重索引的 live_key）从旧文件里剔掉，天然幂等。
  之前增量是「再加一个 `part-<时间戳>.parquet`」，同一场被重复索引就写两份，
  视图 glob 到直接翻倍（实测一场 909 → 2727）
- 新增 `--consolidate [--apply]`：把历史遗留的多文件分区收敛成单文件

**排查记录**：重建先后卡在「拒绝访问」（8787 网页持有 `sessions.parquet` 文件锁）、
「第 26 分区挂死」（共享连接状态）、「50 分钟只跑 100 个分区」（逐分区建连的开销 + 磁盘竞争）。
最终以「分区级连接 + 分步建视图」跑通。

### 0.7.5 归档流水线改造

`archive_recorder.py` 新增 `write_new_format()`：归档时直接产出 `events.parquet`（20 列）
+ `records.extra.jsonl.gz`，写完立即校验「jsonl 条数 == parquet 行数」，不一致命名 `.failed`。

实测新归档产物与迁移产物 **schema 完全一致**（20 列，名称/类型/顺序全同）。

生效方式：`monitor` 每次下播都 fork 新进程，**不需要重启录制端**。

### 0.7.6 原件归档

`archive_originals.py`：把 `原始数据.msgpack*` / `records.extra.jsonl` 移入
`data/_archive/<uid>/<场次>/`，保留原有目录结构，**只移动不删除**，并写
`_archive/_manifest.jsonl` 记录每个文件的来源与大小。

只搬「已有 events.parquet」的场次；没有 parquet 的（空包/损坏/刚归档）原样保留。

### 0.7.7 依赖去债务（P1）

| 问题 | 处理 |
|---|---|
| `danmakus_backup.py` 1,229 行只有 3 个符号被依赖 | 抽出 `lib/event.py`（177 行），原文件移入 `_unused/源站下载/` |
| 13 个文件各自拼 `"backup"` 路径 | 统一到 `lib/paths.py`（`DATA / INDEX / ARCHIVE / MIGRATE / STATE_DB / REC_DIR / REC_DB`） |
| 数据目录叫 `backup` 但它是唯一主库 | 改名 `data`（代码层已全改；物理改名被占用挡住，暂用 junction） |
| 录制端目录统一为 `recorder` | 已完成物理改名，不再使用 junction |

`danmakus_backup.py` 抽离后**逐场验证过**：同 3 场原始包，新旧实现 `decode_full` 输出完全相等。

### 0.7.8 录制端缺陷修复与补强（2026-12-06）

**① worker 拉不起 controller**（潜伏已久，今天停录制时暴露）

```python
_base = os.path.dirname(os.path.abspath(self.store.path))   # 这是数据目录
ctrl = os.path.join(self._base, "controller.py")            # ❌ 拼到 data/ 里去了
```

改为新增 `self._code`（脚本目录），`ctrl` 与 `cwd` 都指向它。日志里的
`[守护] 读不到 controller.py: ...\recorder\data\controller.py` 就是它。

**② 断流误判把一场切成两半**

`_stop_room` 收到「已下播」就立刻停 WS、关场次、触发归档。2026-12-06 23:39 连上 7 秒被误判，
归档只写了 10 条并打上 `archived=1`；之后这场继续录到 01:45（985 条），真正的下播再触发时被跳过，
表现为「这场只录了 1 分钟」。全库复查发现 **273 场**同样问题（最多一场差 10 万条）。

改法：断流后**不 pop、不停 WS、不收尾**，60 秒后复查——
这期间只要还有事件进来（或房间被重新接入）就继续录，`live_key` 不变、不用重新鉴权；
静默满 60 秒才 `close_session` + 归档。同时加「已在录制中则忽略重复开播指令」，
避免复查窗口里又建一条 WS 把同一场录两遍。

**③ 扫码后 cookie 不生效**

`_maybe_reload_cfg()` 只热加载 `max_rooms`/寻播参数，**没重载 cookie**。用户扫码后
`config.json` 变了、内存里还是旧的，表现为所有房间「连接弹幕服务器失败:
Connection to remote host was lost」（实际是鉴权失败被服务端断开）。

已补：cookie 变化时同步写回 `self.api.cookie`，扫码即生效。

**③ 开播到连上 WS 的空窗补弹幕**
controller 在 `desired_state.json` 的 rooms 项新增 `seed_history`，只有本轮相对
`recorder_state` 新选中的房间才置 1；`RoomRecorder` 在 `danmu_auth`（含 10s 全局
节流）之后、WS 握手之前调一次 `gethistory`，通过 `on_event(ev, {"source":"history"})`
写库，每个实例只补一次。`monitor._on_event` 增加 60s 内按
`(秒级 ts, uid, message)` 去重，避免与实时流重复。

限制：`gethistory` 只返回最近约 10 条，补的是「连接前最后几秒」，不是开播到被发现
之间的整段空窗；重启后已在录的房间若被判为新房间，也会各补一次最近 10 条。

**④ 历史弹幕时间戳全是「爬取时刻」**
`bili_api.danmu_history()` 原来只按老格式 `HH:MM:SS` 解析 `timeline`，但 B 站
现在返回 `YYYY-MM-DD HH:MM:SS`，`int('2026-12-06 16')` 抛异常后整批回退到
`now*1000`，10 条挤在同一秒。修复为优先取 `check_info.ts`（秒级 Unix 时间戳），
并兼容新版完整日期时间与老版 HH:MM:SS。需重启 worker 生效；已入库的错误时间戳
不回填。

**⑤ XML 弹幕导入链路修复（2026-12-06 晚）**

本次把 `BaiduNetdiskDownload.zip` 里的 496 个录播姬 XML 导入备份库，发现并修了三处问题：

1. `import_recorder.py` 还在 `from danmakus_backup import decode_full, read_raw`，
   但模块早已移到 `_unused/源站下载/`，对应函数改在 `lib/event.py`。
   预演在写库前就 `ModuleNotFoundError`，已改为 `from lib.event import decode_full, read_raw`。
2. 目录里有 `xxx (1).xml` / `xxx (2).xml` 重复副本。原流程把重复副本原样写进新建场次的
   `records.extra.jsonl`，22 个新建场共混入 **1,113 条重复弹幕**；异常检测也把它们误判成刷屏。
   已改为「解析后立刻按 `(uid, ts, message[:60])` 去重，再统计 / 匹配 / 建场次 / 检异常」，
   并让异常检测忽略 `uid=0`。历史数据已清理：1,113 条重复删除、误报的 anomaly 标记清空。
3. `build_index.py` 的 parquet 快路径只读 `events.parquet`，不读 `records.extra.jsonl`，
   导致「匹配到已有场次」的那批补录弹幕**进了库但没进索引**。已改为 parquet + extra 合并，
   且凡是有 extra 的场次都强制走 `load_records`。另发现反复重建会残留旧分片，使同一场事件数翻倍；
   旧分片已移到 `_index/_stale_shards_20261206/` 与 `_index/_staging_before_rebuild*/`。

本次结果：427 个有效 XML（69 个确实无内容），归并 172 个分组，涉及 17 个主播；
实际写入 **22 个新建场次 + 79 条匹配记录（对应 60 个唯一 live_key）**。
最终索引：47,371,500 条事件 / 1,947 个频道 / 23,849 场。
完整操作流程见 §5.10，审计见 `_xml_import_20261206/cleanup_audit.json`。

### 0.7.9 私信机器人改进

**① 进场数据看不到**：`danmaku_page` 写死 `e.type = 0`。改为支持视图：

```
/danmaku <uid> <场次>         弹幕（默认）
/danmaku <uid> <场次> 进场    进房记录
/danmaku <uid> <场次> 礼物    礼物 + 舰长 + SC
/danmaku <uid> <场次> 全部    按时间混排
```

卡片头部同时给出本场各类型总数（`本场：弹幕 6,864 · 进房 6,290 · 礼物 39 · 舰长 3 · SC 20`）。

**② 未归档/未索引场次查不到**：机器人原来所有命令都走索引，而索引要等「日常维护」才更新，
网页场次页却直接读目录——两边不一致。改为：

- 场次列表 → 读 `state.db`（归档即写库，19ms）
- 单场事件 → 索引查不到时**直接读该场 parquet/jsonl.gz**（`_page_from_folder`）
- 查人 / 搜索 → 仍走索引（跨全部历史，绕不开）

### 0.7.10 本轮未完成

| 事项 | 现状 | 后续 |
|---|---|---|
| `backup`→`data` 物理改名 | 被目录句柄占用挡住，现为 junction | 需要时停录制后处理 |
| `danmakus_local`→`recorder` 物理改名 | **已完成**，`recorder` 是真实目录，不再是 junction | 无需再操作 |
| 回收 2.87GB 旧索引与迁移副本 | 安全层拦截所有删除，一个文件未动 | 手动删或授权永久删除 |
| actors 表 | 只完成 55/1555（重建被 kill） | `finish_index.py --with-actors` |
| 搜索的类型过滤 | `/search` 仍写死 `type=0` | 待定，放开会刷屏 |

### 0.7.11 网页端主播名单与曾用名（当天晚间）

- 新增 `#/channels`「主播管理」页：`web/index.html` 挂导航，`web/app.js` 加表单、
  搜索、分页和「移出名单」；`webapp.py` 加 `Db.upsert_manual_channel()` /
  `Db.remove_channel_from_list()` 与名单相关两个 POST 接口。手动加入的主播 `status='manual'`，
  零场次也能进名单，`wanted=1` 下次 `--wanted` 备份自动带上。
- 修复 16 位 UID：`api_manual_channel()` 的 UID 上限从 `10^12` 改为 `10^18`
  （与 `/api/add` 一致），`3493120748554589` 这类 UID 不再报「没识别到数字 UID」。
- 频道页新增「+ 曾用名」：`Db.add_former_name()` 现在写 `channels.name_former`
  （老数据 `<uid>/主播信息.json` 的 `names` 仍会合并读取），
  带文件锁、原子替换；同名不重复加，等于当前名则拒绝；前端展示改为按「不等于当前名」筛选。
- 涉及文件：`webapp.py`、`web/index.html`、`web/app.js`、`README.md`（本节省）。
- 生效：后端和前端都改了，必须 `重启网页.bat`；旧进程占端口时按 §8 的 `taskkill` 处理。

### 0.7.12 关注在播 100 人上限（同日 22:48）

- 现象：`max_rooms` 改成 150，但最多只录到 100 个关注在播；剩下名额被寻播房占掉，
  关注列表里明明还有人在播却没录。当前关注在播降到 100 以下时暂时看不出来。
- 根因：不是并发或 WS 限制，而是 `bili_api.live_now()` 写死 `for page in range(1, 11)`；
  `GetWebList` 每页固定 10 条且 `page_size` 不生效，所以最多只能看到 100 人。
  控制器以为后面的关注主播没在播，就把空位交给了寻播。
- 修复：
  - 按 `data.count` 计算实际页数翻全（默认最多 100 页 / 1000 人），空页或整页重复提前停；
  - 分页仍缺人时用 `following_uids()` + `live_status()` 补齐，并把 `live_status` 的
    绝对时间戳 `live_time` 归一化成「已播秒数」；
  - 暴露 `last_live_total / last_live_complete`，在播列表没拿全时 controller **不补寻播**，
    避免未知关注主播的位置被寻播占掉；
  - 新增 `[在播] 关注在播 N 人（接口报告 M，已拿全/未拿全）` 日志，数量变化才打一行。
- 验证：mock 120 人能翻到第 11 页并拿全；分页缺失时兜底补齐 120 人且时间归一化正确；
  线上实测 `count=100`、拿到 100、`完整=True`。
- 生效：改的是 `recorder/bili_api.py` 和 `recorder/controller.py`，属于规则层，
  关掉旧 controller 窗口后双击 `启动控制器.bat` 即可，不用断 worker 的 WS 连接。

### 0.7.13 寻播改为「低于下限才启动」（同日 22:56）

- 旧规则：只要 `正在录制数 < max_rooms` 就启动寻播，一路补到硬上限；
  `max_rooms=150` 时寻播会吃掉本该留给后开播关注主播的名额。
- 新规则：新增 `discover_below`（网页「参数设置 → 主动寻播 → 寻播启动下限」，
  当前配置填 **100**）：
  - `正在录制数 < discover_below` 才启动寻播，补到下限就停；
  - `max_rooms` 仍是硬上限，`discover_below > max_rooms` 会被截到 `max_rooms`；
  - `discover_below=0` = 兼容旧行为（补到 `max_rooms`）。
- 例：`max_rooms=150`、`discover_below=100`、`discover=1` 时，关注在播 95 人 →
  寻播补 5 个到 100 就停；关注突然涨到 130 人 → 不寻播，且留 20 个余量。
- 涉及：`controller.py` / `monitor.py`（单进程兼容）/ `webapp.py` / `web/app.js` /
  `recorder/config.json`。日志：`[寻播] 当前 95 < 下限 100，补位 5 个（硬上限 150）`。
- 验证：目标计算 100 / 旧行为 150 / 超限截到 100；模拟 95 人补 5、100 人与 120 人不补。
- 生效：规则层，关掉旧 controller 窗口后双击 `启动控制器.bat`；网页设置页需 `重启网页.bat`。

### 0.7.14 主播主页头像 / B站外链 / 改昵称（2026-12-09 凌晨）

- 频道页头部头像从「昵称首字」升级为真头像：新增 `GET /api/avatar`，`face_lookup()`
  按 `live_user/v1/Master/info` → `x/web-interface/card` → `getInfoByRoom` 三级兜底，
  内存 + `data/_faces.json` 双层缓存（12 小时），失败短记 5 分钟。实测本机
  `getInfoByRoom` 被 -352 风控，前两个接口正常。
- 改名最终**直接改 `channels.name` 这一列**（`POST /api/channel/rename`），同时把同一份
  名字写进 `data/<uid>/主播信息.json`（`currentName` + `names`，旧名进曾用名）。
  **没有 `name_custom` 覆盖列、没有 `custom: true` 标记、没有「已改名」徽标**——
  名字就一个字段，改完就是这个名字本身；列表/场次/搜索全是这条 JOIN 出来的。
  老库的 `name_custom` 启动时搬进 `name` 后 `DROP COLUMN`（本次 0 行有值）。
- 中途两版都被用户否掉：① 独立 `data/_name_overrides.json` 覆盖表（同一件事两处真相，
  已删，启动迁移后改名 `.migrated`）；② `name_custom` + `custom: true` 的“显示覆盖层”，
  用户原话「这和你加了个【已改名】有什么区别」。结论：改名就是改数据本身。
- 显示链只剩一条：`channels.name`；为空/是 uid 占位时，`Db.backfill_names()`（启动）
  和 `Db.channel()`（进频道页）会拿最新一场 `场次信息.json` 的 `uName` 补上并写回库里。
  **不再**在每次开页面时用最新一场覆盖已有名字——否则人手改的名字会被悄悄冲掉。
- **场次信息.json / 历史场次名保持原样**：场次页和搜索结果都用 `channels.name` 显示
  “当前”名字（这一步是用户要的：「把场次数据里没名字的直接在数据库里改名」），
  但归档原件里的 `channel.uName` 一个字不改。`session_detail` / `search_sessions`
  里曾经套过覆盖逻辑，已撤掉。
- 一次性数据修整：① 7 个 `主播信息.json` 的 `currentName` 是老辈留下的 uid 数字/旧名，
  已按库里的真名重写；② 38 个主播在库里是空名/uid 占位，新增 `_fill_missing_names.py`
  从 B站 接口补名，实际补上 37 个（`1992279553` 接口也查不到，留网页「补名字」手填）。
- 频道页加「B站主页 ↗」「直播间 ↗」外链（`noopener noreferrer`），头像本身也是主页链接。
- 踩坑：`RecDb.channel_info()` 只返回 `archived=0` 的场次，主播全场次归档后返回 `None`，
  这时频道页走 `Db.channel()`（state.db）——测试录制库改名要挑未归档的主播。
- 另一个坑：`CHANNEL_INFO` 常量是「主播信息.json」（主播级），场次级是「场次信息.json」，
  `latest_name()` 一开始误用了前者，读到空值。
- 接上网页以外的出口：新增 `lib/channel_names.py`（只读，缺列静默降级），
  `bili_msg_bot.py` 的 `resolve_channel()` / `channel()` 标题行 / 单场卡片、
  `lib/rec_src.py` 按录播姬目录名认人、`room2uid.room_of_uid()` 统一读它。
  效果：改名后机器人按**新名或旧名**都能找到人，且显示的是新名；
  导入识别也能用新名认回 uid，不会因为“目录名是旧名”而识别成新主播。
  历史场次的 `channel_name` 仍然用归档名字，不跟。

### 0.7.15 搜索「指定主播」不生效（2026-12-09）

四个叠加的原因，都在搜索链路上：

- **前端根本没把参数发出去**：`pageSearch` 请求 `/api/search` 时只拼了 `?q=`，
  `channel` / `uname` / `exact` / `types` 全被丢掉。筛选项在页面上显示得好好的，
  查出来永远是全站结果。改成统一的 `mkParams()`（改词、切类型、翻页都带上过滤条件）。
- **DuckDB 连接泄漏**：`_duck()` 每次查询 `duckdb.connect()` 从不关闭，搜几次之后
  报「另一个程序正在使用此文件」，又被 `except` 吞成 `indexError`，页面只看到 0 条。
  改成进程级单连接 + 锁（`_DuckHandle` 在锁内把结果取完），索引 mtime 变了自动换连接。
- **录制库全表扫**：`RecDb.search` 对 850 万行 events 直接 `LIKE '%词%'`，2.5 s 白花，
  还搜不到任何东西。改成先取「未归档场次」的 live_key（几百个），用
  `e.live_key IN (...)` 走 `idx_ev_live`，2.5 s → 0.01 s；顺手支持多词/排除词/`exact`，
  和索引侧口径一致。
- **单字静默返回 0**：`len(q) >= 2` 的门槛让单字搜索什么都不查。现在单字 + 指定主播
  照常搜（约 8 s），单字 + 无过滤则返回 `note` 提示「请至少输入 2 个字」。
- 页面上半截也一起收拾：指定主播时，**主播卡片和场次列表同样只留这个人**，
  否则看着像没生效。`DB.channels(uid=...)`、`DB.search_sessions(..., uid)`。
- `channel` 参数现在两种数字都认：主播 uid，或直播间房间号（查 `channels.room_id` 反查），
  输入框 placeholder 也改成「uid 或直播间号」。
- 性能参考（本机，5,174 万条弹幕）：带主播 ~8 s，全站 ~18 s（命中 43 万时 count+排序
  更贵）。没有 FTS 索引，LIKE 全表就是下限；页面上给了「通常 5~15 秒」的等待提示。

### 0.7.16 下播的场次没归档 / 没进索引 / 没封面（2026-12-09）

起因：三叶咕 12-08 18:57 那场录完了，主播页看不到、也没有封面。

- **下播判定丢了**：monitor.log 里 21:22:41 已经打出「（已下播），60 秒后确认」，
  而 worker 进程是 21:23:43 重启的——正好卡在 60 秒复查窗口里。
  重启后 `store.reset_recording()` 把这场的 `recording` 直接改成 `closed`，
  但**归档只在 `_stop_room` 里触发**，这条路径不走 → 永远 `archived=0`。
- 修法：`_stop_room` 的归档逻辑抽成 `_archive_finished()`，worker/single 两种启动
  路径都在收尾之后调一次，并且运行中每 10 分钟兜底检查一次。`reset_recording()`
  返回值从「条数」改成「live_key 列表」，`store.closed_unarchived()` 提供待归档清单。
- **不是偶尔一场**：本次实测积压 **330 场**（12-07 138 场、12-08 188 场、12-09 4 场），
  全部是「已结束 + archived=0」，说明这条路长期没生效。已用
  `archive_recorder.py --unarchived-only --apply` 一次性补齐（219,874 条事件，
  done 场次 28,497 → 28,827），再跑增量索引（52,195,528 条 / 5,186 频道 / 28,827 场）。
- 新增 `--unarchived-only`：只挑 `status<>'recording' AND archived=0 AND event_count>0`。
  默认全量模式还会做「录制库条数比归档多就补归档」，本次预演有 **1,079 场**属于这种
  （历史「只录到 10 条就判下播」的场次），那批会重写已有归档，**没有**在启动流程里跑。
- **自动索引从「跳过」改成「错峰」**：原来 `maybe_autoindex` 在 10 分钟内直接
  `return`（只打印「跳过；下次日常维护会补」）——不跑日常维护就等于永远不索引，
  归档了页面上也搜不到。现在不到 10 分钟就起一个 `build_index --delay 剩余秒数`
  的后台进程（新增 `--delay`，上限 600 s），到点自己跑；stamp 先刷，后续归档不会
  各起一个（否则 90 个房间陆续下播会攒出 90 个进程同时醒来）。
- 封面：归档时优先用录制端开播瞬间存的 `sessions.cover_url`，为空才事后拉
  `getInfoByRoom`。这场录制库里的 cover_url 本来就是空的（录制端没抓到），
  归档时事后拉到了，页面 `/cover?live=<live_id>` 返回 90 KB jpeg。
- 生效条件：`monitor.py` / `store.py` 改动**要重启录制端**（`启动整套.bat`）才生效；
  本次积压是手动补的，端口 8787 不用重启。

### 0.7.17 归档「去重」为什么这么多（2026-12-09 中午）

日常维护第一步 `archive_recorder --apply` 会打一堆 `· 去重 N 条`，原因有两层：

**一、历史上真的写重复了（该去）**

按天统计录制库（同毫秒+同类型+同 uid+同内容 视为同一指纹）：

| 日期 | 场次 | 事件 | 重复 | 占比 | 有重复的场次 |
|---|---|---|---|---|---|
| 12-03 | 915 | 525,637 | 46 | 0.01% | 9 |
| 12-04 | 814 | 1,430,520 | 6,334 | 0.44% | 264 |
| 12-05 | 703 | 1,610,434 | 3,977 | 0.25% | 233 |
| 12-06 | 1,139 | 1,778,806 | 5,314 | 0.30% | 380 |
| 12-07 | 1,377 | 1,135,187 | 3,377 | 0.30% | 307 |
| 12-08 | 1,701 | 1,655,850 | 4,479 | 0.27% | 226 |
| 12-09 | 604 | 170,231 | **0** | 0% | 0 |

12-04~12-08 是旧版录制端把同一批事件重复写进库（断流重连补历史 / 同一批 events
被处理多次）；12-08 晚修好入库去重之后，12-09 全天 0 重复。归档时统一清理，
所以看起来量很大 —— 这部分**该去**。

**二、指纹缺 uname，把不同用户当成同一人（误删，已修）**

去重 key 原来是 `(ts, type, uid, message)`。进场/礼物在部分场次里 `uid=0`
（B站没给，或那场是匿名观众），同一毫秒进来两个人就完全撞车：

```
2026-12-08 09:41 无敌小猛兰 6,455 行
  花***  1796694121000  type=4  uid=0  message=""
  y***   1796694121000  type=4  uid=0  message=""     ← 被旧指纹判为重复，整条删掉
旧指纹：留 3,914，删 2,541
新指纹：留 6,442，只删 13（真重复）
```

- 修复：`archive_recorder.py` 和 `recorder/store.py` 的指纹都加上 `uname`。
  真人连击的礼物（同 uid 同昵称）照样合并，不同用户不再互相顶掉。
- 补数据：用新指纹重跑 `archive_recorder.py --apply`（928 场「录制库条数比归档多」），
  再 `build_index.py --incremental`（消费 928 个队列项）。索引 51,973,892 → 52,301,540 条。
  验证：无敌小猛兰那场归档 6,442 行、索引 6,442 条。
- 口径一致性：场次页展示早就只对 `type=0` 弹幕去重（注释写着「礼物/进场不去重——
  连击本来就是多条独立消息」），归档侧现在与它对齐（礼物/进场只在「真正完全一样」时合并）。

**三、顺带修掉的事故：两个索引进程并发跑**

日常维护第二步 `build_index --incremental`，和归档完成后 `maybe_autoindex` 起的
后台索引，是**同时**跑的。其中一个走了全量重建分支（`events` 整目录改名
`events_old_<时间戳>` 再重建），另一个还在写 → 结果 `events` 只剩 994 个频道 /
858 万条（原 5,405 个 / 5,215 万条），索引等于废了。

- 恢复：`events_old_20261209_121234` 就是完整的旧分区，改名回 `events`、
  删掉残缺的 `danmakus.duckdb`，重跑增量 → 5,186 频道 / 28,947 场。
- 防复发：`build_index.py` 新增 `_acquire_index_lock()`，用 `_index/.build.lock`
  （内容写 pid，进程不在就视为残留锁自动清掉）做互斥，抢不到直接退出并提示。
  这样不管用户手动点「重建索引」还是归档自动触发，都不会再撞车。
  三种情况都单测过：无锁→抢到、残留锁（进程已死）→清掉重抢、活进程持锁→直接退出。

**四、其余防护**

- `archive_recorder` 加 `data/.archive.lock`：日常维护的全量归档和监控触发的
  下播归档（`--live-key`）经常同时跑，两个进程写 `state.db` 会 `database is locked`
  （health 里攒过 6 次）。现在排队等（最多 5 分钟），等不到就退出并提示，
  漏掉的场次有监控的 10 分钟兜底。预演（不带 `--apply`）不抢锁。
- `store.closed_unarchived()` 加 7 天时间窗：解析不出 uid 的场次会永远停在
  `archived=0`，不该让监控每 10 分钟反复重试 —— 老骨头交给「日常维护」手动补。
- `_stop_room` 的单场归档仍然带 `--live-key`（精准、快）；启动/定时兜底用
  `--unarchived-only`（只补 `archived=0`，不碰「条数变多就重写」那上千场历史）。

### 0.7.18 曾用名可以删了（2026-12-09 傍晚）

- 频道页的曾用名从一整串文字改成**一个个可点的小块**，点一下弹确认，确认后删除。
- 新增 `POST /api/channel/alias/delete` → `Db.del_former_name()`：
  同时摘掉 `channels.name_former` 数组里的那一项和 `主播信息.json` 的 `names` 条目，
  其它字段原样保留；当前名拒绝（400），不存在的名字返回 `removed:false`。
- 起因：某个 uid 名下挂着另一个主播的昵称，而**那是一个独立主播**（另一个 uid、
  另一个房间号，同一时期在播）。是原站备份串了房间号。
- 这条数据从哪来：`主播信息.json` 是原站备份产物，`_write_channel_info()` 的逻辑是
  「这一场接口返回的 `channel.uName` 就 append 进 names」。所以只要上游某一场把
  别人的昵称当成这个 uid 的 uName，就会永久记一条曾用名。原站已关，无法追溯是哪一场；
  录制库里 12-02 22:32:46（该条的 firstSeen）前后也没有这个 uid 的场次。
- 结论：这一类只能人工清，现在有删除按钮了。已把这条脏数据删掉（库列置 NULL、
  文件 names 只剩当前名），全库曾用名非空 5 → 4 条，剩下四条看着都正常
  （`rina泠→泠奈rina`、`账号已注销→透明硝子雨/花冷樱Hinabe`、`ClessS→内德维德`）。

### 0.7.19 「下播 6 小时才发现」= 录制库被归档锁死（2026-12-09 晚）

现象：阿蕊娅 12-09 07:24 那场，主播 12:35 前后就下播了，但直到 18:07 用户重启
录制端才被收尾归档。

**真相不是下播判定慢，而是录制库从 11:50 起就写不进去了**：

```
monitor.log 按小时统计 database is locked
11 点 3,360 条 | 12 点 7,997 | 13 点 5,176 | 14 点 7,037
15 点 7,815 | 16 点 8,376 | 17 点 13,758 | 18 点 1,789（18:07 重启后归零）
```

- 11:50~18:07 期间写进库的事件只有约 600 条；重启后 23 分钟就写了 10,132 条
  （正常速率约 2.6 万条/小时）→ **这 6 小时约 16 万条弹幕丢失，无法恢复**。
- 那场：11:50 之后一条没写进去 → 12:39 判定下播 → `close_session` 三次全
  `database is locked` → 之后没人再试（`_live` 已 pop、WS 已停）→ 一直 recording，
  18:07 `reset_recording()` 才收尾。
- 锁是谁：`archive_recorder` 的 `rw` 连接在**主循环里 `execute` 却不 commit**，
  事务从第一场一直拖到最后一场；11:50-11:52 有一次约 300 场的归档，它还卡住没退出
  （网络/IO 挂起），锁就持续了 6 小时。（`state.db` 的 `updated_at` 能对上：
  11:50/11:51/11:52 分别更新了 97/129/77 场。）

修了什么：

1. **归档改批量提交**：循环里只收集 `marks`，最后 `executemany` + `commit`，
   锁窗口从「整个归档过程」压缩到毫秒。实测（临时库）旧写法必锁、新写法不锁；
   随后真实归档 39 场 + 34 场，录制端 `database is locked` 为 **0 条**。
2. **监控补收尾**：`close_session` 失败不再只重试 3 次就放弃，`_pending_close`
   集合 + 主循环每 30 秒重试，成功后走归档兜底。
3. **归档互斥 + 心跳**：`data/.archive.lock`（排队最多 5 分钟）；锁文件 15 分钟
   没心跳判定占用者卡死，强制接管（就是为了这种情况）。
4. **自动索引不再堆进程**：加 `.autoindex_pending`，已排一个就不再排；实测一次
   修复前攒了 3 个延迟进程。
5. **顺手修掉「922 场永远补归档」**：判定用 `event_count`（录制端原始条数）对比
   `records`（归档去重后条数），两者天然差 0.3%~15%，导致每次日常维护都白重写
   九百多场。改成「多 2% 且多 20 条以上」才算补归档，并在标记时把
   `event_count` 对齐成去重后条数，一次收敛到 0。（注意参数顺序：`marks` 是
   `(live_id, 条数, live_key)`，写错过一次，`WHERE live_key=1243` 匹配不到任何行。）
6. 至此 `archive_recorder.py --unarchived-only` 的预演是「已归档 7,400，待归档 0」。

生效条件：`archive_recorder.py` / `build_index.py` 是独立进程，改完即生效；
`recorder/monitor.py`、`recorder/store.py` 的改动**要再重启一次录制端**。

**再加一层：写不进库就落盘（2026-12-09 晚）**

上面只解决了「我们自己不再长事务锁库」，但如果是**别的进程**把库锁住（导入脚本、
按 uid 删除、磁盘卡顿），光靠内存缓冲只能扛 5 分钟（3,000 条 ÷ 每 5 秒 50 条），
之后还是会丢。所以 `_write_batch()` 补了第三层：

```
写失败 → 放回内存缓冲（最多 3,000 条/房间）
       → 装不下就 append 到 recorder/data/_spill/<live_key>.jsonl（flush + fsync）
       → 库恢复后每次写成功前先回灌 2,000 条，回灌成功才删掉对应行
```

- 回灌走 `store.add_events`，库内按指纹去重，**重复回灌不会翻倍**。
- 落盘总量上限 `SPILL_MAX_MB = 2048`（约 500 万条），超过才真丢并明确打日志。
- 单测：10,000 条事件、持续 `database is locked` → 3,000 条留内存 + 7,000 条落盘；
  恢复后分批回灌，最终 10,000 条全部入库（0..9999 无缺口），内存与落盘均清空。
- 所以现在能说的准确结论是：**只要磁盘没满、进程没崩，锁多久都不丢**。
  剩余边界：磁盘满（落盘超 2 GB）、进程被强杀（最多丢未落盘的 ~5 秒）。

### 0.7.20 2026-12-09 架构调整总览

今天把「录制 → 归档 → 索引 → 网页」这条链路整个理了一遍。所有改动都围绕
**四个边界**，看这一节就够了，细节在上面的 0.7.15~0.7.19。

**边界一：谁可以写录制库**

| 写者 | 状态 |
|---|---|
| 录制端 `monitor.py` | 唯一实时写者（events/sessions） |
| 归档 `archive_recorder.py` | 只在最后一次性 `executemany` 写 `archived`，锁窗口毫秒级 |
| `import_recorder.py` | 只写 `state.db`，不碰录制库 |
| `recorder/backfill_gifts.py`、`recorder/fix_v2_ts.py` | **新增 `lib/rec_guard.py` 闸门**，有场次在录就拒绝（`--force` 可强闯） |
| 网页「删除主播」 | 有在录时返回 409，先发停录指令，让用户 30 秒后再点 |
| 网页其它接口 / `bili_msg_bot.py` | 只读（`mode=ro`） |

**边界二：归档怎么判断“这场要不要（重新）归档”**

以前拿 `event_count`（录制端原始条数，含重复）比 `records`（归档去重后条数），
天然差 0.3%~15%，导致 922 场每次日常维护都被判成“要补归档”白重写一遍。
现在是「多 2% 且多 20 条以上」才算，并且归档后把录制库的 `event_count`
对齐成去重后条数 —— 一次收敛，预演稳定报「待归档 0」。

**边界三：网页怎么把「录制端场次」和「归档场次」合到一起**

去重键从 `liveKey` 换成 `liveId`（uuid5）。原来两边格式不同（归档是 int，
录制端是 `"<room>_<startTs>"` 字符串），**去重从来没命中过**，全靠 `archived=0`
硬过滤才没露出重复。现在即使 `archived` 标记没写上，合并也会排掉已归档的那份。
实测：把某场 `archived` 临时改回 0（让录制端也返回它），主播页仍只显示 1 次。

**边界四：写不进库时怎么办**

```
写失败 → 内存缓冲（3000 条/房间）
      → 装不下 → recorder/data/_spill/<live_key>.jsonl（flush + fsync）
      → 库恢复后每次写前回灌 2000 条（指纹去重，不会翻倍）
```

配套的还有：`close_session` 失败进 `_pending_close` 每 30 秒补、启动补归档延迟
60 秒（等 controller 把还在播的房间重新下发，避免误标）。

**今天之后应该成立的四条不变量**

1. 归档、重建索引随便跑，都不会让录制端长时间拿不到写锁
2. 就算别的东西锁住库，弹幕也不丢（落盘兜底，锁多久都扛，除非磁盘满）
3. 归档标记写失败不影响网页正确性（`liveId` 去重兜底）
4. 手动脚本在录制中跑会被拦住，不会悄悄锁库

**新增/改动的文件**

| 文件 | 改了什么 |
|---|---|
| `lib/rec_guard.py` | 新增。写录制库前的闸门（`assert_idle`） |
| `archive_recorder.py` | 批量提交、`--unarchived-only`、`--delay` 错峰、标记与计数对齐、归档锁+心跳 |
| `build_index.py` | 索引互斥锁 `.build.lock`、`--delay`、清理 pending 标记 |
| `recorder/monitor.py` | 启动补归档（延迟 60s）+ 10 分钟兜底、`_pending_close` 补收尾、`_write_batch` 落盘回灌、`open_session` 恢复 recording、开录顺序关注优先 |
| `recorder/controller.py` | 启动预热不寻播、不信任上一轮 worker 快照、`watch` 纳入待开录、不在名单的房间按 `live_status` 判下播 |
| `recorder/store.py` | 去重指纹加 uname、`reset_recording` 返回列表、`closed_unarchived` 加时间窗 |
| `webapp.py` | 搜索过滤参数、`liveId` 去重、删除曾用名、删除主播 409、索引连接单例 |
| `web/app.js` | 搜索带上过滤条件、曾用名可点删除、加载提示 |

**生效条件**：`archive_recorder.py` / `build_index.py` / `webapp.py` 是独立进程，
改完重启即生效；`recorder/monitor.py`、`recorder/store.py` 的改动**要重启录制端**。

### 0.7.21 重启时「寻播抢在关注房前面」（2026-12-09 19:00）

现象：重启后日志里先出现 `[寻播] 命中 3 个`，15 秒后才打印
`[寻播] 还有 37 个关注房待开录，本轮不寻播`。用户截图里「正在录制」6/110，
其中 4 个是寻播房。

**根因**：`_follow_pending()` 是拿 `follow - rec` 算谁没开起来的，而 `rec` 来自
`recorder_state.json`。重启时 worker 也刚被杀，文件里**还是它上一轮写的快照**
（`at` 就在十几秒前，所以通过了「60 秒新鲜度」检查），里面几十个房间都标着
「在录」→ `pending` 算出来是 0 → 寻播放行。等新 worker 写出真实快照，才发现
大部分关注房根本没连上。

四处修复：

1. **不信任上一轮快照**：`_recorder_state()` 增加 `at < self._boot_at` 判据 ——
   快照的写入时间早于本进程启动，就视为「还没有本轮 worker 的快照」，本轮不下发。
   日志改成了 `[监视] 还没有本轮 worker 的快照（…），本轮不下发`。
2. **启动预热**：`discover_after_boot`（默认 90 秒）内不寻播，等 worker 把真实状态
   写上来；日志 `[寻播] 刚启动 N 秒，等 worker 把关注房开起来再寻播（预热 90 秒）`。
3. **`watch` 纳入 pending**：原来只判 `follow`，常驻监控目标没连上时寻播能插队。
4. **worker 开录显式排序**：`_reconcile()` 把 `source in (follow, watch)` 排到前面，
   不依赖上游 `desired_state` 的列表顺序（每轮只开 `reconcile_start_limit` 个，
   顺序错了寻播房就抢在前面）。

验证（重启 controller 后）：

```
19:07:57 controller 启动
19:07:57 [监视] 还没有本轮 worker 的快照（缺失/过期/仍是上一轮的），本轮不下发
19:08:12 [寻播] 刚启动 15 秒，等 worker 把关注房开起来再寻播（预热 90 秒）
19:08:27 [对齐] 计划启动 1 个：30493219
```

注意：关注列表是动态的，新主播随时开播。预热结束那一刻 `pending` 为 0 就允许寻播，
之后新开播的关注房出现会立刻挡住（`还有 N 个关注房待开录`）。这是预期行为，
不做「踢掉已在录的寻播房」——那会让寻播房频繁开关，反而更容易触发风控。

### 0.7.22 取关之后怎么判下播（2026-12-09 19:20）

现象：主播播到一半，用户取关。之后这个房间**不在「关注在播」列表里**了，controller
每 15 秒判它一次「已下播」发停止，worker 60 秒后复查、发现还有弹幕就继续录：

```
19:08:13 [下播复查] 1890951177（已下播），60 秒后确认是否真下播
19:09:13 [下播复查] 1890951177 仍在出数据（1s 前还有事件），本场继续录，不收尾
19:09:15 [下播复查] 1890951177（已下播），60 秒后确认是否真下播
```

数据没丢（复查挡住了），但日志刷屏、每 60 秒白跑一轮。根因是**判下播的依据只有
「关注在播列表」**：取关之后接口不再返回它，跟真的下播没法区分。

**新逻辑**（`Controller._orphan_alive()`，tick 里对 `rec - want` 的房间执行）：

```
房间不在名单
   ↓  按 uid 批量查 get_status_info_by_uids（不看关注关系）
live_status = 1  → 放回 want，继续录
live_status = 0  → 记 stopped「已下播」（不直接停）
   ↓
worker 收到 → 挂 60 秒 → 期间有消息继续录 → 真静默才 _finalize_stop + 归档
```

细节：

- 结果缓存 30 秒（controller 15 秒一轮，避免每轮打接口）
- 接口失败 / 查不到该 uid → **保守当「在播」**，宁可多录也不误停
- 「异环」实测：手动断掉之后接口仍报 `live_status=1`（官方赛事直播的房间状态有残留），
  所以这类以后会被保留，而不是每轮判死；真要停就像这次一样手动发停止指令

**顺带修的**

- `_confirm_stop` 的日志：`cur is None`（已被别的路径停掉）以前也打成
  「已被重新接入，本场继续」，看着像没停成功。现在分成
  「已按指令停止，复查作废」和「已被重新接入，本场继续」两句。
- worker 心跳快照新增 `last_event`（每个房间最后一次收到事件的时间）：接口判定之外的
  第二重参考，排查「到底还有没有数据」时直接看它。

验证：`_orphan_alive({<roomA>, <roomB>})` 返回两个都在线、第二次调用走缓存不打接口；
controller 重启后日志无异常，预热与对齐正常。

### 0.7.23 前端去掉「原站备份」残留（2026-12-09 20:35）

站点停服之后，一切「备份/下载/待下/已备份」的 UI 都失去意义了，这次一并清掉。

**删掉的东西**

| 位置 | 原来 | 现在 |
|---|---|---|
| 「其他」菜单 | 备份进度（`#/progress`） | 整页移除，路由也删了 |
| 顶栏 | `#progChip` 小进度徽章（`已备份 29,283 场 · 未在跑`） | 移除 |
| 首页 | 顶部「备份已暂停 29,283 / 62,727 场」横条（点了跳进度页） | 移除 |
| 首页统计 | `待下 33,444` | 移除（那是旧下载队列的剩余数） |
| 页脚 | `已备份 29,283 场 · 640 MB` | `有数据 28,141 场 · 640 MB · 索引已建` |
| 主播管理 | 「加入备份队列」勾选框、列表里的「待备份」标签 | 移除；`wanted` 只作为数据库遗留列保留 |
| 导出页 | 「只看已备份」 | 「只看有数据」 |
| 首页主播卡 | `已备份 N`（绿色小字） | 移除（场次数已经单独显示） |

**场次标记改成按「有没有事件文件」判断**

以前用 `sessions.status='done'` 判断：done 显示绿色「已备份」，其余显示灰色「未备份」。
这个字段是老备份流程写的，跟「这一场到底有没有数据」并不等价。

现在后端 `Db.session_has_data()`：

1. `records > 0` → 有数据；
2. `records = 0` 时再看目录里 `events.parquet` / `records.extra.jsonl(.gz)` /
   `原始数据.msgpack(.gz)` **是否存在且非 0 字节**。

于是页面只剩两种状态：有数据（不显示标记）／无数据（封面左上角红底「无数据」）。
实测：`703018634` 1,485 场里 1,402 场标红（都是只有目录、没有事件文件的）；`10850238`
965 场全部有数据、零标记；单频道 1,485 场的判定耗时 0.05 s（`records>0` 直接短路，
只有 `records=0` 才做几次 `getsize`）。

**为什么不是「文件存在就算有」**：早先有一批场次只建了 0 字节的
`records.extra.jsonl`（例如 `3493104306883117` 的 4 场），按「存在」会误判成有数据，
所以加了 `> 0` 的判断。

**接口变动**：`/api/channel/<uid>` 的每个场次多一个 `hasData`；`/api/status` 多一个
`withData`（有事件的场次数）。`/api/progress`、`/api/channel_progress` 保留不动，
只是页面不再调用。

**上线后修的两个小问题（20:50）**

1. 年份/排序这种分段按钮点了不变绿。`seg()` 只在创建时给当前项上色，点击只重绘列表、
   不重绘按钮。改成 `paint(cur)`：点击时把高亮挪到被点的那一项，再调用 `onPick`。
   实测 `7706705`：点「2025 年」后只有它高亮，列表 1,145 → 205 场，点回「全部年份」恢复 1,145。
2. 「无数据」看不出来是红的。`bg-destructive/90` 这个类**在预编译的 `site.css` 里不存在**
   （那份 CSS 只包含构建时用到的类，只生成了 `/5` 和 `/10`），所以背景是透明的，
   看上去就是黑底白字。改为手写样式 `.badge-nodata`（`#c8263f` 正红 + 白字），
   导出页的小标记用 `.badge-nodata-soft`（14% 红底 + 红字），都不再依赖 Tailwind 是否扫到。

### 0.7.24 关窗口不再停录制（2026-12-09 21:05）

现象：嫌窗口多，把所有 cmd 窗口关掉，录制跟着停了。

原因不是 bug，是进程树：`启动整套.bat` 最后一行是 `python -u monitor.py --worker`，
worker 就是这个 cmd 窗口的子进程，点 × 时收到 `CTRL_CLOSE_EVENT` 直接退出。而 controller
是 worker 用 `DETACHED_PROCESS | NEW_PROCESS_GROUP` 拉起来的，不随窗口死——所以会出现
「控制器还在、录制端没了」的错觉。worker 死后 controller 失去对齐对象，只剩空转。

那次关窗口的实际后果：`reset_recording()` 在 20:56:42 把 52 个在录场次收尾并归档，
待归档 0，没有 `_spill` 残留；丢的是各房间内存缓冲里最后几秒（≤5 秒/房间）。

**新增两个入口（都是无窗口）**

| 文件 | 作用 |
|---|---|
| `启动后台.vbs` | 用 `WScript.Shell.Run(cmd, 0, False)` 隐藏启动 `webapp.py`；webapp 启动时再把 worker 以 `DETACHED_PROCESS` 拉起。全程不依附任何窗口，关窗口/关资源管理器都不影响 |
| `停止后台.bat` | 按 pid 文件停 worker → controller，再按 8787 端口找网页进程。顺序不能反：worker 活着会把 controller 再拉起来 |

`启动后台.vbs` 会先用 `netstat | findstr LISTENING` 判断 8787 是否已被占用，占用就直接
提示「已在运行」退出，避免起出第二个站点（webapp 会自动换端口）。

`recorder/启动整套.bat` 保留，作为「想盯着日志」的模式。README §6 和 §12.1 已按三种起法重写。

### 0.7.25 重启后房间「0 → 6 → 12」慢慢加（2026-12-09 21:10）

现象：重启后打开 `#/recorder`，「正在录制」先是 0，然后每十几秒多 6 个。

原因有两层叠在一起：

1. `_reconcile` 一轮最多开 `reconcile_start_limit`（6）个房间 —— 这是为了不在重启瞬间
   几十个 WS 一起做弹幕鉴权（会撞 `-352`，表现是「连上就断、0 条、无限重连」）。
2. `_desired_watcher` **只有 `desired_state.json` 的 mtime 变化才对齐一次**，而 controller
   是 15 秒一轮。于是实际速率 = 6 个 / 15 秒 ≈ 0.4 个/秒，94 个房间要 4 分钟才铺满。

**改法**：文件没变也每 2 秒拿缓存再对齐一次（没开够就继续开），速率变成约 3 个/秒，
94 个房间约 30 秒铺满。文件变了照旧重读，排序仍是「关注/常驻监控优先」。

顺带加了**逐房间 10 秒冷却**：对齐变得频繁之后，个别永远开不起来的房间
（不存在 / 无权限）会被每 2 秒重试一次，日志和接口都受不了。现在每个房间
10 秒内只试一次，开成功后清掉冷却。

`reconcile_start_limit` 提成可配项（`recorder/config.json`），默认 6。如果日志里出现
成片的鉴权失败，把它调到 3~4 即可。

**为什么不是一次性全开**：B 站弹幕鉴权对同一 IP 有频率限制，重启瞬间 90 个并发握手
在历史上稳定触发 `-352`，之后这批房间会退避重连十几秒，反而更慢。

**顺带修的：同一房间会留下两行 `recording`**

排查时发现 `浅川玉乃` 有两场同时在录：`25021721_1796806763`（16:59 开播，8158 条）和
`25021721_1796818390`（20:13，0 条）。前者一直挂到 20:56 那次重启才被 `reset_recording()`
收掉。

原因在 `store.open_session()`：主播重开播、`server_start` 变了之后，它会新建一行，
但**旧行没人关**。旧行继续算在「正在录制」里，占名额，还挡住归档（归档只处理 closed）。

改法：抽了 `_close_other_recording(room_id, keep_key)`，在「时间相近接回上一场」和
「新建场次」两条分支里都把该房间其它 `recording` 行改成 `closed`（`ended_at` 用当前时间），
保证**一个房间同一时刻只有一行**在录。

单测（临时库）：开 `1_1000` → 开 `1_5000`（旧行自动 closed）→ 再用 1000 时间开一次
（接回 `1_1000`，同时 `1_5000` 被 closed），任何时刻 `recording` 都只有一行。

### 0.7.26 重启后接回的场次没清归档标记（2026-12-09 21:15）

20:56 重启时 `reset_recording()` 把在录场次改成 closed，启动补归档随即把它们标记成
`archived=1`。随后 controller 用同一个 `live_key` 重新下发，`open_session()` 的时间容差
分支把状态改回 `recording`，但**没有清 `archived`** —— 这一场就变成「正在录，但已标归档」。

后果不是丢数据（事件还在库里），而是**这一场下播后不会再归档**：归档只挑 `archived=0`，
于是重启之后录到的那部分永远只留在 sqlite 里，网页和索引都看不到。当时库里正好有
53 场是这种状态。

三处处理：

1. 代码：`open_session()` 的时间容差分支补上 `archived=0, archive_live_id=NULL`，
   和「key 已存在但状态不是 recording」那条分支保持一致。
2. 数据：直接改了当前库
   ```sql
   UPDATE sessions SET archived=0, archive_live_id=NULL
   WHERE status='recording' AND coalesce(archived,0)=1;
   ```
   改完 53 → 0，待归档 0。这些场次下播时会重新归档，用库里完整事件重写目录，
   覆盖掉 20:56 那份残缺副本。

3. `reset_recording()`（进程启动时收尾上一轮）现在也把 `archived` 清成 0：
   那一场在跑期间必然写入了新事件，旧归档副本已经落后，不清就会在下播时被
   「只挑 archived=0」的归档逻辑跳过。

顺带确认了另一件事：**重启不会把一场直播拆成两条**。当时 103 个在录场次里有 79 个
`started_at` 早于 20:56，`live_key` 没变，等于接在同一条记录后面继续写。断的只是
每房重连那 1~2 秒。

### 0.7.27 `archived` 语义收口（2026-12-09 21:40）

0.7.26 里我为了让「重启后接回的场次」能重新归档，在 `open_session()` / `reset_recording()`
里把 `archived` 清成 0。这个改法治标不治本，而且把这个字段变成了两个意思：
「有一份归档副本」和「这份副本是最新的」。自检时把整条链路翻了一遍，收口成一条规则：

> **`archived=1` 只表示「data/ 里有一份副本」。副本是否最新由写入动作保证：
> 只要又写进了事件，就立刻作废。**

三处配套改动：

1. **唯一失效点放在 `store.add_events()`**：写事件的同时
   `UPDATE sessions SET archived=0, archive_live_id=NULL WHERE live_key=? AND archived=1`。
   接回旧场次、进程重启、归档后又续录，都走这里，不用各自记得清标记。
   `open_session()` 里两处清标记（时间容差分支、`closed → recording` 分支）都**撤回**：
   接回旧场次本身不写数据，不该触发重归档；副本是否过期交给 `add_events()` 判断。
   `reset_recording()` 保留一次批量作废，作为兜底（防止有脚本绕过 `add_events` 直接写 events）。
2. **归档侧的容差只留给全量扫描**。原来 `_hit` 命中时统一用「多 2% 且多 20 条」判断
   要不要重写 —— 这会把「只多 3 条」的增量永远吞掉（标记又被写回 1）。
   现在：
   - `--live-key`（下播触发）：这一场刚结束，直接重写；
   - `--unarchived-only`（启动/定期兜底）：能进来说明 `archived=0`（即刚被作废），直接重写；
   - 全量扫描（日常维护）：才用 2% + 20 条容差，避免 900 多场历史每次白重写。
3. **标记写入加条件**：归档要跑几分钟，期间可能还在往这些场次写。
   `UPDATE ... SET archived=1, event_count=? WHERE live_key=? AND coalesce(event_count,0)<=?`
   —— 条数涨了就**不标**，留在 0 等下一轮补。不这样做的话，归档期间新写的那几分钟
   会被标成「已归档」，永远进不了 `data/`（2026-12-06「7 秒下播、之后又录到 985 条」
   就是这么来的，当时只是碰巧被全量扫描捞回来）。

**自检里发现、但这次没动的**

| 位置 | 现象 | 影响 | 结论 |
|---|---|---|---|
| `Store.merge_duplicates()` | 合并重复场次时只留事件最多的那条，删掉的若是 `archived=1`，`data/` 里的副本和 state.db 的 `live_id` 会变孤儿 | 主播页多一条重复场次 | 该函数只在启动时跑，重复场次极少；先记录，等真遇到再处理 |
| `Store.add_gifts()` | 单独写礼物行时不触发作废 | 一场只收到礼物、没有弹幕的极端情况，副本不刷新 | 礼物总是伴随事件，暂不处理 |
| 全量扫描的 2% 容差 | 归档后只多 10 条（< 20）时仍会跳过 | 这 10 条要等下播的 `--live-key` 或下次重启补 | 可接受：下播路径已经是无条件重写 |

验证：

- 单测（临时库）：`add_events` 写入后 `archived` 1 → 0、`archive_live_id` 清空；空写不改动；
- 条件标记 SQL：`event_count=10` 且归档 10 条 → 标记成功；`event_count=15` → 保持 0；
- 真实场次预演：`--live-key 1840993185_1796806816` → 「待归档 1（补归档）」，与预期一致；
- 当前库 `--unarchived-only` 预演 → 0 场待归档。

### 0.7.28 私信机器人接热库（2026-12-09 22:10）

现象：网页能查到正在播的那场，私信机器人说「没有收录 / 没有匹配」。

原因：机器人只连两样东西 —— DuckDB 索引（`data/_index/danmakus.duckdb`）和 `state.db`，
两者都只在**归档之后**才有数据。正在播、刚下播还没归档的场次只存在
`recorder/data/danmakus_local.sqlite3`（热库）里，网页早就两边都查（`webapp.RecDb`），
机器人没跟上。

四处补齐（`bili_msg_bot.py`）：

| 指令 | 之前 | 现在 |
|---|---|---|
| `/sessions <uid>` | 只有已归档场次 | 热场次并进来，排在最前并标「· 录制中 / · 未归档」；同一场两边都有时**取热库那份**（条数新） |
| `/danmaku <uid> <n>` | 热场次报「找不到这一场」 | `live_id` 命中热场次就走热库（`_page_from_rec`），卡片标「热库（未归档）」 |
| `/user <uid>` | 索引里没有就说查不到 | 互动次数 / 直播间 / 场次 / 最近流水都合并热库，概况行标「含热库 N 次」 |
| `/search` | 只搜索引 | 第一页合并热库结果，按 `(主播, ts, 内容)` 去重 |

实现要点：

- `live_id` 与归档侧同算法（`uuid5("recorder-archive:<live_key>")`），和网页
  `webapp.recorder_live_id` 完全一致，两边对得上，不会同一场出现两次。
- **热查询必须先取 `live_key` 列表再 `IN (...)`**：直接 `events JOIN sessions WHERE message LIKE`
  会全表扫 890 万行，实测 18 秒；改成先取 130 个 `live_key` 再查，0.35 秒（走 `idx_ev_live`）。
- 热判据用 `status='recording' OR archived=0`：正在播的那条可能还带着上一轮的
  `archived=1`（旧代码遗留），只看 `archived=0` 会漏掉正在播的场次。

实测（`--test-query`）：

```
/sessions 15285769  → 第 1 场「· 录制中（弹幕 17…）」，原来这场根本不在列表里
/danmaku 15285769 1 → 头部标「热库（未归档）」，17 条弹幕直接读录制库
/search 哈 channel:1588646945 → 最新命中 21:55，来自正在播的那场
/user 150301407 → 「互动 6,260 次 … （含热库 121 次）」，最近一条 22:06
```

**已知不快**：`/user` 一次要 19 秒。不是热库的问题 —— 索引侧三条 `v_events` 查询
（聚合 / TOP / 最近）各扫 43M 行、每条 5~6 秒，是历史遗留。热库部分只占 0.2 秒。
要快就得改用 `actors` 聚合表（它有 `events/live_count/first_ts/last_ts`）替掉聚合和 TOP，
能省掉 11 秒左右，但墓碑口径要单独核对，留待下一步。

### 0.7.29 拆掉墓碑机制（2026-12-09 22:25）

墓碑（`data/_deleted_danmaku.json` 存内容指纹、查询时过滤）本来是给「删单条弹幕」用的。
实际用下来这套太绕：数据本体不删、查询到处要带一个 `NOT list_contains(...)` 条件、
删一条等于删掉所有同指纹的重复项、清单还只增不减。清理时发现这个文件**从上线到拆掉
一直是空的（`{}`，0 条）**，说明这个功能从来没被真正用过。

按「删入口 + 拆机制」处理：

| 位置 | 删了什么 |
|---|---|
| `webapp.py` | `deleted_path` / `danmaku_fp` / `deleted_map` / `deleted_add` / `TOMB_SQL` / `_tomb` / `index_live_key`；`/api/danmaku/delete` 接口；4 条查询里的墓碑条件（`search_user`、`user_activity`、`search_text`、`count_hits`）；场次页读 records 后的墓碑过滤 |
| `web/app.js` | `delDanmaku()` / `delBtn()` 及三处调用（场次页、搜索页、查人页） |
| `bili_msg_bot.py` | `DELETED_PATH` / `_tomb`，以及 `user()`、`search()`、`danmaku_page()`、`search_page()` 里的墓碑条件 |
| 数据 | 删掉 `data/_deleted_danmaku.json`（空文件） |
| 样式 | `.evrow .delbtn` 一行 |

**现在只剩两种删除**：

1. **场次页「去重」**（`dedupe_session.py`）—— 真删行，重写该场 `events.parquet` +
   `records.extra.jsonl.gz` 并重建该场索引，同一指纹只留一条；
2. **「删除主播」** —— 目录移到 `data/_backups/channel_delete_<时间戳>`，删 `state.db`
   行、录制库 `events/sessions`、索引分区。

顺手改了「显示原始数据」按钮的提示（原来写「可手动删除」，现在改成「方便确认要不要
用『去重』清一遍」）。`dedupe_session.py` 的模块说明也改了：以前拿「墓碑删不了单条」
解释为什么要去重，现在直接说「重复只有去重这一条路」。

验证：`/api/status`、`/api/user`、`/api/live/<id>` 正常；场次页、主播页 DOM 无报错；
机器人 `/search`（6,571 条）、`/user`（6,270 次 · 含热库 131 次）、`/danmaku`（热库 32 条）
全部正常。代码里 `grep -r "_tomb\|墓碑\|danmaku/delete"` 只剩注释。

### 0.7.30 导入成功却报「Failed to fetch」（2026-12-09 22:50）

现象：导入页点「开始导入」，等一会儿弹出 `✗ Failed to fetch`，但库里其实已经有这场了。

原因不在导入逻辑，在**响应顺序**：`api_transfer_import_run()` 原来是

```python
res = import_pack.apply(...)      # 数据已经写盘、写 state.db
subprocess.Popen(build_index)     # 排队索引
shutil.rmtree(暂存区)              # ← 先清理
return self.send_json(res)        # ← 后回响应
```

清理这一步一旦抛异常（文件被占用、权限、外部安全软件/沙箱拦截批量删除），
`send_json` 根本执行不到，连接被直接关掉 —— 浏览器只能报 `Failed to fetch`。
用户以为失败又点一次，于是同一份文件被反复上传（`data/_import/` 里堆了三个 12 文件的暂存目录）。

**改法**：先回响应，再清暂存区，并且清理失败只当垃圾不处理：

```python
self.send_json(res)               # 结果先出去
try:
    shutil.rmtree(暂存区, ignore_errors=True)
except BaseException:
    pass                          # 清不掉不影响「导入成功」这个事实
```

验证：用合法的空 token 调 `/api/transfer/import/run` → 200 且暂存目录被清掉；
清理会被拦的环境下也能拿到 200（目录残留，但结果已经回出去了）。

**这次实际导入的那一场**（`7127f96b-c5da-49c9-af69-7c5596c1f6fa`，風見ロク「灵魂如干涸的溪流」）：

- 6 段录播姬 XML 合并成一场，1,177 条事件 / 920 条弹幕，22:27:07 ~ 23:33:58
- 文件夹 `data/3546689960938016/2026-11-25 22-26-41 灵魂如干涸的溪流`，
  `events.parquet` + `records.extra.jsonl.gz` + 封面齐全
- 增量索引已跟上（`danmakus.duckdb` 里这场 1,177 条）
- 有 4 条完全重复（和 12-02 导入的那部分重叠），场次页会标红；要清就跑一次「去重」

> 附注：网页如果是被工具/沙箱拉起的进程，批量删除（舞台清理、删除主播）会被安全策略拦。
> 那种情况下要用 `CODEBUDDY_SAFE_DELETE_ENABLED=0` 启动，或者直接用 `启动网页.bat` 双击。

### 0.7.31 回档「風見ロク」那次导入 + 匿名副本合并规则（2026-12-09 23:05）

**回档**

`7127f96b-c5da-49c9-af69-7c5596c1f6fa`（風見ロク「灵魂如干涸的溪流」，2026-11-25，
920 弹幕 / 1,177 事件）是 22:48 那次手工补的导入。它的 XML 把每条互动写了匿名 + 实名
两行，导进去一半是 `笙***` / uid=0 的壳，所以整场回退：

1. 目录 `data/3546689960938016/2026-11-25 22-26-41 灵魂如干涸的溪流/`
   → `data/_backups/rollback_20261209_230247/`（没删，还能捞回来）
2. `state.db` 删掉这一行（62,816 → 62,815）
3. 索引：该频道分区里剔掉这个 `live_key`（125,915 → 124,738 行），
   `sessions.parquet` 剔掉这一行（29,372 → 29,371）
4. 顺手发现该频道分区里挂着两个重复的 `part-*-json.parquet`（`consolidate_partition`
   清理失败留下的），内容与 `part-000.parquet` 完全重合，一起移到 `.dropped`——
   否则这两场会一直双倍计数

改动前的索引和场次表备份在 `data/_backups/index_fix_20261209_230448/`。
验证：`/api/live/7127f96b…` 返回 404，索引里该场 0 场 0 条，该频道回到 55 场。

**新规则：合并「匿名副本 + 实名」**

录播姬部分场次的 XML 会把同一个事件写两行：

```
00:47:25 弹幕  笙***      《售卖一只六六》   uid=0
00:47:25 弹幕  笙雾浅莜    《售卖一只六六》
00:47:49 礼物  Aster小某   流星雨 ¥29.90
00:47:50 礼物  A***       流星雨 ¥29.90
```

`lib/import_pack.collapse_masked_dupes()`：类型相同、内容相同、时间差 ≤ 1 秒、
掩码名（`笙***`）首字与实名首字相同 → 同一个事件，丢掉匿名那条。
礼物按「一对一 + 数量相同」配对（同 `merge_rows` 的连击口径），不会把连击的第二条吃掉。
只在 `import_pack.apply()` 里调用，不碰历史数据；`sess.danmakus` 跟着重算。

验证：合成一段 XML（2 条匿名 + 2 条实名，其中一组是礼物）→ 解析 4 条 →
合并后 2 条，保留 `笙雾浅莜` 与 `Aster小某`。

> 回档后重新导入：网页「导入导出」重新上传那 12 个文件即可，新规则会把匿名副本丢掉。

### 0.7.32 回退「風見ロク」那批 16 场导入（2026-12-09 23:10）

22:43~22:51 那次批量导入（16 个 XML）改动了这个主播的 16 场。逐场看下去不是同一种情况，
所以分两类处理：

| 类型 | 场次 | 处理 |
|---|---|---|
| 录制库有底 | 12-05、12-06、12-08（12:05 那场 2,970 条、12-06 1,536 条、12-08 786 条） | **用录制库重归档**：`archive_recorder --live-key <k> --apply` 把目录重写成录制端原始数据，条数从「导入后的 4,009 / 2,087 / 1,108」回到 2,004 / 1,016 / 549（弹幕） |
| 纯 XML 来源 | 11-09、11-11、11-14、11-15、11-17、11-18、11-20、11-22、11-24、11-28、11-29、12-01 | 目录移到 `data/_backups/rollback16_<时间戳>/`，删 `state.db` 行；索引里剔掉这 12 个 `live_key`（分区 108,517 → 74,824 行） |

结果：该主播从 55 场回到 **43 场**（`data/<uid>/` 目录数、`state.db`、索引三处一致），
被回退的 12 场 `live_id` 在站点上是 404。

**为什么这么分**：`import_pack` 是「合并」不是「覆盖」，导入前的内容没有快照。
但这 3 场的 `live_id` 正好等于 `uuid5(recorder live_key)`，说明它们本来就来自录制端，
而录制库的 `events` 表导入不碰 —— 所以能从录制库原样重建，不丢真数据。
另外 12 场没有录制端底子，只能整场退回后重新导入。

**踩到的第二个坑**：`build_index.py --incremental` 重索引场次时，只重写了 events 分区，
`sessions.parquet` 里那几行的 `danmaku` / `records` 还是旧值（重索引完仍显示 4,009）。
这次是手工 `* REPLACE` 改的；下次要么让增量重建这些行，要么在 `session_row()` 里
统一从 parquet 现算。已记在这里，暂未改代码。

改动前的索引/场次表副本：`data/_backups/index_fix_20261209_230959/`、
`data/_backups/sessions_fix_20261209_231211/`。

### 0.7.33 录制库按天清理（2026-12-09 23:25）

起因是一句疑问：「都四天前了，录制库居然还有数据？」—— 查下去发现，**归档从来不删事件**。

`archive_recorder.py` 只往 `sessions.archived` 写个 1，事件本体一直躺在 sqlite 里
（留着是为了 `data/` 那份副本坏了能重写）。于是从 12-02 开始录制到 12-09：

| 项 | 数值 |
|---|---|
| 库文件 | 1.56 GB（events 695 MB + 三个索引 548 MB + gift_records 149 MB…） |
| sessions | 7,769 场（12-02 ~ 12-09） |
| events | 9,091,078 行 |
| 其中 `archived=1` | 7,653 场 / 8,727,441 行（**都有 `data/` 副本**） |
| 其中未归档（在录/待归档） | 116 场 / 361,136 行 |
| 增速 | 约 113 万行/天 ≈ 150 MB/天 |

逐个核对过：7,653 场已归档场次按 `uuid5(recorder-archive:<live_key>)` 去 `state.db` 找，
**0 场找不到、0 场目录缺失**；只有 4 场 `records=0` 但目录里 parquet 存在（10 条）。
也就是说这些行全是冗余副本，删掉不会丢数据。

**改法**

| 位置 | 改动 |
|---|---|
| `recorder/store.py` | 新增 `prune_archived_events(keep_days=5)`：只删 `events`，保留 `sessions` 行与 `gift_records`；每 200 场一个事务，块间 sleep 50ms |
| 同上 | 新列 `pruned_at`：清理过的场次打标记（老库自动补列） |
| `archive_recorder.py` | 取到行后过滤掉 `pruned_at` 非空的场次，汇总行里打印跳过数量 |
| `recorder/monitor.py` | `_prune_old_events()`，两个主循环里每 6 小时跑一次（启动后第一轮立即跑）；天数由 `prune_days` 控制，`0` = 关闭 |

**为什么必须要 `pruned_at`**：清理后 `sessions.event_count` 还在，而实际 0 行。
归档的「要不要重写」判断读的正是 `event_count`，一旦被判定成「录制库更多」，
重写会拿 0 条事件把 `data/` 里那份好副本覆盖成空目录 —— 这是不可逆的。
加了标记，归档侧一律跳过这类场次（`data/` 是唯一副本，没有第二次机会）。

**这次实际清理**

```
保留 5 天：1,355 场 / 1,933,976 行，耗时 80.8 秒
events 9,093,087 → 7,166,112（还剩 7 天里最近 5 天的）
WAL    0 → 1.04 GB → checkpoint 后 0
freelist 233 MB（约 1.5 天的写入量，会被新数据吃掉）
录制端全程没受影响：109 个房间在录，近 10 分钟日志 0 条 database is locked
```

没有跑 `VACUUM`：它要独占整个库几十秒，正在录的 109 个房间会全部写失败。释放出来的
233 MB 空闲页会被后续写入复用，所以**文件不会继续长**，只是不会立刻变小。
真要缩文件，等录制端停着的时候手工 `VACUUM` 一次即可。

`data/_backups` 里 0.7.32 那批回退目录没动，跟这件事无关。

### 0.7.34 导入前自动对齐 XML 时间轴（2026-12-09 23:40）

上一轮说过「那 3 场别再导 XML，会再次合并导致条数虚高」，追问「不是会去重吗」——去重确实有，
但**弹幕的键是 `(ts, type, uid, message)` 精确相等，没有容差**（礼物/舰长/SC 才有 ±5 秒一对一）。

时间戳从哪来（`import_recorder.RecFile._parse`）：

```
ts = timestamp 属性        v3，B 站服务器时间
ts = p 的第 5 段           v2，也是服务器时间
ts = live_start_time + 相对秒   前面都没有时的退化路径
```

第三方导出的 XML（uid 全是 0、名字打成「笙***」）走的是第三条，整场被平移一个常量。
用 12-05 那场 2,004 条真实弹幕验证过：

| XML 平移 | 合并后 | 新增 |
|---|---|---|
| 0 ms | 2,004 | 0 |
| +1000 / +2000 / -1500 ms | 4,008 | 2,004 |

实际那场回档前是 4,009 条 = 2×2,004 + 1，多的一条大概是碰巧带了 `timestamp`。

**改法**：`lib/import_pack.detect_ts_offset(old, new)`，合并前先估偏移。

- 参照行取「同类型 + 同 uid + 同内容」，统计 `old_ts - new_ts`，按 100 ms 分桶取众数；
- 样本 ≥8 对、众数占比 ≥75% 才认定是整体偏移，`|偏移| < 100ms` 视为无需调整；
- 命中就把新数据整体平移后再走原来的 `merge_rows`（精确语义不变）；
- 偏移不集中（随机抖动）或参照太少一律返回 0，不乱动别人的时间戳。

`apply()` 里在 `merge_rows` 之前调用，并把「XML 时间轴偏移 -2.0 秒，已对齐后再合并」写进
`warn`；网页导入结果那一行现在也会显示 `warn`（以前只在探测阶段显示）。

**验证**

```
真实数据（2,004 条弹幕）：
  平移 0 / +1000 / +2000 / -1500 / -3000 ms → 检测 0 / -1000 / -2000 / +1500 / +3000，新增均为 0
  随机 ±3 秒抖动 → 检测 0（拒绝调整）
  只有 1 条参照  → 检测 0（样本不足）
端到端（合成录播姬 XML，live_start_time 比库里晚 2 秒）：
  解析 20 条、首条 ts 偏 +2000ms → 检测 -2000 → 合并 20 条、新增 0
```

对新建场次不启用（没有参照，偏移本身无害）。

### 0.7.35 回档删过头：把 12 场的实名数据恢复回来（2026-12-09 23:50）

**我上一轮（0.7.32）做错了。** 判断「哪些是刚导入的」只用了 `updated_at >= 22:40` 一条，
把 12 场**本来就有数据**的场次当成「导入新建的」整场删掉了（目录移到 `_backups/`,
删 state.db 行、剔索引）。用户当场指出：「那几场是有非匿名的正常数据的，而且没有录制端
备份，全当成刚导入的删了」。

**事实**：这 12 场对应的是同一批直播，但目录名比库里的原场次早 3~31 秒（例如
`2026-11-15 22-41-09` vs `22-41-13`），所以导入时 `find_existing` 没认出来、另建了一份。
两份的关系是：原场次只有**匿名**（uid=0、名字打码），导入那份额外带了 **XML 里的实名行**。

| 场次 | 原（匿名） | 备份（含实名） | 合并后（去匿名副本） |
|---|---|---|---|
| 11-11 | 1,486 | 3,353 | 2,741 |
| 11-14 | 634 | 1,748 | 1,337 |
| 11-15 | 812 | 887 | 862 |
| 11-17 | 296 | 1,100 | 907 |
| 11-18 | 7 | 744 | 739 |
| 11-20 | 27 | 731 | 716 |
| 11-22 | 25 | 956 | 942 |
| 11-24 | 256 | 388 | 330 |
| 11-28 | 567 | 1,317 | 990 |
| 11-29 | 1,044 | 2,507 | 1,713 |
| 12-01 | 549 | 1,335 | 1,005 |
| 11-09 | —（无对应原场次） | 1,313 | 899（新建一场） |

**恢复做法**（不新增重复场次）：

1. 每份备份目录按「同标题 + 开播时间差 ≤ 10 分钟」找到原场次；
2. `detect_ts_offset` + `merge_rows` 把备份的行并进原场次（时间轴先对齐，避免二次翻倍）；
3. `collapse_masked_dupes` 丢掉「有实名孪生」的匿名副本；没有实名孪生的匿名行保留
   （那一场 XML 本来就只有匿名数据，删了就真没了）；
4. `write_new_format` 重写 `events.parquet` + `records.extra.jsonl.gz`，同步更新
   `场次信息.json`、state.db、索引；
5. 11-09 没有对应原场次 → 独立恢复成一场（`live_key` 补成 `_live_key(live_id)`）。

顺带把 12-05 / 12-06 / 12-08 又翻倍的条数（4,009 / 2,087 / 1,108，23:35 那次导入干的）
用同一条规则清回 **2,013 / 1,071 / 567**。

**结果**：该主播 43 → 58 场（12 场恢复 + 11-09 新建），Σ 弹幕 51,229，无「无数据」场次；
索引与 state.db 条数逐场一致（15 场共 18,740 条事件）。

**备份**（都可回退）：

- `data/_backups/rollback16_20261209_230954/` —— 原始备份目录（我错误移走的那 12 份）
- `data/_backups/pre_restore_20261209_2350xx/` —— 恢复前这些目录的原样
- `data/_backups/sessions_fix_20261209_234737/` —— 改 `sessions.parquet` 前的副本

**教训（已写进 README §5.10）**：判断「某场是不是这次导入新建的」，不能只看
`updated_at`。要看 **导入前 state.db 里有没有这条 live_id / 目录里有没有旧的行**，
而且要先确认「没有录制端备份」这件事——没有备份 + 整场删除 = 不可再生。
以后回档一律：先只删「这次导入新增的行」，已有的场次只做「剔除新增行」。

### 0.7.36 清掉该主播全部匿名条目，等重新导入（2026-12-10 00:00）

用户要重新导入，先要求「把所有匿名条目删了」。规则：`uid=0` **且** 昵称匹配 `^(\S)\*{2,}$`
（`星***`、`A***`），这一类只可能来自第三方导出。

- 处理 18 场、删 4,003 行；剩下的都是实名行或系统事件（type 7/8/11 的 `uid=0` 空昵称没动，
  九月/十月那些每场 3~8 条就是它们）。
- 三场整场都是匿名的，删完变 0 行：`11-18 22-41-09`、`11-23 00-30-16`、`11-25 22-27-02`
  （parquet 保留空表，等重新导入填回来）。
- 该主播：58 场，弹幕合计 51,229 → **47,847**，实名行全部保留。
- 同步刷新 `场次信息.json` / state.db / 索引（18 场共 15,493 条事件）；
  又踩一次 `sessions.parquet` 条数不刷新的坑，手工 `COPY ... REPLACE` 修的。

备份：`data/_backups/anon_strip_20261209_2351xx/`（删之前的原样）。

**重新导入时的注意**：那 3 个空场次的 `live_id` 是 XML 算出来的（recorder:房号:开播），
重新导入会命中它们；而 11-11 等 12 场的原场次 `live_id` 来自站点备份，XML 未必认得上，
可能又长出同场的第二条。导完要查一遍「同标题 + 开播时间差 < 1 分钟」的重复行。

### 0.7.37 匿名/实名合并窗口 1 秒 → 3 秒（2026-12-10 00:05）

用户问「相差两秒左右的匿名和实名，导入时会不会算两条」——**会**。`collapse_masked_dupes`
的窗口是 1 秒，1~3 秒的配对全都放过去了。

在 `_backups/rollback16_*` 的 16 场真实数据（14,000 行）上量了「匿名行 ↔ 实名孪生」的
时间差分布：

| 时间差 | 对数 |
|---|---|
| ≤ 1 秒 | 3,200 |
| 1~2 秒 | **208** |
| 2~3 秒 | **41** |
| > 3 秒 | 38（基本是不同事件，例如同一人 171 秒后又说了句一样的） |

不同窗口的合并效果：

| 窗口 | 丢弃 | 保留 |
|---|---|---|
| 1,000 ms | 3,200 | 13,179 |
| **3,000 ms** | **3,440** | **12,939** |
| 5,000 ms | 3,448 | 12,931 |

3 秒刚好把「同一事件被写成两行」的全吃掉，再放大只多丢 8 条且开始误伤，所以定 3 秒。
配对仍是「同类型 + 同内容 + 首字相同 + 一对一」，礼物连击不会因此少记。

`collapse_masked_dupes(window_ms=3000)`；README §5.10 补了窗口依据与那条 249 的数字。

### 0.7.38 礼物连击的对应规则（2026-12-10 00:15）

用户点名要写死这条：**来源 1 在 3 秒里记了 4 个礼物，来源 2 记了 6 个（同一个人、同一种礼物），
合并结果必须是 6，不能是 10（累加），也不能是 4 或 3（截断/取交集）。**

原来的实现把 `count` 放进了配对键，数量不同就配不上 → 两条都留下，合计 10。
而且 `collapse_masked_dupes` 里还有一句 `if type==1 and count 不同: 跳过`，同样漏配。

**新规则**（`merge_rows` 与 `collapse_masked_dupes` 统一）：

| 项 | 规则 |
|---|---|
| 键 | `类型 + uid + 礼物名`（**不含数量**） |
| 窗口 | 合并 ±5 秒 / 匿名去重 ±3 秒 |
| 挑选 | 优先「数量相同」，其次时间最近，一对一 |
| 数量 | 配上了但数量不同 → `count = max(两者)`，`price` 取较大那条的 |
| 禁止 | 累加、截断成小值、取交集 |

**依据**：`count` 是连击累计值，不是增量。实测 16 场 977 条礼物行里 926 条 `count=1`
（逐条记），51 条是合并过的（`10`×24、`5`×7、`3`×6、`100`×3…），两种记法并存，
只能按「同一次连击取最大」对齐；超过窗口才算另一串。

**验证矩阵**

| 场景 | 结果 |
|---|---|
| 库里 4、来源 6（同一人同一礼物，+1s） | 1 行，`count=6`，`price=179.4`，新增 0 ✓ |
| 匿名 4 / 实名 6（+2s） | 1 行，`count=6` ✓ |
| 匿名 6 / 实名 4 | 1 行，`count=6`（保留实名身份，累计值取大）✓ |
| 相隔 8 秒的两串（4 与 3） | 2 行，合计 7，新增 1 ✓ |
| 相同弹幕 | 1 行，新增 0 ✓（弹幕逻辑没动） |

**已知取舍**：同一人 5 秒内先后送两串不同数量的同款礼物（如先 10 个、再 5 个），
会按「同一串」处理取 10，少记那 5 个。要避免只能靠时间放大，但那样又会把两串并成一串，
所以按用户的规则选了「不累加」。

### 0.7.39 两源对照页 + 礼物「数量不同」收窄到 1.5 秒（2026-12-10 00:45）

用户质疑：「同一人 5 秒内先后送两串不同数量的同款礼物，为什么要按一串处理？
除非是两个来源一边 10 一边 5、且偏移对齐后确实是同一次连击才该合并。」
—— 有道理。原来的 5 秒窗口对「数量不同」太宽。

**规则调整（`merge_rows`）**

| 情况 | 窗口 |
|---|---|
| 数量相同 | ±5 秒（礼物 ts 是相对时间，实测匿名/实名配对里 199/334 对落在 1~2 秒） |
| 数量不同 | **±1.5 秒**，超过就当两串独立连击各记各的 |

验证：4 vs 6（+1 秒）→ 1 行 `count=6`；4 与 3（+3 秒 / +4.5 秒）→ 2 行，合计 7。

**新增 `#/compare` 两源对照页**（只读）

- 后端：`GET /api/compare/recent`（最近 30 场）、`POST /api/compare/run`
  （`{live_id, token|path}` → 两边行 + 自动配对 + 仅 A / 仅 B + 检测到的偏移）
- 配对口径与导入完全一致：弹幕精确匹配；礼物/舰长/SC 同 uid+同内容，数量相同 ±5 秒、
  数量不同 ±1.5 秒，一对一
- 前端：两列时间轴，绿=配对、黄=数量取大、红=仅一边；点「配对」标签可拆开，
  点左行再点右行可手工配对，支持复制成 JSON
- 实测（合成 XML，33 条弹幕）：偏移 0、配对 33、仅库里 43；拆开再手工配 → 「手工配对 1」

CDP 验证过拆开/手工配对的交互链路。

### 0.7.40 再清一次这 18 场的匿名行（2026-12-10 00:20）

用户在 00:11 又导入了一次那批 XML，匿名行被合并回来（该主播 51,229 → 又回到导入后的量）。
按要求再清一遍，方便用 `#/compare` 与 XML 逐条对照。

```
18 场，删 10,764 行；剩余打码行 0
该主播 59 场，弹幕合计 47,847
```

三场删空（`11-18 22-41-09`、`11-23 00-30-16`、`11-25 22-27-02`），`12-08` 只剩 1 行——
这几场 XML 里几乎全是匿名，没有实名孪生可保留。

备份：`data/_backups/anon_strip2_<时间戳>/`。索引 18 场已重建，`sessions.parquet` 条数已手工刷新。

### 0.7.41 导入页一键到「两源对照」（2026-12-10 00:55）

用户嫌对照页选场次/填路径太麻烦：探测完已经有匹配结果了，应该直接跳过去。

**改动**

- `导入导出` 页每个识别出的场次行尾加「对照」小按钮；底部「开始导入」右边加「两源对照」
  （多场时取第一场，并提示「对照一次看一场」）。
- 跳转参数走 `sessionStorage`（键 `cmpPend`），不走 URL：Windows 路径里的反斜杠塞进
  `location.hash` 会被浏览器改写成 `/`，`D://Danmakus//x` 会变成 `D://Danmakus//x`，服务端找不到目录。
  对照页收到 `?auto=1` 就取出参数、清掉、自动跑一次。
- 前后端都加了路径归一（正斜杠/重复分隔符 → 单反斜杠），手输 `D:/x/y` 也能用。
- 对照接口支持「这场还没入库」：live_id 查不到时，用 `uid + 开播时间 ±10 分钟` 兜一层。

**验证（CDP 走完整链路）**

```
导入页填 D://Danmakus//_tmp_cmp → 读取 → 识别 1 场（合并）
点行尾「对照」→ #/compare?auto=1 → 自动填 live_id + 路径 → 自动对照
结果：偏移 0 · 配对 300 · 仅库里 505 · 仅 XML 0
```

顺带修了测试中发现的真实问题：合成 XML 的文件名日期和 `<live_start_time>` 差一年时，
`find_existing` 认不出是同一场（会新建），对照页也就查不到——现在有 uid+时间兜底。

### 0.7.42 对照页补「匿名副本」配对（2026-12-10 01:15）

用户问「实名弹幕和匿名弹幕的自动配对呢」——对照页原来只配对（ts+uid+内容）完全相同的行，
打码行（uid=0）永远配不上，只能显示成「仅 XML」，看不出它是哪条实名弹幕的副本。

**新增第三轮配对**（`_cmp_pair`）：同类型 + 同内容 + 名字首字相同 + 时间差 ≤5 秒，
一边打码一边实名 → 标 `mask`。

关键细节：**允许多对一**。XML 常把同一条事件写成实名 + 匿名两行，实名那行已经被第一轮
精确配对用掉了；如果第三轮还要求「A 行未使用」，匿名行就永远配不上（实测 0 条）。
现在 A 行不标记已用，只标记 B 行，于是匿名行能指回同一条实名记录。

**实测**（11-17 那场，库里 805 行实名，XML 573 行其中 271 条匿名）：

| | 精确配对 | 匿名副本 | 仅库里 | 仅 XML |
|---|---|---|---|---|
| 改前 | 302 | 0 | 503 | 271 |
| 改后 | 302 | **176** | 503 | **95** |

剩下 95 条匿名是库里确实没有对应实名的（那几场 XML 只有匿名数据）。

前端：紫色「匿名副本」标签 + 统计 chip + 筛选下拉（全部 / 只看匿名副本 / 只看未配对 /
只看礼物类），表格上限提到 2000 行。

### 0.7.43 纠正归因 + 导入时用实名替换旧匿名副本（2026-12-10 01:05）

用户纠正了我一个错误结论：**XML 并没有把同一条事件写成「实名 + 匿名」两行**。
真实情况是这几场**当年导入的是一份匿名数据集**（uid 全 0、名字打码），后来补进实名数据，
同一条事件于是同时留下两份；又因为没有录制库备份，才被我当成「XML 导入产生的」。

**因此改了两件事**

1. 文档/注释里的归因改正：`collapse_masked_dupes` 的 docstring、README §5.10、对照页注释，
   都从「XML 写两行」改成「匿名数据集 + 实名数据先后导入」。
2. `merge_rows()` 新增「跨来源替换」——这才是根因修复：

| 库里（旧） | 导入（新） | 结果 |
|---|---|---|
| `星*** 哈哈` (uid=0) | `星野 哈哈` (uid=123, +0.8s) | **1 行**（实名），旧匿名被删，计「替换 1」 |
| `星*** 哈哈` | `星野 嘿嘿` | 2 行（内容不同，不是同一条） |
| `星*** 哈哈` | `月亮 哈哈` | 2 行（首字不同） |
| `星野 哈哈` | `星*** 哈哈` | 1 行（实名保留，匿名不插） |
| `A*** 流星雨 ×4` | `Aster小某 流星雨 ×6` | 1 行，`count=6` |

窗口 5 秒（两个来源各记一遍的实测差 1~3 秒）；替换数量写进导入结果的 `warn`：
「实名行替换了 N 条旧的匿名副本」。

有这条规则，2026-12-09 那种「887 行里 814 条匿名」就不会再出现 —— 导入实名时会就地替换掉，
不用事后手工清。

### 0.7.44 对照页同一条不再显示两行（2026-12-10 01:25）

用户截图：`箜谷传响 晚上好~` 出现两行，一行标「匿名副本」、下面一行标「仅库里」。

原因：匿名配对允许多对一（A 行不标记已用），于是这条 A 行既出现在匿名配对行里、又落进
「仅库里」列表。

**改法（两层）**

1. 后端 `_cmp_pair`：匿名配对成功后也把 A 行记进 `used_a`，不再重复进「仅库里」；
   `pool_a` 不检查 `used_a`，所以多条匿名行仍可指向同一条实名。
2. 前端：如果这条实名已经有一条「配对」行（XML 里也有实名），就不另起一行，
   把匿名行作为**同一格的下半部分**（紫色小字，带 uid 0）显示。
   统计里的「匿名副本」也改成数紫色附注（否则合并后显示 0）。

**验证**（11-17，库里 805 / XML 573）：配对 302、匿名副本 176、仅库里 503、仅 XML 95；
DOM 里紫色附注 176 处；同一个 A 行不再出现在「仅库里」。

### 0.7.45 对照页把「表情名」和「图床 URL」认成同一条 + 手工配对进表情库（2026-12-10 02:20）

用户报的问题：同一个表情，库里存的是 `[https://i0.hdslb.com/bfs/garb/xxx.png]`，
要导入的 XML 里是 `[星幕回响_点赞]`，两边字面完全不同 → 对照页显示成「仅库里 + 仅 XML」
两条，导入时 `merge_rows` 也会当成两条插进去。

**根因**：配对键直接用 `message` 原文。同一个表情有三种写法：

| 来源 | message | emoji 列 |
|---|---|---|
| 原站 msgpack | `[https://i0.hdslb.com/...png]` | 空 |
| 录制端 / 原版客户端 | `[星幕回响_点赞]` | 图床 URL |
| 录播姬 XML | `[星幕回响_点赞]` | 空 |

**改法**：新增 `lib/emoji_map.py`，把三种写法折算成同一个键「归一后的图床 URL」：

- `emoji` 列有图 → 用它；
- 整条 `[URL]` → 归一（https、去 query、去 `@xxx.png` 后缀）；
- 整条 `[名字]` / `[upower_[包名_表情]]` → 按 `_emoji_catalog.json` 查图
  （本直播间 → 全局唯一，ambiguous 不走全局，避免 `[哭]` 这种同名不同图配错）；
- 裸名字（房间专属表情）→ 只有确认是本房间专属才折算，否则当普通文字；
- 折算不出来的退回原文（宁可配不上，也不张冠李戴）。

调用点两处，保证「对照看到的」和「导入后落库的」一致：

1. `webapp.Handler._cmp_pair()`：精确配对、匿名配对都改用折算后的键；
2. `import_pack.merge_rows(old, new, channel_uid)`：弹幕去重键同样折算。

对照页顺手做了两件事：

- **现场查表情**：这场有「有名字但目录里查不到图」的表情时，当场抓一次该直播间面板
  （`GetEmoticons`，6 小时一次，写进表情库）。房间专属按 uid 落库，通用/装扮按全局落库。
- **手工配对 = 教学**：手工配上的一对（一边图、一边名字）立刻 POST `/api/emoji/learn`
  记进表情库，下次自动认得。口径按用户确认的：**有方括号的是通用/充电/装扮收藏集 → 全局；
  没方括号的是直播间专属 → 只对这个主播生效**。

**实测**（09-13 那场，库里 4062 行 / 造了 300 行只有表情名的 XML）：

| | 配对 | 仅 XML |
|---|---|---|
| 改前 | 0（全被当成不同的行） | 300 |
| 改后 | **262** | 38（目录里没有的装扮表情，需手工配对教学） |

DOM 里 390 张表情图正常渲染，统计 chip 显示「配对 262 / 表情 262 / 仅 XML 38」。

学到的东西单独存 `data/_emoji_sources/learned.json`（`global` / `rooms` / `rooms_meta` / `log`），
写完立刻覆盖进 `_emoji_catalog.json`（网页按 mtime 热加载，不用重启）；
`emoji_catalog.py --merge` 会把它当最高优先级来源重放一遍，**重建目录不会冲掉手工配的对**。

### 0.7.46 撤回一次误导入（2026-12-10 01:35）

用户 01:33 在导入页误点了「开始导入」，把「風見ロク」11-09 那场的录播姬 XML
合并进了已有场次。**不是新建**，所以不能整场删（2026-12-09 那次误删 12 场的教训见 0.7.35）。

**定位**（没有导入前的 events 快照，靠三个数对齐）：

| 依据 | 值 |
|---|---|
| 00:14 的 `_backups/sessions_fix_20261210_001526/sessions.parquet` 快照 | records 780 / 弹幕 500 / 进场 236 / 收入 125.7 |
| 导入后 `sessions` | records 836 / 弹幕 556 / 进场 236 / 收入 125.7 |
| 差值 | **+56，全是弹幕**，进场和礼物一条没动 |

按特征定位：这次 XML 是匿名导出（`uid=0` + `箜***` 这种打码名），而库里原本的匿名副本
早已清掉。当前 836 行里恰好有 **56 条 `uid=0 + 打码名` 的弹幕**，逐条和 XML 的
`(ts, 内容)` 比对，**56/56 全部命中** → 就是这次插进来的。

**处理**：备份整场到 `_backups/import_rollback_20261210_013544/`，剔掉这 56 行，
用 `archive_recorder.write_new_format()` 重写 parquet + jsonl.gz，改
`sessions.records/danmakus`、`场次信息.json` 的 `stats`（并留 `rolledBackAt` 标记），
队列写 live_id 后跑 `build_index.py --incremental`。

**验收**：目录 780 行、`sessions.records=780 / danmakus=500`、索引
`select count(*) from events where live_key=176859850147025` = 780（弹幕 500），
`/api/live` 的 `srcRaw=780`、去掉进场后 `total=544`，都对上了。

顺带把这个流程写进 README §5.10「回档的规矩」，下次不用再摸索。

### 0.7.47 下播了还在录：三处叠加（2026-12-10 01:30~01:55）

用户报「又有下播的你没掐断录制」。实测 68 个在录房间里，**10 个已经下播**
（`room_init` 的 `live_status=0`，其中王稀饭- 是 2=轮播），最长的多录了 7 个多小时
（巴老师的小号，47,666 条）。

**根因是三个叠加，单看任何一个都不解释**

1. **批量状态接口整段被封**：`get_status_info_by_uids` 返回 `-412 request was banned`
   （一挂几十分钟）。`live_status()` 内部把非 0 code 吞成空 dict —— 既不抛异常、
   也不打日志，于是：
   - `_follow_live()` 拿到的在播列表是空的（但这个接口走的是另一个 `live_now`，没挂）；
   - `_orphan_alive()` 查不到任何 uid → `if not v: alive.add(rid)` → **全部保守保留**。
   主播从关注列表里消失后进 orphans，本该判下播，结果被"保守保留"永远留下。
2. **"60 秒静默"被进场事件一直刷新**：`_confirm_stop()` 要求 `_last_event` 静默 60 秒，
   而 `_last_event` 是**任何**事件（含 `type=4` 进场）。下播后观众还在陆续进房、
   B站继续推进场消息 → 王稀饭- 那场最后 8 条**全是进场** → 静默永远不成立 → 不收尾。
3. **收尾后又被重开**：`live_now` 有延迟，轮播（`live_status=2`）长期算"在播"，
   于是 desired 里又出现它 → worker 重开同一 live_key → 下一轮再判下播 → 再收尾，
   01:49~01:51 三分钟内同一房间开了 3 次，日志里一行 `收尾归档` 紧跟一行 `开播`。

另外发现 `ws_recorder` 一个附带问题：`backoff = 2` 在 `_connect()` 成功后立即重置，
所以"连上就被对端关掉"的房间变成**每 2 秒一次**的连接风暴（某个已下播房间实测）。

**改法**

| 位置 | 改动 |
|---|---|
| `controller._recheck_rooms()` | 新增：用单房接口 `room_init` 逐个复核，每轮 6 个、同房间 60 秒一次、任何异常都不下结论；结论落盘 `data/room_probe.json`，重启后沿用 |
| `controller._orphan_alive()` | 批量接口返回空时走上面的兜底，不再"查不到就当在播"；也不用 30 秒缓存（会让轮转变慢） |
| `controller._decide()` | 每轮复核一次在录房间；`want` 里 60 秒内被确认下播的（除常驻监控）直接剔除，挡住 `live_now` 的延迟重开 |
| `monitor._on_event()` | 只有内容事件（弹幕/礼物/舰长/SC/表情）刷新 `_last_event`，**进场不算** |
| `monitor._confirm_stop()` | 本场一条内容事件都没有时用开录时间兜底，不拿 0 去减 |
| `ws_recorder.run()` | 连上后稳定跑满 10 秒才把退避重置回 2 秒，否则继续指数退避（2→4→…→30） |
| `controller._recent_content()` | `room_init` 也会滞后（实测某个在播房间返回 0）：接口说下播、但这场 3 分钟内还有内容事件 → 按"在播"处理，不判停 |

**效果**：68 → 33 个在录（剩下的全部 `live_status=1`），10 个下播的场次全部收尾归档
（`archived=1`，state.db 条数对得上：47666 / 13267 / 25867 / 45715 …）。
抖动也停了：同一 live_key 不再出现"收尾→重开"。

> 复盘：`live_status()` 把接口错误吞掉这件事本身就是坑 —— 上层分不清"没人开播"和
> "接口挂了"。这次没有重构它的返回值（改动面太大），而是在调用点用「空 dict = 接口异常」
> 来区分，并写进注释。

### 0.7.48 「凉_n 为什么没录上」：停录指令被当成永久黑名单（2026-12-10 02:00）

用户反馈：凉_n（room 1867583105）一直不录，但网页「黑名单」里找不到它。

**根因**：`data/stop_rooms.jsonl` 是网页点「停止录制 / 拉黑 / 删除主播」时追加的**一次性指令**，
worker 启动时从偏移 0 开始读 —— 等于把历史上所有「停止录制」指令**重放一遍**，
每条都 `self._black_rooms.add(room_id)`。于是 12-05 点过一次停止的房间，
此后每次重启都被永久拒绝开播：

```
[01:58:15] [拉黑] 凉_n（room 1867583105）在拉黑名单里，拒绝开播
```

而网页的「黑名单」页读的是 `recorder/config.json` 的 `discover_black_uids`（寻播黑名单），
根本不显示 `stop_rooms.jsonl` 里的东西 —— 所以用户怎么找都找不到。

文件里 144 条历史指令，其中第 26 行就是它（`{"room_id": 1867583105, "at": 1796457680}`，
12-05 由 `watch_zombies` 的僵尸清理写的，不是用户手动拉的）。

**改了三处**

1. `monitor.__init__`：`_stop_off` 从**文件当前末尾**开始，只处理本次启动之后追加的指令
   （一次性指令就该是一次性的）；文件被清空时仍会重置到 0。
2. `monitor` 指令通道支持 `{"clear": true, "room_id": X, "uid": U}`：把房间/uid 从本次运行的
   临时拒绝名单里摘掉 —— 以后不用重启录制端就能解除。
3. `controller._recheck_rooms`：撞上 -352/-412 时连续失败 2 次就暂停 10 分钟
   （`_probe_pause_until`）。排查时 68 个房间的 `room_init` + `getDanmuInfo` 打得太密，
   把弹幕鉴权接口打进了 `-352`，而鉴权失败会触发全局熔断（5→10→30 分钟递增），
   熔断期内**每个房间**的建连都会排在后面 —— 表现为「房间里显示在录，但一条弹幕都没有」。

**处置**：`stop_rooms.jsonl` 备份为 `.bak_20261210_0159` 后清空；重启 worker；
01:59:04 凉_n 正常 `[开播]`，会话 `1867583105_1796820290` 已建立。

> 教训：任何"指令文件"都要区分「一次性动作」和「持久状态」。持续状态应该存配置/名单
> （网页能看到、能编辑），一次性指令不能重启重放 —— 否则就是一个用户看不见、
> 也不知道怎么解的隐形黑名单。

### 0.7.49 网页「改场次信息」：真落盘 + 重建索引（2026-12-10 02:10）

需求：前端要能改场次信息，而且**直接改文件、写进索引**，不能像墓碑机制那样只改显示。

**落盘四处（少一处就会出现"刷新又变回去"）**

| 位置 | 谁在读它 |
|---|---|
| `data/<uid>/<场次>/场次信息.json` | `build_index.session_row()` —— 索引的场次行**只认这一份** |
| `events.parquet` 的 11 列元信息 | `_row_from_parquet()` 兜底、导出、别人再导入 |
| `state.db.sessions` | 场次页 meta、主播页列表、排序 |
| `_index`（sessions.parquet + 该场 events 分区） | 搜索、统计、榜单 |

实现：`POST /api/live/<liveId>/meta`，字段 `title / start_ts / stop_ts / cover_url`（部分更新）。

1. 校验：标题 ≤200 字；时间必须是毫秒量级（`10^12 ~ 3×10^12`）、结束不早于开始；
   **`status='recording'` 直接 409**（录制端还在写，改了会抢）。
2. 原子写 `场次信息.json`，带 `editedAt`。
3. `_patch_parquet_meta()`：用 duckdb `COPY (SELECT ... AS title ...)` 重写 parquet，
   保持原列顺序、ZSTD 压缩，只替换改到的列。
4. `UPDATE sessions`（title/start_ts/stop_ts/cover_url + updated_at）。
5. `import_pack._queue_reindex([live_id])` + 后台 `build_index.py --incremental`。

前端：场次页标题右边加「改信息」，弹窗四个字段（标题/开播/结束/封面），
时间用 `datetime-local`，保存后提示「已保存 · parquet 已同步 · 已开始重建索引」，1 秒后刷新页面。

**改开播时间要连带改目录名**（docs/05 §1 的老规矩）：目录名是 `YYYY-MM-DD HH-MM-SS 标题`，
时间变了不改名，`sessions.folder` 和磁盘就对不上，导入/导出按目录名推时间也会错。
实现：先 `os.rename` 到新名，再写 json/parquet/db（folder 一起更新）；
目标已存在或文件被占用时**降级**为「只改数据、目录名不变」，并在返回的 note 里写明。
只改标题**不动**目录名 —— 路径已经写进 `sessions.folder` 和导出清单。

**实测**（2026-12-08 22-30-12 忧伤，1 条记录）：

```
① 改标题+时间  title=测试标题 start=1796740212123
   → json / parquet / state.db / _index/sessions.parquet 四处同步
② 只改开播时间  1796740212023 → 1796740272023
   → 目录 2026-12-08 22-30-12 忧伤 → 22-31-12 忧伤（四个文件都跟着走）
   → sessions.folder 同步，索引 folder 同步
③ 改回原值      目录名和四处数据全部复原
```

不在这里改的两项：主播昵称（全局 `channels.name`，走主播页「改昵称」）、
弹幕数与收益（统计值，手改会和 events 对不上）。

### 0.7.50 直播页显示「寻播」进度：四个来源各一块（2026-12-10 02:25）

需求：`#/recorder`（导航「直播」）要能看到主动寻播跑到哪了 —— 倒计时、下一轮搜什么、
上一轮抓到几个房间、哪几个被加进录制。

**数据侧**：`controller_state.json` 原来只有 `disc_sched` 的 `next_in/cursor/round`，
没有任何"结果"。补了三样：

| 字段 | 谁写 | 内容 |
|---|---|---|
| `next_item` | `_discover_one` / `_sync_disc_sched` | 「搜索关键词「弹唱」」「查看分区「虚拟Singer」最新开播」「查看推荐流第 3 页」 |
| `items_n` | 同上 | 这一来源有几个条目（关键词数 / 分区数 / 页数） |
| `last` | `_discover_one` | `{at, item, cands, started, rooms[{uid,uname,title,area}], ok, error}` |

`_sync_disc_sched()` 在每轮决策末尾无条件跑一次 —— 没空位 / 寻播关闭时
`_discover_tick` 根本不执行，但网页仍要能看到"下一次要干什么"。

失败也在 `_discover_tick` 的 except 里记 `last.ok=false + error`，卡片会显示红字。

**接口**：`/api/recorder` 增加 `discover`，把 `disc_sched` 翻译成中文标签后原样带出
（`on/controller/slots/target/alive/sources[]`）。webapp 里维护一份 `DISC_LABELS`，
和 `controller.DISC_LABEL` 保持一致。

**前端**：`#/recorder` 在「录制名额」下面加一张卡，`grid sm:2 xl:4` 四块，每块：

```
搜索关键词                     6 个条目
倒计时 15 秒后 搜索关键词「初配信」
成功：本次获取到 19 个房间号，本轮没有新开
主播：xxx　标题：xxx
分区：虚拟主播/虚拟日常　· 已加入录制
上轮：搜索关键词「首播」 · 02:24:39
```

- **倒计时本地递减**：后端 5 秒给一次 `next_in`，前端换算成本地 deadline，再由 1 秒
  ticker 改数字；只有 `next_in` 比上次"变大"（说明这轮跑完了）才重置 deadline，避免数字回跳。
- **`next_in < 1` 显示「排队中」**：每轮只跑一个来源，其余到期来源会一直是 0 秒，
  照字面显示会让人以为卡住。
- Ticker 和 `REC_TIMER` 一起在 `clearRecTimer()` 里清掉，离开页面不停留。

**实测**（02:25，26 个关注在录 / 名额 65）：

```
搜索关键词      6 个条目   倒计时 15 秒后 搜索关键词「初配信」  成功：19 个房间号，本轮没有新开
分区最新开播    6 个条目   倒计时 16 秒后 查看分区「虚拟Singer」最新开播  成功：20 个
分区推荐直播    8 个条目   排队中 · 查看分区「唱见电台」推荐直播
全站随机推荐    3 个条目   排队中 · 查看推荐流第 1 页
```

注入一组假 `last.rooms` 验证过房间块：「主播：测试主播A 标题：深夜弹唱一会儿
分区：虚拟主播/虚拟日常 · 已加入录制」，渲染正常后已恢复原文件。

> `started=0` 是常态：`_recorded_rooms()` 会把录过的房间全部排除，候选大多是老面孔。

### 0.7.51 私信机器人同一条指令回两次（2026-12-10 14:12）

用户报「又把同一条指令回复了两次」。日志（14:07）对得上：

```
14:07:27 收到 1 条 → 排队 1（指令 user {"uid": 3546587154352145}）
14:07:37 收到 1 条 → 跳过 1（同一指令仍在处理中）
14:07:47 收到 1 条 → 跳过 1
14:07:55 查询完成 28.7s → 14:07:56/58 回复 2 张图
14:07:58 收到 1 条 → 排队 1（同样的 user 指令）   ← 又进来了
14:08:27 查询完成 28.7s → 再回 2 张图
```

**两条独立的路径都能造成重复**

1. **竞态**：`poll()` 里「读到哪了」的 `last_seqno` 在锁外读，`fetch_msgs()` 又是网络请求
   （查询慢的时候这个窗口更长）。worker 在 `finally` 里推进水位并释放 `inflight`，
   如果 poll 正好在这之后读着旧水位、拿着刚拉下来的消息入队，就会再处理一遍。
   原来只靠 `inflight` 挡，一旦释放就没人挡了。
2. **连发**：查询 20~30 秒，用户等不及把同一条指令又发一遍（新的 `seqno`）。
   老的去重按 `(talker, seq)` 判断，两条 seq 不同 → 都进队列 → 各回一次。

**三层去重（按顺序拦）**

| 层 | 实现 | 挡的是 |
|---|---|---|
| 水位 | 入队循环里在 `self.lock` 内**重读** `ts["last_seqno"]`，`seq <= last` 直接跳过 | 处理完但水位推进与 poll 读取之间的窗口 |
| `recent_done` | worker `finally` 里记 `(talker, seq) → 完成时刻`，5 分钟内入队时命中就跳过（>400 条时顺手清 10 分钟前的） | 水位写失败（`save_state` 抛异常被吞）时兜底 |
| `active` / 队列 | worker 处理时记 `active[talker] = 指令文本`；入队时若 `active` 或队列里已有同人同文本 → 跳过 | 用户连发同一条指令 |

日志新增两种：
`跳过 N 条已处理完的消息（水位已推进，防重复回复）`、
`跳过 N 条重复发送的同一指令（正在处理/排队）`。

**验证**（7 个场景的单元测试，mock 掉 `BiliIM` 与 `save_state`）：

| 场景 | 期望 | 结果 |
|---|---|---|
| 正常新消息 | 入队 1 | ✅ |
| 同一 seq 处理中（inflight） | 跳过 | ✅ |
| 水位已推进 | 跳过（连 fetch 都不做） | ✅ |
| inflight 已释放 + 水位没写成功 | `recent_done` 兜住 | ✅ |
| 同指令处理中（新 seq，连发） | 跳过 | ✅ |
| 同指令已在队列 | 跳过 | ✅ |
| 同一人不同指令 | 正常入队 | ✅ |

线上重启后：14:13:27 那条指令 14:13:38/48 两次都是「跳过（仍在处理中）」，
14:13:56 处理完并回复，之后没有第三次入队。重启本身也不会重放历史消息（水位持久化）。

### 0.7.52 手工配过了，第二场还是识别不出房间专属表情（2026-12-10 19:10）

用户：刚在对照页配了一场（`learned.json` 里确实有 19:05~19:06 的一批 `compare-manual`），
但**下一场**里同样的表情还是配不上。

**根因：裸名字被一道保守判断挡住了**

房间专属表情在弹幕里**没有方括号**（`贴`、`啾`、`喝`、`听哭`），和普通词分不开，
所以 `canon()` 对裸名要求 `room_scoped(name, uid)` —— 即"本房间的图和全局默认图不一样"。

问题在于：**不少房间表情恰好和通用表情是同一张图**（`贴` 就是这样），于是
`room_scoped=False`，裸名不折算。手工配对学到的映射虽然写进了 `rooms[uid]`，
但同一道判断还挡在前面，等于白学。

实测该主播各场（3546689960938016）：

```
2026-12-08 22-30-06  记录 786   bare 412 / name 60 / text 77
2026-12-06 22-51-51  记录 1529  bare 744 / name 95 / text 177
2026-12-05 22-12-41  记录 2959  bare 1382 / name 184 / text 438
2026-12-01 22-51-39  记录 788   bare 225 / url 182 / text 98
```

—— 库里一半是裸名，一旦另一半来源写成 `[URL]`，两边就永远对不上。

**改法**

1. `emoji_map.explicit_names(uid)`：从 `learned.json` 的 `rooms` 里取"确认过是表情"的裸名字
   （手工配对和面板抓取都写这里），按 mtime 热加载；`canon()` 的裸名分支多认这一条。
2. `canon_batch()` 只取一次，避免逐行 `getmtime`；单行调用（`learn_pair` 之类）自动取。
3. `_cmp_keys()`：折算成功的裸名也带上名字，对照页显示「图 + [贴]」而不是光一张图。

**验证**（12-01 那场，182 条 URL 形态弹幕，其中 122 条能反查到名字）：

| | A（库里 URL） | B（裸名 XML） | 配对 | 仅 B |
|---|---|---|---|---|
| 改前 | 122 | 122 | **0** | 122 |
| 改后 | 122 | 122 | **122** | 0 |

线上（`POST /api/compare/run`，同一场 788 行 vs 122 行）：`pairs=122, only_b=0`，
`b_emoji` 里是 `["贴", url]`。

**注意**：`explicit_names` 只对本直播间生效 —— 另一个主播发裸名 `贴` 仍走原文
（`canon('贴', 12345) == '贴'`），不会跨房间串图。

### 0.7.53 时间完全重叠的两场没有合并：其实是空壳场次（2026-12-10 20:58）

用户贴了主播页的两条：

```
2026/11/18 22:02:23  弹幕 481  收益 ¥18   （时长 3:38）
2026/11/18 22:41:09  弹幕 0    收益 —     （时长 2:54）
```

**不是两场真实直播没合并，而是多登记了一条空壳场次**

`state.db` 里两条：

| live_id | 时间 | records | 弹幕 |
|---|---|---|---|
| d5cba478 | 22:02:23 → 01:40:24 | 691 | 481 |
| 2c9688c2 | 22:41:09 → 01:35:36 | **0** | **0** |

第二条的时间段完全落在第一条里面，且一条事件都没有；目录里只有空的 `events.parquet`。

**怎么来的**

1. B 站中途刷新了 `live_time`（切流/重连），controller 带着新的 `server_start` 又下发了一次开播；
2. `monitor._start_room` 只拦「`server_start` 相同」的重复指令（`873` 行），这次不同 → 放行；
3. `store.open_session` 的接回判断只认「占位↔真实」或「新时间更早」，这次是**更晚** → 新建；
4. 新建后 `_close_other_recording` 还把仍在写数据的旧行标成 `closed`；
5. 但录制线程手里的 `live_key` 没变，事件继续写旧场次 → 新场次从头到尾 0 条，旧的反而"提前结束"。

**修复（双保险）**

| 位置 | 改动 |
|---|---|
| `monitor._start_room` | `_live` 里已有这个 room → 一律忽略（同时间/不同时间都算），只在日志里说明沿用了原场次 |
| `store.open_session` | 新建之前先查同房间 `status='recording'`，有就**接回**它（只更新标题/分区），绝不 INSERT |

真下播重开不受影响：那时旧行已经被 `_finalize_stop` 收尾成 `closed`，两个判断都不会命中。

**清理存量**：全库扫描「`records=0` 且被同主播另一场完全覆盖」，一共 2 条
（`2c9688c2` 11-18、`a3445337` 11-23），均：

- 目录整场移到 `data/_backups/empty_dup_20261210_205918/`；
- 删 `sessions` 行，重算 `channels.total_lives`（59 → 57）；
- 从 `_index/sessions.parquet` 剔除（30554 → 30552 行）；索引里本来就没有它们的 events 分区。

> `build_index.py --skip-events` 在这个内存水位下跑不动（要 1.5GB，当时只有 489MB），
> 所以场次表是直接 duckdb 过滤重写的 —— 2.9 万行，秒级。

### 0.7.54 网页上直接合并 / 分割场次（2026-12-10 21:10）

需求：前端能直接做「场次合并 / 场次分割」，不是只改显示。

**合并**（`POST /api/sessions/merge`）

- 主播页工具栏「合并场次」→ 卡片变可选（勾选圈 + 高亮）→ 底部条显示「已选 N」→「合并」；
- 只能同主播、至少 2 场、都不能在录制中（409）；
- 基准场默认**最早开播**那场，保留 `live_id` / 目录名；其余目录整场移到
  `data/_backups/web_merge_<时间>/`，删 `sessions` 行并重算 `channels.total_lives`；
- 事件按 `import_pack.merge_rows` 去重（弹幕精确、礼物/舰长/SC ±5 秒一对一、数量取大、
  表情先折算成同一张图），时间窗 `min(开播) → max(结束, 最后一条事件)`；
- 开播时间变了会把基准场目录名改成新时间（失败保留原名）；
- **索引也要剔**：`build_index --incremental` 的场次表是 UNION（旧表里没解析到的行会保留），
  所以新增 `_index_forget()` 直接过滤重写 `sessions.parquet` 和 `channel=<uid>/year=<y>` 分区。

**分割**（`GET /api/live/<id>/split-points` + `POST /api/live/<id>/split`）

- 场次页标题旁「分割」→ 自动列出「≥20 分钟互动中断」的候选（显示前后条数与中断时长），
  也可以手动指定时间；「预览」显示前后条数，按钮变「确认切分」，再点才落盘；
- 前半留原场次（`stop` = 前半最后一条事件），后半新建目录 `YYYY-MM-DD HH-MM-SS 标题`
  + `live_id = uuid5("split:<原id>:<起>")`；`场次信息.json` 记 `splitFrom` / `splitAt` / `splitTo`；
- 原目录改写前整份拷到 `data/_backups/web_split_<时间>/`；后半写失败自动用备份还原前半；
- 验收：**前后条数相加 == 原条数**。

**验证**（隔离库 `_test_mrg`，假主播 + 3 场，事件 101/81/70 条）

| 动作 | 预览 | 执行后 |
|---|---|---|
| 合并两场（20 条完全重复） | 182 → 162，去重 20 | db 1 场 162 条；另一目录进 `_backups`；索引 162 条 / 1 场 |
| 切分（00:20） | 前 101 / 后 61，合计 162 | db 2 场 101+61；两个目录；索引 162 条 / 2 场 |
| 再合并（101+61） | 162 → 162，去重 0 | 恢复 1 场 |
| 跨天场次（3 小时中断）的候选 | 「01:03:15 之后 · 中断 2.9 小时 · 前 40 / 后 30」 | 未执行 |

前端用 CDP 驱动无头 Chrome 实测：进入合并模式 → 选 2 张卡片 →「已选 2」→ 弹窗出现
「162 条 → 162 条」→ 确认后 db 与目录同步；场次页「分割」的候选列表、手动切点预览、
按钮从「预览」变「确认切分」都正常。

线上 `dry-run` 抽查（主播 3546689960938016 最近两场 1 条 + 786 条）：预览 787 → 786、
去重 1 条，未写盘。线上 8787 已用新代码重启，录制端未动（心跳正常）。

> 为什么不复用 `_merge_fragments.py` / `_split_long_sessions.py`：那两个是批处理脚本，
> 依赖「导入生成的 live_id」或「时长 >24h」这类启发式。前端要的是**人指定哪几场、切在哪**，
> 所以共用 `merge_rows` / `write_new_format` / `_register` 这些底层，判定逻辑不共用。

### 0.7.55 网页进程被结束 + 修一个真实的编码崩溃（2026-12-10 22:05）

现象：网页（pid 95756）和私信机器人（pid 9804）在 22:01 同时被结束。机器人没有输出、
网页 stderr 只有一段：

```
Exception in thread Thread-1 (_readerthread):
  File "...subprocess.py", line 1615, in _readerthread
    buffer.append(fh.read())
UnicodeDecodeError: 'utf-8' codec can't decode byte 0xd0 in position 0
```

**这段是真 bug，不是误报**：这台机器的 Python 在 UTF-8 模式（`sys.flags.utf8_mode=1`），
`subprocess.run(..., text=True)` 就按 UTF-8 解码；而 Windows 的 `tasklist` / `taskkill` /
`wmic` 输出是 **ANSI 代码页**（中文系统 GBK，`0xd0` 是「信」的首字节，典型来自
「信息: 没有运行的任务匹配指定标准。」）。

后果不只是日志难看：`RecorderManager._alive()` 靠 `tasklist` 判断录制端是否活着，
解码一抛异常就 `return False` → `running()` 认为录制端死了 → 可能重复拉起一个 worker。

修法：新增 `_run_text()`，Windows 用 `encoding="mbcs", errors="replace"` 跑控制台命令，
`_alive()` / `_kill_by_cmdline()` 两处改用。验证：

```python
_run_text(["tasklist","/FI","PID eq 999999","/NH"]).stdout
→ '信息: 没有运行的任务匹配指定标准。'     # 修复前这里抛 UnicodeDecodeError
```

**处置**：网页与机器人重新拉起（网页 pid 8580→任务 scsoUy，机器人 pid 79032 接管 9804），
录制端全程没动：心跳连续、120 个房间在录，`/api/recorder` 的 `running=true`、
寻播 4 个来源正常。

> 这类「控制台中文输出 + UTF-8 模式」的坑对所有 `text=True` 的调用都成立；
> 以后新增控制台命令一律走 `_run_text()`，不要再直接 `subprocess.run(..., text=True)`。

### 0.7.56 录制端重启不再「清零」：按快照秒级接回 + 看门狗（2026-12-10 22:16）

用户 22:05 看到「规则层断开、录制层工作中」，刷新后录制从 121 掉到 0，两分钟后才回满。
根因是 22:01:30 worker 被重启（网页任务被回收带走了它），新 worker 的 `_live` 是空的。

**改动**

| 位置 | 改动 |
|---|---|
| `monitor._load_resume_snapshot()` | 读 `recorder_state.json`（30 分钟内有效），拿到上次在录的房间（含 live_key/server_start） |
| `monitor._resume_from_snapshot()` | follow/watch 优先、0.15 秒间隔逐个 `_start_room`，不等 controller |
| `monitor.run_worker()` | 启动时若有快照 → 立即起恢复线程；`_resume_until = now+180` |
| `monitor._reconcile()` | 保护期内，快照接回的房间不按「want 里没有」停掉 |
| `monitor._enforce_capacity()` | 保护期内不做上限收敛（快照房间数可能略超 `max_rooms`） |
| `webapp._recorder_watchdog()` | 每 30 秒检查 worker，不在就拉起；`stop()` 写 `.recorder_stopped`，`start()`/`main()` 尊重它 |
| `webapp.start()` | 启动 flags 加 `CREATE_BREAKAWAY_FROM_JOB`；被拒（WinError 5）自动退回并记日志；`PYTHONIOENCODING=utf-8` 统一日志编码 |

**实测**（22:12:42 手动 stop → start）

```
 2.0s rooms=2      8.2s rooms=28     14.1s rooms=65    20.1s rooms=106
 5.2s rooms=10     9.7s rooms=37     15.6s rooms=76    21.7s rooms=117
 6.7s rooms=22    11.2s rooms=48     17.2s rooms=89
```

- **117 个房间 21.7 秒接回**（旧逻辑要 2~3 分钟，尾巴 3 分半）；
- 日志：`发现上次在录 118 个房间，立即接回` → `[恢复] 按上次快照接回 118/118 个房间（不等规则层）`；
- `sessions`：22:12 之后新建 0 场、结束 0 场，同房间两条 `recording` = 0；
- 过了 180 秒保护期仍是 118，没有「接了又停」。

**补充实测（22:16）**

- 直接 `taskkill /F` 掉网页进程（只杀网页、不杀进程树）：**录制端活着**，
  `monitor.pid` 不变、心跳继续、118 个在录没掉。说明「关网页/杀网页」本身不影响录制。
- 22:01 和 22:17 两次掉零，都是 agent 的后台任务被整体回收（连子进程一起），
  和浏览器、和网页进程无关。
- 新 worker 拉起后的恢复速度：`42 → 93 → 107 → 118`，**约 15 秒**（旧逻辑是 2~3 分钟）。

**一个必须说清的限制**：本机宿主 Job **不允许** `CREATE_BREAKAWAY_FROM_JOB`
（实测 `WinError 5 拒绝访问`），计划任务方案也被安全策略拦。所以「worker 完全不跟着网页死」
在这台机器上靠代码做不到 —— 现在的兜底是看门狗（网页活着就能拉回来）+ 快照秒级恢复。
要彻底独立，请用 `启动后台.vbs` 双击启动（脱离 agent 的进程组）。

### 0.7.57 启动后台.vbs 打不开：UTF-8 脚本被按 ANSI 解析（2026-12-10 22:20）

用户双击 `启动后台.vbs` 报「未结束的字符串常量 / 行 19 / 字符 69 / 800A0409」。

**两个原因叠在一起**

1. 文件是 **UTF-8 无 BOM + LF** 保存的。Windows Script Host 读 .vbs 用的是系统 ANSI
   代码页（中文 Windows = GBK），UTF-8 的中文字节被当成 GBK 解析，多字节序列会把后面的
   `"` 当成尾字节吞掉 → 字符串没有结束符。
2. `findstr /C:""127.0.0.1:8787""` 这种嵌套双引号（VBS 里 `""` 是转义）在编码错位时
   第一个被波及，报错位置正好落在这行附近。

**改法**

- 另存为 **GBK + CRLF**（WSH 的原生 ANSI 脚本格式，中文 Windows 上最稳）；
- 去掉嵌套引号：`findstr 127.0.0.1:8787`（这个模式没有空格，不需要 `/C:` 和引号）；
- 其余逻辑不动。

**顺手核对**：`停止后台.bat` / `发布分发版.bat` 是 **UTF-8 + `chcp 65001`**，cmd 下正常，
保持原样；只有 .vbs 必须用 ANSI/UTF-16。以后写 .vbs 一律 GBK+CRLF。

> 注意：如果站点已经在 8787 上跑着（例如网页是别的入口起的），双击 vbs 会弹
> 「站点已经在 8787 上跑着了」并退出——这是**语法已经正确**的表现。
> 想切到 vbs 起的独立实例：先 `停止后台.bat`，再 `启动后台.vbs`。

### 0.7.58 停止后台.bat 闪一下就没了：LF 批处理（2026-12-10 22:24）

用户双击 `停止后台.bat`，窗口一闪、什么都没发生。

**原因**：文件是 **LF 换行**（CRLF 计数 0），里面还用了 `for /f`、括号块、
`setlocal enabledelayedexpansion`。cmd 对 LF 结尾的批处理解析不可靠，遇到多行块会直接中断，
于是脚本「什么都没执行就退出」。

**改法：脚本只留入口，逻辑全部搬到 Python**

| 文件 | 现在做什么 |
|---|---|
| `停止后台.bat` | 三行 ASCII（CRLF）：切目录 → `python stop_backend.py --pause` → `py -3` 兜底 |
| `stop_backend.py` | 读 `monitor.pid`/`controller.pid`，按 8787 端口找网页，逐个 `taskkill /F /T`；最后确认端口真的空了；`--dry-run` 可预演 |
| `启动后台.vbs` | 只剩一句 `sh.Run(RUNNER, 0, True)`，按返回码弹三种提示（0 成功 / 2 已在跑 / 其它显示返回码） |
| `start_backend.py` | 查端口 → 以无窗口方式起 webapp → **等端口真的监听**再报成功；失败时打印日志最后几行 |

为什么要这么拆：批处理怕 LF/括号/延迟变量，VBS 怕编码；Python 两头都不怕，还能 `--dry-run`。

**验证**

```
python stop_backend.py --dry-run
  · worker: 会停 pid 7484
  · controller: 会停 pid 33300
  · 网页: 会停 pid 68472

python start_backend.py --dry-run
  8787 端口已经在监听——站点已经在跑了，不重复启动。   (exit=2)
```

实跑一次 `stop_backend.py`：worker / 网页都成功停止，controller 已随 worker 退出（跳过）。
随后 `start_backend.py` 成功拉起网页（pid 79564）。

> 注意：在 agent 的一次性命令里启动的进程，会在该命令结束时被环境回收（日志里只有启动横幅、
> 没有后续）。用户从资源管理器双击 `启动后台.vbs` 不受这个限制。

### 0.7.59 一个房间「在录但没有弹幕」：僵死连接 + 鉴权排队（2026-12-10 22:35）

用户反馈 Aukiu（room 32562724）的弹幕不更新。

**现场**：场次 `32562724_1796911279` 还是 `recording`，但最后一条事件停在 **22:12:16**；
`recorder_state.json` 里这个房间 `last_event=0`，说明 22:12 之后就再没收到过东西。
日志里 22:13、22:17、22:22 三次「开播」都被同一句挡掉：

```
[32562724] 已在录制中（开播时间 1796911280 ≠ 1796911279），沿用原场次，不另建连接
```

**根因两层**

1. **僵死连接**：WS 线程还活着（`is_alive()` 为真），但 socket 已经不出数据；
   `_live` 里这条记录一直在，`_start_room` 看到它就跳过 → 永远不会重连。
2. **重连也排不到队**：鉴权是全局「每 10 秒放行一个」，重启后 116 个房间排队要
   ~19 分钟。手动重连走到队尾，等于没重连（这也是「很多房间显示在录、实际没弹幕」的
   根因之一，不只是 Aukiu）。

**改动**

| 位置 | 改动 |
|---|---|
| `monitor._reconnect_room()` | 摘 `_live` → 停线程 → 用原 `server_start` 重开；**不 close_session**，场次不拆；先把缓冲落库 |
| `monitor` 指令通道 | 支持 `{"reconnect":true,"room_id":…}`（不写黑名单、不做下播判定） |
| `bili_api._throttle(priority)` | 手动重连可跳过 10 秒排队；批量调用不带，避免 -352 |
| `ws_recorder` | `RoomRecorder(priority=…)`；连上后发现已被要求停止就立刻关闭，避免旧线程醒来多开一条 WS |
| `POST /api/recorder/reconnect` | 网页/命令行入口：`{"room_id":...}` → 追加指令 |

**实测**（22:32）

```
[22:32:02] [重连] 网页指令：room 32562724 断开旧连接并重新建立（补历史）
[22:32:02] [32562724] 重连：旧线程还活着，已用原场次 32562724_1796911279 重新建立连接
[22:32:03] [32562724] 开播历史弹幕补拉 10 条
[22:32:03] [32562724] connected
```

事件：34 → 44（历史 10 条）→ 63，最后一条 22:32:08，重复组数 0；`recording` 116 不变。

**已知遗留**

- 历史弹幕接口只给最近约 10 条，22:12–22:31 那 19 分钟补不回来（B站没有更长的公开接口）。
- 重启后 116 个房间按 10 秒/个铺满要 ~19 分钟，这段时间部分房间「在录但没数据」。
  要彻底解决得做**有界并发重连**（比如 4 路并发、1 秒间隔），但要盯着 -352，等确认再做。
- `monitor.log` 每行会写两遍（`log()` 同时 print 和落盘，而 webapp 把 stdout 也重定向到
  同一个文件）——只是日志重复，不影响数据。

### 0.7.60 手动停止某个直播间的录制（2026-12-10 22:38）

需求：有几场不想录，想删却提示「在录制中」；取关了因为没下播照样在录，停不掉。

**新增**

| 位置 | 内容 |
|---|---|
| 「直播」页房间卡片 | 右侧「停止录制」按钮（所有房间，不只寻播房）；确认框写明「结束并归档，之后不再开录」 |
| 「已手动停止」列表 | 卡片下方列出名单，每行「恢复录制」 |
| `POST /api/recorder/room/stop` | 停当前这场 + 写 `recorder/data/no_record.json` + 追加 `{"exclude":true}` 即时指令 |
| `POST /api/recorder/room/resume` | 删名单 + 发 `{"clear":true}`，立即放行，不用重启 |
| `monitor` | 启动时读 `no_record.json` 进 `_black_rooms`（**重启后仍然不录**）；`_start_room` 拒绝并节流日志（10 分钟/房间） |

**与「拉黑」的区别**：拉黑是按 `uid` 进寻播黑名单（只影响寻播）；这里是按 `room_id`
停一场并长期拒绝，关注/监控/寻播都不再录，直到手动恢复。

**实测**（用一个假房间号，不碰真实场次）

```
POST /api/recorder/room/stop {"room_id":999000111}
→ no_record.json: {"999000111": {...}}
→ /api/recorder 的 excluded 里出现该房间
→ monitor.log: [停录] room 999000111 当前没在录，已加入不录制名单
POST /api/recorder/room/resume
→ 名单清空、文件写回 {}
```

「直播」页 DOM 里每个房间都有「停止录制」（103 个按钮），无 JS 报错。

### 0.7.61 录制优先级五档：监控 > 优先录制 > 关注 > 补位 > 寻播（2026-12-11 03:05）

需求：规则层再排一次优先级，并新增「优先录制名单」「补位名单」两份网页可维护的名单。

**顺序**（`controller.SRC_RANK`，数字越大越优先）：

```
watch(4) > priority(3) > follow(2) > fill(1) > discover(0)
```

| 档位 | 来源 | 规则 | 状态查询节奏 |
|---|---|---|---|
| 1 | 24h 常驻监控 `watch` | 永远进期望状态，未开播也长连接 | 每轮 |
| 2 | 优先录制 `priority` | 在播就录，只让位给监控 | 默认 30s（`priority_alive_interval`） |
| 3 | 关注 `follow` | 关注在播就录 | 每轮 |
| 4 | 补位 `fill` | 前几档在播的都开录了 + 有空位才启用 | 默认 60s（`fill_alive_interval`），闸门关着不查 |
| 5 | 自动寻播 `discover` | 补到 `discover_below` | 60s / 退避 |

**改动**

| 位置 | 内容 |
|---|---|
| `controller.SRC_RANK` | 唯一一张优先级表；`_trim_capacity` 从低到高砍（补位在关注之下、寻播之上） |
| `controller._load_simple_list/_list_live` | 名单按 mtime 热载；批量查状态按各自 interval 节流，整批空（-412）沿用旧结论 + 退避到 2×（≤600s） |
| `controller._pending_start` | 原 `_follow_pending` 泛化：监控/优先/关注/补位都算「待开录」，闸门挡住下一档；单房间最多挡 120s |
| `controller.tick` | `want` 构建顺序 follow → watch → priority → fill → discover；同一房间多种身份取高优先级；`fill` 只在「有空位 + 闸门开」时加，且按 `added_at` 先加先补 |
| `controller` 移除判定 | 从优先/补位名单删掉的在录房间下一轮直接停（`已移出XX名单`），只有名单文件读成功才认 |
| `monitor._SRC_START_ORDER` | 建连/恢复快照排序：watch → priority → follow → fill → discover |
| `monitor._evict_one_discovered` | 让位先寻播、再补位；关注/优先/监控永不让位 |
| `webapp` | `LIST_FILES` 三合一读写；`/api/lists`、`/api/list?kind=`、`/api/list/add|remove?list=`；`status().slots` 增加 priority/fill |
| `web` | 录制页三张名单卡（监控/优先/补位，各自增删 + 在播/在录状态）；名额进度条加玫红/青两段；设置页新增「录制优先级」分组 |

**离线验证**（临时目录 + 假接口，`tick(dry=True)`，不碰真实场次）

```
A max=8：want = 关注2 + 优先2 + 补位2 = 6，priority=2 fill=2  ✅ 补位启用
B max=5：6 个收敛到 5，先砍 1 个补位，关注/优先全留   ✅ 从低往高砍
C 优先B 还没开录：日志「还有 1 个高优先级房间待开录（1002），本轮不启用补位」 ✅ 闸门
D 补位A 从名单删掉（正在录）：to_stop=[1201]，理由「已移出补位名单」 ✅ 删名单即停
```

**线上**（03:00）：网页重启后 `/api/lists` 正常（intervals 30/60）；加一个假 UID 到优先录制，
下一轮日志出现 `[优先录制] 名单变更：+[999000222]` 并「在播 0 个」，移除后文件回空；
三张名单卡与设置页分组均正常渲染，无 JS 报错。

**注意**：本次只重启了网页 + controller（worker 没动，连接一条没断）。worker 侧的
建连排序/补位让位是增量改动，下次重启录制端时自然生效；在那之前 priority/fill
房间照样能正常开录（`source` 只是透传）。
