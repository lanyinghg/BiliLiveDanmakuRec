"""单个直播间的弹幕 WebSocket 录制器：连接 → 认证 → 心跳 → 解包 → 回调。

设计要点：
- 用 B 站服务器的开播时间 (live_time) 作为场次开始时间，不信本地时钟；
- 事件时间优先取消息里的 timestamp，取不到才用本地接收时间；
- 连接断了自动重连，直到外部 stop()。
"""
import json
import random
import ssl
import struct
import threading
import time

import websocket

import proto
from bili_api import UA, GaiaRiskError, risk_gate_active

# 原版 DanmakuClient.ts：
#   LIVEWS_HEARTBEAT_TIMEOUT_MS = 45_000  →  45s 没收到心跳回包就关连接重连
#   收到 heartbeat 回包后 setTimeout(30_000 + ±2.5s 抖动) 发下一次心跳，
#   钳制在 25~35s（jitterMs = (random-0.5)*5000）
HEARTBEAT_TIMEOUT = 45.0
HEARTBEAT_BASE = 30.0
HEARTBEAT_JITTER = 2.5

# 实时弹幕失效兜底（2026-12-18）：
# 连上但 N 秒没有一条「内容事件」，或连续 N 次连不上时，用历史弹幕接口探一下。
# 只有历史接口确实拿到了新弹幕才降级——安静房间不会误切。
HISTORY_FALLBACK_AFTER = 120.0      # 秒：实时失效判定窗口
HISTORY_FALLBACK_FAILS = 3          # 次：连续连接失败次数门槛
HISTORY_FALLBACK_FAIL_SECONDS = 90  # 秒：连接失败至少持续这么久才探测
HISTORY_POLL_INTERVAL = 15          # 秒：历史弹幕轮询间隔
HISTORY_RETRY_MINUTES = 30          # 分钟：兜底多久后重试实时连接
HISTORY_PULL_MIN_GAP = 20.0         # 秒：开播/重连补拉的最小间隔，防握手抖动密集调用
# 独立保底补拉（2026-12-18）：主线程可能卡在 danmu_info 的 10s/账号排队+风控重试里
# （room 1992279553 实测反复卡住），run 循环推不动 → 开播补拉之后就再也不补。
# 起一条与实时连接完全解耦的定时器线程，房间静默时周期性拉历史兜底：
# gethistory 是独立 HTTP 接口，不经 danmu_info 的排队锁，卡鉴权也能拿到弹幕。
HISTORY_KEEPALIVE_INTERVAL = 60.0   # 秒：保底补拉的周期（静默时才拉）；2026-12-31 从 30 拉到 60 降负载
HISTORY_KEEPALIVE_IDLE = 45.0       # 秒：距上次实时内容事件超过它才算「静默」，触发补历史
HISTORY_FRESH_MAX_AGE = 300.0       # 秒：历史弹幕里最新一条距今不超过它，才算「历史在出新弹幕」
                                    #     （安静房间历史接口也返回旧的 50 条，不能误判成实时坏了）
# 保底线程上报 history（前端 WRONG）的静默门槛，必须**远大于**普通直播间的正常安静间隔。
# 45s 太短：直播间安静几十秒很常见，一静默就报红、一收到弹幕又自愈 → 前端红卡反复横跳
# （2026-12-18 实测 126 个房间 10 分钟内反复 realtime↔history，异常数被越记越多）。
# 真正的「连上后断流」由主线程 _stall_watch（120s 无弹幕）负责，更早更准；
# 保底线程只在「长期静默（5 分钟）且已轮到过鉴权」时才补报，避免频繁闪烁。
HISTORY_STALL_REPORT = 300.0        # 秒：保底线程据此判定「长期静默」并上报 history


