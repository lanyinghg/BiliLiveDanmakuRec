# Bug 修复日志（含踩坑与复盘）

> 记录已踩过的坑、根因、处理方式与复盘；按「现象 → 原因 → 处理」组织。
> 对应版本号/一句话索引见 [UPDATE_LOG.md](./UPDATE_LOG.md)，详细变更过程见 [CHANGELOG.md](./CHANGELOG.md)。
> 新增 bug 修复：先在 [UPDATE_LOG.md](./UPDATE_LOG.md) 补编号行，再在这里记现象/根因/处理。
> 版本号说明：历史版本 `7.x` 已统一改为 `0.7.x`，当前正式版本为 `1.0.2`。

| 现象 | 原因 | 处理 |
|---|---|---|
| 历史弹幕补拉总只有 10 条（app 版 50 条接口 12-23 18:04 后长期返回空） | app 版 gethistory 窗口式限流：开窗 50、关窗全 0（与 access_key/sign/代理/UA 无关，换了大量变量对照）；web 版降级只有 10 条约 | 已修：`danmu_history()` 多 access_key 轮换 + 拿到非空即返回；重启后已多次补到 50 条。留意：接口仍会关窗（服务端限流），不是 100% 稳定 |
| 历史补拉的表情弹幕显示成文字（emoji 空） | `_history_item_to_event()` 没读 emoticon.url/emoticon_unique | 已修：写入 emoji/emoji_name（对齐实时解析）；回填七屿场 8 条并重归档 |
| 三个进程一起被杀后无人重启（06:53–07:52 空窗 1 小时） | 看门狗 `_recorder_watchdog` 是 webapp 内线程，webapp 死则一起死；无外部守护；重启时守护拉 controller 还踩了「死 pidfile 被单实例误判」 | 已修：独立 `watchdog.py`（webapp 启动 spawn + start_backend 兜底 + stop_backend 停它），实测杀 webapp 12s 内自动拉起；守护拉起 controller 前清死 pidfile |
| 24h 监控两个只显示一个 | 正式直播结束后监控房场次 closed、没有 recording 行，/api/recorder 只查 recordings 列表 | 已修：/api/recorder 补 recorder_state 的 source=watch 占位房（2 个都返回，前端显示「监控中」） |
| 直播间早已下播、卡片却一直显示 REC（咲野好叶 1924022246 / 云崎早_haya 27885573，12-23 下播后挂了 4 天，停录/重连/解除拉黑都提示「当前没在录」） | monitor 的 60 秒下播复查线程在打印「确认下播，收尾归档」之后、写回 `sessions.status='closed'` 之前断了（Timer 线程异常被静默吞掉，无日志）；兜底 `_reap_orphan_recordings()` 只收尾 0 事件的场次（`if n>0: continue`），有数据的长静默僵磁场永远挂着；前端卡片只读 `status='recording'` 不校验录制端；同时 `_live` 里线程已退出的残留会让 `_start_room` 误判「已在录制中」而跳过 | 已修（2026-12-27）：① 复查定时器包 `_safe_confirm_stop`，异常写 `[下播复查] … 复查线程异常`；② `_finalize_stop` 加单房间锁 + 已 closed 跳过；③ `_reap_orphan_recordings` 补收「worker 未在录 + 非 24h 监控 + 静默 > 30 分钟（`reap_quiet_max_sec`）」的有事件场次，收尾时 `ended_at=最后事件+120s` 并 `--live-key` 补归档；④ 新增 `_reap_dead_threads`：`_live` 里线程退出超 60 秒就摘掉登记让 controller 重新下发；`_start_room` 也先清已死线程；⑤ `ws_recorder.run` 顶层异常日志 + 主循环 reap 异常日志；`store.close_session` 支持显式 `ended_at`；⑥ 数据侧：两场僵尸先手工收尾为 closed（`ended_at`=最后事件+120s）并补归档（435 / 1615 条）。重启录制端后生效 |
| 场次页「显示原始数据」点了和没点一样、单条「删除」没了（用户报） | 12-22 在 `/api/live/<id>` 加了自动去重（type=0 按 ts,type,uid,message 合并成 1 条，raw_mode 才不合并），前端「显示原始数据」只是切这个开关，视觉上只剩重复×N 标记，几乎无差别；单条删除在 0.7.29（12-09）随墓碑机制一起被移除 | 已修（1.0.4）：`/api/live` 去掉自动去重、原样返回源数据（`dup` 字段删除），前端删「显示原始数据」按钮；恢复单条删除 `POST /api/live/<id>/danmaku-delete` + 墓碑 `data/_deleted_danmaku.json`，每行「删除」按钮，删错可从文件去掉恢复 |
| 已下播的直播间被「主动寻播」反复录（`#/rec/1992694920_1797689336`） | 搜索候选残留 live_status=1；候选复核只查 `need[:8]` 前 8 个（候选 40 个时排后死房直接放行）；`room_probe` 下播结论只认 1800 秒窗口、候选复核写入的 live_key 为空 → 放行→开录→兜底判死→停→冷却过期→再捞回 | 已修（1.0.2）：`_probe_dead`/候选复核的 dead 结论按场次绑定（候选 live_time 对 probe 的 `live_key`）；复核写 probe 带 live_key；`need` 队列让 probe 24 小时内有结论的候选优先复核 |
| 下播了页面还标在播（`#/rec/...` 的场次反复 recording/closed 切换） | 批量在播接口 -412 期间名单来源缓存沿用 live=1，want 项来自列表缓存没有 `live_key` → `_probe_dead` 退回 60 秒窗口，room_init 判下播的结论 60 秒后失效 → 停→开→停循环 | 已修（1.0.2）：`_probe_dead` 加 `room_id/server_start` 兜底（缺 live_key 时拼 `"<room>_<server_start>"` 比对）；want 构建时补 rec 的 live_key；未重启进程，重启后生效 |
| 历史弹幕一次只有约 10 条（web 版 gethistory）、字段少 | 旧 web 版接口本身限 10 条左右；app 版 gethistory 一次 50 条且带表情映射/徽章/精确时间 | 已改（1.0.1，2026-12-20）：`bili_api.danmu_history()` 先走 app 版 `xlive/app-room/v1/dM/gethistory`（≤50 条、`emots`→`emoji_map`、`check_info.ts` 秒级时间），异常/空自动回退旧 web 版；实测带 `access_key` 稳定 50 条（不带约半数 0 条）。注：仍是滚动窗口，无翻页/更早历史；`admin` 段（全是房管 isadmin=1）未合并（`room` 已含房管弹幕） |
| user 页报 `loadUserBlind is not defined`；查询结果页事件格式没改 | 重写用户页代码块时整段替换把 loadActivity 与 renderUserHead 之间的 `loadUserBlind`（盲盒盈亏）一起删了；查询页弹幕仍用旧 `dmCard`（类型+时间+发言人+主播+标题+内容挤在 top 行），且没接合并/排序/分页 | 已修（1.0.1）：从上一版本恢复 `loadUserBlind`；查询结果页换成新样式（组头主播+标题、行=时间 发言人：内容 / 进入了直播间）、同场次合并开关、最新/最早切换、页码翻页（替代加载更多）；后端 /api/search、/api/search_danmaku 加 order=asc\|desc |
| 事件显示不好看（类型 时间 发言人 标题 内容挤一行）；用户页只有「加载更多」、无排序/合并/导出 | 用户页 actRow 把类型/时间/主播/标题/内容堆在 top 行；分页只支持追加；后端 user_activity/RECDB 无 order 参数 | 已改（1.0.1）：新行样式（时间 + 发言人：内容 / 进了直播间）；场次分组卡片头；新增同场合并开关、正倒序（后端 order=asc/desc）、页码翻页、导出互动记录（/api/user/<uid>/export） |
| 查询页「弹幕内容/主播/发言人任一非空」只填 uid 搜不到 | 发言人框/uid 输入走的是 `uname ILIKE '%数字%'` 名称模糊匹配，uid 数字根本不是名字 → 0 条 | 已修（1.0.1）：新增 `uid` 参数，发言人框填纯数字时按 `e.uid = ?` 精确查；三接口与 `_search_where` 全链路支持 `uid` |
| 查询很慢、加载更多要等很久、点筛选也等很久；查询页要分两个卡片 | 每次查询都让 DuckDB 现场 glob 13,800 个 parquet（8.5s）；「加载更多」每次重新全扫；条数/类型切换各自再扫一遍；查询页把「用户信息查询」「弹幕内容查询」分成两卡片且 q 必填 | 已修（1.0.1）：`_ev_files` 文件清单缓存 + `read_parquet($1)` 列表参数；`search_text_cached_page` 整批缓存（1000 条/120s）；`count_hits_capped` 缓存；types=all 批次本地过滤复用；查询页合并为一张卡片，弹幕内容/主播/发言人任一非空即可查（q 为空 + channel/uname 支持） |
| 主动寻播老是捞到「昨天的直播间」：卡片开播时间显示昨天 | search_live 的 live_time 是上一场开播时间（字符串），int() 抛 ValueError 被当拉取失败；即便解析成功也写成 server_start 一路继承；_recheck_rooms 静默优先导致非静默房永远轮不到复核 | 已修（1.0.1）：新增 to_ts / _fix_cand_start；_room_probe_info 返回真实开播时间写 room_probe 第4项；tick 覆盖 server_start；webapp 用 desired.server_start 覆盖库值；_recheck_rooms 改最久未复核优先 |
| 场次页一直显示「录制中」但其实没在录（灵溪-X 1931165310_1797615780 挂了 13 小时） | `monitor._start_room` 先 `open_session` 后选账号，账号全满/不可用时直接 return，库里留下 status=recording、0 事件的空行，worker `_live` 没登记 → 下播判定/收尾/归档都碰不到 | 已修（1.0.1 补充）：选账号提前到 open_session 之前；新增 `_reap_orphan_recordings()` 每 5 分钟收尾「不在 _live 且 0 事件」的残余 recording 行；遗留行已手动 closed |
| 点导航「主页/直播/查询/盲盒」没反应，必须刷新 | 视图保活命中缓存时 `swapView` 没把全局 `app` 指回缓存的 `view-pane`（仍是 `appRoot`）；之后页面内重渲染（排序/定时器/切视图）会 `clear(appRoot)` 拆掉 pane，再点导航新页只追加在旧内容后面 | 已修（0.7.106）：缓存命中后 `app = hit.node`，重渲染回到 pane 内 |
| 页面出现已下播的寻播房卡片不自动断、甚至还是绿色（realtime）；同一批房间反复「启动→下播复查→停→又被捞回」 | ① B 站搜索接口 `search_type=live` 对已下播房间仍返回 live_status=1（实测查 25 个搜索候选 23 个已死）；② room_init 全局 -412 风控时 `_recheck_rooms` 盲停 10 分钟复核；③ 寻播房确认下播时没写冷却表 | 已修（1.0.1）：`_pick_candidates` 前 8 个候选经 `_room_is_alive`（room_init→getInfoByRoom 兜底）复核，死房剔除并进冷却 + `_room_probe` 缓存；确认下播写 `_seen`；`_recheck_rooms` 同样走兜底接口 |
| 表情表越来越乱：同一个包/收藏集/充电表情在几千个主播名下各存一份；通用表情与房间专属混在 `learned.rooms`；同名同图/同名不同图分不清 | `emoji_sweep` 扫到带 `[]` 的全局表情（扫裸名时）也写 `rooms[uid]`；`emoji_catalog --merge` 把 1073 个房间面板的 r1~r5 全部当房间条目；通用/专属只看名字不看 URL | 已修（1.0.1）：按三类 URL 对比清理（同 URL=通用删、不同 URL=专属覆盖留、`包名_`/`UPOWER_` 归全局去重）；sweep 只扫裸名且跳过同 URL 通用；merge 按档位分流并收口同名同 URL。learned 7.44→3.72MB，catalog 23.8→6.65MB；备份 `data/_emoji_cleanup_bak_20261219/` |
| 设了 `discover_below=120` 仍「低于 120 才启动」不生效：页面 160~176 人在录，寻播照常每轮启动 3 个 | 寻播名额用 `target - len(want)`，`want` 只是 controller 期望集合，不含 worker 下播复查 60 秒 / 重启恢复保护期 180 秒内仍实际占着连接的在录房（实测 want=104、实际=167、discover_slots=19） | 已修（1.0.1）：`live_n = len(set(want) ∪ set(rec))`，`disc_slots = target - live_n`；`controller_state.json` 加 `discover_live` |
| 寻播停不下来 / 每轮计划停止 70 个又不断补新房间 | 历史弹幕补拉（`source=history`）每 30 秒调 `_on_event` 刷新 `_last_event`，下播复查永远认为「仍在出数据」→ 已下播寻播房停不掉，actual 堆到 180，控制器每轮计划停 70 个又补 3 个 | 已修（1.0.0）：`_on_event` 只有实时非进场内容事件才刷新 `_last_event`，历史补拉不再续命 |
| 334 场原始包解不开 | `Unpack failed: incomplete input`（下载被截断） | 无法挽救，见 `损坏场次清单.json` |
| 613 场 msgpack 是空包 | 文件只有 167–193 字节，0 条事件 | 无数据可转，跳过 |
| 重建索引时「拒绝访问」 | 8787 网页持有 `sessions.parquet` 文件锁 | 先停网页再重建 |
| 重建卡在某个分区 | 共享 duckdb 连接处理上千分区会挂 | 已改分区级连接；仍卡则 `--only-channel` 单独跑 |
| 网页改了代码没生效 | 旧进程占着端口 | `netstat -ano \| findstr :8787` → `taskkill /F /PID` |
| 导入成功却报 `Failed to fetch` | 旧代码在回响应前清暂存区，删除被拦就整个请求作废 | 已修（0.7.30）：先回响应、再清理 |
| 搜索提示「需要索引」 | `_index` 不存在或正在重建 | 跑 `维护菜单.bat → 2 重建索引` |
| 表情显示成 https 长链接 | 表情 CSS 选择器只匹配了场次页 | 已修：`img.emj` 通用 |
| 封面 403 | B 站图床防盗链 | 走 `/api/img` 代理（已内建） |
| 搜索指定了主播还是全站结果 | 前端只发了 `?q=`，过滤参数全被丢掉（2026-12-09 已修，见 CHANGELOG 0.7.15） | 统一走 `mkParams()`，翻页也带全条件 |
| 搜几次后所有搜索都 0 条 | `_duck()` 每次新建连接从不关闭，报「另一个程序正在使用此文件」被吞成 `indexError` | 已修：进程级单连接 + 锁 |
| 搜索要等 10 秒以上 | 录制库 850 万行 events 全表 LIKE（2.5 s）+ 两次 DuckDB 全扫 | `e.live_key IN (未归档)` 走索引；DuckDB 侧无 FTS，全站搜索仍是秒级到十几秒 |
| 归档时「去重」删掉一堆进场/礼物 | 指纹 `(ts,type,uid,message)` 缺 uname，uid=0 时同毫秒不同用户撞车 | 已修：指纹加 uname（归档 + 入库两处），见 CHANGELOG 0.7.17 |
| 索引突然只剩几百个频道 / 事件数腰斩 | 两个 build_index 并发跑，一个把 events 改名重建，另一个还在写 | 已修：`.build.lock` 互斥；恢复时用 `events_old_*` 改名回来，见 CHANGELOG 0.7.17 |
| 关掉 cmd 窗口后录制停了 | worker 是那个窗口的子进程，收到 CTRL_CLOSE 就退；controller 是 DETACHED 拉起的，反而活着 | 改用 `启动后台.vbs`（无窗口），见 CHANGELOG 0.7.24 |
| 重启后「正在录制」0 → 6 → 12 慢慢涨 | 对齐一轮最多开 6 个，且以前只在期望状态变化（15 秒）时跑一次 | 已修：每 2 秒按缓存补开，约 3 个/秒，见 CHANGELOG 0.7.25 |
| 同一房间出现两条在录记录 | 主播重开播时 `server_start` 变了，旧行没人关 | 已修：开新场次时把同房间其它 `recording` 收尾，见 CHANGELOG 0.7.25 |
| 重启后录的场次下播不归档 | 归档副本过期但 `archived` 仍是 1，兜底扫描只挑 `archived=0` | 已修：写入事件即作废归档标记，见 CHANGELOG 0.7.26 / 0.7.27 |
| 曾用名里挂着别人的名字 | 原站备份把某一场的 `channel.uName` 记成了这个 uid 的昵称 | 页面点曾用名上的 ✕ 删掉（§5.11 / CHANGELOG 0.7.18） |
| 跑一次维护脚本，录制端丢了几小时弹幕 | 手动脚本（导入/补礼物/修 ts/删主播）在录制中写录制库，长时间占写锁 | 已加闸门 `lib/rec_guard.py`，录制中直接拒绝（CHANGELOG 0.7.20 边界一） |
| 网页开着时每隔几秒闪一个黑窗口 | `/api/recorder` 每 5 秒轮询，`_alive()` 里调 `tasklist` 判存活 —— 控制台程序每跑一次分配一个窗口；`DETACHED_PROCESS` 不等于无窗口 | 已修：`_alive()` 改 `OpenProcess`+`GetExitCodeProcess`；两处 `Popen` 补 `CREATE_NO_WINDOW`，见 CHANGELOG 0.7.63 |
| 主播页同一场出现两次 | 合并去重用的 `liveKey` 两边格式不同（int vs 字符串），从来不命中 | 已改成 `liveId`（uuid5），见 CHANGELOG 0.7.20 边界三 |
| 取关后某房间每 60 秒「计划停止」又继续录 | 判下播只看「关注在播列表」，取关后就不在列表里了 | 已改成按 uid 查 `live_status` 确认，见 CHANGELOG 0.7.22 |
| 点「删除主播」报 500 `NameError: name 'path'` | `do_POST` 里 `/api/live/<id>/dedupe` 那行写成了裸 `path`（该函数只有 `u.path`），任何没命中前面分支的 POST 都会炸 | 已修成 `u.path`；`do_GET` 里 `path` 是局部变量，不受影响 |
| 下播了但主播页没有这场 / 没有封面 | 重启正好卡在「下播复查 60 秒」窗口里，收尾走了 `reset_recording()`，归档不触发 | 已修：`_archive_finished()` 启动补 + 每 10 分钟兜底，见 CHANGELOG 0.7.16 |
| 归档了却搜不到 | `maybe_autoindex` 10 分钟内直接跳过（不排队、不延迟），没跑日常维护就永远不索引 | 已修：改成 `build_index --delay` 错峰自动跑 |
| 想把积压的「录音结束没归档」一次补齐 | — | `python archive_recorder.py --unarchived-only --apply`（只碰 archived=0 的，不动历史归档） |
| 想删掉某条弹幕 | 单条删除入口已移除（墓碑机制太绕，2026-12-09 拆掉） | 用场次页「去重」整场重写，或删掉整场/整个主播 |
| 重建卡在第 26 个分区 | 单连接处理上千分区会挂 | 已改分区级连接；仍卡则 `--only-channel` 单独跑 |
| 扫码后所有房间「连接弹幕服务器失败」 | `config.json` 换了但进程内还是旧 cookie | 已修：cookie 跟随配置热加载 |
| XML 导入后弹幕进了库但搜索不到 | `build_index.py` 快路径只读 `events.parquet`，漏掉 `records.extra.jsonl` | 已修：parquet + extra 合并；有 extra 的场次走慢路径，见 §5.10 |
| 导入后弹幕里有一堆「笙***、A***」（uid=0） | XML 把同一条事件写了匿名 + 实名两行 | 已修（0.7.31）：导入时按「首字相同 + 内容相同 + ≤1 秒」一对一合并，见 §5.10 |
| 同一场 XML 再导一次，弹幕条数翻倍 | 第三方 XML 没有服务器时间戳，整场被平移 1~3 秒；弹幕去重是精确比 ts，一条都对不上 | 已修（0.7.34）：`detect_ts_offset()` 先对齐再合并，见 §5.10 |
| 导入后同一句话出现两次，一条打码一条实名 | 匿名/实名两行的时间差可能到 2~3 秒，而合并窗口原来只有 1 秒 | 已修（0.7.37）：`collapse_masked_dupes` 窗口放宽到 3 秒 |
| 礼物连击数量被算错（4 和 6 变成 10 或 4） | 配对键里带了数量，两边记法不同就配不上 | 已修（0.7.38）：键去掉数量，配上后取较大者，见 §5.10 |
| 撤销导入时把正常场次一起删了 | 只看 `updated_at` 判断「刚导入」，没看库里原本有没有这场 | 已修（0.7.35）：按 `live_id` 判断新建/既有；已有的只剔新增行 |
| 重索引后场次卡片条数还是旧的 | `build_index --incremental` 只重写 events 分区，`sessions.parquet` 那几行没更新 | 已知未修（见 CHANGELOG 0.7.32），临时可 `* REPLACE` 手改 |
| 同一场索引条数正好翻倍 | 历次重建残留旧 `part-*.parquet` 分片被同时读进视图 | 移走旧分片与 `_staging` 后全量重建，见 §5.10 |
| `[守护] 读不到 controller.py` | 用数据目录拼脚本路径 | 已修：改用 `self._code` |
| 录制库越涨越大（1.56 GB / 909 万行） | 归档只打 `archived=1`，事件本体从来没删过 | 已修（0.7.33）：`prune_days=5`，worker 每 6 小时清；清过的场次写 `pruned_at`，归档跳过 |
| 机器人查不到刚归档的场次 | 只走索引，索引要等日常维护 | 已修：场次读 state.db，单场读文件 |
| 网页改了昵称，私信机器人还叫旧名 | 机器人只 `SELECT channels.name` | 已修：统一走 `lib/channel_names.py`，见 §5.12 |
| 主播页显示成一串数字 | 老 `主播信息.json` 的 `currentName` 是抓不到昵称时填的 uid；库里这一行名字也是 uid | 已修：补名脚本 + 网页「补名字」；7 个文件已重写，37 个主播已按 B站 真名补齐，见 §5.12 |
| 机器人看不到进场 | `/danmaku` 写死 `type=0` | 已修：`进场/礼物/全部` 三种视图 |
| `data` 看着像目录，其实是联接 | 物理改名被 `state.db` 句柄挡住 | 不要在线删，见 §10.1 |
| 历史弹幕时间戳全是同一秒 | `timeline` 格式变了，解析失败回退 `now` | 已修：优先 `check_info.ts`；旧数据不回填 |
| 感觉历史弹幕没补到 | `gethistory` 只给最近约 10 条，且写进同一场次 | 非全量补录；早期空窗无法补 |
| 16 位 UID 加入名单报「没识别到数字 UID」 | UID 上限误写成 `10^12` | 已修：放宽到 `10^18`，见 §5.11 |
| 加了曾用名但频道页没显示 | ①改了网页代码没重启；②旧前端用 `slice(0,-1)` 猜当前名，顺序一变就漏 | 已修：重启网页；前端按 `!= 当前名` 筛，见 §5.11 |
| 手动加的主播想「移出名单」却没按钮 | 有场次的主播不允许从这里删，防止误删数据 | 到频道页走完整删除流程，见 §5.11 |
| 频道页头像一直不显示 | B站 接口被风控（-352），或图床 403 | 服务端三级兜底 + `/api/img` 代理；仍空则保持首字占位，见 §5.12 |
| 改了昵称，录制端下一场又变回原名 | 录制端每场按 B站 实时昵称写 `sessions.uname` | 不受影响：站点显示只看 `channels.name`（改名直接改它）；`sessions.uname` 是录制库自己的字段，归档只在本列为空 / 是 uid 时回填，见 §5.12 |
| 并发改到 150 仍只录 100 个关注在播 | `live_now()` 旧版只翻 10 页 × 每页 10 条 | 已修：按 `data.count` 翻全 + 批量状态兜底；没拿全就不补寻播，见 CHANGELOG 0.7.12 |
| 寻播把名额占满，后开播的关注主播没位置 | 旧规则一路补到 `max_rooms` | 已修：`discover_below` 下限（当前 100），补到下限就停，见 CHANGELOG 0.7.13 |
| 同一场索引条数变成 21 倍 | ①增量每次都写新 `part-<时间戳>`，靠 consolidate 删旧文件；删不掉就永久重复 ②全量重建只重写 `part-000`，不清 `events/` ③`_index/_staging` 里上轮的 jsonl 被复用 | 三条都已修，见 §8.1 |
| 归档条数少于录制库，后半场查不到 | 归档提前收尾后打了 `archived=1`，之后继续录的部分再没进归档（全库 273 场） | 已修：归档前比对「录制库条数 vs 归档条数」，多就补归档 |
| 「这场只录了 1 分钟」 | 连上 7 秒被判下播 → 归档当时只有 10 条 → 继续录到 01:45 却没再归档 | 已修：断流后 60 秒复查，期间有数据就继续录，见 CHANGELOG 0.7.8 |
| 想删「其中一条重复弹幕」 | 已没有单条删除；重复用「去重」一次清干净 | 场次页「去重」，见 §5.6 |
| 导出 msgpack 只有 117 字节 | 响应头写了中文文件名，HTTP 头只能 latin-1 → `UnicodeEncodeError`，响应发一半 | 已修：头字段百分号编码，文件名走 `filename*=UTF-8''` |
| 全量重建 OOM，索引残废 | 88 路录制把内存吃光（可用 0.6 GB），duckdb 分配失败；而旧分区已被移走、新分区只写了一半 | 已修：重建前查可用内存，< 1.5 GB 直接拒绝；日常维护也会跳过 |
| 「沿用上次场次行」优化完全没生效 | `sessions.parquet` 的 `folder` 存的是相对路径（`uid/目录`），拼 key 时又多拼了一层 uid | 已修：两种形态都归一化后再比，见 CHANGELOG 0.7.4 |
| 增量索引每次都留一份旧分片（21 倍） | `pcon.close()` 写在 `consolidate_partition()` 之前，合并永远抛异常被 except 吞掉 → 收敛从没执行过 | 已修：把 close 移到合并之后，合并失败会打印原因 |
| 去重把真礼物删了 | `ts` 只有秒级精度，同一秒连送多个相同礼物是合法的；按 (ts,uid,message) 合并等于删钱 | 规则收窄到「只查开头成对段、只动弹幕」，见 §8.4 |
| 判断「能不能删」不能只比条数 | 条数相同不代表内容相同，条数少也不代表是子集 | 必须做集合包含：每条 `(live_key,ts,type,uid,message)` 都要在索引里存在，见 `verify_trash.py` |
| parquet 只有 61 条、索引却有 4,321 | 12-06 03:2x 那次批量归档只拿到残事件就写了 parquet+gz；下午补录只更新了未压缩 `records.extra.jsonl` | 新增 `resync_parquet.py`：只增不减 + 写 `.part` 再替换 + 回读校验，见 §5.6 |
| 「同一场两个目录」是我误判 | 扫了 24,605 个 `场次信息.json`，liveId 重复 **0 组**；撞的是老数据 parquet 里的 `live_key` | 已撤销按 live_key 去重（会把两场真直播合成一场）；查重复要看 liveId |
| 同一场在磁盘上有两个目录 | 补归档按「新日期+标题」建目录，没复用旧的；全量重建把两个都读进来 → 条数翻倍 | 已修：索引按 `live_key` 去重只留最多的那个；目录本身待合并 |
| 手工重建分区的脚本把数据搞翻倍 | 从 `sessions` 表取源文件时同一 `folder` 有多行 → 同一个 parquet 读两遍 | 已删该脚本；要修分区就整场重跑 `build_index`，别手写 |
| 用 `records` 对账误报 1.8 万场 | 老场次 `records` 列本来就是 0（站点时代只写了 `danmakus`） | 改用 live_key 队列驱动重索引，不做全量条数比对 |

