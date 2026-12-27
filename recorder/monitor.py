"""监控主循环：定期刷关注列表 → 查开播 → 给在播房间起录制线程。

开播时间一律用 B 站返回的 live_time（服务器时间，秒），不用本地时钟，
避免本机时钟偏差导致场次时间错位。
"""
import json
import os
import sys
import subprocess
import threading
import time
from datetime import datetime

# 断流后不立刻收尾：60 秒内房间又连上就继续录（同一个 live_key），
# 否则才关闭场次并归档。2026-12-06 23:39 的「只录了 1 分钟」就是缺这层复查。
RECHECK_SEC = 60
RECHECK_REASONS = ("已下播", "已下播（寻播）", "期望状态移除")

from bili_api import BiliApi
from store import Store
from ws_recorder import RoomRecorder

# 扫码登录凭证自动续期（原版 BilibiliAuthApi.ts 同款四个接口）
try:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import bili_login as BILI_LOGIN
except Exception:
    BILI_LOGIN = None
_COOKIE_REFRESH_LAST = 0.0
_LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "monitor.log")
_PROCESS_STARTED_AT = time.time()   # 用于「代码更新但没重启」自检

# 开播历史补拉与实时流可能重叠（同一条弹幕两边都收到）；在这个窗口内按
# (秒级时间, uid, 文本) 去重。60s 足够覆盖补拉 ↔ WS 开始读之间的重叠，
# 又不会把主播稍后重复刷的同一句话误杀。
HISTORY_DEDUP_WINDOW = 60.0