class RoomRecorder:
    def __init__(self, api, room_id: int, on_event, on_state=None, logger=print,
                 seed_history: bool = False, priority: bool = False,
                 fallback_after: float = HISTORY_FALLBACK_AFTER,
                 history_interval: int = HISTORY_POLL_INTERVAL,
                 history_retry_minutes: int = HISTORY_RETRY_MINUTES):
        self.api = api
        self.room_id = int(room_id)
        # 手动重连：跳过全局鉴权排队（只给单房间的显式操作用）
        self.priority = bool(priority)
        self.on_event = on_event
        self.on_state = on_state or (lambda *a, **k: None)
        self.log = logger
        self._stop = threading.Event()
        self._ws = None
        self._last_close_reason = ""
        self.popularity = 0
        # 开播/重连补拉：每次建立连接都补一次历史弹幕（每次重启都能多十条），
        # 不再依赖 controller 的 seed_history —— 那个标记只对「本轮新选中」置 1，
        # 重启后老房间拿不到，导致连不上/被风控的房间连历史弹幕都补不到（2026-12-18）。
        # 写库按 (ts,type,uid,uname,message) 幂等去重，重复补不会污染数据。
        self.seed_history = bool(seed_history)   # 保留参数兼容，逻辑上已不再依赖
        self._last_history_at = 0.0
        # 原版心跳模型：定时器驱动、响应重置，不是独立线程盲目 30s 循环。
        self._hb_lock = threading.Lock()
        self._hb_timer: threading.Timer | None = None       # 下一次发心跳
        self._hb_timeout_timer: threading.Timer | None = None  # 45s 无回包看门狗
        self._hb_cancel: threading.Event | None = None       # 本次连接的所有定时器，断连时一起取消
        # 实时弹幕失效兜底
        self.fallback_after = max(30.0, float(fallback_after or HISTORY_FALLBACK_AFTER))
        self.history_interval = max(5, int(history_interval or HISTORY_POLL_INTERVAL))
        self.history_retry_minutes = max(1, int(history_retry_minutes or HISTORY_RETRY_MINUTES))
        self._last_notify_at = 0.0                 # 本次连接最后一次收到内容事件
        self._stall_cancel: threading.Event | None = None
        self._probe_lock = threading.Lock()
        self._history_fallback = False
        self._fallback_reason = ""
        # 五种链路状态（前端据此给房间卡上色，2026-12-18）：
        #   realtime    绿  正常活跃（收到实时弹幕）
        #   connecting  灰  排队/重连中（还没连上 WS）
        #   silent      蓝  连上但历史接口也无新弹幕 = 真安静房间
        #   fake_silent 黄  连着 WS 但实时静默、历史却在出新弹幕 = 伪安静
        #   history     红  真连不上（鉴权失败/风控/连续失败），靠历史弹幕续命
        # 关键区分「连没连上 WS」：看 _ws_connected（本次连接），伪安静是「连着但静默」。
        self._ws_connected = False                 # 当前是否握着一条 WS 连接
        self._fallback_state = "history"           # 本次降级的目标态：history(红)/fake_silent(黄)
        # 独立保底补拉定时器：与 run() 主循环/鉴权排队完全解耦
        self._keepalive_stop = threading.Event()
        self._keepalive_thread: threading.Thread | None = None
        self._in_history_mode = False              # 已在历史轮询时，保底不再重复拉
        self._keepalive_flagged = False            # 保底已上报过异常态（避免重复刷 recorder_state）
        self._keepalive_state = ""                 # 保底上报的异常态：history(红)/fake_silent(黄)
        # 「已真正尝试过鉴权」计数：danmu_info 内部有 10s/账号排队，重启后上百房间
        # 同时在队列里等，少则几分钟多则十几分钟才轮到。排队期间不算「实时坏了」，
        # 保底线程不许上报 history（否则重启瞬间几十上百房间被误判 WRONG，2026-12-18）。
        # 只有走完至少一次 danmu_info（轮到过、真正连过）仍无实时弹幕，才算异常。
        self._auth_attempts = 0

    # ------------------------------------------------------- 开播历史补拉
    def _emit_opening_history(self, tag: str = "连上先补",
                              min_gap: float | None = None) -> list[dict]:
        """每次连 WS 前补一次历史弹幕：开播/重启/重连都补，不只「新选中」的房间。

        历史弹幕是实时链路的常规补充，不是「出事了才用」：实时正常时它填上
        「开播 → 连上」的空档；实时断流/连不上时它是唯一能拿到弹幕的来源。
        写库按 (ts,type,uid,uname,message) 幂等去重，重复补不会重复入库。
        tag 仅用于日志区分来源（连上先补 / 保底定时器）。
        min_gap 默认 HISTORY_PULL_MIN_GAP（防握手抖动密集调用）；保底定时器
        传 0——它自带周期节流，不能再用开播的 gap 把整段挡掉。
        返回本次拉到的弹幕列表（供保底线程判断「历史是否仍在出新弹幕」）。
        """
        now = time.time()
        # 2026-12-31 风控门：-412/-352 触发后 1 分钟内暂停历史补拉，别继续往上撞
        if risk_gate_active():
            return []
        if now - self._last_history_at < (HISTORY_PULL_MIN_GAP if min_gap is None else min_gap):
            return []
        self._last_history_at = now
        try:
            items = self.api.danmu_history(self.room_id)
        except Exception as e:
            self.log(f"[{self.room_id}] 历史弹幕补拉失败（不影响实时录制）：{e}")
            return []
        if not items:
            return []
        for ev in items:
            try:
                self.on_event(ev, {"source": "history"})
            except Exception as e:
                self.log(f"[{self.room_id}] 历史弹幕写库失败：{e}")
        self.log(f"[{self.room_id}] 历史弹幕补拉 {len(items)} 条（{tag}，写库幂等）")
        return items

    # ------------------------------------------------- 独立保底补拉定时器
    def _history_keepalive_loop(self) -> None:
        """与实时连接完全解耦的历史补拉，专治「主线程卡在鉴权排队」。

        run() 的 _connect() 可能长期卡在 danmu_info 的排队/风控重试里，
        此时 run 循环推不动、开播补拉只发生一次 → 房间持续 0 条。这条独立线程
        每隔 HISTORY_KEEPALIVE_INTERVAL 检查一次：房间静默（超过 IDLE 秒没收到
        实时内容事件）就补一次历史弹幕；实时正常或已在历史轮询模式时跳过，
        不打扰正常房间、不与 _history_mode() 重复拉接口。

        gethistory 不经 danmu_info 的排队锁，也不依赖 token/hosts，所以鉴权卡住
        时它照样能拿到弹幕。写库走 on_event，按内容幂等去重，重复补不会多记。
        """
        while not self._keepalive_stop.wait(HISTORY_KEEPALIVE_INTERVAL):
            if self._stop.is_set() or self._in_history_mode:
                continue
            # 实时链路活着（最近有内容事件）就不打扰，省接口也避免重复；
            # 同时清掉之前的异常标记——房间恢复实时后前端要能回到 REC。
            if time.time() - self._last_notify_at < HISTORY_KEEPALIVE_IDLE:
                if self._keepalive_flagged:
                    self._keepalive_flagged = False
                    self._keepalive_state = ""
                    self._safe_state("realtime", room_id=self.room_id,
                                     reason="实时弹幕已恢复")
                continue
            try:
                items = self._emit_opening_history(tag="保底定时器", min_gap=0)
            except Exception as e:
                # _emit_opening_history 内部已兜底，这里再包一层，绝不让线程死掉
                self.log(f"[{self.room_id}] 保底历史补拉异常（已忽略）：{e}")
                continue
            if not items:
                continue
            # 关键：判定「实时坏了但历史还能用」→ 上报 history，前端才能报红 WRONG。
            # 只看历史里最新一条弹幕的时间：距今很近说明直播间正在出新弹幕，
            # 而我们这边实时静默 → 实时链路异常；若历史全是旧的，是真安静房间，不误报。
            try:
                newest_ms = max(int(ev.get("ts") or 0) for ev in items)
            except (ValueError, TypeError):
                newest_ms = 0
            fresh = bool(newest_ms) and (time.time() - newest_ms / 1000.0) < HISTORY_FRESH_MAX_AGE
            # 必须已真正尝试过鉴权（轮到过队列）才能判异常：重启后上百房间在
            # 10s/账号的队列里排队，排队期 attempts=0，此时「静默」是正常的等待，
            # 不是「实时坏了」—— 误报会让前端瞬间冒出上百个 WRONG（2026-12-18）。
            # 且必须「长期静默」：正常直播间安静几十秒很常见，45s 一静默就报红、
            # 一收到弹幕又自愈 → 126 个房间 10 分钟内红卡反复横跳、异常越记越多。
            # 真断流由主线程 _stall_watch（120s）先处理；这里用更长的 300s 兜底。
            silent_for = time.time() - self._last_notify_at
            if (fresh and self._auth_attempts > 0 and not self._keepalive_flagged
                    and silent_for >= HISTORY_STALL_REPORT):
                # 连着 WS 却静默、历史在出新 → 伪安静(黄)；连不上 → 真连不上(红)
                state = "fake_silent" if self._ws_connected else "history"
                self._keepalive_flagged = True
                self._keepalive_state = state
                self._fallback_state = state
                note = ("连着弹幕服务器但实时弹幕几乎没更新，历史弹幕反而在更新（伪安静）"
                        if state == "fake_silent"
                        else "实时弹幕连不上/无数据，正靠历史弹幕续命")
                self.log(f"[{self.room_id}] 实时静默但历史有新弹幕，上报 {state}"
                         f"（{'黄-伪安静' if state == 'fake_silent' else '红-连不上'}）")
                self._safe_state(state, room_id=self.room_id, reason=note)

    def _start_keepalive(self) -> None:
        """启动保底补拉线程（每个 RoomRecorder 实例只启一条）。"""
        self._keepalive_stop.clear()
        if self._keepalive_thread is not None and self._keepalive_thread.is_alive():
            return
        self._keepalive_thread = threading.Thread(
            target=self._history_keepalive_loop, daemon=True,
            name=f"hist-keepalive-{self.room_id}")
        self._keepalive_thread.start()

    def _stop_keepalive(self) -> None:
        self._keepalive_stop.set()

    def _safe_state(self, state: str, **kw) -> None:
        """通知外部状态；回调抛错绝不能打断录制/降级主流程。

        2026-12-18：monitor 的回调曾因重复传 room_id 抛 TypeError，
        恰好发生在连接失败的 except 块里，导致后面的历史接口探测被整段跳过
        （房间一直重连、历史弹幕一次都没拉）。这里兜底，同类错误只记一次日志。

        状态聚合：保底线程确认「实时坏了靠历史续命」后（_keepalive_flagged），
        主线程的 connected（只是 WS 握手成功，不代表有弹幕）/ disconnected /
        silent 都不再覆盖 history——否则前端红色会被反复刷掉，用户看不到 WRONG。
        只有收到真实时内容事件后保底线程上报的 realtime 才解除标记、恢复正常态。
        """
        if self._keepalive_flagged and state in ("connected", "disconnected", "silent"):
            return
        try:
            self.on_state(state, **kw)
        except Exception as e:
            key = (state, str(kw.get("reason") or "")[:80])
            if key != getattr(self, "_last_state_err", None):
                self.log(f"[{self.room_id}] 状态回调异常（已忽略）：{e}")
                self._last_state_err = key

    # ------------------------------------------------- 实时失效探测 / 兜底
    def _recent_history(self, since: float) -> list[dict]:
        """历史接口里「since 之后」的新弹幕。

        这是区分「风控断流」和「房间确实安静」的关键：
        连上没数据但历史接口也在出弹幕 → 实时链路坏了；两边都没数据 → 只是没人说话。
        """
        try:
            items = self.api.danmu_history(self.room_id)
        except Exception as e:
            self.log(f"[{self.room_id}] 历史接口探测失败：{e}")
            return []
        cutoff = int((since - 5) * 1000)
        return [ev for ev in items if int(ev.get("ts") or 0) >= cutoff]

    def _probe_and_fallback(self, since: float, why: str) -> bool:
        """探测历史接口：无新弹幕=真安静(蓝)；有新弹幕=实时坏了，标记降级。

        历史有新弹幕时按「是否连着 WS」区分两种异常（2026-12-18 五色卡片）：
        - 连着 WS 却静默（_stall_watch 触发）→ 伪安静 fake_silent（黄）
        - 没连着 WS（连续连不上触发）→ 真连不上 history（红）
        """
        with self._probe_lock:
            if self._history_fallback or self._stop.is_set():
                return False
            recent = self._recent_history(since)
            if not recent:
                # 2026-12-31 用户要求：连不上就是连不上(红)，别用安静蓝卡糊弄。
                # 只有真的连着 WS 才允许报 silent；连不上直接 history 红。
                if self._ws_connected:
                    self.log(f"[{self.room_id}] {why}；历史接口也无新弹幕，按安静房间继续实时连接")
                    self._safe_state("silent", room_id=self.room_id,
                                     reason="连上弹幕服务器但实时静默；历史接口也无新弹幕（安静直播间）")
                else:
                    self.log(f"[{self.room_id}] {why}；历史接口也无新弹幕 → 连不上就是连不上，报红")
                    self._safe_state("history", room_id=self.room_id,
                                     reason=why + "；历史接口也无新弹幕")
                return False
            self._fallback_state = "fake_silent" if self._ws_connected else "history"
            self._fallback_reason = why + "；历史接口仍有新弹幕"
            # 异常态一旦确认，主线程的 connected/disconnected/silent 不再覆盖它
            self._keepalive_flagged = True
            self._keepalive_state = self._fallback_state
            self.log(f"[{self.room_id}] {why}；历史接口有 {len(recent)} 条新弹幕 → "
                     f"上报 {'伪安静(黄)' if self._fallback_state == 'fake_silent' else '连不上(红)'}")
            self._safe_state(self._fallback_state, room_id=self.room_id,
                             reason=self._fallback_reason)
            self._history_fallback = True
            ws = self._ws
            if ws is not None:
                try:
                    ws.close()          # 打断 _read_loop 的 recv，让 run() 去切兜底
                except Exception:
                    pass
            return True

    def _stall_watch(self, connected_at: float, cancel: threading.Event) -> None:
        """连上后长时间没有一条内容事件 → 探测历史接口决定是否降级。"""
        deadline = connected_at + self.fallback_after
        while not self._stop.is_set() and not cancel.is_set():
            remain = deadline - time.time()
            if remain <= 0:
                break
            self._stop.wait(min(5.0, remain))
        if self._stop.is_set() or cancel.is_set() or self._history_fallback:
            return
        if self._last_notify_at >= connected_at:
            return                  # 期间收到了实时弹幕（心跳不算）
        self._probe_and_fallback(connected_at,
                                 f"连上 {int(self.fallback_after)}s 无实时弹幕")

    def _cancel_stall_watch(self) -> None:
        cancel = self._stall_cancel
        if cancel is not None:
            cancel.set()
        self._stall_cancel = None

    # ---------------------------------------------------------------- 连接
    def _connect(self):
        # 历史弹幕补拉必须在 danmu_info 之前（2026-12-18 修）：
        #   danmu_info 内部有 10s/账号排队 + 风控重试，卡住时（room 1992279553 实测
        #   连续 -352）会一直排在这个函数里，补拉放在它后面就永远执行不到，
        #   于是「连不上 → 历史也补不到 → 已录 0 条」。
        #   danmu_history 是独立的 gethistory 接口，不依赖 danmu_info 的 token/hosts，
        #   提前补不影响实时连接；写库幂等，重复补不会多记。
        self._emit_opening_history()
        token, hosts = self.api.danmu_info(self.room_id, priority=self.priority)
        # 走到这里说明排到队、真正完成了鉴权（可能耗时几分钟），之后才允许
        # 保底线程把「静默」判成 history 异常。排队期 attempts 仍为 0。
        self._auth_attempts += 1
        last = None
        for h in hosts:
            url = f"wss://{h.host}:{h.wss_port}/sub"
            try:
                ws = websocket.create_connection(
                    url,
                    timeout=15,
                    origin="https://live.bilibili.com",
                    header=[f"User-Agent: {UA}"],
                    sslopt={"cert_reqs": ssl.CERT_NONE},
                )
                uid, buvid = self.api.auth_identity()
                ws.send(proto.pack(proto.OP_AUTH, proto.auth_body(self.room_id, token, uid, buvid)),
                        opcode=websocket.ABNF.OPCODE_BINARY)
                # 认证回应不一定第一个包，循环等到 op=8 为止
                got_auth = False
                ws.settimeout(10)
                for _ in range(5):
                    for op, _ver, body in proto.unpack(ws.recv()):
                        if op != proto.OP_AUTH_REPLY:
                            continue
                        got_auth = True
                        # 认证回应多数房间是 JSON {"code":0}，少数是 4 字节 int，两种都认
                        try:
                            code = int(json.loads(body.decode("utf-8", "replace")).get("code", -1))
                        except Exception:
                            code = struct.unpack(">i", body[:4])[0] if len(body) >= 4 else -1
                        if code != 0:
                            raise RuntimeError(f"认证被拒 code={code}")
                    if got_auth:
                        break
                if not got_auth:
                    raise RuntimeError("没收到认证回应")
                # 原版库收到 welcome（认证回应）后立刻发一次心跳：
                #   if (type === "welcome") { this.live = true; this.send(encoder("heartbeat")); }
                ws.send(proto.pack(proto.OP_HEARTBEAT, proto.heartbeat_body()),
                        opcode=websocket.ABNF.OPCODE_BINARY)
                # 心跳回复间隔随抖动可到 ~35s，超时给 60s，避免安静房间被误判断线
                ws.settimeout(60)
                return ws
            except Exception as e:
                last = e
                try:
                    ws.close()
                except Exception:
                    pass
                continue
        raise RuntimeError(f"连接弹幕服务器失败: {last}")

    # ---------------------------------------------------------------- 心跳（对齐原版库 + DanmakuClient）
    def _cancel_heartbeat_timers(self) -> None:
        """断连时取消本次连接的所有心跳定时器。"""
        cancel = self._hb_cancel
        if cancel is not None:
            cancel.set()
        with self._hb_lock:
            for name in ("_hb_timer", "_hb_timeout_timer"):
                t = getattr(self, name)
                if t is not None:
                    try:
                        t.cancel()
                    except Exception:
                        pass
                    setattr(self, name, None)

    def _send_heartbeat(self) -> None:
        """发一次心跳（空 body）。原版 encoder("heartbeat") → 16 字节头 + 空体。"""
        ws = self._ws
        if ws is None or self._stop.is_set():
            return
        try:
            ws.send(proto.pack(proto.OP_HEARTBEAT, proto.heartbeat_body()),
                    opcode=websocket.ABNF.OPCODE_BINARY)
        except Exception:
            pass    # 连接已断，_read_loop 会收尾

    def _arm_heartbeat(self) -> None:
        """收到心跳回包后：重置 45s 看门狗 + 安排下一次心跳（30s ±2.5s，钳 25~35s）。

        原版 DanmakuClient.ts 983-992：
            refreshHeartbeatTimeout();                       // 45s watchdog
            const jitterMs = Math.floor((Math.random() - 0.5) * 5000);
            const nextInterval = Math.max(25_000, Math.min(35_000, 30_000 + jitterMs));
            baseLiveWS.timeout = setTimeout(() => baseLiveWS.heartbeat(), nextInterval);
        """
        cancel = self._hb_cancel
        if cancel is None or cancel.is_set():
            return
        with self._hb_lock:
            if self._stop.is_set():
                return
            # 看门狗：45s 没收到下一个回包就关连接（原版 LIVEWS_HEARTBEAT_TIMEOUT_MS）
            if self._hb_timeout_timer is not None:
                try:
                    self._hb_timeout_timer.cancel()
                except Exception:
                    pass

            def _timeout():
                if cancel.is_set() or self._stop.is_set():
                    return
                self._last_close_reason = "心跳超时 45s（原版 watchdog）"
                ws = self._ws
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass

            self._hb_timeout_timer = threading.Timer(HEARTBEAT_TIMEOUT, _timeout)
            self._hb_timeout_timer.daemon = True
            self._hb_timeout_timer.start()
            # 下一次心跳：30s ±2.5s
            interval = HEARTBEAT_BASE + random.uniform(-HEARTBEAT_JITTER, HEARTBEAT_JITTER)
            interval = max(25.0, min(35.0, interval))
            if self._hb_timer is not None:
                try:
                    self._hb_timer.cancel()
                except Exception:
                    pass
            self._hb_timer = threading.Timer(interval, self._send_heartbeat)
            self._hb_timer.daemon = True
            self._hb_timer.start()

    # ---------------------------------------------------------------- 主循环
    def _history_mode(self, minutes: int | None = None, reason: str = "") -> None:
        """第 3 套兜底：实时链路不可用时，定时轮询历史弹幕接口。

        接口一次给「最近约 50 条」（app 版 gethistory；旧 web 版约 10 条作回退），
        不保证完整——但总比断档好。
        默认 30 分钟后返回，让主循环再试一次实时连接。
        """
        minutes = int(minutes or self.history_retry_minutes)
        interval = self.history_interval
        note = reason or "实时弹幕链路不可用"
        self.log(f"[{self.room_id}] {note}，切换历史弹幕轮询"
                 f"（每 {interval}s 一次，{minutes} 分钟后重试实时）")
        # 用探测阶段锁定的异常态：连不上=history(红)，伪安静=fake_silent(黄)（2026-12-18）
        self._safe_state(self._fallback_state, room_id=self.room_id, reason=note)
        seen: dict[tuple, float] = {}
        deadline = time.time() + minutes * 60
        # 标记「已在历史轮询」，让独立保底定时器跳过，避免两条线程重复拉同一接口
        self._in_history_mode = True
        try:
            while not self._stop.is_set() and time.time() < deadline:
                try:
                    items = self.api.danmu_history(self.room_id)
                    for ev in items:
                        key = (ev["uid"], ev["message"], ev["ts"])
                        if key in seen:
                            continue
                        seen[key] = time.time()
                        try:
                            self.on_event(ev, {"source": "history"})
                        except Exception as e:
                            self.log(f"[{self.room_id}] 历史弹幕写库出错: {e}")
                    # 清理 1 小时前的去重记录，防内存膨胀
                    cutoff = time.time() - 3600
                    if len(seen) > 2000:
                        for k in [k for k, t in seen.items() if t < cutoff]:
                            seen.pop(k, None)
                    interval = self.history_interval
                except Exception as e:
                    self.log(f"[{self.room_id}] 历史弹幕拉取失败：{e}")
                    interval = min(interval * 2, 120)
                self._stop.wait(interval + random.uniform(0, 5))
        finally:
            self._in_history_mode = False

    def run(self) -> None:
        self._stop.clear()
        # 独立保底补拉：与下面的鉴权/连接主循环解耦。主线程卡在 danmu_info
        # 排队/风控重试时也会持续补历史弹幕，房间不再长期 0 条（2026-12-18）。
        self._start_keepalive()
        try:
            self._run_loop()
        except BaseException as e:
            # 线程顶层异常以前会静默死掉（daemon 线程没人等它）：_live 里还留着条目，
            # 但连接没了、事件不再涨，下播判定也等不到数据。至少打出来，能追。
            import traceback
            self.log(f"[{self.room_id}] 录制线程异常退出: {type(e).__name__}: {e} | "
                     + traceback.format_exc()[-600:].replace("\n", " ⏎ "))
            raise

    def _run_loop(self) -> None:
        backoff = 2
        fail_count = 0
        fail_since = 0.0
        while not self._stop.is_set():
            conn_at = 0.0
            try:
                self._ws = self._connect()
                if self._stop.is_set():
                    try:
                        self._ws.close()
                    except Exception:
                        pass
                    break
                conn_at = time.time()
                fail_count, fail_since = 0, 0.0
                self._ws_connected = True      # 握着一条 WS：此刻静默=伪安静(黄)而非连不上(红)
                self._safe_state("connected", room_id=self.room_id)
                # 原版 open/live 事件就启动心跳看门狗（发出后等回包）。
                self._hb_cancel = threading.Event()
                self._arm_heartbeat()
                # 连上没弹幕的看门狗：超时后探测历史接口，确认有效才降级
                self._stall_cancel = threading.Event()
                threading.Thread(target=self._stall_watch,
                                 args=(conn_at, self._stall_cancel),
                                 daemon=True, name=f"stall-{self.room_id}").start()
                self._read_loop()
                # 正常返回 = 连接被对端关闭或超时；把原因打出来（诊断「连上但 0 条」）
                if not self._stop.is_set():
                    self.log(f"[{self.room_id}] 连接结束：{self._last_close_reason or '未知'}")
            except Exception as e:
                if not self._stop.is_set():
                    if isinstance(e, GaiaRiskError):
                        # 实时鉴权（两套接口）都被风控 → 第三套：历史弹幕轮询
                        self.log(f"[{self.room_id}] 实时鉴权被风控（{str(e)[:60]}…）")
                        self._ws_connected = False
                        self._fallback_state = "history"   # 风控=真连不上(红)，不是伪安静
                        self._safe_state("history", room_id=self.room_id,
                                         reason=f"实时鉴权被风控：{str(e)[:120]}")
                        self._history_mode(reason="实时鉴权被风控")
                    else:
                        self.log(f"[{self.room_id}] 连接中断：{e}，{backoff}s 后重连")
                        # 2026-12-31 用户要求：连接失败直接变红(history)，不要灰/蓝误导。
                        self._safe_state("history", room_id=self.room_id,
                                         reason=f"连接弹幕服务器失败：{str(e)[:120]}")
                        # 连续连不上（例如被风控掐掉 WS 链路）也探测历史接口
                        now = time.time()
                        if not fail_since:
                            fail_since = now
                        fail_count += 1
                        if (fail_count >= HISTORY_FALLBACK_FAILS
                                and now - fail_since >= min(
                                    self.fallback_after, HISTORY_FALLBACK_FAIL_SECONDS)):
                            why = (f"连续 {fail_count} 次连不上弹幕服务器"
                                   f"（{str(e)[:60]}）")
                            if self._probe_and_fallback(fail_since, why):
                                self._history_mode(reason=self._fallback_reason)
                                self._history_fallback = False   # 已在上面切换，别再切一次
                                fail_count, fail_since = 0, 0.0
            finally:
                self._cancel_stall_watch()
                self._cancel_heartbeat_timers()
                self._ws_connected = False     # 连接已断：之后静默=真连不上(红)
                try:
                    if self._ws:
                        self._ws.close()
                except Exception:
                    pass
                self._ws = None
            if self._stop.is_set():
                break
            # 看门狗确认「实时坏了但历史还能用」→ 上面已切历史轮询；这里再兜一次
            if self._history_fallback and not self._stop.is_set():
                self._history_mode(reason=self._fallback_reason)
                self._history_fallback = False
                fail_count, fail_since = 0, 0.0
                continue
            # 只有「连上后稳定跑过 10 秒」才算恢复正常、把退避重回到 2 秒。
            # 以前是一 connect 成功就 backoff=2，于是「连上就被对端关掉」的房间
            # 变成每 2 秒一次的连接风暴（2026-12-10 实测：某个已下播房间
            # 每 2 秒一条 connected，既刷日志又容易被风控）。
            if conn_at and time.time() - conn_at >= 10:
                backoff = 2
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 30)   # 与原版一致：30s 封顶

    def _read_loop(self) -> None:
        ws = self._ws
        while not self._stop.is_set():
            try:
                raw = ws.recv()
            except Exception as e:
                # 以前这里静默 return，断开原因全丢了（诊断不了「连上但 0 条」）。
                # 保留原因给 run() 打印：超时/对端关闭/协议错误要分得清。
                self._last_close_reason = f"{type(e).__name__}: {str(e)[:80]}"
                return
            if raw is None:
                self._last_close_reason = "服务端返回空帧（连接被关闭）"
                return
            if isinstance(raw, str):
                raw = raw.encode("utf-8", "replace")
            recv_ms = int(time.time() * 1000)
            try:
                packets = proto.unpack(raw)
            except Exception:
                continue
            for op, _ver, body in packets:
                if op == proto.OP_HEARTBEAT_REPLY:
                    if len(body) >= 4:
                        self.popularity = struct.unpack(">i", body[:4])[0]
                    # 原版库收到 heartbeat 回包后 refresh 45s 看门狗 + 重排下次心跳。
                    self._arm_heartbeat()
                    continue
                if op != proto.OP_NOTIFY:
                    continue
                try:
                    payload = json.loads(body.decode("utf-8", "replace"))
                except Exception:
                    continue
                cmd = str(payload.get("cmd") or "").split(":")[0]
                # normalize 必须包住：新版消息（INTERACT_WORD_V2 等）要解 protobuf，
                # 单条脏数据抛错会打断读循环 → 触发整条连接重连（表现为「连上就断」）。
                try:
                    ev = proto.normalize(cmd, payload, recv_ms)
                except Exception as e:
                    self.log(f"[{self.room_id}] 消息解析出错 {cmd}: {e}")
                    continue
                if ev:
                    self._last_notify_at = time.time()   # 有真实弹幕/礼物/SC，实时链路活着
                    try:
                        self.on_event(ev, payload)
                    except Exception as e:
                        self.log(f"[{self.room_id}] 事件处理出错: {e}")

    def stop(self) -> None:
        self._stop.set()
        self._stop_keepalive()
        self._cancel_stall_watch()
        self._cancel_heartbeat_timers()
        try:
            if self._ws:
                self._ws.close()
        except Exception:
            pass