## 8.1 复盘：把索引写乱的那半天

**现象**：一场 985 条的直播，网页上每条弹幕出现 21 次（用户报「42 条重复」）；全库事件数从 4,600 万涨到 6,377 万。

**起因**：排查「分区文件重复」时，在生产数据目录上反复跑了约 20 次 `build_index --incremental`。

**三个机制缺陷叠加**（单独看都不致命）：

1. **增量写新分片**：`part-<时间戳>-pq.parquet`，靠写完后的 `consolidate_partition` 删旧文件。删除失败（或被安全策略拦）→ 同一场永久存在两份。
2. **全量重建不清 `events/`**：只重写 `part-000`，历次增量留下的分片仍在，视图 glob 到就重复计数。
3. **`_staging` 复用**：`if os.path.exists(sp): continue` 会把上一轮残留的 `live_key.jsonl` 当成这一轮的数据，用旧的 10 条覆盖新的 985 条。

**修复**：

| 层 | 改动 |
|---|---|
| 写入 | 写完即 `consolidate_partition`（按 live_key 剔旧 + 新数据），并把本次写的文件传进去，避免自己过滤自己 |
| 全量 | 重建前把 `events/` 整体改名移走（`events_old_<时间戳>`），从空目录开始 |
| 暂存 | 每次运行用 `_staging/run-<时间戳>`，彻底不复用 |
| 资源 | 重建前查可用内存，< 1.5 GB 拒绝执行（避免半成品） |
| 入库 | `store.add_events` 按指纹去重，补历史变幂等 |