def _pid_alive(pid: int) -> bool:
    """进程是否还活着（Python 3.8 兼容，Windows 用 OpenProcess 零开销判断）。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED
        if not h:
            return False
        # 关键：进程已退出但对象还没释放时 OpenProcess 仍然会成功，
        # 只看句柄会把「刚被杀掉的 pid」当成活的（2026-12-08 就是这样导致
        # 重启录制端被单实例守卫拦住，一直没人录）。必须再看退出码。
        code = ctypes.c_ulong(0)
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259          # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


# 建连顺序（越小越先）：24h 监控 > 优先录制 > 关注 > 补位 > 寻播。
# 与 rule 层 controller.SRC_RANK 的方向相反（那边越大越优先），但语义一致；
# 这里只决定「重启/恢复时先开谁」，名额收敛仍由规则层负责。
_SRC_START_ORDER = {"watch": 0, "priority": 1, "follow": 2, "fill": 3, "discover": 4}


# ---------------------------------------------------------------- 多账号配置
# config.json 的 accounts 字段（可选）：
#   [{"uid": "29182486", "name": "备注", "cookie": "SESSDATA=...", "enabled": true,
#     "max_rooms": 100, "follow_enabled": false}, ...]
# 账号唯一标识是 B 站 UID（从 uid 字段或 cookie 里的 DedeUserID 取），name 只是备注。
# 兼容旧配置：没有 accounts（或为空）时自动退化成单账号（uid 取全局 cookie 的 DedeUserID），
# 行为与改造前一致。每个账号在 monitor 里对应一个独立 BiliApi（scope = uid），节流/熔断互不影响。
import re as _re

_COOKIE_UID_RE = _re.compile(r"(?:^|;\s*)DedeUserID\s*=\s*(\d+)")


def uid_from_cookie(cookie: str) -> str:
    """从 B 站 Cookie 里取 DedeUserID（数字 uid），取不到返回空串。"""
    m = _COOKIE_UID_RE.search(str(cookie or ""))
    return m.group(1) if m else ""


def _norm_accounts(cfg: dict) -> list[dict]:
    """从 config 解析账号列表（保持配置顺序；无账号时回退单账号）。

    每个账号：uid（B 站 UID，唯一）、name（备注）、cookie、enabled、max_rooms（0=不限）、
    follow_enabled（是否把该账号的关注列表当作录制来源）。
    """
    raw = cfg.get("accounts")
    out: list[dict] = []
    seen: set[str] = set()
    if isinstance(raw, list):
        for a in raw:
            if not isinstance(a, dict):
                continue
            ck = str(a.get("cookie") or "").strip()
            uid = str(a.get("uid") or "").strip()
            legacy_id = str(a.get("id") or "").strip()
            if not uid:
                uid = uid_from_cookie(ck) or legacy_id or str(a.get("name") or "").strip()
            if not uid or uid in seen:
                continue
            seen.add(uid)
            try:
                lim = int(a.get("max_rooms", 100) or 100)
            except (TypeError, ValueError):
                lim = 100
            out.append({
                "uid": uid,
                "name": str(a.get("name") or "").strip() or uid,
                "cookie": ck,
                # 旧数据没有 enabled 字段 → 视为启用（除非显式 false）
                "enabled": bool(a.get("enabled", True)),
                "max_rooms": max(0, lim),
                "follow_enabled": bool(a.get("follow_enabled", True)),
                "legacy_id": legacy_id,
            })
    if not out:
        # 旧配置：单账号 = 全局 cookie + 全局 max_rooms
        try:
            lim = int(cfg.get("max_rooms", 100) or 100)
        except (TypeError, ValueError):
            lim = 100
        ck = str(cfg.get("cookie") or "").strip()
        out.append({
            "uid": uid_from_cookie(ck) or "0",
            "name": "主账号",
            "cookie": ck,
            "enabled": True,
            "max_rooms": max(0, lim),
            "follow_enabled": True,
            "legacy_id": "",
        })
    return out


def _account_key(a: dict) -> str:
    return str(a.get("uid") or "0")


def _src_order(st: dict) -> int:
    return _SRC_START_ORDER.get((st or {}).get("source") or "follow", 2)


def ts2str(ms_or_s: int, is_ms: bool = True) -> str:
    return datetime.fromtimestamp(ms_or_s / 1000 if is_ms else ms_or_s).strftime("%m-%d %H:%M:%S")


def _merge_rp_meta(ev: dict, meta: dict) -> None:
    """把红包 START 的份数/条件合并进 NEW 事件：message 追加「 · N人」，extra 补 rp_num/rp_cond 等。"""
    try:
        n = int(meta.get("rp_num") or 0)
        msg = str(ev.get("message") or "红包")
        if n and "·" not in msg:
            ev["message"] = "%s · %d人" % (msg, n)
        ex = ev.get("extra")
        if not isinstance(ex, dict):
            ex = {}
        ex["rp_num"] = n
        for k in ("rp_cond", "rp_join", "rp_danmu", "rp_follow", "rp_guard", "rp_end", "rp_last"):
            if k in meta:
                ex[k] = meta[k]
        ex["rp_type"] = int(ev.get("rp_type") or ex.get("rp_type") or 0)
        ex["rp_type_name"] = ev.get("message") and msg.split(" · ")[0] or ex.get("rp_type_name") or "红包"
        ex["rp_price"] = float(ev.get("price") or ex.get("rp_price") or 0)
        ex["rp_lot"] = int(ev.get("lot_id") or ex.get("rp_lot") or 0)
        ex["rp_cond"] = meta.get("rp_cond") if meta.get("rp_cond") is not None else ex.get("rp_cond", "")
        ev["extra"] = ex
    except Exception:
        pass


class Monitor:
    def __init__(self, config: dict):
        self.cfg = config
        # 多账号：每个账号一个独立的 BiliApi（scope=账号id，节流/熔断互不影响）。
        # 无 accounts 配置时退化成单账号，self.api 即唯一账号的 api（旧行为不变）。
        self._proxy = config.get("proxy", "")
        self._timeout = int(config.get("timeout", 15) or 15)
        self._apiset: dict[str, BiliApi] = {}
        self._accounts: dict[str, dict] = {}
        self._acct_lock = threading.RLock()
        self._room_acct: dict[int, str] = {}      # room_id -> 当前归属账号 id
        self._init_accounts(config)
        self.api = self._primary_api()
        db_path = config.get("db") or os.path.join(
            config.get("recording_dir", "data"), "danmakus_local.sqlite3")
        self.store = Store(db_path)
        self.poll = int(config.get("poll_interval", 60))
        self.follow_ttl = int(config.get("follow_ttl", 1800))
        # 一轮对齐最多开几个房间。重启后要恢复上百个，一次全开会撞鉴权（-352），
        # 但 6 个/15 秒（controller 15 秒才写一次期望状态）又太慢 —— 见 _desired_watcher：
        # 现在每 2 秒就按缓存重新对齐一次，所以 6 个 ≈ 3 个/秒，94 个房间约 30 秒铺满。
        self.reconcile_start_limit = int(config.get("reconcile_start_limit", 6) or 6)
        # 重启恢复：上一次在录的房间快照 + 保护期（这段时间里规则层还没追上，
        # 不按「期望状态里没有」把它们停掉）。见 _load_resume_snapshot()。
        self._resumed: dict[int, dict] = {}
        # 红包人数（份数）关联：NEW 比 START 约早 1 秒到；START 的 awards[].num 才是份数。
        #   _rp_lots[live_key][lot_id] = num          （START 先到的情况）
        #   _rp_pending[live_key][lot_id] = (ev, ts)  （NEW 先到、等 START 来补）
        self._rp_lots: dict[str, dict[int, int]] = {}
        self._rp_pending: dict[str, dict[int, tuple]] = {}
        self._resume_until = 0.0
        # 已归档的事件在录制库里还留一份（归档只打标记）。留几天用于「副本坏了重写」，
        # 超过就从 sqlite 里删掉 —— 否则一天涨 150 MB，见 store.prune_archived_events。
        self.prune_days = int(config.get("prune_days", 5) or 0)
        # 每个房间上次尝试建连的时间：对齐现在每 2 秒跑一次，开不起来的房间
        # （房间不存在 / 无权限）不能每轮都试，给它 10 秒冷却，避免日志和接口被打爆
        self._start_try: dict[int, float] = {}
        # _live 里线程已退出但条目还在的房间：room_id -> 第一次发现的时间
        self._dead_since: dict[int, float] = {}

        # ---- 主动寻播（discover）----
        # 正在录制数 < discover_below 时，从 B 站首页推荐/排行榜找新直播间录制，
        # 补到下限就停（max_rooms 仍是硬上限）。discover_below=0 表示补到 max_rooms。
        # 每类词都是逗号分隔字符串；黑名单命中直接跳过，优先词加分排序。
        self.discover = bool(int(config.get("discover", 0) or 0))
        self.discover_below = int(config.get("discover_below", 0) or 0)
        self.discover_title_kw = self._split_kw(config.get("discover_title_kw"))
        self.discover_black_title_kw = self._split_kw(config.get("discover_black_title_kw"))
        self.discover_black_uname_kw = self._split_kw(config.get("discover_black_uname_kw"))
        # 分区筛选：写分区名（大分区如「娱乐」、子分区如「唱见电台」均可）或分区数字 ID，
        # 逗号分隔。黑名单命中直接跳过；优先分区命中加分。子分区名包含匹配，ID 精确匹配。
        self.discover_areas = self._split_kw(config.get("discover_areas"))
        self.discover_black_areas = self._split_kw(config.get("discover_black_areas"))
        self.discover_black_uids = set()
        for u in self._split_kw(config.get("discover_black_uids")):
            try:
                self.discover_black_uids.add(int(u))
            except ValueError:
                pass
        self.discover_interval = int(config.get("discover_interval", 180))
        self._discover_at = 0.0
        # 网页「拉黑」指令：stop_rooms.jsonl 增量消费（webapp 追加、这里按偏移读）
        # 只处理「本次启动之后」新追加的指令。这个文件是"立刻停止正在录的这个房间"的
        # 一次性指令，不是黑名单；以前从 0 开始重放全部历史，于是历史上点过一次
        # 「停止录制」的房间，每次重启都被永久拒绝开播 —— 用户还会在网页黑名单里
        # 找不到原因（2026-12-10：凉_n / room 1867583105 就这么被挡了）。
        self._stop_off = 0
        _base = os.path.dirname(os.path.abspath(self.store.path))   # 数据目录
        self._base = _base
        # 代码目录：controller.py 与 monitor.py 同级，不在 data/ 里。
        # 之前错误地用 _base 拼 controller.py，导致 worker 永远拉不起控制器
        # （只在控制器异常退出时才暴露，2026-12-06 停录制重启时发现）。
        self._code = os.path.dirname(os.path.abspath(__file__))
        self._stop_file = os.path.join(_base, "stop_rooms.jsonl")
        # 跳过历史指令（见上）：从文件当前结尾开始读。
        try:
            self._stop_off = os.path.getsize(self._stop_file)
        except OSError:
            self._stop_off = 0
        # 已收到「拉黑/停录」指令的 room_id：指令可能早于开播到达（房间还在启动
        # 队列里），_start_room 见到这个集合就拒绝，避免拉黑后又被开起来
        self._black_rooms: set[int] = set()
        # 「手动停止录制」名单（网页写的 no_record.json）：只按 room_id 生效，
        # 重启后仍然有效——否则用户点了停止、重启一次又自己开录，等于没停。
        self._black_log_at: dict[int, float] = {}
        try:
            with open(os.path.join(_base, "no_record.json"), encoding="utf-8") as f:
                _nr = (json.load(f) or {}).get("rooms") or {}
            for _k in _nr:
                if str(_k).isdigit():
                    self._black_rooms.add(int(_k))
        except Exception:
            pass
        # worker 模式：controller 写「期望录哪些」的快照，本进程只负责对齐。
        # 用全量快照而不是增量指令——避免进程重启后重放历史指令把早就下播的房间全开起来。
        self._desired_file = os.path.join(_base, "desired_state.json")
        self._state_file = os.path.join(_base, "recorder_state.json")
        # 寻播翻页游标 + 上轮启动的房间（健康检查用）
        self._rec_page = 0
        self._last_discover_rooms: list[int] = []
        self._seen_rooms: set[int] = set()     # 本次运行已评估过的候选
        self._recorded_rooms: set[int] | None = None
        self._stop = threading.Event()
        self._follow: list[int] = []
        self._follow_at = 0.0
        self._live: dict[int, dict] = {}          # room_id -> 录制状态
        self._missing: dict[int, int] = {}        # room_id -> 连续几轮不在在播列表
        self._pending_stop: dict[int, tuple] = {}  # room_id -> (state, reason) 等复查
        # 单房间收尾锁：下播复查定时器、_stop_room、网页停录可能同时收尾同一个房间，
        # 两路并发写库/归档会撞锁或重复归档；同一房间的 finalize 串行。
        self._stop_locks: dict[int, threading.Lock] = {}
        # 兜底收尾（reap）：上次运行时间 + 本轮已处理过的 live_key
        self._reap_since: float = 0.0
        self._reaped_keys: set[str] = set()
        self._last_event: dict[str, float] = {}    # live_key -> 最后一次收到事件的时间
        # room_id -> 实时/历史弹幕链路状态（由 RoomRecorder.on_state 更新，写进 recorder_state.json）
        self._room_feed: dict[int, dict] = {}
        self._lock = threading.Lock()
        # live_key -> {(秒, uid, 弹幕文本): 写入时间}，只用于开播历史/实时去重
        self._history_seen: dict[str, dict[tuple, float]] = {}
        # close_session 失败（录制库被归档进程锁住）的场次，主循环里慢慢补
        self._pending_close: set[str] = set()
        self._last_close_retry = 0.0
        # 写库失败日志的节流（按 live_key 记上次打印时间）
        self._wfail_log: dict[str, float] = {}
        self.log = self._make_logger()

    # ------------------------------------------------------- 多账号：账号表与 BiliApi
    def _init_accounts(self, cfg: dict) -> None:
        """按配置初始化/更新账号表与每个账号的 BiliApi。

        只在启动/热加载时调用。已存在的账号复用原 BiliApi（保留其节流/熔断状态），
        只有当账号的 cookie 变化时才替换（新 cookie 的熔断签名不同 → 自动清零重来）。
        """
        accts = _norm_accounts(cfg)
        wanted = {_account_key(a): a for a in accts}
        with self._acct_lock:
            old = dict(self._apiset or {})
            new_set: dict[str, BiliApi] = {}
            for aid, a in wanted.items():
                prev = old.get(aid)
                ck = (a.get("cookie") or "").strip()
                if prev is not None and (prev.cookie or "").strip() == ck:
                    new_set[aid] = prev
                    prev.scope = aid
                else:
                    new_set[aid] = BiliApi(cookie=ck, proxy=self._proxy,
                                           timeout=self._timeout, scope=aid)
            self._apiset = new_set
            self._accounts = wanted

    def _acct_ids(self) -> list[str]:
        return list((getattr(self, "_accounts", {}) or {}).keys())

    def _enabled_accts(self) -> list[str]:
        return [aid for aid, a in (getattr(self, "_accounts", {}) or {}).items()
                if a.get("enabled", True)]

    def _acct(self, aid: str | None) -> dict:
        """账号配置（未知 id 返回空 dict）。"""
        if not aid:
            return {}
        return (getattr(self, "_accounts", {}) or {}).get(str(aid)) or {}

    def _acct_label(self, aid: str | None) -> str:
        """账号的展示名（日志用）：名(id)，无账号返回「-」。"""
        aid = str(aid or "").strip()
        if not aid:
            return "-"
        a = (getattr(self, "_accounts", {}) or {}).get(aid) or {}
        nm = str(a.get("name") or "").strip()
        return f"{nm}({aid})" if nm and nm != aid else aid

    def account_snapshot(self) -> dict:
        """多账号状态快照（写进 recorder_state.json，controller / 网页读）。"""
        st = self._acct_stats()
        accts = [dict(a) for a in ((self._accounts or {}).values())]
        return {
            "accounts": accts,
            "stats": {aid: {k: v for k, v in s.items() if k != "rooms"}
                      for aid, s in st.items()},
            "strategy": str((self.cfg or {}).get("account_strategy") or "load"),
        }

    def _acct_api(self, aid: str | None) -> BiliApi | None:
        aid = str(aid or "").strip()
        return (getattr(self, "_apiset", {}) or {}).get(aid) if aid else None

    def _primary_api(self) -> BiliApi:
        """全局主账号的 BiliApi（旧代码里的 self.api）。"""
        for aid in self._enabled_accts():
            api = self._acct_api(aid)
            if api is not None:
                return api
        # 没有任何启用的账号：用一个空 cookie 的默认 api 兜底，旧逻辑照跑
        aid = self._acct_ids()[0] if self._acct_ids() else "0"
        api = self._acct_api(aid)
        if api is None:
            api = BiliApi(cookie=(self.cfg or {}).get("cookie", ""),
                          proxy=self._proxy, timeout=self._timeout, scope=aid)
            self._apiset[aid] = api
        return api

    def _acct_of_room(self, room_id: int) -> str:
        """房间当前归属的账号 id（未分配返回空串）。"""
        with getattr(self, "_acct_lock", threading.RLock()):
            return getattr(self, "_room_acct", {}).get(int(room_id)) or ""

    def _pick_account(self, room_id: int, need_auth: bool = True,
                      ignore_risked: bool = False) -> str:
        """给一个新开的房间选账号：平滑加权 + 容量上限 + 熔断排除。

        规则（尽量确定性，避免同一房间在不同轮次被来回挪）：
          1. 只考虑「启用 + 有 cookie + 未满额」的账号；
          2. 配了 account_strategy="room" 时，按 room_id % n 固定到某个可用账号
             （同一直播间重启后落到同一账号，便于观察/排查）；
          3. 默认 "load"：平滑加权分配（Nginx smooth WRR 风格），让各账号在录数
             大致均衡，同时不会出现某个账号刚开一个就被塞满的抖动；
          4. 用了最久（空闲）的账号优先：cap 剩余越多越优先，其次当前在录越少越优先；
          5. 若所有可用账号都在熔断期，返回空串（本轮不开，等熔断恢复）。
        """
        st = self._acct_stats()
        enabled = self._enabled_accts()
        cands: list[tuple] = []
        for aid in enabled:
            a = self._acct(aid) or {}
            api = self._acct_api(aid)
            if api is None or not (a.get("cookie") or "").strip():
                continue
            s = st.get(aid) or {}
            lim = int(a.get("max_rooms") or 0)
            if lim > 0 and int(s.get("active") or 0) >= lim:
                continue
            if (need_auth and not ignore_risked) and float(
                    getattr(api, "risked", lambda: False)() or 0):
                continue
            # 剩余容量（0 = 不限，当作很大）
            remain = (lim - int(s.get("active") or 0)) if lim > 0 else 10 ** 6
            cands.append((aid, remain, int(s.get("active") or 0)))
        if not cands:
            return ""
        # 策略：默认平滑加权（负载均衡）
        strategy = str((self.cfg or {}).get("account_strategy") or "load").strip().lower()
        if strategy == "room":
            # 固定映射：按 room_id 取模，在候选中找第 k 个可用的（转圈，保证必命中）
            cands.sort(key=lambda x: x[0])
            n = len(cands)
            idx = int(room_id) % n
            for off in range(n):
                aid, remain, _act = cands[(idx + off) % n]
                if remain > 0:
                    return aid
            return cands[idx][0]
        # 已分配过的房间：尽量留在原账号（避免同一房间每轮换号/重连）。
        # 注：已分配账号被删/停用/满额/熔断时不会进候选，这里只做偏好。
        prefer = (self._room_acct or {}).get(int(room_id)) or ""
        # 空位 = 剩余容量；同分按「在录数」升序，再按 id 稳定（账号 id 排序是
        # 确定性兜底，保证多账号轮流开时不会永远只落同一个号）。
        #   例：a1(0/100)、a2(0/100) → 交替；a1 满了只剩 a2 → 全给 a2。
        def _score(x):
            aid, remain, active = x
            lim = int((self._acct(aid) or {}).get("max_rooms") or 0)
            ratio = (active / lim) if lim > 0 else 0.0
            return (aid != prefer, round(ratio, 6), active, -remain, aid)
        cands.sort(key=_score)
        return cands[0][0]

    def _account_risk(self, aid: str) -> dict:
        api = self._acct_api(aid)
        if api is None:
            return {"risk_until": 0.0, "strikes": 0}
        try:
            return api.risk_snapshot()
        except Exception:
            return {"risk_until": 0.0, "strikes": 0}

    def _acct_stats(self) -> dict:
        """每个账号的实时负载快照：{aid: {active, max_rooms, cookie_set, enabled, ...}}。"""
        with getattr(self, "_acct_lock", threading.RLock()):
            limits = {aid: int((a or {}).get("max_rooms") or 0)
                      for aid, a in (getattr(self, "_accounts", {}) or {}).items()}
            counts = {aid: 0 for aid in limits}
            rooms_by = {aid: [] for aid in limits}
            live = getattr(self, "_live", {}) or {}
            for rid, st in live.items():
                aid = st.get("account") or ""
                if aid and aid in counts:
                    counts[aid] += 1
                    rooms_by[aid].append(rid)
                elif aid:
                    # 账号已被删除但仍挂着连接：不丢账，归到未知桶
                    counts.setdefault(aid, 0)
                    counts[aid] += 1
                    rooms_by.setdefault(aid, []).append(rid)
        out = {}
        for aid, a in (getattr(self, "_accounts", {}) or {}).items():
            api = self._acct_api(aid)
            risk = self._account_risk(aid)
            out[aid] = {
                "id": aid,
                "name": a.get("name") or aid,
                "cookie_set": bool((a.get("cookie") or "").strip()),
                "enabled": bool(a.get("enabled", True)),
                "active": counts.get(aid, 0),
                "max_rooms": limits.get(aid, 0),
                "rooms": sorted(rooms_by.get(aid) or []),
                "risk_until": float(risk.get("risk_until") or 0),
                "strikes": int(risk.get("strikes") or 0),
                "risked": bool(api and getattr(api, "risked", lambda: False)()),
            }
        return out

    @staticmethod
    def _make_logger():
        lock = threading.Lock()

        def log(msg: str):
            line = f"[{datetime.now():%H:%M:%S}] {msg}"
            with lock:
                try:
                    print(line, flush=True)
                except UnicodeEncodeError:
                    # cmd 窗口是 GBK 时，主播名里的特殊字符（▶、「」、૮˃̵ ֊ ˂̵ ა）
                    # 会让 print 自己抛异常。这行日志是在 _start_room 里调的，
                    # 一抛就中断整轮 tick，后面的房间全部启动不了 —— 表现为「录制数比实际少」。
                    enc = sys.stdout.encoding or "gbk"
                    print(line.encode(enc, "replace").decode(enc, "replace"), flush=True)
                # 同时落盘：双击 bat 启动时 stdout 只在窗口里，出问题没东西可查。
                try:
                    with open(_LOG_PATH, "a", encoding="utf-8") as f:
                        f.write(line + "\n")
                except Exception:
                    pass
        return log

    # ---------------------------------------------------------------- 名单
    def _uids(self) -> list[int]:
        """关注列表（带缓存）；拉不到就用配置里写死的 uids。"""
        now = time.time()
        if self._follow and now - self._follow_at < self.follow_ttl:
            return self._follow
        try:
            uids = self.api.following_uids()
            if uids:
                self._follow = uids
                self._follow_at = now
                self.log(f"关注列表刷新：{len(uids)} 人")
                return uids
        except Exception as e:
            self.log(f"关注列表拉取失败（用缓存/配置兜底）：{e}")
        if self._follow:
            return self._follow
        return [int(u) for u in (self.cfg.get("uids") or [])]

    # ---------------------------------------------------------------- 录制
    @staticmethod
    def _history_key(ev: dict) -> tuple | None:
        """只对普通弹幕去重；历史接口只返回 type=0，礼物等事件不参与。"""
        if int(ev.get("type") or 0) != 0:
            return None
        ts = int(ev.get("ts") or 0)
        # 历史接口与实时流的 ts 都统一压到秒级再比，避免同一秒的重复弹幕。
        return (ts // 1000, int(ev.get("uid") or 0), ev.get("message") or "")

    def _dedup_history_event(self, live_key: str, ev: dict) -> bool:
        """历史补拉与实时流重叠时返回 True（跳过）；首次出现则登记并放行。"""
        key = self._history_key(ev)
        if key is None:
            return False
        now = time.time()
        with self._lock:
            seen = self._history_seen.setdefault(live_key, {})
            if len(seen) > 200:
                for k, t in [x for x in seen.items()
                             if now - x[1] > HISTORY_DEDUP_WINDOW * 2]:
                    seen.pop(k, None)
            if key in seen and now - seen[key] < HISTORY_DEDUP_WINDOW:
                return True
            seen[key] = now
        return False

    # 单个房间的内存缓冲上限：写库一直失败时（比如归档把库锁住），
    # 事件留在缓冲里重试，超过这个数就**落盘**（不是丢弃），锁一放开自动补写。
    FLUSH_MAX = 3000
    # 落盘缓冲目录：真正扛「锁很久」靠它。内存那 3000 条只够 5 分钟，
    # 今天那种 6 小时的锁，光靠内存还是会丢 —— 所以溢出的写文件，不丢。
    SPILL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "_spill")
    SPILL_MAX_MB = 2048          # 落盘总量上限（约 500 万条），超了才真的丢

    def _spill_path(self, live_key: str) -> str:
        return os.path.join(self.SPILL_DIR, f"{live_key}.jsonl")

    def _spill_append(self, live_key: str, evs: list) -> None:
        """把放不进内存缓冲的事件落到磁盘（append，崩溃也不丢已落盘部分）。"""
        try:
            os.makedirs(self.SPILL_DIR, exist_ok=True)
            with open(self._spill_path(live_key), "a", encoding="utf-8") as f:
                for e in evs:
                    f.write(json.dumps(e, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
        except Exception as e:
            self.log(f"[{live_key}] 落盘缓冲失败（真的会丢）：{e}")

    def _spill_drain(self, live_key: str, limit: int = 2000) -> None:
        """写库恢复正常后，把落盘的事件补回去。"""
        p = self._spill_path(live_key)
        if not os.path.exists(p):
            return
        rows = []
        try:
            # 只解析前 limit 行：文件可能有几十万行，全解析会把 flush 拖死
            with open(p, encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    rows.append(json.loads(line))
                    if len(rows) >= limit:
                        break
        except Exception:
            return
        if not rows:
            try:
                os.remove(p)
            except OSError:
                pass
            return
        try:
            self.store.add_events(live_key, rows)     # 库内有指纹去重，重复写不会翻倍
        except Exception:
            return                                     # 还锁着，下轮再试
        # 已补的部分从文件里去掉
        left = 0
        try:
            with open(p, encoding="utf-8") as f:
                rest = [line for line in f if line.strip()][limit:]
            if rest:
                with open(p, "w", encoding="utf-8") as f:
                    f.writelines(rest)
                left = len(rest)
            else:
                os.remove(p)
        except Exception:
            pass
        self.log(f"[{live_key}] 补写落盘事件 {len(rows)} 条" + (f"（还剩 {left}）" if left else ""))

    def _write_batch(self, live_key: str, buf: list) -> bool:
        """把 buf 里的事件写库；失败就放回队头，装不下就落盘，绝不整批丢。

        以前失败了就整批丢：2026-12-09 录制库被归档进程锁死 6 小时，这期间
        每个房间都是「等 30 秒 → database is locked → 批次丢弃」，6 小时的弹幕
        就这么没了。现在分三层：内存缓冲（5 分钟）→ 落盘 jsonl（磁盘有多大扛多久）
        → 真超过 SPILL_MAX_MB 才丢，并明确打日志。
        """
        # 先补之前落盘的（顺序更早），补成功再说新的
        self._spill_drain(live_key)
        with self._lock:
            batch, buf[:] = buf[:], []
        if not batch:
            return True
        try:
            self.store.add_events(live_key, batch)
            return True
        except Exception as e:
            overflow = 0
            with self._lock:
                buf[0:0] = batch                 # 放回队头，保持时间顺序
                overflow = len(buf) - self.FLUSH_MAX
                if overflow > 0:
                    spill = buf[:overflow]
                    del buf[:overflow]
                else:
                    spill = []
            if spill:
                total = 0
                try:
                    for name in os.listdir(self.SPILL_DIR):
                        total += os.path.getsize(os.path.join(self.SPILL_DIR, name))
                except OSError:
                    total = 0
                if total > self.SPILL_MAX_MB * 1024 * 1024:
                    self.log(f"[{live_key}] 落盘缓冲超 {self.SPILL_MAX_MB}MB，丢弃 {len(spill)} 条（请尽快查录播库为何被锁）")
                else:
                    self._spill_append(live_key, spill)
            now = time.time()
            if now - self._wfail_log.get(live_key, 0) > 60:
                self._wfail_log[live_key] = now
                self.log(f"[{live_key}] 写库失败（{e}），{len(batch)} 条留在内存"
                         + (f"，{len(spill)} 条已落盘" if spill else "") + "，稍后重试")
            return False

    def _on_rec_state(self, state: str, room_id: int = 0, **kw) -> None:
        """接收 RoomRecorder 的链路状态，供 recorder_state.json / 网页展示。

        realtime     绿  实时弹幕正常
        connecting   灰  排队/重连中（monitor._start_room 初始上报）
        silent       蓝  连上但历史也没新弹幕 = 真安静房间（不算错误）
        fake_silent  黄  连着 WS 但实时静默、历史在出新弹幕 = 伪安静
        history      红  真连不上（鉴权失败/风控/连续失败），靠历史弹幕续命
        disconnected 连接断开（短暂重连中）
        """
        note = str(kw.get("reason") or "")
        if state == "connected":
            state, note = "realtime", ""
        elif state == "history_pending":
            state = "pending"
        elif state == "silent":
            note = note or "连上弹幕服务器但实时静默，历史接口也无新弹幕（安静直播间）"
        elif state == "fake_silent":
            note = note or "连着弹幕服务器，但实时弹幕几乎没更新，历史弹幕反而在更新"
        elif state == "history":
            note = note or "实时弹幕连不上，正靠历史弹幕续命"
        with self._lock:
            self._room_feed[int(room_id)] = {
                "state": state, "note": note, "at": time.time(),
            }

    def _on_event(self, live_key: str, buf: list, ev: dict, _raw) -> None:
        # 只把「内容事件」（弹幕/礼物/舰长/SC/表情）记成"还在出数据"。
        # 进场（type=4）不算：主播下播后观众还会陆续进来，B站也继续推进场消息，
        # 以前把它算进去 → 下播复查要求"60 秒静默"永远不成立 → 房间一直挂着录
        # （2026-12-10：王稀饭- 那场最后 8 条全是进场，多录了两个多小时）。
        # 历史补拉（source=history）也不算：下播后/风控房每 30s 补拉都会回放旧弹幕，
        # 若刷新 _last_event → 下播复查永远「仍在出数据」→ 房间停不掉、寻播无限补位
        # （2026-12-19：actual 堆到 180，每轮计划停止 70 个又反复补 3 个）。
        src = str(_raw.get("source") or "") if isinstance(_raw, dict) else ""
        if int(ev.get("type") or 0) != 4 and src != "history":
            self._last_event[live_key] = time.time()
        if self._dedup_history_event(live_key, ev):
            return
        # ---- 红包（type=14）：NEW 与 START 合并出「份数（人数）」 ----
        # START 带 awards[].num = 红包份数（实测 2元/20人 -> num=20），单独不写库；
        # NEW 先到（约早 1 秒），等 START 到了给 message 补上「 · N人」。
        if int(ev.get("type") or 0) == 14:
            try:
                _lot = int(ev.get("lot_id") or 0)
                if ev.get("_rp_start"):
                    _n = int(ev.get("rp_num") or 0)
                    if _lot and _n:
                        _meta = {"rp_num": _n, "rp_cond": ev.get("rp_cond") or "",
                                 "rp_join": int(ev.get("rp_join") or 0),
                                 "rp_danmu": ev.get("rp_danmu") or "",
                                 "rp_follow": int(ev.get("rp_follow") or 0),
                                 "rp_guard": int(ev.get("rp_guard") or 0),
                                 "rp_end": int(ev.get("rp_end") or 0),
                                 "rp_last": int(ev.get("rp_last") or 0)}
                        with self._lock:
                            self._rp_lots.setdefault(live_key, {})[_lot] = _meta
                            _pend = self._rp_pending.get(live_key) or {}
                            _wait = _pend.pop(_lot, None)
                        if _wait and _wait[0]:
                            _ev0 = _wait[0]
                            _merge_rp_meta(_ev0, _meta)
                            buf.append(_ev0)
                    return
                # NEW：看 START 是否已到（START 先到的情况），已到就直接补；没到就存 pending 等 3 秒
                _meta = None
                with self._lock:
                    _meta = (self._rp_lots.get(live_key) or {}).get(_lot)
                if isinstance(_meta, dict):
                    _merge_rp_meta(ev, _meta)
                else:
                    with self._lock:
                        self._rp_pending.setdefault(live_key, {})[_lot or id(ev)] = (ev, time.time())
                    return
            except Exception:
                pass
        buf.append(ev)
        # 表情：积累「名 ↔ 图床地址」字典（归档数据的 [URL] 靠它还原成 [名称]）
        if ev.get("type") == 0 and ev.get("emoji") and ev.get("emoji_name"):
            self.store.add_emoticon(ev["emoji_name"], ev["emoji"])
        # 礼物单独进 gift_records（带盲盒标记：价值 vs 实付），用于主播流水/盲盒盈亏
        if ev.get("type") == 1 and "gift_value_coin" in ev:
            try:
                room_id = int(str(live_key).split("_")[0]) if "_" in str(live_key) else 0
                self.store.add_gifts(live_key, room_id, [ev])
            except Exception as e:
                self.log(f"[{live_key}] 礼物明细写库失败: {e}")
        if len(buf) >= 50:                       # 攒批写，减少 IO
            self._write_batch(live_key, buf)

    def _flush_loop(self, live_key: str, buf: list) -> None:
        while not self._stop.is_set():
            self._stop.wait(5)
            # 红包 NEW 等 START 超过 3 秒还没来 → 按原样（无份数）写出
            try:
                _now = time.time()
                _rel = []
                with self._lock:
                    _pend = self._rp_pending.get(live_key) or {}
                    for _k in [k for k, (e0, t0) in _pend.items() if _now - float(t0 or 0) >= 3.0]:
                        _rel.append(_pend.pop(_k)[0])
                if _rel:
                    buf.extend(_rel)
            except Exception:
                pass
            with self._lock:
                if not buf:
                    continue
            self._write_batch(live_key, buf)

    @staticmethod
    def _split_kw(v) -> list[str]:
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        return [x.strip() for x in str(v or "").replace("，", ",").split(",") if x.strip()]

    def _recorded(self) -> set[int]:
        if self._recorded_rooms is None:
            try:
                self._recorded_rooms = self.store.recorded_room_ids()
            except Exception:
                self._recorded_rooms = set()
        return self._recorded_rooms

    def _idle_rooms(self) -> set[int]:
        """因「闲置断开」被停过的房间（controller 写在 discover_seen.json 的 idle 表）。"""
        try:
            import json as _json
            p = os.path.join(os.path.dirname(self._desired_file), "discover_seen.json")
            with open(p, encoding="utf-8") as f:
                return {int(k) for k in (_json.load(f).get("idle") or {})}
        except Exception:
            return set()

    def _stop_watcher(self) -> None:
        """监听网页「拉黑」指令：立即停止对应房间并把 uid 记入寻播黑名单。

        webapp 往 stop_rooms.jsonl 追加一行 JSON，这里按字节偏移增量消费，
        2 秒轮询一次。重启后偏移归零会重放旧指令——此时 _live 是空的，
        顶多把 uid 再记一遍黑名单，无害。
        """
        while not self._stop.wait(2):
            try:
                if not os.path.exists(self._stop_file):
                    continue
                size = os.path.getsize(self._stop_file)
                if size < self._stop_off:          # 文件被清空/重建
                    self._stop_off = 0
                if size == self._stop_off:
                    continue
                with open(self._stop_file, "r", encoding="utf-8") as f:
                    f.seek(self._stop_off)
                    data = f.read()
                    self._stop_off = f.tell()
                for line in data.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        cmd = json.loads(line)
                    except Exception:
                        continue
                    try:
                        rid = int(cmd.get("room_id") or 0)
                    except (TypeError, ValueError):
                        rid = 0
                    if cmd.get("exclude") and rid:
                        # 手动停止录制：加入本次运行的拒绝名单（网页已写 no_record.json，
                        # 重启后这里会重新读回来）+ 停掉正在录的这场（会归档）。
                        self._black_rooms.add(rid)
                        if rid in self._live:
                            self.log(f"[停录] 手动停止 room {rid}"
                                     f"（{cmd.get('reason') or '手动停止'}）")
                            try:
                                self._stop_room(rid, str(cmd.get("reason") or "手动停止"))
                            except Exception as e:
                                self.log(f"[停录] room {rid} 停止失败：{e}")
                        else:
                            self.log(f"[停录] room {rid} 当前没在录，已加入不录制名单")
                        continue
                    if cmd.get("reconnect") and rid:
                        # 手动重连：只换连接，不动场次（不能走 _stop_room，那会 close_session
                        # 把一场拆成两段）。重连时带 seed_history，先补一段历史弹幕。
                        # account 非空 = 网页「切换录制账号」：强制用指定账号重连（_start_room
                        # 会校验该账号可用；无效则自动回退）。
                        want_acct = str(cmd.get("account") or "").strip()
                        self.log(f"[重连] 网页指令：room {rid} 断开旧连接并重新建立"
                                 + (f"（切账号 {want_acct}）" if want_acct else "（补历史）"))
                        try:
                            self._reconnect_room(rid, account=want_acct)
                        except Exception as e:
                            self.log(f"[重连] room {rid} 失败：{type(e).__name__}: {e}")
                        continue
                    if cmd.get("clear"):
                        # 解除：把房间/uid 从本次运行的临时拒绝名单里摘掉。
                        # 网页「解除停录」写这条；不用重启录制端。
                        if rid:
                            self._black_rooms.discard(rid)
                        try:
                            _u = int(cmd.get("uid") or 0)
                        except (TypeError, ValueError):
                            _u = 0
                        if _u:
                            self.discover_black_uids.discard(_u)
                        self.log(f"[拉黑] 网页指令：解除 room {rid or '-'}"
                                 f" / uid {_u or '-'} 的停录限制")
                        continue
                    try:
                        uid = int(cmd.get("uid") or 0)
                    except (TypeError, ValueError):
                        uid = 0
                    if uid:
                        self.discover_black_uids.add(uid)
                    try:
                        rid = int(cmd.get("room_id") or 0)
                    except (TypeError, ValueError):
                        rid = 0
                    if rid:
                        # 记下来：即使此刻还没开起来（在 worker 启动队列里），
                        # _start_room 看到它也会拒绝，避免「拉黑后又开一轮」
                        self._black_rooms.add(rid)
                    if rid and rid in self._live:
                        reason = str(cmd.get("reason") or "已拉黑")
                        self.log(f"[拉黑] 网页指令：停止录制 room {rid}（{reason}）")
                        try:
                            self._stop_room(rid, reason)
                        except Exception as e:
                            self.log(f"[拉黑] 停止 room {rid} 失败: {e}")
            except Exception as e:
                self.log(f"[拉黑] 指令处理出错: {e}")

    # ================================================ worker 模式（规则在 controller）
    # 本进程不拉在播列表、不做下播判定、不管容量：只「连接 + 对齐期望状态」。
    # 收益：改规则（下播判定 / 寻播 / 容量）只重启 controller，WS 连接一条都不断。
    def _read_desired(self) -> dict | None:
        """读 controller 的期望状态快照；超过 120 秒视为过期（controller 挂了）。"""
        try:
            with open(self._desired_file, encoding="utf-8") as f:
                d = json.load(f)
            if time.time() - float(d.get("at") or 0) > 120:
                return None
            return d
        except Exception:
            return None

    def _reconcile(self, desired: dict) -> None:
        """实际录制集合对齐到期望集合：多的停、少的开。幂等，可反复调用。

        开房间限速：一轮最多开 reconcile_start_limit 个。重启后要恢复几十个场次，
        一次全开会让 B 站鉴权撞 -352（表现为「连上就断、0 条、无限重连」）。
        """
        want: dict[int, dict] = {}
        for r in desired.get("rooms") or []:
            try:
                rid = int(r.get("room_id") or 0)
            except (TypeError, ValueError):
                continue
            if rid > 0:
                want[rid] = r
        reasons = desired.get("stopped") or {}
        with self._lock:
            have = set(self._live)
        grace = time.time() < self._resume_until
        for rid in sorted(have - set(want)):
            if grace and rid in self._resumed:
                # 恢复保护期：这条是刚从快照接回来的，规则层还没把期望列表补齐
                continue
            try:
                self._stop_room(rid, str(reasons.get(str(rid)) or "期望状态移除"))
            except Exception as e:
                self.log(f"[{rid}] 对齐停止失败: {e}")
        limit = int(getattr(self, "reconcile_start_limit", 6) or 6)
        started = 0
        # 关注/常驻监控**绝对优先**建连：每轮只开 limit 个，如果按 desired 列表顺序
        # 走，寻播房可能排到关注房前面（尤其 controller 刚重启、两边快照不一致时）。
        # 这里显式排序，不依赖上游的列表顺序。
        ordered = sorted(want.items(), key=lambda kv: _src_order(kv[1]))
        for rid, info in ordered:
            if rid in have:
                # 常驻监控：离线长连接场次 ↔ 正式开播场次 的 server_start 相差很远，
                # 必须停旧连接、按新场次重开（否则开播后还挂在「未开播」那条记录上）。
                st = self._live.get(rid) or {}
                if (st.get("source") == "watch" or info.get("source") == "watch"):
                    old = int(st.get("server_start") or 0)
                    new = int(info.get("server_start") or 0)
                    # 「正式直播 → 未开播占位」不切场次：连接保持不动，
                    # 期间收到的弹幕接在同一场后面（store.open_session 会接回去）。
                    # 以前这里只要时间差 >300 秒就停旧连接重开，会把一场直播拆成好几条。
                    if new and new % 86400 == 0 and old and old % 86400 != 0:
                        continue
                    if old and new and abs(old - new) > 300:
                        self.log(f"[{rid}] 监控目标开播/下播切换场次：{old} → {new}")
                        self._stop_room(rid, "切换监控场次")
                        with self._lock:
                            have.discard(rid)
                    else:
                        continue
                else:
                    continue
            if started >= limit:
                break
            last_try = self._start_try.get(rid) or 0
            if time.time() - last_try < 10:      # 刚试过，10 秒内不再试
                continue
            self._start_try[rid] = time.time()
            try:
                self._start_room(info)
                started += 1
            except Exception as e:
                self.log(f"[{rid}] 对齐启动失败: {e}")

    RESUME_MAX_AGE = 30 * 60      # 快照超过这么久就不自动接回（多半早下播了）

    def _load_resume_snapshot(self) -> dict:
        """读上一次的在录快照（recorder_state.json），用来在重启后立刻接回。

        为什么需要：worker 起来时 `_live` 是空的，只能等 controller 把期望状态补齐；
        这段时间页面上就是「0 个在录」，要几十秒到几分钟才回满
        （2026-12-10 22:01 那次重启，尾巴上的房间空了 3 分半）。
        快照里的 `live_key` / `server_start` 都是原值，`open_session` 会接回同一条
        场次记录，不会把一场直播拆成两段。
        """
        try:
            with open(self._state_file, encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            return {}
        try:
            at = float(d.get("at") or 0)
        except (TypeError, ValueError):
            at = 0
        if not at or time.time() - at > self.RESUME_MAX_AGE:
            return {}
        out: dict[int, dict] = {}
        for r in d.get("rooms") or []:
            try:
                rid = int(r.get("room_id") or 0)
            except (TypeError, ValueError):
                continue
            if rid > 0:
                out[rid] = dict(r, source=r.get("source") or "follow")
        return out

    def _resume_from_snapshot(self, rooms: dict) -> None:
        """按快照把房间逐个接回来，不等规则层。

        间隔 0.15 秒：太快会把弹幕鉴权打进 -352（2026-12-09 的教训：68 个房间
        连续查接口，结果全局熔断半小时）。`_start_room` 本身只是建线程、不阻塞，
        所以 100 多个房间二十来秒能铺完。
        """
        order = sorted(rooms.items(), key=lambda kv: _src_order(kv[1]))
        ok = 0
        for rid, info in order:
            if self._stop.is_set():
                break
            try:
                self._start_room(info)
                ok += 1
            except Exception as e:
                self.log(f"[恢复] room {rid} 接回失败：{e}")
            self._stop.wait(0.15)
        self.log(f"[恢复] 按上次快照接回 {ok}/{len(rooms)} 个房间（不等规则层）")

    def _desired_watcher(self) -> None:
        """对齐实际录制集合到期望集合。

        controller 每 15 秒才写一次 desired_state，而 `_reconcile` 一轮最多开
        `reconcile_start_limit` 个房间。以前只有 mtime 变了才对齐，等于「6 个/15 秒」，
        重启后 90 多个房间要 4 分钟才铺满，页面上就是 0 → 6 → 12 慢慢加。
        现在文件没变也每 2 秒按缓存再对齐一次（未开够就继续开），约 3 个/秒，
        90 个房间半分钟铺满；文件变了就重读。
        """
        last = 0.0
        cached = None
        while not self._stop.wait(2):
            try:
                mt = os.path.getmtime(self._desired_file)
            except OSError:
                continue
            if mt != last:
                last = mt
                d = self._read_desired()
                if d:
                    cached = d
            if cached:
                self._reconcile(cached)

    def _heartbeat_loop(self) -> None:
        """每 5 秒把「实际在录什么」写成快照，controller 靠它算差集。"""
        while not self._stop.wait(5):
            try:
                with self._lock:
                    rooms = [{
                        "room_id": rid,
                        "live_key": st.get("live_key"),
                        "uid": st.get("uid") or 0,
                        "uname": st.get("uname") or "",
                        "title": st.get("title") or "",
                        "source": st.get("source") or "follow",
                        "server_start": st.get("server_start") or 0,
                        "since": st.get("since") or 0,
                        # 分区：controller 用它把「已在录的寻播房」原样回写成期望状态
                        "area": st.get("area") or "",
                        # 最后一次收到事件的时间：controller 判「已下播」时参考它。
                        # B站的「关注在播」列表不可靠（官方号、刚开播、分页漏），
                        # 只看列表会把还在出数据的房间每 60 秒判一次下播，
                        # 白折腾一轮复查（2026-12-09 的「异环」官方直播就是这样）。
                        "last_event": self._last_event.get(rid) or 0,
                        # 多账号：本房间当前使用的账号 id（网页/规则层展示与调度用）
                        "account": st.get("account") or "",
                        # 实时/历史弹幕链路状态（网页据此显式报错，不再静默断档）
                        "feed_state": (self._room_feed.get(rid) or {}).get("state") or "realtime",
                        "feed_note": (self._room_feed.get(rid) or {}).get("note") or "",
                        "feed_at": (self._room_feed.get(rid) or {}).get("at") or 0,
                    } for rid, st in self._live.items()]
                try:
                    acct_snap = self.account_snapshot()
                except Exception:
                    acct_snap = {}
                snap = {"pid": os.getpid(), "role": "worker",
                        "at": time.time(), "rooms": rooms, **acct_snap}
                tmp = self._state_file + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(snap, f, ensure_ascii=False)
                os.replace(tmp, self._state_file)
            except Exception:
                pass

    # ------------------------------------------------------- controller 守护
    def _controller_guard_loop(self) -> None:
        """守护 controller：规则进程被关掉/崩掉就自动拉起。

        拆分后 controller 是单点。它的窗口被误关时，worker 连接一条都不会断，
        但寻播、下播判定、容量全部静默停摆；desired 超过 120 秒还会被判过期，
        连「对齐」也停 —— 表面在录，实际已经不再接新房间、也不再收僵尸。
        这种「安静地坏掉」最难发现，所以让 worker 兜住它。

        改规则的正确姿势随之变成：直接 kill 掉 controller，这里会用刚改的代码
        重新起一个，WS 连接不受影响（控制器重启不碰 monitor 进程）。

        拉起前先做语法编译检查：controller.py 改坏了就别拉起来把房间全停掉。
        """
        ctrl = os.path.join(self._code, "controller.py")
        pid_file = os.path.join(self._base, "controller.pid")
        backoff = 15.0
        last_spawn = 0.0
        warned_bad = 0.0
        while not self._stop.wait(10):
            pid = 0
            try:
                with open(pid_file, encoding="utf-8") as f:
                    pid = int((f.read() or "0").strip() or 0)
            except Exception:
                pid = 0
            if _pid_alive(pid):
                backoff = 15.0
                continue
            if time.time() - last_spawn < backoff:
                continue
            # 语法/缩进错误：拉起必然秒退，别刷屏，10 分钟提醒一次
            try:
                with open(ctrl, encoding="utf-8") as f:
                    compile(f.read(), ctrl, "exec")
            except SyntaxError as e:
                if time.time() - warned_bad > 600:
                    warned_bad = time.time()
                    self.log("[守护] controller.py 有语法错误（第 %s 行 %s），不拉起；"
                             "录制维持现状但规则已停" % (e.lineno, e.msg))
                last_spawn = time.time()
                continue
            except OSError as e:
                self.log("[守护] 读不到 controller.py: %s" % e)
                last_spawn = time.time()
                continue
            # 拉起前把「确认已死」的 pidfile 清掉：新实例启动时会读它做单实例检查，
            # 若 pid 文件里是个刚被杀的旧 pid（OpenProcess 还短暂能查到 / STILL_ACTIVE 竞态），
            # 新实例会误判「已有 controller 在运行」而立刻 exit(0) → 守护 12 秒后报
            #「新实例没活过 12 秒」，规则层一直拉不起来（2026-12-27 重启时连续 3 次）。
            try:
                if pid and not _pid_alive(pid):
                    with open(pid_file, "w", encoding="utf-8") as _pf:
                        _pf.write("0")
            except Exception:
                pass
            try:
                flags = 0
                if os.name == "nt":
                    # DETACHED 只保证不随父进程退出，不负责隐藏窗口；
                    # 缺 CREATE_NO_WINDOW 时每次拉起都会闪一个黑色控制台。
                    flags = (0x00000008   # DETACHED_PROCESS
                             | 0x00000200  # CREATE_NEW_PROCESS_GROUP
                             | 0x08000000)  # CREATE_NO_WINDOW
                subprocess.Popen(
                    [sys.executable, "-u", ctrl], cwd=self._code,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True,
                )
            except Exception as e:
                self.log("[守护] 拉起 controller 失败: %s" % e)
                last_spawn = time.time()
                backoff = min(backoff * 2, 300.0)
                continue
            last_spawn = time.time()
            self.log("[守护] controller 不在（pid %s），已拉起新实例" % (pid or "无"))
            self._stop.wait(12)
            ok = 0
            try:
                with open(pid_file, encoding="utf-8") as f:
                    ok = int((f.read() or "0").strip() or 0)
            except Exception:
                ok = 0
            if _pid_alive(ok):
                backoff = 15.0
            else:
                backoff = min(backoff * 2, 300.0)
                self.log("[守护] 新实例没活过 12 秒，%d 秒后重试（规则暂停中）"
                         % int(backoff))

    @staticmethod
    def _area_hit(areas: list[str], c: dict) -> bool:
        """候选房间的分区是否命中名单（分区名包含匹配 / 数字 ID 精确匹配）。"""
        names = f"{c.get('parent_area_name') or ''} {c.get('area_name') or ''}"
        ids = {str(c.get('parent_area_id') or 0), str(c.get('area_id') or 0)}
        for w in areas:
            if w in names or (w.isdigit() and w in ids):
                return True
        return False

    def _enforce_capacity(self, max_rooms: int) -> None:
        if time.time() < self._resume_until:
            return                        # 恢复保护期内不按上限收敛
        """超过并发上限就收敛：优先停最晚开始的寻播房，其次停最晚开始的关注房。

        B 站对同账号的并发弹幕连接有上限，超出的会被静默踢掉（连上就断、0 条、
        无限重连）。到上限后主动收手，比被对方踢更稳。

        多账号：逐账号检查各自上限（accounts[i].max_rooms）；全部账号合计再超
        全局 max_rooms（>0 时）也收敛。单账号模式下与改造前一致。
        """
        with self._lock:
            live_snapshot = {rid: dict(st) for rid, st in self._live.items()}
        # 1) 按账号收敛：某个账号超了自己的 max_rooms → 先停它的寻播房、再停关注房
        by_acct: dict[str, list[int]] = {}
        for rid, st in live_snapshot.items():
            by_acct.setdefault(st.get("account") or "", []).append(rid)
        stopped_any = 0
        for aid, rids in by_acct.items():
            if not aid:
                continue
            a = self._acct(aid)
            lim = int((a or {}).get("max_rooms") or 0)
            if lim <= 0 or len(rids) <= lim:
                continue
            over = len(rids) - lim
            cands = sorted(((live_snapshot[r].get("since") or 0, r,
                             live_snapshot[r].get("source") or "follow") for r in rids),
                           reverse=True)
            stopped = 0
            for _since, rid, src in cands:
                if stopped >= over:
                    break
                if src != "discover" or rid not in live_snapshot:
                    continue
                try:
                    self._stop_room(rid, "超出账号并发上限（寻播）")
                    stopped += 1
                    stopped_any += 1
                except Exception as e:
                    self.log(f"[{rid}] 收敛录制出错: {e}")
                live_snapshot.pop(rid, None)
            for _since, rid, src in cands:
                if stopped >= over:
                    break
                if rid not in live_snapshot:
                    continue
                try:
                    self._stop_room(rid, "超出账号并发上限")
                    stopped += 1
                    stopped_any += 1
                except Exception as e:
                    self.log(f"[{rid}] 收敛录制出错: {e}")
                live_snapshot.pop(rid, None)
            if stopped:
                self.log(f"[上限] 账号 {self._acct_label(aid)} 并发 {len(rids)} 超过 {lim}，"
                         f"已收敛停止 {stopped} 个场次")
        # 2) 全局上限（兼容旧 max_rooms / 用户想设总闸；0 = 不限）
        if max_rooms > 0:
            with self._lock:
                total = len(self._live)
            if total > max_rooms:
                over = total - max_rooms
                with self._lock:
                    cands = sorted(((st.get("since") or 0, rid, st.get("source") or "follow")
                                    for rid, st in self._live.items()), reverse=True)
                stopped = 0
                for _since, rid, src in cands:
                    if stopped >= over:
                        break
                    if src != "discover" or rid not in self._live:
                        continue
                    try:
                        self._stop_room(rid, "超出并发上限（寻播）")
                        stopped += 1
                    except Exception as e:
                        self.log(f"[{rid}] 收敛录制出错: {e}")
                for _since, rid, src in cands:
                    if stopped >= over:
                        break
                    if rid not in self._live:
                        continue
                    try:
                        self._stop_room(rid, "超出并发上限")
                        stopped += 1
                    except Exception as e:
                        self.log(f"[{rid}] 收敛录制出错: {e}")
                if stopped:
                    self.log(f"[上限] 并发 {total} 超过 {max_rooms}，已收敛停止 {stopped} 个场次")

    def _maybe_reload_cfg(self) -> None:
        """配置文件变了就热加载（改 max_rooms / 寻播参数不用重启录制端）。"""
        path = getattr(self, "cfg_path", "")
        if not path or not os.path.exists(path):
            return
        try:
            mt = os.path.getmtime(path)
            if mt == getattr(self, "_cfg_mtime", 0):
                return
            self._cfg_mtime = mt
            cfg = json.load(open(path, encoding="utf-8"))
            self.cfg = cfg
            self.discover = int(cfg.get("discover", 1) or 0) == 1
            self.discover_below = int(cfg.get("discover_below", 0) or 0)
            for k in ("discover_title_kw", "discover_black_title_kw",
                      "discover_black_uname_kw",
                      "discover_areas", "discover_black_areas"):
                setattr(self, k, self._split_kw(cfg.get(k)))
            self.discover_black_uids = set(
                int(x) for x in self._split_kw(cfg.get("discover_black_uids")))
            self.discover_interval = int(cfg.get("discover_interval", 180))
            # cookie 也要跟着热加载：网页扫码后会把新 cookie 写进 config.json，
            # 之前只加载了规则参数，导致扫完码还得重启录制端（表现为连续
            # 「连接弹幕服务器失败 / 认证被拒」，2026-12-06 踩过）。
            # 多账号：accounts 列表有变化 → 重建账号表（已有连接不挪动，新开房用新表），
            # 没有 accounts 的旧配置 → 兼容单账号 cookie 热加载。
            try:
                new_accts = _norm_accounts(cfg)
                if self._accounts_changed(new_accts):
                    # 哪些账号被删/停用了？它们身上还挂着的连接要尽快挪走（不然
                    # 旧 cookie 失效后一直重连失败）。逐个重连 = 换账号接到同一场。
                    dropped = set(self._accounts or {}) - set(self._enabled_accts_new(new_accts))
                    self._init_accounts(cfg)
                    self.api = self._primary_api()
                    if dropped and hasattr(self, "_rebalance_dropped"):
                        try:
                            self._rebalance_dropped(dropped)
                        except Exception as e:
                            self.log(f"[配置] 账号迁移失败: {e}")
                    self.log(f"[配置] 账号表已更新，共 {len(self._accounts)} 个账号"
                             f"（{', '.join(self._acct_ids() or ['无'])}），新开连接立即生效")
            except Exception as e:
                self.log(f"[配置] 账号表热加载失败: {e}")
            npx = str(cfg.get("proxy") or "").strip()
            if npx != (self._proxy or ""):
                self._proxy = npx
                for _a in (self._apiset or {}).values():
                    try:
                        _a._opener = _a._make_opener(npx)
                    except Exception:
                        pass
            if not cfg.get("accounts"):
                try:
                    self._timeout = int(cfg.get("timeout", self._timeout) or self._timeout)
                except (TypeError, ValueError):
                    pass
                new_ck = (cfg.get("cookie") or "").strip()
                if new_ck and new_ck != (getattr(self.api, "cookie", "") or ""):
                    self.api.cookie = new_ck
                    self.log("[配置] Cookie 已更新，本进程立即生效")
            self.log(f"[配置] 热加载完成：max_rooms={cfg.get('max_rooms')} "
                     f"discover={cfg.get('discover')} discover_below={self.discover_below}")
        except Exception as e:
            self.log(f"[配置] 热加载失败: {e}")

    def _enabled_accts_new(self, new_accts: list[dict]) -> list[str]:
        return [str(a.get("uid") or "") for a in (new_accts or [])
                if a.get("enabled", True) and str(a.get("uid") or "").strip()]

    def _rebalance_dropped(self, dropped: set[str]) -> None:
        """账号被删/停用后，把它名下的连接逐个重连到别的账号（同一场次）。

        用 _reconnect_room：摘掉旧记录、停旧线程、按原 server_start 重开——
        open_session 会接回同一条 recording 记录，弹幕不断、不拆场。节流由
        monitor 自己控制（一次最多挪 1 个，避免一波同时重连），下一轮对齐再挪下一个。
        """
        with self._lock:
            rooms = [(rid, st) for rid, st in self._live.items()
                     if (st.get("account") or "") in dropped]
        if not rooms:
            return
        moved = 0
        for rid, _st in rooms:
            if moved >= 1:
                break
            # 交给 _reconnect_room：摘旧连接、按原 server_start 重开，open_session
            # 接回同一条场次记录（不拆场、不丢弹幕），新账号由 _start_room 重新选。
            # 平滑迁移：先确认别的账号还有空位（不把连接硬塞进已满的账号）。
            need = 1 if _st.get("source") in ("watch", "priority", "follow") else 0
            if need and not self._any_account_free():
                continue
            try:
                self._reconnect_room(rid)
                moved += 1
                self.log(f"[账号] room {rid} 原账号已删除/停用，重连到新账号")
            except Exception as e:
                self.log(f"[账号] room {rid} 迁移重连失败: {e}")
        if moved:
            self.log(f"[账号] 本轮迁移 {moved} 个房间（其余等待下一轮）")

    def _any_account_free(self) -> bool:
        """是否还有可用账号能接新连接（未满额、启用、有 cookie、未熔断）。"""
        with self._lock:
            live = dict(self._live)
        counts: dict[str, int] = {}
        for st in live.values():
            a = st.get("account") or ""
            if a:
                counts[a] = counts.get(a, 0) + 1
        for aid, a in (self._accounts or {}).items():
            if not a.get("enabled", True) or not (a.get("cookie") or "").strip():
                continue
            api = self._acct_api(aid)
            if api is None or api.risked():
                continue
            lim = int(a.get("max_rooms") or 0)
            if lim <= 0 or counts.get(aid, 0) < lim:
                return True
        return False

    def _accounts_changed(self, new_accts: list[dict]) -> bool:
        """账号表是否相对当前内存有变化（id/cookie/上限/启用状态任一不同）。"""
        cur = self._accounts or {}
        new_map = {_account_key(a): a for a in new_accts}
        if set(cur) != set(new_map):
            return True
        for aid, a in new_map.items():
            c = cur.get(aid) or {}
            if (c.get("cookie") or "") != (a.get("cookie") or ""):
                return True
            if int(c.get("max_rooms") or 0) != int(a.get("max_rooms") or 0):
                return True
            if bool(c.get("enabled", True)) != bool(a.get("enabled", True)):
                return True
        return False

    def _discover_once(self, slots: int) -> None:
        """从首页推荐翻页找候选，按规则筛+排序，把空余名额填上。

        防爆量三道闸（2026-12-03 事故后加，都是寻播自己的限制，不动原版逻辑）：
        1. 每轮只翻一页（约 12 个候选），逐轮向后翻，不再每轮重捞首页第一屏
        2. 每轮最多启动 3 个房间（原来不限，重启后 6 分钟建了 30 个直接把 IP 打进风控）
        3. 上一轮寻播房间全是 0 条 = 鉴权被拒，本轮直接暂停，别火上浇油
        """
        if slots <= 0:
            return
        # 闸 3：上轮全 0 条 → 暂停一轮
        if self._last_discover_rooms:
            if self.store.events_sum(self._last_discover_rooms) <= 0:
                self.log("[寻播] 上轮寻播房间全部 0 条（疑似鉴权被拒），本轮暂停")
                self._last_discover_rooms = []
                return
            self._last_discover_rooms = []
        # 闸 1：逐轮翻页（1~6 页循环）
        self._rec_page = self._rec_page % 6 + 1
        try:
            cands = self.api.discover_candidates(self._rec_page)
        except Exception as e:
            self.log(f"[寻播] 候选拉取失败: {e}")
            return
        live = self._live
        # 只排除「因闲置断开被停」的房间（与 controller._idle_rooms 同源：
        # discover_seen.json 的 idle 表，由 controller 的 _trim_idle_discover 写入）。
        # 2026-12-18：不再排除全部历史录过的房间（recorded_room_ids）。
        idle_rooms = self._idle_rooms()
        seen = self._seen_rooms
        scored = []
        for c in cands:
            rid = int(c["room_id"])
            if rid in live or rid in idle_rooms or rid in seen:
                continue
            uid = int(c["uid"] or 0)
            if uid and uid in self.discover_black_uids:
                continue
            title = c["title"] or ""
            uname = c["uname"] or ""
            if any(w in title for w in self.discover_black_title_kw):
                continue
            if any(w in uname for w in self.discover_black_uname_kw):
                continue
            if self.discover_black_areas and self._area_hit(self.discover_black_areas, c):
                continue
            score = 0
            if any(w in title for w in self.discover_title_kw):
                score += 2
            if self._area_hit(self.discover_areas, c):
                score += 3
            area_txt = "/".join(x for x in (c.get("parent_area_name"), c.get("area_name")) if x)
            scored.append((score, rid, c, area_txt))
        if not scored:
            self.log("[寻播] 本轮无新候选")
            return
        scored.sort(key=lambda x: (-x[0], x[2].get("live_time") or ""))
        # 闸 2：每轮最多 3 个，鉴权压力约 1 个/分钟，远低于 10 秒节流上限
        start_limit = min(slots, 3)
        started = 0
        started_rooms: list[int] = []
        for score, rid, c, area_txt in scored:
            if started >= start_limit:
                break
            self._seen_rooms.add(rid)
            info = {
                "room_id": rid, "uid": c["uid"], "uname": c["uname"],
                "title": c["title"],
                "server_start": int(c.get("live_time") or 0) or int(time.time()),
                "discovered": True,
            }
            try:
                self._start_room(info)
                started += 1
                started_rooms.append(rid)
                self.log(f"[寻播] 命中（优先词分 {score}）{c['uname']} room {rid}"
                         + (f" 分区 {area_txt}" if area_txt else ""))
            except Exception as e:
                self.log(f"[寻播] 启动 room {rid} 失败: {e}")
        self._last_discover_rooms = started_rooms
        if started:
            self.log(f"[寻播] 第 {self._rec_page} 页：本轮启动 {started} 个"
                     f"（候选 {len(scored)}，名额 {slots}）")

    def _fetch_cover(self, room_id: int, api=None) -> str:
        """开播瞬间拉一次直播间封面。

        开播时拿的是当时的真实封面；等归档时再拉可能已经被主播换掉了。
        必须带 cookie，否则会撞 -352 风控。多账号时用该房间所属账号的 cookie。
        """
        try:
            import urllib.request
            h = {"User-Agent": "Mozilla/5.0",
                 "Referer": f"https://live.bilibili.com/{room_id}"}
            ck = (getattr(api, "cookie", "") if api is not None else "") \
                or self.cfg.get("cookie") or ""
            if ck:
                h["Cookie"] = ck
            op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(
                f"https://api.live.bilibili.com/xlive/web-room/v1/index/getInfoByRoom?room_id={room_id}",
                headers=h)
            with op.open(req, timeout=8) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
            if int(d.get("code") or 0) == 0:
                data = d.get("data") or {}
                cover = data.get("cover") or (data.get("room_info") or {}).get("cover") or ""
                if cover.startswith("//"):
                    cover = "https:" + cover
                return cover
        except Exception:
            pass
        return ""

    def _start_room(self, info: dict) -> None:
        room_id = int(info.get("room_id") or 0)
        if room_id <= 0:
            return
        # 来源：controller 的期望快照直接带 source（watch 是常驻监控，优先级最高）。
        # 老快照没有 source 时按 discovered 兼容旧逻辑。
        src = info.get("source") or ("discover" if info.get("discovered") else "follow")
        watch_live = int(info.get("watch_live") or 0) == 1
        # 拉黑兜底：网页「拉黑」指令可能比开播指令先到（房间还在 worker 的启动队列里），
        # 那时 _live 里没有它，指令只能记下 uid/room_id；这里再拦一次，别让它照常开。
        # 常驻监控是用户显式指定的目标，不受「寻播黑名单」影响；但 stop_rooms.jsonl
        # 里的实时停录指令优先级更高，仍然拦。
        _uid = int(info.get("uid") or 0)
        if ((_uid and src != "watch" and _uid in self.discover_black_uids)
                or room_id in self._black_rooms):
            # controller 每轮都会重发这些房间，日志按房间 10 分钟一条，别刷屏
            now_l = time.time()
            if now_l - self._black_log_at.get(room_id, 0) > 600:
                self._black_log_at[room_id] = now_l
                self.log(f"[停录] {info.get('uname') or room_id}（room {room_id}）"
                         f"在「不录制」名单里，跳过")
            return
        server_start = int(info.get("server_start") or time.time())
        # 断流复查期间房间还在 _live 里且 WS 没停，这时再来一条开播指令
        # 不能又建一条连接（会两个 WS 同时录同一场）。
        self._start_try.pop(room_id, None)     # 已经进来了，别留着冷却
        with self._lock:
            _old = self._live.get(room_id)
        if _old:
            # 录制线程已经退出（异常/被系统掐）但 _live 还留着条目：之前这里当「已在录制中」
            # 跳过 → 连接没了、数据不涨、下播判定也没有来源，场次永远挂着 REC。
            # 线程确实死了就清掉登记，让后面的逻辑重新接上同一场（open_session 复用 recording 行）。
            _th = _old.get("thread")
            if _th is not None and not _th.is_alive() and not self._stop.is_set():
                try:
                    self.log(f"[{room_id}] 发现录制线程已退出（_live 残留登记），清理后重新接入")
                except Exception:
                    pass
                with self._lock:
                    if self._live.get(room_id) is _old:
                        self._live.pop(room_id, None)
                        self._room_feed.pop(room_id, None)
                try:
                    _old.get("rec").stop()
                except Exception:
                    pass
                _old = None
        if _old:
            # 一个房间同一时刻只可能有一场直播。B 站有时会中途刷新 live_time
            # （切流/重连），controller 就会带着新的 server_start 再下发一次开播；
            # 以前只拦「server_start 相同」的情况，于是同一个房间挂了两条 WS、
            # 库里多出一条「时间完全重叠、0 条记录」的影子场次（2026-12-10 用户报的
            # 11-18「于再次相遇的冬季」：22:02 在录，22:41 又登记了一条空的）。
            old_start = int(_old.get("server_start") or 0)
            if old_start == server_start:
                self.log(f"[{room_id}] 已在录制中，忽略重复开播指令")
            else:
                self.log(f"[{room_id}] 已在录制中（开播时间 {old_start} ≠ {server_start}），"
                         f"沿用原场次，不另建连接")
            return
        # 多账号：给这个房间选一个账号（controller 指定优先，否则按负载/容量/熔断
        # 现场调度；都不可用就暂时不开，等下一轮对齐再试）。记录归属供状态展示。
        # 注意：选账号必须在 open_session 之前 —— 以前先 open_session 再选号，
        # 选不到号直接 return 时库里已经留下一条 status='recording'、0 事件的空场次，
        # 之后 worker 不在 _live 里、下播判定/收尾/归档全都碰不到它，它会一直挂在
        # 「正在录制」里（2026-12-19 灵溪-X 1931165310_1797615780 就是这样僵尸了 13 小时）。
        acct_id = str(info.get("account") or "").strip()
        if acct_id:
            a = self._acct(acct_id)
            api = self._acct_api(acct_id)
            if api is None or not (a.get("cookie") or "").strip() or not a.get("enabled", True):
                self.log(f"[{room_id}] 指定账号 {acct_id} 不可用（不存在/已停用/无 cookie），改用自动分配")
                acct_id = ""
        if not acct_id:
            acct_id = self._pick_account(room_id)
        if not acct_id:
            # 全部账号都在熔断冷却期：先选一个熔断中的账号挂上。
            # RoomRecorder 的鉴权会按账号自己的节流/熔断等待（bili_api 按 scope 隔离），
            # 熔断结束自动连上；好过这里永远不开导致整个房间断录。
            acct_id = self._pick_account(room_id, need_auth=False, ignore_risked=True)
            if acct_id:
                self.log(f"[{room_id}] 所有账号都在熔断冷却中，暂用 {self._acct_label(acct_id)} 排队等待恢复")
        if not acct_id:
            self.log(f"[{room_id}] 暂无可用账号（无 cookie / 全部满额 / 已停用），本轮暂不开录")
            return
        live_key = self.store.open_session(
            room_id=room_id,
            uid=int(info.get("uid") or 0),
            uname=info.get("uname") or "",
            title=info.get("title") or "",
            server_start=server_start,
            source=src,
            # 分区（「虚拟主播/虚拟日常」）：controller 从在播列表/寻播候选带过来
            area=info.get("area") or "",
        )
        buf: list[dict] = []
        acct_api = self._acct_api(acct_id) or self.api
        with self._acct_lock:
            self._room_acct[room_id] = acct_id
        # 开播即取封面（异步，不阻塞启动流程）
        def _cover_job(k=live_key, rid=room_id, _api=acct_api):
            cover = self._fetch_cover(rid, _api)
            if cover:
                try:
                    self.store.set_cover(k, cover)
                except Exception as e:
                    # 以前这里把异常吞了，set_cover 写不进去（锁名写错）也完全看不出
                    self.log(f"[{room_id}] 封面写入失败: {e}")
            else:
                self.log(f"[{room_id}] 开播封面获取失败（接口可能风控或房间号无效）")
        threading.Thread(target=_cover_job, daemon=True, name=f"cover-{room_id}").start()
        def _safe_num(key, default, cast):
            try:
                return cast((self.cfg or {}).get(key) or default)
            except (TypeError, ValueError):
                return cast(default)
        rec = RoomRecorder(
            acct_api, room_id,
            on_event=lambda ev, raw: self._on_event(live_key, buf, ev, raw),
            # 录制器调用 on_state(st, room_id=..., reason=...)，room_id 已在 k 里，
            # 不能再当位置参数传一次，否则 TypeError 会打断「连接失败→探测历史」的except 块。
            on_state=lambda st, **k: (self._on_rec_state(st, **k),
                                      self.log(f"[{k.get('room_id', room_id)}] {st} {k.get('reason','')}")),
            logger=self.log,
            # controller 只在「本轮新选中」时置 1；重连、重启后不会反复补拉。
            seed_history=bool(int(info.get("seed_history") or 0)),
            # 网页「手动重连」：跳过鉴权排队，立即连（只对单个房间）
            priority=bool(int(info.get("priority") or 0)),
            fallback_after=_safe_num("history_fallback_after", 120, float),
            history_interval=_safe_num("history_poll_interval", 15, int),
            history_retry_minutes=_safe_num("history_retry_minutes", 30, int),
        )
        self._on_rec_state("connecting", room_id=room_id)
        t = threading.Thread(target=rec.run, daemon=True,
                             name=f"rec-{room_id}")
        t.start()
        threading.Thread(target=self._flush_loop, args=(live_key, buf), daemon=True).start()
        with self._lock:
            self._live[room_id] = {
                "rec": rec, "thread": t, "live_key": live_key,
                # uid 必须有：寻播房间的下播检测是 `live_status([st["uid"], ...])`，
                # 缺这个键 → uids 恒为空 → 判定整段被跳过 → 永久停在 recording。
                "uid": int(info.get("uid") or 0),
                "buf": buf, "title": info.get("title") or "",
                "uname": info.get("uname") or "",
                "source": src,
                "watch_live": watch_live,
                "server_start": server_start,
                "since": time.time(),
                "area": info.get("area") or "",
                "account": acct_id,
            }
        tag = {"priority": "[优先]", "fill": "[补位]"}.get(src, "[开播]")
        if src == "watch" and not watch_live:
            self.log(f"[监控]  {info.get('uname') or room_id}（room {room_id}）"
                     f"未开播，保持长连接监听（弹幕接在最近一场后面，不另建场次）")
        else:
            self.log(f"{tag}  {info.get('uname') or room_id}（room {room_id}）"
                     f"「{info.get('title') or ''}」开播时间 {ts2str(server_start, False)}"
                     f" · 账号 {self._acct_label(acct_id)}")

    def _evict_one_discovered(self) -> int | None:
        """录制名额满时让位：**先寻播、再补位**，停最晚开始录的那个。

        关注/优先录制/24h 监控的场次永远不让位（用户明确要录的）。
        返回被让位的 room_id；没有可让的房间时返回 None。
        注意：让位 = 本场停录。被让位的房间已有场次记录，会被
        recorded_room_ids 排除，不会立刻又被寻播捞回来。
        """
        for victim_src, reason in (("discover", "让位给关注主播"),
                                   ("fill", "补位让位给高优先级")):
            with self._lock:
                cands = [(st.get("since") or 0, rid)
                         for rid, st in self._live.items()
                         if st.get("source") == victim_src]
            if not cands:
                continue
            cands.sort()          # 开始时间早的在前
            rid = cands[-1][1]    # 让最晚开始的走
            self._stop_room(rid, reason)
            return rid
        return None

    def _safe_confirm_stop(self, room_id: int) -> None:
        """下播复查定时器入口：Timer 线程里抛的异常会静默死掉（不打日志），
        2026-12-23 的僵尸 REC 就是这样：复查线程在打印「确认下播」之后、
        写回 closed 之前断了，没有任何痕迹。这里兜住并记一条，至少能看见。"""
        try:
            self._confirm_stop(room_id)
        except Exception as e:
            import traceback
            self.log(f"[下播复查] {room_id} 复查线程异常（本场未收尾）: "
                     f"{type(e).__name__}: {e} | " + traceback.format_exc()[-500:].replace("\n", " ⏎ "))

    def _confirm_stop(self, room_id: int) -> None:
        """断流 60 秒后的复查：真下播才收尾+归档。

        WS 全程不动 —— 断流多半只是连接断了，recorder 自己会重连；
        只要这 60 秒里还有事件进来，就当这场没结束，继续录（不重新鉴权）。
        """
        with self._lock:
            item = self._pending_stop.pop(room_id, None)
            cur = self._live.get(room_id)
        if not item:
            return
        st, reason = item
        if cur is not st:
            # cur 为 None = 这期间被别的路径（拉黑/期望状态移除）停掉了，
            # 不是"重新接入"。以前两种情况都打"已被重新接入"，日志看着像没停成功。
            if cur is None:
                self.log(f"[下播复查] {room_id} 已按指令停止，复查作废")
            else:
                self.log(f"[下播复查] {room_id} 已被重新接入，本场继续")
            return
        # 静默只看「内容事件」；本场一条内容事件都没有时用开录时间兜底，
        # 不能拿 0 去减（那会算成静默了几十年，一秒都不等就收尾）。
        last = self._last_event.get(st["live_key"]) or st.get("since") or 0
        quiet = time.time() - last
        if quiet < RECHECK_SEC:
            self.log(f"[下播复查] {room_id} 仍在出数据（{quiet:.0f}s 前还有事件），"
                     f"本场继续录，不收尾")
            return
        self.log(f"[下播复查] {room_id} 已静默 {quiet:.0f}s，确认下播，收尾归档")
        with self._lock:
            self._live.pop(room_id, None)
            self._room_feed.pop(room_id, None)
        try:
            st["rec"].stop()
        except Exception:
            pass
        with self._lock:
            batch, st["buf"][:] = st["buf"][:], []
        self._finalize_stop(room_id, st, reason, batch)

    def _reconnect_room(self, room_id: int, account: str = "") -> bool:
        """把一个房间的 WS 连接换掉，但**不结束场次**。

        为什么需要：WS 线程有时会静默死掉（对端断开、心跳没了），而 `_live` 里还留着
        这条记录 —— 之后 controller 再下发「开播」，`_start_room` 看到 `_live` 有它就
        直接跳过，表现成「房间一直在录、弹幕一条不涨」（2026-12-10 Aukiu 22:12 之后）。
        这里把旧记录摘掉、停掉线程，再用原来的 server_start 重开：`open_session`
        会接回同一条 recording 记录，场次不会拆。

        account 非空 = 切换录制账号：写进 info["account"]，_start_room 会强制用它
        （并校验停用/无 cookie/不存在则回退自动分配）。空则沿用原账号的粘性逻辑。
        """
        with self._lock:
            st = self._live.pop(room_id, None)
            self._room_feed.pop(room_id, None)
        if not st:
            # 不在 _live 里：可能是线程自己退了。交给 controller 下一轮重新下发。
            self._start_try.pop(room_id, None)
            self.log(f"[{room_id}] 重连：当前没有连接记录，等规则层下一轮重新下发")
            return False
        alive = False
        try:
            alive = bool(st.get("thread") and st["thread"].is_alive())
        except Exception:
            pass
        try:
            st["rec"].stop()
        except Exception:
            pass
        # 把缓冲里剩下的先落库，别丢
        with self._lock:
            batch, st["buf"][:] = st["buf"][:], []
        if batch:
            try:
                self.store.add_events(st["live_key"], batch)
            except Exception as e:
                self.log(f"[{room_id}] 重连前写库失败：{e}")
        info = {
            "room_id": room_id,
            "uid": int(st.get("uid") or 0),
            "uname": st.get("uname") or "",
            "title": st.get("title") or "",
            "server_start": int(st.get("server_start") or 0),
            "source": st.get("source") or "follow",
            "area": st.get("area") or "",
            "seed_history": 1,          # 连上先补最近的历史弹幕
            "priority": 1,              # 跳过 10 秒/房间 的鉴权排队
        }
        if account:
            info["account"] = str(account).strip()   # 网页切换账号：强制指定
        self._start_try.pop(room_id, None)
        self._start_room(info)
        self.log(f"[{room_id}] 重连：旧线程{'还活着' if alive else '已退出'}，"
                 f"已用原场次 {st.get('live_key')} 重新建立连接")
        return True

    def _stop_room(self, room_id: int, reason: str, force: bool = False) -> None:
        with self._lock:
            st = self._live.get(room_id)
        if not st:
            return
        with self._lock:
            batch, st["buf"][:] = st["buf"][:], []
        if batch:
            try:
                self.store.add_events(st["live_key"], batch)
                gifts = [e for e in batch if e.get("type") == 1 and "gift_value_coin" in e]
                if gifts:
                    self.store.add_gifts(st["live_key"], room_id, gifts)
            except Exception as e:
                self.log(f"[{room_id}] 收尾写库失败: {e}")
        if reason in RECHECK_REASONS and not force:
            # 不 pop、不停 WS：60 秒后复查，这期间重连直接续上同一个 live_key。
            with self._lock:
                if room_id in self._pending_stop:
                    return
                self._pending_stop[room_id] = (st, reason)
            self.log(f"[下播复查] {room_id}（{reason}），{RECHECK_SEC} 秒后确认是否真下播")
            threading.Timer(RECHECK_SEC, self._safe_confirm_stop,
                            args=(room_id,)).start()
            return
        with self._lock:
            self._live.pop(room_id, None)
            self._room_feed.pop(room_id, None)
        with self._acct_lock:
            self._room_acct.pop(room_id, None)
        try:
            st["rec"].stop()
        except Exception:
            pass
        self._finalize_stop(room_id, st, reason, batch)

    def _finalize_stop(self, room_id: int, st: dict, reason: str, batch: list) -> None:
        """真正的收尾：写库 → close_session → 触发归档。

        合成一个方法，是因为「60 秒复查通过」时 state 已经从 _live 摘掉了，
        不能再走一遍 _stop_room（那里 pop 不到会直接 return，场次永远不停）。
        同一房间的下播复查 / 停录 / 网页停录可能同时走到这里：用单房间锁串行，
        重复调用时如果库里已经 closed 就直接跳过（不会重复写库/归档）。
        """
        lock = self._stop_locks.get(room_id)
        if lock is None:
            lock = self._stop_locks.setdefault(room_id, threading.Lock())
        with lock:
            self._finalize_stop_locked(room_id, st, reason, batch)

    def _finalize_stop_locked(self, room_id: int, st: dict, reason: str, batch: list) -> None:
        # 同一房间可能被两条路径收尾（下播复查 vs 网页停录/让位）：先看一眼库里状态，
        # 已经 closed（且不是本次 recording 态）就不再重复写库/归档。
        try:
            row = self.store.con.execute(
                "SELECT status FROM sessions WHERE live_key=?", (st["live_key"],)).fetchone()
            if row and row[0] != "recording":
                with self._lock:
                    self._live.pop(room_id, None)
                    self._room_feed.pop(room_id, None)
                try:
                    st["rec"].stop()
                except Exception:
                    pass
                return
        except Exception:
            pass
        # 收尾三步各自兜底：写库失败也绝不能挡住 close_session，
        # 否则场次会永远停在 recording（表现为「下播了还在录」）。
        if batch:
            try:
                self.store.add_events(st["live_key"], batch)
                gifts = [e for e in batch if e.get("type") == 1 and "gift_value_coin" in e]
                if gifts:
                    self.store.add_gifts(st["live_key"], room_id, gifts)
            except Exception as e:
                self.log(f"[{room_id}] 下播收尾写库失败: {e}")
        closed = False
        for attempt in range(3):
            try:
                self.store.close_session(st["live_key"])
                closed = True
                break
            except Exception as e:
                # 多半是 archive_recorder 正在写录制库（database is locked）。
                # 3 次立刻重试等于没重试 —— 记进待收尾集合，主循环里慢慢补。
                if attempt == 2:
                    self.log(f"[{room_id}] 关闭场次失败: {e}（转入后台重试）")
                    with self._lock:
                        self._pending_close.add(st["live_key"])
        n = 0
        try:
            n = self.store.event_count(st["live_key"])
        except Exception:
            pass
        with self._lock:
            self._history_seen.pop(st["live_key"], None)
        with self._acct_lock:
            self._room_acct.pop(room_id, None)
        self.log(f"[下播]  {st['uname'] or room_id}（{reason}），本场共 {n} 条"
                 + ("" if closed else "（状态未写回，后台继续重试）"))
        # 下播即归档：写库收尾成功后，后台进程把这场转成标准场次目录并进索引，
        # 用户不用再手动跑「日常维护」。失败不影响录制（独立进程）。
        if closed and n > 0:
            try:
                archive = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                       "archive_recorder.py")
                kwargs = {}
                if os.name == "nt":
                    kwargs["creationflags"] = 0x08000000   # CREATE_NO_WINDOW
                subprocess.Popen(
                    [sys.executable, archive, "--live-key", str(st["live_key"]), "--apply"],
                    cwd=os.path.dirname(archive), **kwargs)
                self.log(f"[归档] 已触发后台归档 room {room_id}（{st['live_key']}）")
            except Exception as e:
                self.log(f"[归档] 触发失败（下次日常维护会补上）: {e}")

    def _reap_dead_threads(self) -> None:
        """_live 里登记的房间，如果录制线程已经死了（异常退出/被系统掐），
        以前没人管：_live 有它 → controller 再下发「开播」时 _start_room 看到 _live
        有它就跳过 → 连接没了、数据不涨、下播判定也等不到数据 → 场次永远挂着 REC。
        这里持续超过 DEAD_THREAD_GRACE（60 秒，留个重连窗口）就摘掉登记：之后
        controller 下一轮对齐会重新下发 → _start_room 用原 live_key 重新接入，
        下播判定/收尾/归档也恢复正常。
        """
        now = time.time()
        with self._lock:
            items = list(self._live.items())
        for rid, st in items:
            th = st.get("thread")
            try:
                alive = bool(th is not None and th.is_alive())
            except Exception:
                alive = False
            if alive:
                self._dead_since.pop(rid, None)
                continue
            since = self._dead_since.setdefault(rid, now)
            if now - since < 60:
                continue
            with self._lock:
                if self._live.get(rid) is not st:
                    continue
                self._live.pop(rid, None)
                self._room_feed.pop(rid, None)
            self._dead_since.pop(rid, None)
            try:
                st["rec"].stop()
            except Exception:
                pass
            self.log(f"[收尾] {rid} 录制线程已退出（{st.get('live_key')}），摘掉登记，"
                     f"等规则层重新下发接入")

    def _reap_orphan_recordings(self) -> None:
        """把库里「status=recording 但 worker 没在录」的残留场次收尾成 closed。

        出现原因：open_session 建了 recording 行，但随后选账号失败/进程被杀/
        连接没建起来，_live 里从没登记过它 → 下播判定、_stop_room、归档都碰不到它，
        它一直挂在「正在录制」里（2026-12-19 灵溪-X 1931165310_1797615780 就这样
        僵尸了 13 小时；2026-12-23 咲野好叶 / 云崎早_haya 因为下播复查收尾线程断了，
        同样挂了 4 天 —— 那两场有 435 / 1615 条数据）。

        收哪两类（都要 started_at 已过 60 秒、room_id 不在 worker 的 _live 里）：
        ① 0 事件的僵尸（上面那种，当时为「不误关有数据的场次」只收这一类）；
        ② 有事件、但**已经长时间没有新事件**的场次（下播复查收尾没落库的那类）：
           - 排除 24h 监控房（watch，未开播占位本来就只有 0 条/很久才来一条，
             它们由 controller 的 watch 逻辑管理，不属于残留）；
           - 静默时长超过 REAP_QUIET_MAX（默认 30 分钟，cfg.reap_quiet_max_sec 可调）
             或超过 30 分钟且从进程启动前就没有新事件（「上次运行就静默很久」）；
           - 收尾前再读一次库里该场 MAX(ts)（worker 缓冲里的条数也算「有数据」），
             若最近 30 分钟还有事件就跳过，避免把正常录制的场次误关。
        """
        now = time.time()
        now_ms = int(now * 1000)
        try:
            with self._lock:
                live = set(self._live)
        except Exception:
            live = set()
        try:
            rows = self.store.con.execute(
                "SELECT live_key, room_id, coalesce(started_at,0), coalesce(event_count,0), "
                "coalesce(source,''), coalesce(server_start,0) "
                "FROM sessions WHERE status='recording'").fetchall()
        except Exception:
            return
        recent_cut = now_ms - 60 * 1000
        try:
            quiet_max = float((self.cfg or {}).get("reap_quiet_max_sec") or 1800)
        except (TypeError, ValueError):
            quiet_max = 1800
        for r in rows:
            lk, rid, started, evc, src, ss = (r[0], int(r[1] or 0), int(r[2] or 0),
                                             int(r[3] or 0), str(r[4] or ""), int(r[5] or 0))
            if rid in live:
                continue
            if started and started > recent_cut and evc == 0:
                continue            # 刚下发、还没来得及进 _live 的瞬间：等 60s 再判
            if src == "watch":
                continue            # 24h 监控房：未开播占位 0 条/长时间无事件是正常的
            try:
                n = self.store.event_count(lk)
            except Exception:
                n = evc
            if n > 0:
                # 有数据的残留：只有「长时间静默」才收尾（下播复查收尾没落库）
                try:
                    last_ms = self.store.con.execute(
                        "SELECT coalesce(MAX(ts),0) FROM events WHERE live_key=?",
                        (lk,)).fetchone()[0] or 0
                except Exception:
                    last_ms = 0
                if not last_ms:
                    # 有 event_count 却查不到事件时间：用开录时间兜底
                    last_ms = started or (ss * 1000) or 0
                quiet = (now_ms - int(last_ms)) / 1000.0 if last_ms else 0.0
                # 缓冲区/还没刷盘的最新事件也算（worker 在录的场次早被 live 排除了）
                if quiet <= 0 or quiet < quiet_max:
                    continue
                if lk in self._reaped_keys:
                    continue
                try:
                    self.store.close_session(lk, ended_at=int(last_ms) + 120 * 1000)
                except TypeError:
                    # 老签名没有 ended_at 参数：退回只用 close_session（ended_at 用当前时间）
                    try:
                        self.store.close_session(lk)
                    except Exception as e:
                        self.log(f"[收尾] 残留 recording {lk} 关闭失败: {e}")
                        continue
                except Exception as e:
                    self.log(f"[收尾] 残留 recording {lk} 关闭失败: {e}")
                    continue
                self._reaped_keys.add(lk)
                self.log(f"[收尾] 残留 recording 场次已静默 {quiet/3600:.1f} 小时、worker 未在录，"
                         f"收尾: {lk}（room {rid}，{n} 条，last={ts2str(int(last_ms)//1000, False)}）")
                try:
                    self._archive_one(lk, rid)
                except Exception as e:
                    self.log(f"[归档] 残留场次 {lk} 触发失败（下次定期检查补）: {e}")
                continue
            # 0 事件的僵尸：直接收（与之前行为一致）
            try:
                self.store.close_session(lk)
            except Exception as e:
                self.log(f"[收尾] 残留 recording {lk} 关闭失败: {e}")
                continue
            self.log(f"[收尾] 残留 recording 场次无数据，已收尾: {lk}（room {rid}，"
                     f"worker 未在录，started_at={started}）")

    def _archive_one(self, live_key: str, room_id: int = 0) -> None:
        """给单个场次触发后台归档（独立进程，--live-key 只处理这一场）。"""
        archive = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "archive_recorder.py")
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000   # CREATE_NO_WINDOW
        subprocess.Popen([sys.executable, archive, "--live-key", str(live_key), "--apply"],
                         cwd=os.path.dirname(archive), **kwargs)
        self.log(f"[归档] 已触发后台归档 room {room_id}（{live_key}，收尾补归档）")

    def _retry_pending_close(self) -> None:
        """补收尾：`close_session` 失败过的场次，隔 30 秒重试一次。

        2026-12-09 的 bug：一次 928 场的归档在循环里 `rw.execute` 却不 commit，
        整个归档期间（几分钟）独占录制库写锁。那场 11:50 就下播的直播，
        12:39 判定成功但 `close_session` 三次全失败，之后**没有任何人再试**，
        场次一直停在 recording，直到 18:07 重启才被 `reset_recording()` 收尾 ——
        用户看到的就是「下播 6 小时了，重启录制端才发现」。
        """
        if not self._pending_close:
            return
        now = time.time()
        if now - self._last_close_retry < 30:
            return
        self._last_close_retry = now
        with self._lock:
            keys = list(self._pending_close)
        for lk in keys:
            try:
                self.store.close_session(lk)
            except Exception as e:
                self.log(f"[下播] 补收尾仍失败 {lk}: {e}")
                continue
            with self._lock:
                self._pending_close.discard(lk)
            n = 0
            try:
                n = self.store.event_count(lk)
            except Exception:
                pass
            self.log(f"[下播] 补收尾成功 {lk}（{n} 条）")
            if n > 0:
                # 走同一条兜底路径：扫 archived=0 的场次交给归档进程
                self._archive_finished("[下播补收尾]")

    def _prune_old_events(self) -> None:
        """把「已归档且结束超过 prune_days 天」的事件从录制库里删掉。

        归档只把 sessions.archived 置 1，事件本体一直留着：2026-12-02 开始录制，
        到 12-09 已经 909 万行 / 1.56 GB，其中 873 万行在 data/ 里都有副本。
        分块删（每块 200 场），块之间让一下锁，不会把正在录的写入饿死。
        """
        if self.prune_days <= 0:
            return
        try:
            n_sess, n_rows = self.store.prune_archived_events(self.prune_days)
        except Exception as e:
            self.log(f"清理录制库失败：{e}")
            return
        if n_rows:
            self.log(f"清理录制库：{n_sess} 场已归档 / {n_rows:,} 条事件"
                     f"（保留最近 {self.prune_days} 天）")

    def _archive_finished(self, reason: str) -> None:
        """把「已收尾但没有归档」的场次交给 archive_recorder（独立进程，全量补）。

        为什么需要这一层：下播归档只在 _stop_room 里触发。进程如果正好在
        「下播复查 60 秒」窗口内重启（2026-12-08 21:23 三叶咕那场就是这样），
        下播判定随进程一起丢了 → store.reset_recording() 把它直接改成 closed →
        归档那一步永远不会跑 → 场次不进索引、没封面，用户看到的就是「昨晚的直播没归档」。
        这里启动时（以及每 10 分钟兜底）扫一遍，有就补。
        """
        try:
            pending = self.store.closed_unarchived()
        except Exception as e:
            self.log(f"[归档] 检查未归档场次失败: {e}")
            return
        if not pending:
            return
        try:
            archive = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                   "archive_recorder.py")
            kwargs = {}
            if os.name == "nt":
                kwargs["creationflags"] = 0x08000000   # CREATE_NO_WINDOW
            # 只补「已结束但还没归档」的：带 --unarchived-only 跳过「条数变多就
            # 重写历史归档」那批（一次可能上千场，启动时不该干这个）。
            subprocess.Popen([sys.executable, archive, "--unarchived-only", "--apply"],
                             cwd=os.path.dirname(archive), **kwargs)
            self.log(f"[归档] {reason}：{len(pending)} 场已收尾未归档，已交给后台归档进程")
        except Exception as e:
            self.log(f"[归档] {reason}：触发失败（可跑「维护菜单.bat」选 4 补）: {e}")

    # ---------------------------------------------------------------- 主循环
    def _check_code_freshness(self) -> None:
        """磁盘代码比进程新就警告（改了没重启 → 跑旧逻辑）。"""
        try:
            started = _PROCESS_STARTED_AT
            newer = []
            for name in ("monitor.py", "ws_recorder.py", "bili_api.py", "proto.py", "store.py"):
                path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name)
                try:
                    if os.path.getmtime(path) > started + 1:
                        newer.append(name)
                except OSError:
                    pass
            if newer:
                self.log(f"⚠️ 检测到代码已更新但进程未重启（{', '.join(newer)}），"
                         f"当前跑的是旧逻辑；需要重启录制端（停止后台.bat 后启动后台.vbs）才生效")
        except Exception:
            pass

    def _maybe_refresh_cookie(self) -> None:
        """扫码凭证自动续期：启动时 + 每 10 分钟检查一次（原版 AuthManager）。"""
        global _COOKIE_REFRESH_LAST
        if BILI_LOGIN is None:
            return
        now = time.time()
        if _COOKIE_REFRESH_LAST and now - _COOKIE_REFRESH_LAST < 600:
            return
        _COOKIE_REFRESH_LAST = now
        try:
            auth = BILI_LOGIN.load_auth()
            if not auth.get("cookie"):
                return
            r = BILI_LOGIN.maybe_refresh()
            if r.get("ok") and r.get("reason") == "refreshed":
                # 新 cookie 写回 config.json，录制端内存里的 api 下次鉴权自然用新的
                cfg_path = os.path.join(os.path.dirname(os.path.abspath(self.store.path)),
                                        "config.json")
                with open(cfg_path, encoding="utf-8") as f:
                    cfg = json.load(f)
                cfg["cookie"] = r["cookie"]
                # 多账号：续期的新 cookie 按 cookie 里的 DedeUserID 找到对应 uid 账号更新；
                # 只改命中的那一个，其它账号的 cookie 一律不动。找不到对应账号时也不去
                # 覆盖第一个账号（避免续期错账号/凭据和账号表对不上时误伤无关账号）——只在日志提示。
                raw = cfg.get("accounts")
                if isinstance(raw, list) and raw:
                    _uid = uid_from_cookie(r["cookie"])
                    hit = False
                    for _a in raw:
                        if not isinstance(_a, dict):
                            continue
                        _au = str(_a.get("uid") or "").strip() or uid_from_cookie(_a.get("cookie") or "")
                        if _uid and _au == _uid:
                            _a["cookie"] = r["cookie"]
                            hit = True
                            break
                    if not hit:
                        self.log(f"Cookie 续期：未找到 uid={_uid or '未知'} 对应的账号，"
                                 f"未改动任何账号的 Cookie")
                with open(cfg_path, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=1)
                self.log("扫码登录 Cookie 已自动续期（原版 refresh 链路）")
            elif not r.get("ok"):
                self.log(f"Cookie 续期检查：{r.get('reason', '')}")
        except Exception as e:
            self.log(f"Cookie 续期检查出错（不影响录制）: {e}")

    def tick(self) -> None:
        self._maybe_refresh_cookie()   # 每 10 分钟检查一次（内部节流）
        # 配置可能被网页改过（max_rooms / 寻播参数），先热加载再干活
        self._maybe_reload_cfg()
        # 直接拉「在播列表」：只返回正在播的，不用全量查 2000 个关注的状态，
        # 也不会撞上 get_status_info_by_uids 的 412 风控。
        try:
            live_list, server_ts = self.api.live_now()
        except Exception as e:
            self.log(f"在播列表获取失败，本轮跳过（不会误停下播）：{e}")
            return

        live_rooms: dict[int, dict] = {}
        for x in live_list:
            rid = int(x.get("room_id") or 0)
            if rid <= 0:
                continue
            live_rooms[rid] = {
                "room_id": rid,
                "uid": int(x.get("uid") or 0),
                "uname": x.get("uname") or "",
                "title": x.get("title") or "",
                # 服务器时间 - 已播秒数 = 开播时间，不依赖本地时钟
                "server_start": int(server_ts - int(x.get("live_time") or 0)),
            }

        with self._lock:
            current = set(self._live)
        max_rooms = int(self.cfg.get("max_rooms", 30))
        # 并发上限收敛：超过 max_rooms 就停掉超出的场次（先停最晚开始的寻播房）。
        # B 站对同账号并发连接数有限制，超了就被静默踢，表现为「连上但 0 条」+ 无限重连。
        self._enforce_capacity(max_rooms)
        started_follow = 0
        for rid, info in live_rooms.items():
            if rid in current:
                continue
            with self._lock:
                full = len(self._live) >= max_rooms
            if full:
                # 名额满了：优先保关注主播——让一个寻播房间让位（停最晚开始录的）
                evicted = self._evict_one_discovered()
                if evicted is None:
                    self.log(f"同时录制已达上限 {max_rooms}，跳过 room {rid}")
                    break
                self.log(f"[寻播] room {evicted} 让位，给关注主播 "
                         f"{info.get('uname') or rid} 腾名额")
            self._start_room(info)
            started_follow += 1
        # 主动寻播：正在录制数低于 discover_below 时补位，补到下限就停。
        # max_rooms 仍管并发硬上限；discover_below=0 才是旧行为（补到 max_rooms）。
        if self.discover and max_rooms:
            with self._lock:
                cur = len(self._live)
            target = max_rooms if self.discover_below <= 0 else min(self.discover_below, max_rooms)
            slots = target - cur
            now = time.time()
            if slots > 0 and now - self._discover_at >= self.discover_interval:
                self._discover_at = now
                self.log(f"[寻播] 当前 {cur} < 下限 {target}，补位 {slots} 个"
                         f"（硬上限 {max_rooms}）")
                self._discover_once(slots)
        for rid in live_rooms:              # 本轮在播，清掉缺席计数
            self._missing.pop(rid, None)
        # 注意：寻播房间不在关注列表里，不能拿 live_rooms 判它下播（否则每轮都被误判），
        # 得单独用「批量查开播状态」接口确认。
        with self._lock:
            live_map = dict(self._live)
        disc_rooms = {rid: st for rid, st in live_map.items()
                      if st.get("source") == "discover" and rid not in live_rooms}
        for rid in current - set(live_rooms) - set(disc_rooms):
            # GetWebList 偶尔会漏掉个别人，只看一轮会误停正在播的场次；
            # 连续两轮都不在，才认定真下播（最坏延迟一个轮询周期）。
            miss = self._missing.get(rid, 0) + 1
            self._missing[rid] = miss
            if miss < 2:
                self.log(f"[{rid}] 本轮不在在播列表，下轮再确认（{miss}/2）")
                continue
            self._missing.pop(rid, None)
            try:
                self._stop_room(rid, "已下播")
            except Exception as e:
                # 单个房间收尾失败不能影响其他房间
                self.log(f"[{rid}] 停止录制出错: {e}")

        # 寻播房间的存活检查：批量查一次开播状态（免登录接口）
        if disc_rooms:
            uids = sorted({int(st.get("uid") or 0) for st in disc_rooms.values()} - {0})
            status: dict[int, dict] = {}
            if uids:
                try:
                    status = self.api.live_status(uids)
                except Exception:
                    status = {}
            if status:                      # 查询失败就本轮不判，避免误停
                for rid, st in disc_rooms.items():
                    info = status.get(int(st.get("uid") or 0)) or {}
                    if not info:            # 这个 uid 没查到结果，不判
                        continue
                    if int(info.get("live_status") or 0) == 1:
                        self._missing.pop(rid, None)
                        continue
                    miss = self._missing.get(rid, 0) + 1
                    self._missing[rid] = miss
                    if miss < 2:
                        continue
                    self._missing.pop(rid, None)
                    try:
                        self._stop_room(rid, "已下播（寻播）")
                    except Exception as e:
                        self.log(f"[{rid}] 停止录制出错: {e}")

        if live_rooms:
            names = ", ".join((v.get("uname") or str(r))[:10] for r, v in list(live_rooms.items())[:5])
            self.log(f"在播 {len(live_rooms)} 个：{names}")

    def _write_pid(self) -> None:
        """把自身 pid 写下来：网页点「停止」要靠它找到进程（有些系统没有 wmic）。"""
        try:
            path = os.path.join(os.path.dirname(os.path.abspath(self.store.path)),
                                "monitor.pid")
            with open(path, "w", encoding="utf-8") as f:
                f.write(str(os.getpid()))
        except Exception:
            pass

    def _clear_pid(self) -> None:
        base = os.path.dirname(os.path.abspath(self.store.path))
        for name in ("monitor.pid", "monitor.heartbeat"):
            try:
                os.remove(os.path.join(base, name))
            except Exception:
                pass

    def _touch_heartbeat(self) -> None:
        """写心跳，网页靠它判断录制端是活着还是被任务管理器杀了。"""
        try:
            path = os.path.join(os.path.dirname(os.path.abspath(self.store.path)),
                                "monitor.heartbeat")
            with open(path, "w", encoding="utf-8") as f:
                f.write(str(int(time.time())))
        except Exception:
            pass

    @staticmethod
    def _alive(pid: int) -> bool:
        """Windows 下判断进程是否活着（OpenProcess 查询，不误杀）。"""
        if pid <= 0:
            return False
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong(0)
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            k32.CloseHandle(h)
            return bool(ok) and code.value == 259          # 已退出 ≠ 活着
        except Exception:
            return False

    def _acquire_instance(self) -> bool:
        """单实例守卫：已有录制端在跑就返回 False（绝不双开）。

        双开的后果：多个 WS 抢弹幕鉴权撞 -352（表现为「录了半天 0 条」）、
        同一场次被多个进程重复写事件。worker 模式和 standalone 共用这一套。
        """
        prev = 0
        try:
            prev = int(open(os.path.join(os.path.dirname(os.path.abspath(self.store.path)),
                                         "monitor.pid")).read().strip() or 0)
        except Exception:
            prev = 0
        if prev and prev != os.getpid():
            hb = os.path.join(os.path.dirname(os.path.abspath(self.store.path)),
                              "monitor.heartbeat")
            fresh = False
            try:
                fresh = time.time() - os.path.getmtime(hb) < 120
            except OSError:
                pass
            if fresh and self._alive(prev):
                self.log(f"已有录制端在运行（pid {prev}），本次启动退出")
                return False
            if self._alive(prev):
                # 进程活着但心跳停了 = 卡死，杀掉接管
                self.log(f"发现残留的录制端进程（pid {prev}，心跳已停），强制接管")
                try:
                    subprocess.run(["taskkill", "/F", "/PID", str(prev)],
                                   capture_output=True)
                except Exception:
                    pass
        self._write_pid()
        return True

    def run_worker(self) -> None:
        """哑执行器模式：不做任何规则判断，只按 controller 的期望状态开停。

        存活靠两个通道：
          · desired_state.json（读）—— controller 说该录哪些
          · recorder_state.json（写）—— 我在录哪些，controller 靠它算差集
        """
        if not self._acquire_instance():
            return
        self._maybe_refresh_cookie()
        threading.Thread(target=self._stop_watcher, daemon=True,
                         name="stop-watcher").start()
        threading.Thread(target=self._desired_watcher, daemon=True,
                         name="desired-watcher").start()
        threading.Thread(target=self._heartbeat_loop, daemon=True,
                         name="heartbeat").start()
        threading.Thread(target=self._controller_guard_loop, daemon=True,
                         name="controller-guard").start()
        # 上一次在录什么：先读快照，恢复线程会把它当成「期望状态」立刻接回来，
        # 不用等规则层一轮轮把房间补进来（这就是重启后页面从 0 开始慢慢涨的原因）。
        snapshot = self._load_resume_snapshot()
        # 上一轮被强杀留下的 recording 先收尾；controller 随后会用同样的 live_key
        # 重新下发（open_session 有 120 秒容差，接的是同一条记录，数据不断）。
        stale = self.store.reset_recording()
        if stale:
            self.log(f"收尾上一轮残留的 {len(stale)} 个未关闭场次")
        dup = self.store.merge_duplicates()
        if dup:
            self.log(f"合并重复场次 {dup} 条")
        # 收尾只改状态，归档得单独补：重启时正好在「下播复查窗口」里的那场
        # 下播判定已经随旧进程丢了，不补就永远不归档（无封面、不进索引）。
        # 延迟 60 秒：controller 要在这几十秒里把「还在播」的房间重新下发，
        # open_session 会把它们的 status 改回 recording；等这一步做完再扫，
        # 才不会把正在录的场次误当成「已结束未归档」抓走（18:27 那次误标了 5 场）。
        threading.Timer(60, lambda: self._archive_finished("启动补归档")).start()
        self._check_code_freshness()
        self.log("worker 模式启动：只对齐 controller 的期望状态，不拉在播列表、不做下播判定")
        if snapshot:
            # 保护期 180 秒：规则层刚起来时它的期望列表还不全，这期间不能因为
            # 「want 里没有」就把刚接回的房间停掉，否则会接了又停、来回抖。
            self._resumed = snapshot
            self._resume_until = time.time() + 180
            self.log(f"发现上次在录 {len(snapshot)} 个房间，立即接回")
            threading.Thread(target=self._resume_from_snapshot, args=(snapshot,),
                             daemon=True, name="resume").start()
        last_archive_check = time.time()
        last_prune = 0.0            # 0 → 启动后第一轮就跑一次
        last_reap = 0.0
        while not self._stop.is_set():
            self._touch_heartbeat()
            # 兜底：把「库里 recording 但 worker 没在录」的残留场次收尾（每 5 分钟一次）
            if time.time() - last_reap > 300:
                last_reap = time.time()
                try:
                    self._reap_dead_threads()
                except Exception as e:
                    self.log(f"[收尾] 线程存活检查异常: {type(e).__name__}: {e}")
                try:
                    self._reap_orphan_recordings()
                except Exception as e:
                    # 以前这里 except: pass —— 兜底自己坏了也毫无痕迹
                    self.log(f"[收尾] 残留场次检查异常: {type(e).__name__}: {e}")
            # 兜底：归档进程失败 / 被系统杀掉时，这里每 10 分钟再补一次
            if time.time() - last_archive_check > 600:
                last_archive_check = time.time()
                self._archive_finished("定期检查")
            if time.time() - last_prune > 6 * 3600:
                last_prune = time.time()
                self._prune_old_events()
            # 库被归档进程锁住时 close_session 会失败，隔 30 秒补一次
            self._retry_pending_close()
            self._stop.wait(5)

    def run(self) -> None:
        if not self._acquire_instance():
            return
        # 扫码登录凭证：启动时检查续期（原版 AuthManager 启动逻辑）
        self._maybe_refresh_cookie()
        # 网页拉黑指令监听（后台线程）
        threading.Thread(target=self._stop_watcher, daemon=True,
                         name="stop-watcher").start()
        # 上次被强杀留下的 recording 会一直挂着，还会导致新的录制另建重复场次
        stale = self.store.reset_recording()
        if stale:
            self.log(f"收尾上一轮残留的 {len(stale)} 个未关闭场次")
        dup = self.store.merge_duplicates()
        if dup:
            self.log(f"合并重复场次 {dup} 条")
        # 延迟 60 秒再补归档：给 controller 时间把还在播的房间重新下发，
        # open_session 会把它们的 status 改回 recording，避免误归档
        threading.Timer(60, lambda: self._archive_finished("启动补归档")).start()
        # 代码版本自检：磁盘上的 .py 比本进程启动还新 → 说明改了代码没重启，
        # 跑的是旧逻辑（今天反复踩的坑）。明确写日志，别让人以为改动生效了。
        self._check_code_freshness()
        self.log(f"开始监控：每 {self.poll}s 刷新在播，关注列表缓存 {self.follow_ttl}s")
        last_archive_check = time.time()
        last_prune = 0.0            # 0 → 启动后第一轮就跑一次
        while not self._stop.is_set():
            self._touch_heartbeat()
            try:
                self.tick()
            except Exception as e:
                self.log(f"轮询出错：{e}")
            if time.time() - last_archive_check > 600:
                last_archive_check = time.time()
                self._archive_finished("定期检查")
            if time.time() - last_prune > 6 * 3600:
                last_prune = time.time()
                self._prune_old_events()
            self._retry_pending_close()
            self._touch_heartbeat()
            self._stop.wait(self.poll)

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            rooms = list(self._live)
        for rid in rooms:
            self._stop_room(rid, "退出")
        self._clear_pid()


def main(argv=None):
    import argparse

    ap = argparse.ArgumentParser(description="BiliLiveDanmakuRec 弹幕录制端")
    ap.add_argument("--worker", action="store_true",
                    help="哑执行器模式：只按 controller.py 的期望状态开停")
    ap.add_argument("--standalone", action="store_true",
                    help="单进程模式：自己拉在播、自己做判定（默认，回滚用）")
    a, _unknown = ap.parse_known_args(argv)

    base = os.path.dirname(os.path.abspath(__file__))
    cfg_path = os.path.join(base, "config.json")
    cfg = json.load(open(cfg_path, encoding="utf-8"))
    if not cfg.get("db"):
        cfg["db"] = os.path.join(cfg.get("recording_dir", os.path.join(base, "data")),
                                 "danmakus_local.sqlite3")
    mon = Monitor(cfg)
    mon.cfg_path = cfg_path          # 供 tick 热加载配置
    try:
        if a.worker:
            mon.run_worker()
        else:
            mon.run()
    except KeyboardInterrupt:
        mon.log("收到中断，收尾中…")
        mon.stop()


if __name__ == "__main__":
    main()