**教训（比修复本身更重要）**：

- **幂等要放在最内层**。指望「上层重写一遍覆盖掉」早晚出事，因为覆盖要删旧文件，而删文件是最容易失败的操作。
- **破坏性操作必须先保证可回滚**，并且**先检查资源**。这次移走 `events/` 之后才 OOM，代价是把 234 MB 目录手工搬回来。
- **不要在唯一一份生产数据上做反复写实验**。要验证写入逻辑，用 `--only-channel` 或复制一个 `_index` 到临时目录跑。
- **数字不对先横向对账再改代码**：索引总数 vs `sessions.records` vs 归档 parquet 行数，三者一比就知道是索引脏还是数据脏。这次一开始误以为是录制端重复，实际是索引自己写重了。
- **告警阈值要写在代码里，不是记在脑子里**。「别在录制高峰跑全量」这种约定，最后一定要变成脚本里的 `if free < 1500: return 1`。

## 8.2 二次复盘：清理临时文件差点把数据删了

**背景**：索引被重复分片撑到 6,377 万条，重建成 4,867 万后要清理过程产物（隔离区、旧分区、暂存），
合计 10.4 GB / 57,921 个文件。

**这一天修掉的 bug（按发现顺序）**：

| # | 缺陷 | 后果 | 修法 |
|---|---|---|---|
| 1 | `store.add_events` 直接 INSERT，重连补历史会重复写 | 同一场 13 条重复 | 入库前按指纹过滤，补历史变幂等 |
| 2 | 曾经用墓碑按内容指纹删单条，删不了“其中一条” | 用户想删重复，结果两条全没 | 改为只保留「去重」；墓碑机制已于 0.7.29 移除 |
| 3 | `pcon.close()` 写在 `consolidate_partition()` 之前 | 分区收敛从未执行，增量每次留一份旧分片 → 21 倍 | close 移到合并之后 |
| 4 | 全量重建不清 `events/` | 旧分片被视图读到，全库 4,600 万 → 6,377 万 | 重建前把 `events/` 改名为 `events_old_*` |
| 5 | `_index/_staging` 复用上一轮 jsonl | 用旧数据（10 条）覆盖新数据（985 条） | 每轮独立 `run-<时间戳>` 目录 |
| 6 | 合并删掉新分片后仍统计其大小 | `FileNotFoundError`，重建到一半崩 | 统计时跳过不存在的文件 |
| 7 | 归档只拿到残事件就写了 parquet | 61 场的 parquet/gz 停在几十条（索引读 jsonl 所以显示正常） | `resync_parquet.py` 重同步 |
| 8 | `channels` 缺行 | 52 个主播从列表消失，看着像被删了 | `restore_channels.py` 补行 |

**第一版判据是错的**（用户当场指出）：

> “在当前索引里存在，而且条数不少于它”——**这个条件不够**。
> 条数相同不代表内容相同；条数更少也不代表是子集。

正确的判据只有一个：**集合包含**。

```sql
-- 临时区里每一条事件，都必须能在索引里找到同一条
SELECT DISTINCT ts,type,uid,message FROM temp WHERE live_key=?
EXCEPT
SELECT DISTINCT ts,type,uid,message FROM index.events WHERE live_key=?
-- 结果非空 = 有索引里没有的事件 = 不能删
```

`verify_trash.py` 就是这么实现的。为了不把 2.4 亿行全量 EXCEPT，先用
`count(DISTINCT md5(...)) + sum(DISTINCT hash(...))` 按 live_key 聚合，快速筛出可疑场次，
再只对可疑场次做逐条 EXCEPT。

**校验结果**（6 个临时目录，共 56,505 场次）：

| 目录 | 场次 | 聚合可疑 | 确缺事件 | 整场缺失 |
|---|---|---|---|---|
| `_quarantine` | 1,220 | 0 | 0 | **1** |
| `events_partial_20261207` | 8,006 | 1 | 0 | 0 |
| `events_old_...113656` | 23,299 | 4 | 0 | 0 |
| `events_old_...115430` | 23,304 | 51 | 0 | 0 |
| `events_old_...120136` | 23,333 | 3 | 0 | 0 |
| `events_old_...123014` | 23,338 | 5 | 0 | 0 |

那 1 场“整场缺失”的存在，恰恰证明这个判据是必要的——换成条数比较，它就会被当成“不存在”直接删掉。

**顺着它查出的三类残留**（处置方式完全不同，不能一删了之）：

| 类别 | 特征 | 正确处置 |
|---|---|---|
| ① 真残数据 | 索引里没有、归档里也没有，只在临时分片里 | 先单独存出来，再决定挂到哪场 |
| ② 已删主播的残留 | `_backups/channel_delete_*/<uid>/` 里有原件 | 确认是用户主动删的，才删 |
| ③ **有数据没列表** | 磁盘目录在、`sessions` 在、`channels` 缺行 | **不能删**，补回 `channels` 行即可，见 §8.3 |

第 ③ 类最容易误判：网页列表是 `FROM channels c LEFT JOIN sessions s`，
`channels` 少一行，主播就从界面上消失，看起来像“被删了”，其实数据完好。
**判断“是不是被删过”，要看 `_backups/channel_delete_*` 有没有目录，而不是看界面上在不在。**

**这一轮我自己犯的错（都记下来）**：

1. **`ls | tail -1` 选备份**：备份名按时间排序 ≠ 按修改时间。恢复配置时挑到了 12-05 的旧备份，
   把 33 项配置冲成 13 项（丢了分区白名单、关键词表）。→ 恢复要按 mtime 或显式指定文件。
2. **凭 live_key 判“同一场”**：扫了 2.4 万个 `场次信息.json`，liveId 重复 0 组；
   撞号的是老数据 parquet 里存的 `live_key`。按它去重会把两场真直播合成一场。
   → **判断重复看 `liveId`，不看 `live_key`**。
3. **手写修分区脚本**：从 `sessions` 表取源文件时同一 `folder` 有多行，同一个 parquet 读两遍，
   5,925 条被拼成 12,636 条。→ 要修分区就整场重跑 `build_index`，别手写。
4. **在唯一一份生产数据上反复实验**：20 次增量把索引写到 21 倍。
   → 验证写逻辑用 `--only-channel` 或复制一份 `_index` 到临时目录。

**删除前的标准流程**（以后照这个来，别凭感觉）：

1. 先 `python healthcheck.py` —— 确认索引本身是对的（逐场一致、没有幽灵频道）
2. 再 `python verify_trash.py` —— 确认要删的东西**每条事件**都在索引里
3. 有“整场缺失”的，先 `salvage`/单独导出，不要跳过
4. 汇总到一个目录（`_trash_<日期>`）再删，别对多个目录分批删
5. 删之前把 `state.db` 复制一份（`data/_migrate/state.db.bak_<时间>`）

## 8.3 「有数据没列表」：channels 缺行 ≠ 主播被删

**现象**：52 个主播从网页列表消失，但磁盘目录、`state.db` 的 `sessions`、索引里的事件全都还在。

```
uid=25386878   樹tatsuki   room 1887782481   76 场 / 39,139 条
uid=291654394  fuyunaxx    room 9316161      14 场
…
合计 52 个 / 120,371 条
```

**判据**：

```sql
-- 列表页用的是这个 JOIN，channels 少一行，主播就"消失"
FROM channels c LEFT JOIN sessions s ON s.channel_uid = c.uid

-- 自检：有场次但 channels 缺行
SELECT s.channel_uid, count(*) FROM sessions s
LEFT JOIN channels c ON c.uid = s.channel_uid
WHERE c.uid IS NULL GROUP BY 1
```

**修复**：`restore_channels.py` —— 从该主播任一场的 `场次信息.json` 取
`channel.uName` / `channel.roomId`，补一行 `channels`。取不到名字就跳过并提示（可再查 B 站接口）。

**关键选择：`wanted` 保持 0**。
恢复只恢复**显示与查询**，不碰录制规则——录制名单始终来自「B 站关注列表 ∩ 实时在播」，
加上网页上主动勾选的常驻监控（`watch`）。

**成因**：2026-12-02 23:26 有一次批量导入，那批场次目录名是 `<uid> 12-02 23-26`（没解析到标题），
只写了 `sessions` 没写 `channels`；2025 年那批老场次是更早的导入/迁移留下的。

## 8.4 去重规则为什么必须收窄到「只查开头成对段」

**背景**：12-07 引入“连接直播间前先写一次历史弹幕”后，部分场次开头出现成对重复。
一开始用「同 (ts,type,uid,message) 即合并」的规则全量清理 12-06，结果**删掉了真实礼物**。

**证据**（Aukiu 那场，原始 985 行）：

| 内容 | seq | 判断 |
|---|---|---|
| 打call / 流口水 / 嘿嘿 / 哈哈 / 噗哼 | [0,1] [2,3] [4,5] [6,7] [8,9] | 开头连续 20 行 = 10 条真消息各写两遍 ← 历史弹幕 bug |
| AULINK / 点歌 / au唱歌×2 | [10,11] … [16,17] | 同上 |
| 啊啊啊啊啊啊 | [18,19] | 同上（不是用户复制粘贴） |
| 薯条（礼物） | [143,144]，ts 23:48:07/08/09/09 | 4 条，3 个不同秒 + 1 个同秒 → 真实连送 |
| 棒棒糖（礼物） | [553,554,555]，ts 全是 00:36:41 | 同一秒连送 3 个 → 真实 |

**关键**：`ts` 只有**秒级精度**。同一秒连送多个礼物、连续刷同一句弹幕，都会产生“同 ts + 同 uid + 同内容”的合法记录。
按指纹合并 = 删真钱。

**最终规则**（`dedupe_session.py`）：

```python
# 只从第 0 行开始，遇到第一处不是成对的地方立刻停止
# 只看 type=0 弹幕；礼物(1)/舰长(2)/SC(3)/进场(4) 一律不动
# 最多去掉 10 对
while i < len(rows) and pairs < 10:
    if type == 0 and key(rows[i]) == key(rows[i+1]):
        留一条; i += 2; pairs += 1
    else:
        break
out.extend(rows[i:])      # 余下原样保留
```

**恢复机制**：`write_new_format` 从不改写 `records.extra.jsonl`（未压缩原件），
所以规则改错还能重来——`dedupe_session.py` 默认优先读这份原件，等于自带回滚。

**12-06 的实际情况**：359 场存在指纹级重复，但按新规则只有 **1 场**（Aukiu）符合“开头成对段”，
去掉 10 条；其余 358 场是礼物/进场的同秒连发，**保持原样不动**。

**性能参考**

| 操作 | 耗时 |
|---|---|
| `/api/live/<id>`（parquet，11 万条） | 190–280ms |
| `/api/live/<id>`（jsonl.gz，同量） | 420–460ms |
| `/api/live/<id>/sources`（全部来源各读一遍） | 0.5–1.5s |
| 单场查询（走 `_index` 视图） | 1.7s（瓶颈是 1900 个文件的 footer） |
| 单分区定向查询 | 11ms |
| 全表聚合 / 全文搜索 | 1.7s / 2.0s |
| 全量重建索引（磁盘空闲） | 3.5–6.5 分钟 |
| 全量重建索引（88 路录制中） | 会被内存护栏拦下；硬跑会 OOM |
| 全量转换归档 | 8 分钟（8 进程） |

---

