#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""规则进程：决定「该录哪些直播间」，写成期望状态快照交给 monitor（worker 模式）。

拆分目的
--------
连接（WS）活在 monitor 进程里，重启就会全断。所以把**所有会频繁改动的规则**搬到
这个进程：拉在播列表、下播判定、容量收敛、主动寻播、归档时机。

    改规则  → 只重启 controller  →  monitor 和 48 条 WS 连接一条都不动
    改协议  → 还是要重启 monitor（proto.py / ws_recorder.py 被线程持有）

通道（都是全量快照，原子写，幂等）
--------------------------------
    desired_state.json    ← 本进程写：该录哪些
    recorder_state.json   → 本进程读：实际在录哪些（monitor 每 5 秒写）

用快照而不是增量指令，是为了避免 monitor 重启后重放历史指令，
把早就下播的房间全部重新开起来。

用法
----
    python controller.py                 # 正常跑
    python controller.py --dry-run       # 只算决策、写 controller_state.json，不发指令
    python controller.py --once          # 跑一轮就退出
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
from bili_api import risk_gate_active, risk_gate_info,  BiliApi  # noqa: E402

# 多账号：与 monitor / webapp 同一套账号配置语义（accounts 列表；无则回退单账号）。
# 账号的唯一标识是 B 站 UID（数字）；备注名只用于展示，不再有人工的 default id。
# 规则层只需要「每个账号的上限」来算总容量，不直接持有账号对象。
_COOKIE_UID_RE = re.compile(r"(?:^|;\s*)DedeUserID\s*=\s*(\d+)")


def to_ts(v) -> int:
    """把接口里的开播时间统一成 Unix 秒：搜索接口给的是 "2026-12-19 15:59:00" 字符串，
    room_init/getInfoByRoom 给的是秒级整数；取不到返回 0。"""
    if v is None:
        return 0
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip()
    if not s:
        return 0
    if s.isdigit():
        return int(s)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return int(time.mktime(time.strptime(s, fmt)))
        except Exception:
            continue
    return 0


def uid_from_cookie(cookie: str) -> str:
    """从 B 站 Cookie 里取 DedeUserID（数字 uid），取不到返回空串。"""
    m = _COOKIE_UID_RE.search(str(cookie or ""))
    return m.group(1) if m else ""


def _norm_accounts(cfg: dict) -> list[dict]:
    """config.json 的 accounts 归一化（与 monitor._norm_accounts 同语义）。

    返回 [{uid, name, cookie, enabled, max_rooms, follow_enabled, legacy_id}]；
    无 accounts 时回退成单账号（uid 取全局 cookie 的 DedeUserID，取不到用 "0"）。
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
            out.append({"uid": uid,
                        "name": str(a.get("name") or "").strip() or uid,
                        "cookie": ck,
                        "enabled": bool(a.get("enabled", True)),
                        "max_rooms": max(0, lim),
                        "follow_enabled": bool(a.get("follow_enabled", True)),
                        "legacy_id": legacy_id})
    if not out:
        try:
            lim = int(cfg.get("max_rooms", 100) or 100)
        except (TypeError, ValueError):
            lim = 100
        ck = str(cfg.get("cookie") or "").strip()
        out.append({"uid": uid_from_cookie(ck) or "0", "name": "主账号",
                    "cookie": ck,
                    "enabled": True, "max_rooms": max(0, lim),
                    "follow_enabled": True, "legacy_id": ""})
    return out


def _account_key(a: dict) -> str:
    return str(a.get("uid") or "0")

STATUS_OK = "ok"

# 寻播四类来源：各自独立调度、独立词表（见 Controller._discover_tick）
#   search      —— 主动搜索房间名关键词
#   area_latest —— 指定分区最新开播
#   area_rec    —— 指定分区推荐直播
#   rec         —— 全站直播随机推荐
DISC_SRCS = ("search", "area_latest", "area_rec", "rec")

# 录制优先级（数字越大越优先）。规则层「容量不够先砍谁」和连接层「先开谁」
# 都按这一张表。默认（旧行为）：
#   24h 监控 > 优先录制名单 > 关注列表 > 补位名单 > 自动寻播
# 多账号/多名单后支持 config 的 priority_order（高→低）自定义任意顺序：
#   24h 监控固定最前、自动寻播固定最后；中间可任意排列
#   （list1/list2/list3 = 名单1/2/3，follow:<账号id> = 该账号的关注列表）。
SRC_RANK = {"discover": 0, "follow": 2, "watch": 4}
# ---------------------------------------------------------------- 名单（文件名即名单名）
# 一个名单 = recorder/lists/<名单名>.txt，一行一个 uid。名单名就是文件名（去 .txt），
# 也是 config.priority_order / source 里的 token —— 全系统只有这一个名字，没有 id/name 分离。
# watch = 固定最高的 24h 常驻监控；discover / follow:<账号id> 是虚拟来源，无文件。
WATCH_LABEL = "24 小时常驻监控"
_RESERVED_LIST_NAMES = {"watch", "discover", "follow"}
_BAD_LIST_NAME_CHARS = set('/\\:*?"<>|\r\n\t')
# 仅用于一次性迁移的旧 json 文件名（新名单都是 .txt）
_LEGACY_LIST_FILES = {"priority": "priority.json", "fill": "fill.json",
                      "list1": "list1.json", "list2": "list2.json", "list3": "list3.json"}
_LEGACY_DEFAULT_NAMES = {"watch": WATCH_LABEL, "priority": "优先录制", "fill": "补位",
                         "list1": "名单1", "list2": "名单2", "list3": "名单3"}


def valid_list_name(name) -> bool:
    s = str(name or "").strip()
    if not s or len(s) > 40 or s in (".", ".."):
        return False
    if s.lower() in _RESERVED_LIST_NAMES or s.startswith("follow:"):
        return False
    if any(ch in s for ch in _BAD_LIST_NAME_CHARS) or s.endswith(".txt"):
        return False
    return True


def is_list_kind(kind) -> bool:
    """可管理名单 = 合法名单名（watch/discover/关注 不算）。"""
    return valid_list_name(kind)


def default_list_label(kind) -> str:
    if str(kind or "") == "watch":
        return WATCH_LABEL
    return str(kind or "")


def discover_list_kinds(lists_dir: str) -> list[str]:
    """扫描 recorder/lists/*.txt，文件名即名单名（watch 单列，不在其中）。"""
    out: list[str] = []
    try:
        for fn in os.listdir(lists_dir):
            if not fn.lower().endswith(".txt"):
                continue
            stem = fn[:-4]
            if stem == "watch" or not valid_list_name(stem):
                continue
            out.append(stem)
    except Exception:
        pass
    return sorted(out)


def list_kinds_all(lists_dir: str) -> list[str]:
    return discover_list_kinds(lists_dir)
DISC_LABEL = {
    "search": "搜索关键词",
    "area_latest": "分区最新开播",
    "area_rec": "分区推荐直播",
    "rec": "全站随机推荐",
}
# 调度默认节奏：同来源两个条目之间 30 秒，一轮走完到下轮开始 5 分钟。
# 分区列表接口有 Gaia 风控，节奏放慢能显著降低触发 -352 的概率。
DISC_GAP_DEFAULT = 30
DISC_ROUND_DEFAULT = 300

# `_list_live` 拿到的在播列表有延迟，刚下播的房间还会被算在播 1~3 分钟。
# 「room_init 说下播」的结论必须绑在 live_key 上（见 `_probe_dead`）：只在同一场
# 有效，否则结论一过期就被列表重新开起来 → 收尾又重开、归档完不成
# （2026-12-13 Aukiu 那场：23:18 判下播，23:19 又开，来回抖到 23:26）。
# 接口说下播、但库里最近还有内容事件时的宽限。必须和 monitor 的下播复查
# （RECHECK_SEC=60）一致，否则判定要白等两分钟才轮到「静默够久」。
CONTENT_GRACE_SEC = 60
# 2026-12-31：风控门激活时 want 沿用上一轮的最长时间（秒）；超时后停止沿用，避免全下播也不踢
WANT_HOLD_MAX = 600
# 2026-12-31 用户要求：所有房间连续 N 秒无任何互动就断开（默认 600；0=关）
CONTROLLER_IDLE_TIMEOUT = 600


def _probe_dead(v, live_key: str, now: float,
                room_id: int = 0, server_start: int = 0) -> bool:
    """这条 room_init 结论是否说明「这一场已经下播」。

    结论是 (时间, live_status, live_key) 三元组，绑定到具体一场：
      · 同一场：结论一直有效 —— 否则 60 秒一过期就被在播列表重新开起来，
        收尾→重开→再收尾，归档永远完不成（2026-12-13 Aukiu 那场抖到 23:26）；
      · 换了新场：旧结论立刻作废，不耽误主播重新开播；
      · 老文件只有两项（没 live_key）：退回 60 秒窗口，保守判断。

    2026-12-20 修（「下播了页面还标在播」的启停循环）：
      名单/关注来源的 want 项来自在播列表缓存，**没有 live_key 字段**（只有
      server_start）。以前 live_key 为空就退回 60 秒窗口 → 60 秒后「已下播」
      结论过期、又被 -412 期间沿用的旧 live=1 缓存开回来 → 停→开→停循环，
      页面一半时间显示录制中。这里补一条：probe 里的 live_key 是
      "<room_id>_<server_start>" 格式，缺 live_key 时用 want 项的
      room_id + server_start 拼出同一场次的 key 来比，结论就能一直有效。
    """
    try:
        ts, ls = float(v[0]), int(v[1])
    except (TypeError, ValueError, IndexError):
        return False
    if ls == 1:
        return False
    plk = str(v[2]) if len(v) > 2 else ""
    if plk and live_key:
        return plk == live_key
    if plk and room_id and server_start:
        return plk == f"{int(room_id)}_{int(server_start)}"
    return now - ts <= 60


def _probe_start(v) -> int:
    """room_probe 里记下的「当前场次开播时间」（Unix 秒，没有为 0）。"""
    try:
        return int(v[3]) if len(v) > 3 and v[3] else 0
    except (TypeError, ValueError, IndexError):
        return 0


def _atomic_json(path: str, obj) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def _pid_alive(pid: int) -> bool:
    """进程是否还活着（Windows 用 OpenProcess + GetExitCodeProcess）。"""
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259        # STILL_ACTIVE
    except Exception:
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False


class Controller:
    def __init__(self, cfg_path: str):
        self.cfg_path = cfg_path
        self.base = os.path.dirname(os.path.abspath(cfg_path))
        self.cfg: dict = {}
        self.cfg_mtime = 0.0
        self.api: BiliApi | None = None
        # 通道文件
        self.desired_file = os.path.join(self.base, "data", "desired_state.json")
        self.state_file = os.path.join(self.base, "data", "recorder_state.json")
        self.decision_file = os.path.join(self.base, "data", "controller_state.json")
        self.log_file = os.path.join(self.base, "data", "controller.log")
        # 寻播状态：每个来源独立计时。结构
        #   {src: {"cursor": 当前条目下标, "next_at": 下次可发请求时刻,
        #          "round": 已完成轮数（搜索/分区来源轮换翻页用）}}
        # 「条目」按来源不同：搜索=关键词，分区来源=分区，全站推荐=页码。
        self._sched: dict[str, dict] = {}
        # 分区目录缓存（把配置里的分区名解析成 id 用，一天刷新一次）
        self._area_dir: list | None = None
        self._area_dir_at = 0.0
        # 分区解析缓存：key=(token 元组, 目录时间戳) → [(parent_id, area_id, 名)]
        self._resolved_cache: dict[tuple, list] = {}
        # 分区备忘：room_id → 「父/子」分区串。寻播房的分区只能靠状态接口补，
        # 而状态接口会被 -412 限流；抓到一次就记下来（落盘），重启也不丢。
        self._area_memo: dict[int, str] = {}
        self._area_memo_dirty = False
        self.area_memo_file = os.path.join(self.base, "data", "discover_area.json")
        self._load_area_memo()
        # 寻播房开播状态（兼分区）按需查询：默认 60 秒一次，失败指数退避到 600 秒，
        # 避免 80 个寻播房把 get_status_info_by_uids 打成 -412。
        self._alive_at = 0.0
        self._alive_cache: set[int] = set()
        self._alive_dead: set[int] = set()     # 上次查询中确认已下播的房（其余一律保守保留）
        self._alive_backoff = 0
        # 关注优先：记录每个关注房「等 worker 开录」的起始时间，用于 120 秒超时兜底
        self._follow_pending_since: dict[int, float] = {}
        self._follow_wait_logged = 0.0
        # 本进程启动时刻：刚启动时 recorder_state.json 还是 worker 旧进程写的快照，
        # 用它算「关注房已开录」会得出假象（pending 变 0）→ 寻播抢先启动。
        # 2026-12-09 19:00 用户截图：18:57:31 启动，18:57:48 就寻播了 3 个，
        # 18:58:03 才发现「还有 37 个关注房待开录」。预热期内不寻播。
        self._boot_at = time.time()
        # 分区接口风控冷却的日志去重（记录已提示过的冷却截止时间）
        self._area_risk_logged = 0.0
        # 关注在播数量的上次日志签名，避免每轮 15 秒刷同一行
        self._last_follow_sig = None
        self._follow_failed = False          # live_now 本轮是否拉取失败
        # -412 时 want 沿用上一轮（2026-12-31 用户要求）：room_id -> want dict
        self._last_want: dict[int, dict] = {}
        # 兜底复核结论：room_init 确认已下播的 room_id（只在 _follow_failed 时非空）
        self._dead_fallback: set[int] = set()
        self._room_probe: dict[int, tuple] = self._load_probe()
        self._probe_log_at = 0.0
        self._probe_pause_until = 0.0     # 复核撞上风控时的暂停截止时间
        # 候选复核用 room_init 的状态结论由 _pick_candidates 写入，持久化到 room_probe.json；
        # 这里字段格式一致（(时间, live_status, live_key)，live_key 空串只在本次寻播判定用）。
        # 复核风控暂停时间只放内存，重启即恢复。
        # 24 小时常驻监控名单（网页「录制」页管理，uid 为准，与关注关系完全解耦）
        #   watch.txt 由 webapp 写（一行一个 uid）；这里只按 mtime 热载，改名单不用重启规则进程。
        #   _watch_info 记住最后一次查到的昵称/房间号/分区，下播时前端仍能显示目标。
        self.lists_dir = os.path.join(self.base, "lists")
        self.watch_file = os.path.join(self.lists_dir, "watch.txt")
        self._watch_mtime = 0.0
        self._watch_uids: dict[int, dict] = {}
        self._watch_info: dict[int, dict] = {}
        self._watch_sig = None
        self._watch_last: dict[int, dict] = {}
        # 在播粘性：两个状态接口都拿不到数据时，沿用上轮确认的在播状态与开播时间，
        # 避免「在播→离线→在播」反复切换场次（每次切换都会停旧连接、产生碎片场次）。
        self._watch_live_seen: dict[int, dict] = {}
        # 优先录制 / 补位名单（网页「录制」页管理，文件格式与常驻监控完全一致）
        # 完整优先级（高 → 低）：
        #   24 小时监控 > 优先录制 > 关注列表 > 补位名单 > 自动寻播
        # 两个名单都「只在开播时录」，差别是查状态的节奏和能不能占名额：
        #   · 优先录制：每 priority_alive_interval（默认 30 秒）批量查一次，在播就录
        #   · 补位名单：每 fill_alive_interval（默认 60 秒）查一次，而且只有
        #     前面几档在播的都开录了、max_rooms 还有空位时才启用
        self.lists: dict[str, dict] = {}
        for _kind in list_kinds_all(self.lists_dir):
            self.lists[_kind] = self._new_list_slot(_kind)
        self._fill_wait_logged = 0.0
        # 多来源关注轮询：每个账号的关注列表（follow:<账号id>）各自一个状态槽位，
        # 轮流爬取（每轮只爬一个来源）——这是用户要求的「关注列表在播状态轮流爬取」。
        self._follow_slots: dict[str, dict] = {}     # acct_id → {api, at, backoff, cache}
        self._follow_rr = 0                          # 轮询游标
        # 可选的自由优先级序列（高→低），来自 config.priority_order；空 = 默认顺序
        self.priority_order: list[str] = []
        # 合并批量状态查询的状态（所有名单/关注 uid 去重后一次查 / 按间隔节流）
        self._batch_live_state: dict = {}
        # 需要查询的在播来源集合（priority_order 里启用的来源）；空 = 全部启用来源
        self._active_sources: set[str] = set()
        # 冷却表：room_id → 上次被寻播选中的时间。曾被选中过（含被闲置/容量断开
        # 的）房间在冷却期内不再参与寻播，避免「刚断开又被立刻捞回来」抖动；
        # 冷却期过（discover_cooldown，默认 600 秒）允许重新评估——主播下播重开
        # 是新场次，值得重新录。落盘，controller 重启不清零。
        self._seen: dict[int, float] = {}
        self.seen_file = os.path.join(self.base, "data", "discover_seen.json")
        self._seen_dirty = False
        # 闲置断开记录：room_id → 断开时间。寻播只排除这些房间（2026-12-18 改），
        # 与 _seen（冷却）不同，它不随时间自动失效（要人工从文件里删才会再被寻播）。
        self._idle: dict[int, float] = {}
        # 寻播房间的优先词分（room_id → score）与命中说明。
        # 用途：关注主播开播、名额不够要踢寻播房时，**优先保留命中了标题/名称/
        # 分区关键词的**，先踢没命中的。score 只在本次启动内存里；重启后按
        # title/uname 重算（分区分拿不回来，但二值判断「有没有命中」仍然准）。
        self._discover_pref: dict[int, int] = {}
        self._discover_hits: dict[int, str] = {}
        # 落盘：controller 重启后内存清空，靠 title/uname 重算只能保住「有没有
        # 命中」，分区命中(+3)拿不回来 → 名额紧张时会把刚命中的房间先踢掉。
        self.pref_file = os.path.join(self.base, "data", "discover_pref.json")
        self._pref_sig = None
        self._load_pref()
        # 已下发、待验证是否真的收到数据的批次：[([room_id...], 下发时间)]
        # 不能一开就查——worker 按 6 个/轮限速排队开房间，刚下发时必然 0 条，
        # 直接查会把「还没开起来」误判成「鉴权被拒」，白停一半寻播轮次。
        self._pending_discover: list[tuple[list[int], float]] = []
        try:
            self._migrate_lists_once()
        except Exception:
            pass
        self._reload_cfg(force=True)
        self._load_seen()
        self._load_watch(force=True)

    # ------------------------------------------------------------------ 基础
    def log(self, msg: str) -> None:
        line = "[%s] %s" % (time.strftime("%m-%d %H:%M:%S"), msg)
        print(line, flush=True)
        try:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    def _reload_cfg(self, force: bool = False) -> None:
        try:
            mt = os.path.getmtime(self.cfg_path)
        except OSError:
            return
        if not force and mt == self.cfg_mtime:
            return
        self.cfg_mtime = mt
        cfg = json.load(open(self.cfg_path, encoding="utf-8"))
        self.cfg = cfg
        self.db = cfg.get("db") or os.path.join(
            cfg.get("recording_dir", os.path.join(self.base, "data")),
            "danmakus_local.sqlite3")
        self.api = BiliApi(cookie=cfg.get("cookie", ""),
                           proxy=cfg.get("proxy", ""),
                           timeout=cfg.get("timeout", 15))
        # 多账号：账号表（只读配置；规则层用它算总容量 + 写进 desired_state 供展示）
        _accts = _norm_accounts(cfg)
        self.accounts = {_account_key(a): a for a in _accts}
        self.account_strategy = str(cfg.get("account_strategy") or "load").strip().lower()
        # 每个账号一个自己 cookie 的 BiliApi（scope 隔离；关注在播轮询用）。
        # 规则进程里只用来查「自己账号关注列表在播」，不做弹幕连接。
        _old_apis = getattr(self, "_acct_apis", {}) or {}
        self._acct_apis: dict[str, BiliApi] = {}
        for a in _accts:
            aid = _account_key(a)
            prev = _old_apis.get(aid)
            ck = (a.get("cookie") or "").strip()
            if prev is not None and (prev.cookie or "").strip() == ck:
                self._acct_apis[aid] = prev
            else:
                self._acct_apis[aid] = BiliApi(cookie=ck, proxy=cfg.get("proxy", ""),
                                               timeout=cfg.get("timeout", 15), scope=aid)
        # 关注来源：follow（兼容旧的单账号关注，用全局主 api） + follow:<账号id>（账号各自关注）
        self._follow_slots = {
            "follow": {"api": self.api, "at": 0.0, "backoff": 0, "cache": {}},
        }
        for aid in self._acct_apis:
            a = self.accounts.get(aid) or {}
            # 没勾「参与关注录制」/ 已停用 / 没 cookie 的账号：不建关注来源槽位
            if not a.get("follow_enabled", True) or not a.get("enabled", True):
                continue
            if not (a.get("cookie") or "").strip():
                continue
            self._follow_slots["follow:" + aid] = {
                "api": self._acct_apis[aid], "at": 0.0, "backoff": 0, "cache": {}}
        # 自由优先级序列（高→低）在 _parse_priority_order 里依赖上面的 _acct_apis；
        # 这里先置空，等 _reload_cfg 尾部（tick 之前）再解析，保证 _acct_apis 已就绪。
        self.priority_order = []
        self.poll = int(cfg.get("poll_interval", 30))
        self.discover = int(cfg.get("discover", 1) or 0) == 1
        # 缺省/空串/非法值都退回 DISC_ROUND_DEFAULT：手改配置留空不能让规则进程起不来
        try:
            self.discover_interval = int(cfg.get("discover_interval") or DISC_ROUND_DEFAULT)
        except (TypeError, ValueError):
            self.discover_interval = DISC_ROUND_DEFAULT
        # 寻播触发下限：正在录制数低于这个值才启动寻播，补到这个值就停。
        # 0 = 兼容旧行为（补到 max_rooms）；大于 max_rooms 会被硬上限截住。
        self.discover_below = int(cfg.get("discover_below", 0) or 0)
        self.discover_title_kw = self._split_kw(cfg.get("discover_title_kw"))
        # 优先主播名词表已废弃：只按房间名/分区给分（旧配置里的 discover_uname_kw 不再读取）
        self.discover_black_title_kw = self._split_kw(cfg.get("discover_black_title_kw"))
        self.discover_black_uname_kw = self._split_kw(cfg.get("discover_black_uname_kw"))
        self.discover_areas = self._split_kw(cfg.get("discover_areas"))
        self.discover_black_areas = self._split_kw(cfg.get("discover_black_areas"))
        # 四类寻播来源（规则类，热载）：
        #   disc_src              —— 启用哪些来源、按什么顺序参与调度
        #   disc_search_kw        —— 搜索来源的关键词（条目序列）
        #   disc_area_*_areas     —— 两个分区来源的分区（条目序列，按顺序逐个捞）
        #   disc_rec_pages        —— 全站推荐来源翻到第几页（条目序列 = 1..N）
        #   disc_<src>_gap        —— 同来源两个条目之间的间隔（默认 10 秒）
        #   disc_<src>_round      —— 一轮走完到下轮开始的间隔（默认 discover_interval）
        #   disc_<src>_<词表>     —— 每来源的优先/黑名单词表，留空 = 继承全局
        self.disc_src_order = [s for s in self._split_kw(cfg.get("disc_src"))
                               if s in DISC_SRCS]
        if not self.disc_src_order:
            # 没配 = 保持旧行为：只翻全站推荐
            self.disc_src_order = ["rec"]
        self.disc_search_kw = self._split_kw(cfg.get("disc_search_kw"))
        # 每来源词表：标题优先词 / 房间名黑名单 / 主播名黑名单 / 分区黑名单。
        # 注意两个刻意的例外：
        #   · 没有「优先主播名」——按主播给优先分意义不大（用户明确要求删除）
        #   · 两个分区来源（area_latest/area_rec）只有自己在指定分区里捞，
        #     再叠一层分区黑名单没有意义 → 它们不读 black_areas
        base_filters = {
            "title_kw": self.discover_title_kw,
            "black_title_kw": self.discover_black_title_kw,
            "black_uname_kw": self.discover_black_uname_kw,
        }
        self._filters: dict[str | None, dict] = {
            None: dict(base_filters, black_areas=self.discover_black_areas)}
        for _s in DISC_SRCS:
            _p = "disc_%s_" % _s
            _f = {k: (self._split_kw(cfg.get(_p + k)) or v) for k, v in base_filters.items()}
            if _s in ("search", "rec"):
                _f["black_areas"] = (self._split_kw(cfg.get(_p + "black_areas"))
                                     or self.discover_black_areas)
            self._filters[_s] = _f
        self.discover_black_uids = set()
        for u in self._split_kw(cfg.get("discover_black_uids")):
            try:
                self.discover_black_uids.add(int(u))
            except ValueError:
                pass
        # 自由优先级序列（高→低）：24h 监控固定最前、寻播固定最后，中间任意排列。
        # 合法 token: <名单名>（对应 lists/<名单名>.txt）、follow:<账号id>（账号关注）、
        # 兼容旧 token follow。不认识/重复/无 cookie 的账号忽略。
        self.priority_order = self._parse_priority_order(cfg.get("priority_order"))
        # 启用来源：priority_order 里出现的来源才查询（未列出的不拉、省接口防 -412）；
        # priority_order 为空（旧配置）→ 全部名单与账号关注都查（旧行为）。
        self._active_sources = set(self.priority_order) if self.priority_order else set()
        if force:
            self.log("[配置] 载入：max_rooms=%s discover=%s discover_below=%s poll=%s"
                     % (cfg.get("max_rooms"), cfg.get("discover"),
                        self.discover_below, self.poll))
            if self.priority_order:
                self.log("[优先级] 自定义顺序（高→低）：%s" % " > ".join(
                    ["watch"] + self.priority_order + ["discover"]))

    @staticmethod
    def _split_kw(v) -> list[str]:
        if not v:
            return []
        if isinstance(v, (list, tuple)):
            return [str(x).strip() for x in v if str(x).strip()]
        return [s.strip() for s in str(v).replace("，", ",").split(",") if s.strip()]

    @staticmethod
    def _area_hit(areas: list[str], c: dict) -> bool:
        names = "%s %s" % (c.get("parent_area_name") or "", c.get("area_name") or "")
        ids = {str(c.get("parent_area_id") or 0), str(c.get("area_id") or 0)}
        for w in areas:
            if w in names or (w.isdigit() and w in ids):
                return True
        return False

    def _score_candidate(self, title: str, uname: str, c: dict | None = None,
                         src: str | None = None):
        """优先词打分：标题 +2、分区 +3。返回 (分数, 命中说明)。

        「优先主播名」已删除（用户要求）：主播名只参与黑名单过滤，不参与加分。
        uname 参数保留是为了调用点兼容，当前不参与计分。

        src 指定用哪套词表（每来源可覆盖，留空继承全局）；src=None 表示
        只拿得到标题/名称（controller 重启后从 recorder_state 补算已在录的
        寻播房）——此时不判分区，分数会偏小 3，但「有没有命中」这个二值
        判断仍然准，足以决定谁先出局。
        """
        f = (self._filters or {}).get(src) or (self._filters or {}).get(None) or {}
        score, hits = 0, []
        t = [w for w in f.get("title_kw") or [] if w in (title or "")]
        if t:
            score += 2
            hits.append("标题:" + t[0])
        if c is not None:
            areas = list(self.discover_areas)
            if src in ("area_latest", "area_rec"):
                # 来源本身就在这些分区里捞：命中等同分区加分
                areas += [lb for _p, _a, lb in self._src_items(src)]
            if areas and self._area_hit(areas, c):
                score += 3
                hits.append("分区")
        return score, "/".join(hits)

    # ---------------------------------------------------------- 寻播冷却表
    def _cooldown(self) -> int:
        """冷却秒数（discover_cooldown，默认 600；0 = 关闭冷却）。"""
        return int(self.cfg.get("discover_cooldown", 600) or 0)

    def _load_area_memo(self) -> None:
        try:
            with open(self.area_memo_file, encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            return
        for k, v in (d.get("rooms") or {}).items():
            try:
                rid = int(k)
            except (TypeError, ValueError):
                continue
            if v:
                self._area_memo[rid] = str(v)

    def _save_area_memo(self) -> None:
        if not self._area_memo_dirty:
            return
        try:
            _atomic_json(self.area_memo_file, {
                "at": time.time(),
                "rooms": {str(k): v for k, v in self._area_memo.items()},
            })
            self._area_memo_dirty = False
        except Exception:
            pass

    def _pending_start(self, rec: dict[int, dict], *groups) -> list[int]:
        """「用户明确要录、但 worker 还没开起来」的房间清单。

        在播的房间还没出现在 recorder_state 里 = worker 还没把它开起来
        （worker 按 6 个/轮限速建连）。这段时间不让下一档（补位/寻播）
        抢名额和连接，否则关注房要多等一轮、还可能被挤出 max_rooms。

        分组按优先级从高到低传：`_pending_start(rec, follow, watch, prio, fill)`。
        常驻监控必须一起算：它是用户显式添加的目标，只判 follow 会让
        「监控目标还没开录、寻播先插队」。

        兜底：个别房间可能永远开不起来（年龄限制、频道锁定、无权限等），
        每个房间最多挡 `follow_wait_timeout` 秒（默认 120），超时就放行，
        避免补位/寻播被一两个开不了的房间永久卡死。
        `discover_after_follow=0` 关闭本闸门（等价于「不等，立刻补」）。
        """
        if int(self.cfg.get("discover_after_follow", 1) or 0) != 1:
            return []
        wait = max(0, int(self.cfg.get("follow_wait_timeout", 120) or 0))
        if wait <= 0:
            return []
        now = time.time()
        pending: set[int] = set()
        for g in groups:
            if g:
                pending |= {rid for rid in g if rid not in rec}
        for rid in [r for r in self._follow_pending_since if r not in pending]:
            self._follow_pending_since.pop(rid, None)      # 已开录/已下播，清掉
        for rid in pending:
            self._follow_pending_since.setdefault(rid, now)
        return sorted(rid for rid, ts in self._follow_pending_since.items()
                      if now - ts < wait)

    # ------------------------------------------------------ 多优先级 / 自由排序
    # 优先级数值越大越高。24h 监控固定最高、自动寻播固定最低；中间层按
    # config.priority_order（高→低）自定义顺序（名单1/2/3 与 各账号关注）。
    PRIO_WATCH = 1000
    PRIO_DISCOVER = -1000

    def _parse_priority_order(self, raw) -> list[str]:
        """解析 priority_order（高→低 token 列表）为规整后的 token 列表。

        token:
          <名单名>               —— 对应 lists/<名单名>.txt 的一个名单（数量不限）
          follow:<账号id>        —— 该账号的关注列表
          follow                 —— 兼容：账号0 / 全局主号关注（仅当没有 follow:* 时）
        不合法/重复/账号不存在或无 cookie 的 token 直接丢弃（不报错，避免规则进程起不来）。
        """
        toks: list[str] = []
        if isinstance(raw, (list, tuple)):
            for t in raw:
                t = str(t or "").strip()
                if t and t not in toks:
                    toks.append(t)
        accts = getattr(self, "accounts", {}) or {}
        acct_ids = set(accts.keys())
        # 兼容旧账号 id（default 等）→ 新 uid 的别名映射（迁移前手滑/旧配置也能接上）
        legacy_to_uid: dict[str, str] = {}
        for uid, a in accts.items():
            lid = str((a or {}).get("legacy_id") or "").strip()
            if lid and lid != uid and lid not in acct_ids:
                legacy_to_uid[lid] = uid
        out: list[str] = []
        for t in toks:
            if t in ("watch", "discover"):
                continue            # 固定位，不接受自定义
            if is_list_kind(t):
                out.append(t)
            elif t.startswith("follow:"):
                aid = t.split(":", 1)[1].strip()
                if aid not in acct_ids and aid in legacy_to_uid:
                    aid = legacy_to_uid[aid]
                a = accts.get(aid) or {}
                # 账号被停用 / 关掉「参与关注录制」/ 没有 cookie 时，这个关注来源不生效
                if (aid and aid in acct_ids
                        and a.get("enabled", True)
                        and a.get("follow_enabled", True)
                        and (a.get("cookie") or "").strip()
                        and self._acct_apis.get(aid) is not None):
                    tt = "follow:" + aid
                    if tt not in out:
                        out.append(tt)
            elif t == "follow" and "follow" not in out:
                out.append(t)
        return out

    def _prio_value(self, source: str, pref: int = 0) -> int:
        """来源→优先级数值（越大越高）。规则层排位与容量收敛统一用这里。"""
        src = str(source or "follow")
        if src == "watch":
            return self.PRIO_WATCH
        if src == "discover":
            return self.PRIO_DISCOVER
        order = list(getattr(self, "priority_order", []) or [])
        if src in order:
            base = len(order) - order.index(src)      # 最高的自定义来源 = len(order)
        else:
            # 不在自定义序列里的来源：按旧默认顺序兜底
            #   priority > follow > fill；其它未知来源 0（仅高于寻播）
            base = {"priority": 3, "follow": 2, "fill": 1}.get(src, 0)
        # 同一来源内：寻播用 pref（优先词分）细分；其它来源按 0
        return base * 100 + (int(pref or 0) if src == "discover" else 0)

    def _migrate_lists_once(self) -> None:
        """兜底迁移：把遗留的 <kind>.json 名单转成 <名单名>.txt（网页侧已迁移则跳过）。

        正常路径由 webapp 迁移；这里只防 controller 单独启动时遇到旧文件。
        旧 json 的 name 字段即新文件名；旧文件改名 .migrated 留底。
        """
        try:
            os.makedirs(self.lists_dir, exist_ok=True)
        except Exception:
            return
        cfg_names = (self.cfg or {}).get("list_names") if isinstance(self.cfg, dict) else {}
        cfg_names = cfg_names if isinstance(cfg_names, dict) else {}
        for kind, fn in _LEGACY_LIST_FILES.items():
            oldp = os.path.join(self.lists_dir, fn)
            if not os.path.exists(oldp):
                continue
            try:
                with open(oldp, encoding="utf-8") as f:
                    d = json.load(f) or {}
                uids = []
                seen = set()
                for t in ((d.get("targets") if isinstance(d, dict) else None) or []):
                    try:
                        uid = int(t.get("uid")) if isinstance(t, dict) else int(t)
                    except (TypeError, ValueError):
                        continue
                    if uid > 0 and uid not in seen:
                        seen.add(uid)
                        uids.append(uid)
                new_name = str(d.get("name") or "").strip() \
                    or str(cfg_names.get(kind) or "").strip() \
                    or _LEGACY_DEFAULT_NAMES.get(kind, kind)
                if not valid_list_name(new_name):
                    new_name = _LEGACY_DEFAULT_NAMES.get(kind, "名单_" + kind)
                newp = os.path.join(self.lists_dir, new_name + ".txt")
                if not os.path.exists(newp):
                    tmp = newp + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        for u in uids:
                            f.write(str(u) + "\n")
                    os.replace(tmp, newp)
                try:
                    os.replace(oldp, oldp + ".migrated")
                except Exception:
                    pass
            except Exception:
                continue

    def _list_label(self, kind: str) -> str:
        """名单展示名 = 名单名本身（文件名即名字，没有第二套 name）。"""
        return default_list_label(kind)

    def _source_counts(self, live_map: dict[int, dict]) -> dict[str, int]:
        """按来源统计在播房间数（排查/网页展示用）。"""
        out: dict[str, int] = {}
        for _rid, st in (live_map or {}).items():
            src = str((st or {}).get("source") or "")
            if src:
                out[src] = out.get(src, 0) + 1
        return out

    def _rank_all(self, mapping: dict[int, dict]) -> None:
        """把当前优先级写成每个房间的 _rank / _prio 方便后续排序。"""
        for rid, st in mapping.items():
            src = st.get("source") or "follow"
            if is_list_kind(src):
                v = self._prio_value(src, 0)
            elif src == "discover":
                v = self.PRIO_DISCOVER + int(st.get("pref") or 0)
            elif src == "watch":
                v = self.PRIO_WATCH
            else:
                v = self._prio_value(src, 0)
            st["_prio"] = v
            st["_rank"] = v

    def _max_rooms(self) -> int:
        """总并发上限（多账号 = 各启用账号 max_rooms 之和；单账号 = 全局 max_rooms）。

        - 有 accounts 且其中有启用项：total = Σ(每账号 max_rooms)，
          其中任一项 max_rooms<=0 视为该账号「不限」，若有不限账号则 total=0（不限）。
        - 没有 accounts（旧配置）：沿用全局 max_rooms（0=不限），行为不变。
        """
        accts = getattr(self, "accounts", None) or {}
        # 旧配置（cfg 里没有 accounts 列表）：一律按全局 max_rooms，行为与改造前一致
        if not self.cfg.get("accounts"):
            try:
                return int(self.cfg.get("max_rooms", 30) or 0)
            except (TypeError, ValueError):
                return 30
        total = 0
        for a in accts.values():
            if not a.get("enabled", True):
                continue
            lim = int(a.get("max_rooms") or 0)
            if lim <= 0:
                return 0          # 有账号不限 → 总上限也不限
            total += lim
        return max(0, total)

    def _discover_target(self) -> int:
        """寻播补到几个人：低于 discover_below 才启动，补到它就停。

        max_rooms 仍是硬上限；discover_below=0 表示兼容旧行为（补到 max_rooms）。
        配得比 max_rooms 大没有意义，按 max_rooms 截住，免得寻播把关注房挤掉。
        多账号：max_rooms 由 self._max_rooms() 换算成「各启用账号上限之和」（与全局
        max_rooms 取严），见该函数说明。
        """
        max_rooms = self._max_rooms()
        if max_rooms <= 0:
            return 0
        below = int(self.cfg.get("discover_below", 0) or 0)
        return max_rooms if below <= 0 else min(below, max_rooms)

    def _load_seen(self) -> None:
        """恢复冷却表 + 闲置断开表：重启 controller 后，刚断开的房间 10 分钟内仍不重录。"""
        cd = self._cooldown()
        try:
            with open(self.seen_file, encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            return
        # 闲置断开表：即使冷却期关了（cd<=0）也要载入 —— 它决定「哪些房间不再被寻播选中」
        for k, ts in (d.get("idle") or {}).items():
            try:
                self._idle[int(k)] = float(ts)
            except (TypeError, ValueError):
                continue
        if self._idle:
            self.log("[寻播] 闲置断开表载入 %d 个房间（这些房间不再被寻播选中）"
                     % len(self._idle))
        if cd <= 0:
            return
        now = time.time()
        for k, ts in (d.get("rooms") or {}).items():
            try:
                rid, t = int(k), float(ts)
            except (TypeError, ValueError):
                continue
            if now - t < cd:
                self._seen[rid] = t
        if self._seen:
            self.log("[寻播] 冷却表载入 %d 个房间（%d 秒内不重新录）"
                     % (len(self._seen), cd))

    def _save_seen(self) -> None:
        try:
            _atomic_json(self.seen_file, {
                "at": time.time(),
                "rooms": {str(k): v for k, v in self._seen.items()},
                "idle": {str(k): v for k, v in self._idle.items()},
            })
        except Exception:
            pass

    def _prune_seen(self) -> None:
        """清掉冷却期已过的房间，让它们重新参与寻播（下播重开算新场次）。"""
        cd = self._cooldown()
        if cd <= 0:
            self._seen.clear()
            return
        now = time.time()
        for k in [k for k, t in self._seen.items() if now - t >= cd]:
            self._seen.pop(k, None)

    def _load_pref(self) -> None:
        """恢复上次的优先词分（controller 重启不丢分，尤其分区命中）。"""
        try:
            with open(self.pref_file, encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            return
        for k, v in (d.get("rooms") or {}).items():
            try:
                rid = int(k)
                self._discover_pref[rid] = int(v.get("pref") or 0)
                self._discover_hits[rid] = str(v.get("hits") or "")
            except (TypeError, ValueError, AttributeError):
                continue
        self._pref_sig = tuple(sorted(self._discover_pref.items()))

    def _save_pref(self) -> None:
        """分数有变化才落盘（每轮都写没必要，30 秒一次的小文件也不贵，但省着写）。"""
        sig = tuple(sorted(self._discover_pref.items()))
        if sig == self._pref_sig:
            return
        try:
            _atomic_json(self.pref_file, {
                "at": time.time(),
                "rooms": {str(k): {"pref": v, "hits": self._discover_hits.get(k, "")}
                          for k, v in self._discover_pref.items()},
            })
            self._pref_sig = sig
        except Exception:
            pass

    def _q(self, sql: str, args=()):
        """只读查询。controller 不写库，避免和 monitor 抢 sqlite 写锁。"""
        try:
            con = sqlite3.connect("file:%s?mode=ro" % self.db, uri=True, timeout=5)
            try:
                return con.execute(sql, args).fetchall()
            finally:
                con.close()
        except Exception:
            return []

    # ------------------------------------------------------------------ 状态读取
    def _recorder_state(self) -> tuple[bool, dict[int, dict]]:
        """(monitor 是否活着, {room_id: state})。

        优先读 worker 模式写的 recorder_state.json；
        读不到就回退到「standalone 的 monitor.heartbeat + DB 里 recording 的场次」——
        这样在还没切换成 worker 的时候也能对账，不用为了测量先重启。
        """
        try:
            with open(self.state_file, encoding="utf-8") as f:
                snap = json.load(f)
            at = float(snap.get("at") or 0)
            if time.time() - at < 60:
                # ⚠️ 刚启动时 worker 也刚被杀，文件里还是它**上一轮**写的快照（at 早于
                # 本进程启动），里面几十个房间都标着「在录」。拿它算 pending 会得到 0，
                # 寻播立刻抢先启动，等真实快照写上来才发现「还有 37 个关注房待开录」。
                # 2026-12-09 18:57 的日志就是这个形状。必须等当前这轮 worker 写新快照。
                if at < self._boot_at - 1:
                    return False, {}
                rooms: dict[int, dict] = {}
                for r in snap.get("rooms") or []:
                    try:
                        rid = int(r.get("room_id") or 0)
                    except (TypeError, ValueError):
                        continue
                    if rid > 0:
                        rooms[rid] = r
                return True, rooms
        except Exception:
            pass

        # 回退：standalone 进程每轮 touch monitor.heartbeat，DB 里有实时 recording
        try:
            hb = os.path.join(os.path.dirname(self.db), "monitor.heartbeat")
            fresh = time.time() - os.path.getmtime(hb) < 90
        except OSError:
            fresh = False
        # 老库可能还没有 area 列（recorder 未升级），有就用、没有给空串
        _cols = {str(r[1]) for r in self._q("PRAGMA table_info(sessions)")}
        _area_sel = "area" if "area" in _cols else "''"
        rows = self._q(
            "SELECT room_id, uid, uname, title, server_start, live_key, source, %s "
            "FROM sessions WHERE status='recording'" % _area_sel)
        rooms = {}
        for room_id, uid, uname, title, server_start, live_key, source, area in rows:
            rid = int(room_id or 0)
            if rid <= 0:
                continue
            rooms[rid] = {
                "room_id": rid,
                "uid": int(uid or 0),
                "uname": uname or "",
                "title": title or "",
                "server_start": int(server_start or 0),
                "live_key": live_key or "",
                "source": source or "follow",
                "area": area or "",
            }
        return fresh, rooms

    def _follow_live(self) -> dict[int, dict]:
        """关注列表里正在播的（live_now 只返回在播，不含寻播房间）。"""
        out: dict[int, dict] = {}
        self._follow_failed = False
        try:
            lst, server_ts = self.api.live_now()
        except Exception as e:
            self._follow_failed = True
            self.log("[在播] 拉取失败（本轮不动任何房间）: %s" % e)
            return {}
        for x in lst:
            rid = int(x.get("room_id") or 0)
            if rid <= 0:
                continue
            out[rid] = {
                "room_id": rid,
                "uid": int(x.get("uid") or 0),
                "uname": x.get("uname") or "",
                "title": x.get("title") or "",
                # 分区（「虚拟主播/虚拟日常」）：前端「正在录制」要显示，也便于排查
                "area": "/".join(v for v in (x.get("area_v2_parent_name"),
                                             x.get("area_v2_name")) if v),
                # 服务器时间 - 已播秒数 = 开播时间，不依赖本地时钟
                "server_start": int(server_ts - int(x.get("live_time") or 0)),
                "source": "follow",
            }
        total = int(getattr(self.api, "last_live_total", 0) or 0)
        complete = bool(getattr(self.api, "last_live_complete", True))
        sig = (len(out), total, complete)
        if sig != self._last_follow_sig:
            self.log("[在播] 关注在播 %d 人（接口报告 %d，%s）"
                     % (len(out), total, "已拿全" if complete else "未拿全"))
            self._last_follow_sig = sig
        return out

    # ---------------------------------------------- 24 小时常驻监控（不依赖关注）
    def _load_watch(self, force: bool = False) -> None:
        """热载网页写的常驻监控名单 lists/watch.txt（一行一个 uid）。

        兼容旧 JSON（targets/uids）；文件不存在/损坏 = 空名单，绝不让规则进程起不来；
        mtime 没变就不重复读。
        """
        try:
            mt = os.path.getmtime(self.watch_file)
        except OSError:
            if force:
                self._watch_uids = {}
            return
        if not force and mt == self._watch_mtime:
            return
        self._watch_mtime = mt
        targets: dict[int, dict] = {}
        try:
            with open(self.watch_file, encoding="utf-8") as f:
                head = f.read(1)
                f.seek(0)
                if head == "{":                       # 兼容旧 JSON
                    data = json.load(f) or {}
                    raw = data.get("targets")
                    if raw is None:
                        raw = data.get("uids") or []
                    for t in raw:
                        try:
                            uid = int(t.get("uid") if isinstance(t, dict) else t)
                        except (TypeError, ValueError):
                            continue
                        if uid > 0:
                            targets[uid] = dict(t, uid=uid) if isinstance(t, dict) else {"uid": uid}
                else:
                    for line in f:
                        s = line.strip()
                        if not s or s.startswith("#"):
                            continue
                        try:
                            uid = int(s.split()[0])
                        except (TypeError, ValueError):
                            continue
                        if uid > 0:
                            targets[uid] = {"uid": uid}
        except Exception as e:
            self.log("[监控] 名单读取失败（本轮按空名单处理）: %s" % e)
        old = set(self._watch_uids)
        self._watch_uids = targets
        if not force:
            added = sorted(set(targets) - old)
            gone = sorted(old - set(targets))
            if added or gone:
                self.log("[监控] 名单变更：+[%s] -[%s]，共 %d 个目标"
                         % (",".join(str(x) for x in added[:8]),
                            ",".join(str(x) for x in gone[:8]), len(targets)))

    def _watch_live(self) -> dict[int, dict]:
        """常驻监控：名单里的每个目标**始终**进入 want，跟开播与否无关。

        和 _follow_live 的本质区别：不看关注关系、不看「关注在播」列表，
        而且即使没开播也保持房间连接（B 站离线房间照样能拿到弹幕 WS 凭证并连上）：

          · 开播   → 用官方 live_time 做 server_start，进正式录制场次
          · 未开播 → 用「当天 0 点」做稳定的 server_start，保持 WS 长连接，
                      离线期间的弹幕/礼物/进场也写库；每天一个离线监控场次

        状态接口查询失败时沿用上轮记住的房间号/昵称，照样保持连接，
        绝不会因为一次网络抖动就把 24 小时监控断开。
        """
        self._load_watch()
        uids = sorted(self._watch_uids)
        if not uids:
            return {}
        try:
            st = self.api.live_status(uids)
        except Exception as e:
            self.log("[监控] 状态查询失败（沿用上轮资料，不断连）: %s" % e)
            st = {}
        now = time.time()
        offline_start = int(now // 86400 * 86400)   # UTC 天界，同一天内不变
        # room_init 兜底不带标题：从上一份期望快照里按房间号沿用，避免冷启动丢标题
        prev_titles: dict[int, str] = {}
        try:
            if os.path.exists(self.desired_file):
                old_snap = json.load(open(self.desired_file, encoding="utf-8"))
                for r in old_snap.get("rooms") or []:
                    t0 = str(r.get("title") or "")
                    if t0 and t0 != "未开播 · 24h 监控":
                        prev_titles[int(r.get("room_id") or 0)] = t0
        except Exception:
            pass
        out: dict[int, dict] = {}
        live_uids: list[int] = []
        for uid in uids:
            t = self._watch_uids[uid]
            prev = self._watch_info.get(uid) or {}
            v = st.get(uid) or {}
            # get_status_info_by_uids 被风控时整批为空：按房间号用 room_init 兜底，
            # 否则明明在播也会被判成「未开播」，切到离线监控场次。
            if not v:
                fallback_rid = int(t.get("room_id") or prev.get("room_id") or 0)
                if not fallback_rid:
                    try:
                        import room2uid
                        fallback_rid = room2uid.room_of_uid(uid)[0]
                    except Exception:
                        pass
                if fallback_rid > 0:
                    try:
                        rv = self.api.room_live_status(fallback_rid)
                        if rv and (rv.get("live_status") == 1 or rv.get("uid") == uid):
                            v = rv
                    except Exception:
                        pass
            has_status = bool(v)
            is_live = int(v.get("live_status") or 0) == 1
            seen_live = self._watch_live_seen.get(uid) or {}
            if not has_status and seen_live.get("live"):
                # 两个接口都没数据：按最近一次确认的在播状态处理，server_start 不变，
                # 别把正在播的主播切成「未开播」再切回来。
                is_live = 1
                v = dict(v, live_time=seen_live.get("server_start") or 0,
                         title=seen_live.get("title") or "", room_id=seen_live.get("room_id") or 0)
            rid = int(v.get("room_id") or t.get("room_id") or prev.get("room_id") or 0)
            uname = v.get("uname") or t.get("uname") or prev.get("uname") or ""
            if rid <= 0:
                # 名单只填了 UID 且状态接口被风控（空结果）时，按 UID 从本地库
                # 反查房间号：否则目标会因为拿不到 room_id 被跳过，永远连不上。
                try:
                    import room2uid
                    rid, local_name = room2uid.room_of_uid(uid)
                    uname = uname or local_name or ""
                    if rid > 0:
                        self.log("[监控] UID %s 房间号本地反查 → %s（状态接口无数据）"
                                 % (uid, rid))
                except Exception:
                    pass
            if rid <= 0:
                continue
            area = "/".join(x for x in (v.get("area_v2_parent_name"),
                                        v.get("area_v2_name")) if x) \
                or str(t.get("area") or prev.get("area") or "")
            if is_live:
                live_uids.append(uid)
                # 标题优先用本次查到的；room_init 兜底没给标题时沿用上轮记住的，
                # 别用空标题覆盖（会丢失「小k一下」这类真实标题）。
                title = v.get("title") or seen_live.get("title") \
                    or prev_titles.get(rid, "") or ""
                server_start = int(v.get("live_time") or 0) \
                    or int(seen_live.get("server_start") or 0) or int(now)
                self._watch_live_seen[uid] = {"live": 1, "title": title,
                                             "server_start": server_start, "room_id": rid}
            else:
                title = "未开播 · 24h 监控"
                server_start = offline_start
                if has_status:
                    self._watch_live_seen.pop(uid, None)   # 明确查到未开播才清除粘性
            self._watch_info[uid] = {"uid": uid, "room_id": rid,
                                     "uname": uname, "area": area}
            out[rid] = {
                "room_id": rid,
                "uid": uid,
                "uname": uname,
                "title": title,
                "area": area,
                "server_start": server_start,
                "source": "watch",
                # 1=正在播（正式场次）0=离线（长连接监控场次）
                "watch_live": 1 if is_live else 0,
            }
        self._watch_last = out
        sig = tuple(live_uids)
        if sig != self._watch_sig:
            names = ", ".join((out[r]["uname"] or str(r)) for r in sorted(out)[:6])
            self.log("[监控] 常驻目标 %d 个（在播 %d）：%s"
                     % (len(out), len(live_uids), names or "无"))
            self._watch_sig = sig
        return out

    # ---------------------------------------- 优先录制 / 补位名单（普通名单）
    def _load_simple_list(self, kind: str, force: bool = False) -> dict[int, dict]:
        """热载名单 lists/<名单名>.txt（一行一个 uid，行序即加入顺序）。

        mtime 没变就不重复读；文件缺失/损坏一律当空名单，绝不让规则进程起不来。
        兼容读取旧版 JSON（targets/uids）一会儿， migrate 后就只剩 txt。
        """
        self._ensure_list_slots()
        slot = self.lists[kind]
        label = self._list_label(kind)
        try:
            mt = os.path.getmtime(slot["file"])
        except OSError:
            slot["ok"] = False
            if force:
                slot["targets"] = {}
            return slot["targets"]
        if not force and mt == slot["mtime"]:
            return slot["targets"]
        slot["mtime"] = mt
        targets: dict[int, dict] = {}
        raw_lines = []
        try:
            with open(slot["file"], encoding="utf-8") as f:
                head = f.read(1)
                f.seek(0)
                if head == "{":                 # 兼容旧 JSON（理论上迁移后不再有）
                    data = json.load(f) or {}
                    raw = data.get("targets")
                    if raw is None:
                        raw = data.get("uids") or []
                    for t in raw:
                        try:
                            uid = int(t.get("uid") if isinstance(t, dict) else t)
                        except (TypeError, ValueError):
                            continue
                        if uid > 0:
                            targets[uid] = {"uid": uid, "added_at": len(targets) + 1}
                else:
                    for line in f:
                        s = line.strip()
                        if not s or s.startswith("#"):
                            continue
                        try:
                            uid = int(s.split()[0])
                        except (TypeError, ValueError):
                            continue
                        if uid > 0 and uid not in targets:
                            targets[uid] = {"uid": uid, "added_at": len(targets) + 1}
        except Exception as e:
            self.log("[%s] 名单读取失败（本轮按空名单处理）: %s" % (label, e))
            slot["ok"] = False
        slot["ok"] = True
        old = set(slot["targets"])
        slot["targets"] = targets
        if not force:
            added = sorted(set(targets) - old)
            gone = sorted(old - set(targets))
            if added or gone:
                self.log("[%s] 名单变更：+[%s] -[%s]，共 %d 个"
                         % (label, ",".join(str(x) for x in added[:8]),
                            ",".join(str(x) for x in gone[:8]), len(targets)))
        return targets

    def _new_list_slot(self, kind: str) -> dict:
        """新建一个名单状态槽位（名单名即文件名）。"""
        return {
            "file": os.path.join(self.lists_dir, kind + ".txt"),
            "mtime": 0.0,
            "targets": {},
            "cache": {},      # uid → {live, room_id, uname, title, area, server_start}
            "at": 0.0,        # 上次批量查状态时刻（按 interval 节流）
            "backoff": 0,     # 接口整批空（-412）时的退避秒数
            "sig": None,      # 上次「在播房间集合」签名，日志去重用
        }

    def _ensure_list_slots(self) -> None:
        """运行时发现新名单：网页新建 <名单名>.txt 后，下一轮规则层自动加槽位，无需重启。"""
        for k in list_kinds_all(self.lists_dir):
            if k not in self.lists:
                self.lists[k] = self._new_list_slot(k)

    def _list_slot(self, kind: str) -> dict | None:
        """名单 slot：优先用 self.lists[kind]；未知 kind 返回 None。"""
        return (getattr(self, "lists", {}) or {}).get(kind)

    def _query_list_live(self, kind: str) -> dict[int, dict]:
        """查单个名单的在播（有节流/缓存/退避，沿用旧 _list_live 的语义）。

        与旧实现相比：不再做「关注旁路补录」（那是旧「优先录制名单」专用的
        越权逻辑）；新模型里名单名下的主播和账号关注是并列来源，各查各的。
        """
        self._ensure_list_slots()
        slot = self.lists[kind]
        label = self._list_label(kind)
        targets = self._load_simple_list(kind)
        if not targets:
            slot["cache"] = {}
            return {}
        now = time.time()
        # 2026-12-31 用户要求：连续 -412/-352 触发全局风控门 → 1 分钟内不再查状态接口
        if risk_gate_active():
            _g = risk_gate_info()
            if now - float(slot.get("_gate_log_at") or 0) > 20:
                slot["_gate_log_at"] = now
                self.log("[%s] 风控暂停中（-%s，还剩 %.0fs），本轮不查状态接口"
                         % (label, _g.get("code"), _g.get("left") or 0))
        else:
            interval = max(base, int(slot["backoff"] or 0))
            _gate_ok = True
        base = max(10, int(self.cfg.get(kind + "_alive_interval", 60) or 0) or 60)
        interval = max(base, int(slot["backoff"] or 0))
        cache = slot["cache"]
        if (not risk_gate_active()) and now - float(slot["at"] or 0) >= interval:
            try:
                got = self.api.live_status(sorted(targets)) or {}
            except Exception as e:
                got = {}
                self.log("[%s] 状态查询失败（沿用上轮结论）: %s" % (label, e))
            slot["at"] = now
            hit = 0
            for uid in targets:
                v = got.get(int(uid))
                if not v:
                    continue
                hit += 1
                try:
                    rid = int(v.get("room_id") or targets[uid].get("room_id") or 0)
                except (TypeError, ValueError):
                    rid = 0
                live = 1 if int(v.get("live_status") or 0) == 1 else 0
                cache[int(uid)] = {
                    "uid": int(uid), "room_id": rid,
                    "uname": v.get("uname") or targets[uid].get("uname") or "",
                    "title": v.get("title") or "",
                    "area": "/".join(x for x in (v.get("area_v2_parent_name"),
                                                 v.get("area_v2_name")) if x),
                    "live": live,
                    "server_start": int(v.get("live_time") or 0),
                }
            if hit:
                slot["backoff"] = 0
            else:
                slot["backoff"] = min(120, base * 2)
                self.log("[%s] 状态接口无数据（疑似 -412），%d 秒内沿用旧结论"
                         % (label, slot["backoff"]))
        out: dict[int, dict] = {}
        for uid in targets:
            v = cache.get(int(uid)) or {}
            if not v.get("live"):
                continue
            rid = int(v.get("room_id") or 0)
            if rid <= 0:
                continue
            out[rid] = dict(v, room_id=rid, source=kind)
        slot["cache"] = {u: v for u, v in cache.items() if u in targets}
        sig = tuple(sorted(out))
        if sig != slot["sig"]:
            slot["sig"] = sig
            names = ", ".join((out[r].get("uname") or str(r)) for r in sorted(out)[:6])
            self.log("[%s] 名单 %d 个，在播 %d 个：%s"
                     % (label, len(targets), len(out), names or "无"))
        return out

    def _list_live(self, kind: str) -> dict[int, dict]:
        """兼容旧调用：单个名单的在播字典。"""
        if kind not in (self.lists or {}):
            return {}
        return self._query_list_live(kind)

    def _follow_ring_query(self, source: str) -> dict[int, dict]:
        """读某个关注类来源（"follow" 或 "follow:<账号id>"）的缓存（只读，不打接口）。

        真正打接口在 `_crawl_follow_round_robin`：每 tick 只爬一个账号的关注列表，
        各账号轮流来（用户要求「关注列表在播状态轮流爬取」）。这里只取缓存，
        缓存由槽位维护；"follow"（兼容旧全局关注）没有槽位时用空。
        """
        slots = getattr(self, "_follow_slots", None) or {}
        slot = slots.get(source)
        if slot is None:
            return {}
        return dict(slot.get("cache") or {})

    def _crawl_follow_round_robin(self) -> None:
        """关注列表在播状态「轮流爬取」：每次 tick 最多爬一个账号的关注列表。

        每个 follow:<账号id> 有自己的缓存 slot（at/backoff/cache）。这里把可爬的
        来源排成一圈，指针 _follow_rr 每次前进一格，只让一个来源真正打接口，
        其它来源直接用它的缓存——避免多个账号同时拉关注在播把接口打密（风控）。
        已经拿到明显新数据、到期的来源优先；没到期的跳过。全部未到期则本轮不爬。
        """
        slots = getattr(self, "_follow_slots", None) or {}
        srcs = [s for s in slots if s.startswith("follow:")]
        if self._active_sources:
            srcs = [s for s in srcs if s in self._active_sources]
        if not srcs:
            return
        srcs.sort()
        n = len(srcs)
        now = time.time()
        base = max(10, int(self.cfg.get("follow_alive_interval", 30) or 30))
        start = int(getattr(self, "_follow_rr", 0) or 0) % n
        crawled = 0
        for off in range(n):
            src = srcs[(start + off) % n]
            slot = slots.get(src) or {}
            interval = max(base, int(slot.get("backoff") or 0))
            if now - float(slot.get("at") or 0) < interval:
                continue                       # 这个来源还没到期，轮到下一个
            api = slot.get("api")
            if api is None:
                continue
            try:
                lst, server_ts = api.live_now()
                out = {}
                for x in lst:
                    rid = int(x.get("room_id") or 0)
                    if rid > 0:
                        out[rid] = {
                            "room_id": rid, "uid": int(x.get("uid") or 0),
                            "uname": x.get("uname") or "",
                            "title": x.get("title") or "",
                            "area": "/".join(v for v in (
                                x.get("area_v2_parent_name"), x.get("area_v2_name")) if v),
                            "server_start": int(server_ts - int(x.get("live_time") or 0)),
                            "source": src,
                        }
                slot["cache"] = out
                slot["backoff"] = 0
            except Exception as e:
                slot["backoff"] = min(120, base * 2)
                self.log("[%s] 关注在播爬取失败（沿用上轮缓存）: %s" % (src, e))
            slot["at"] = now
            self._follow_rr = (start + off + 1) % n
            crawled += 1
            break                              # 每轮只爬一个来源
        if crawled:
            self._follow_slots = slots

    def _source_live(self, source: str) -> dict[int, dict]:
        """按来源取在播：名单类 → 名单查询；关注类 → 关注在播（带缓存节流）。"""
        src = str(source or "")
        if src in (self.lists or {}):
            return self._query_list_live(src)
        if src == "follow" or src.startswith("follow:"):
            return self._follow_ring_query(src)
        return {}

    def _any_cookie_api(self) -> BiliApi:
        """随便挑一个有 cookie 的 api（统一批量查询优先用它做主力）。"""
        for aid, api in (getattr(self, "_acct_apis", {}) or {}).items():
            if (getattr(api, "cookie", "") or "").strip():
                return api
        return self.api

    def _query_live_batch(self, uids: list[int]) -> dict[int, dict]:
        """一次批量查多个 uid 的在播状态（合并所有名单，防请求过密）。

        这是用户要求的「单次批量获取多个名单中主播的在播状态」：
        把本轮涉及的 uid 去重后合并成一次 get_status_info_by_uids 请求；
        所有来源共用节流间隔与 -412 退避，自动拆批。
        返回 {uid: 状态 dict}。
        """
        uids = sorted({int(u) for u in (uids or []) if int(u or 0) > 0})
        if not uids:
            return {}
        now = time.time()
        prev = getattr(self, "_batch_live_state", None) or {}
        # 2026-12-31 风控门：激活时直接返回旧缓存，不打状态接口
        if risk_gate_active():
            if now - float(prev.get("_gate_log_at") or 0) > 20:
                prev["_gate_log_at"] = now
                _g = risk_gate_info()
                self.log("[批量] 风控暂停中（-%s，还剩 %.0fs），本轮不查状态接口"
                         % (_g.get("code"), _g.get("left") or 0))
            return dict(prev.get("cache") or {})
        base = max(10, int(self.cfg.get("batch_alive_interval", 30) or 30))
        interval = max(base, int(prev.get("backoff") or 0))
        if now < float(prev.get("next_at") or 0):
            # 节流中也按间隔走，但允许把新的 uid 加进待查
            if now - float(prev.get("at") or 0) < interval:
                return dict(prev.get("cache") or {})
        api = self._any_cookie_api()
        out: dict[int, dict] = {}
        hit = 0
        for i in range(0, len(uids), 50):
            chunk = uids[i:i + 50]
            try:
                got = api.live_status(chunk) or {}
            except Exception:
                got = {}
            hit += len(got)
            out.update(got)
        if hit:
            prev["backoff"] = 0
        else:
            prev["backoff"] = min(120, base * 2)
            self.log("[批量] 状态接口无数据（疑似 -412），%d 秒内沿用旧结论"
                     % prev["backoff"])
        prev["at"] = now
        prev["cache"] = out
        prev["next_at"] = now + max(base, int(prev.get("backoff") or 0))
        self._batch_live_state = prev
        return out

    def _collect_all_live(self) -> dict[int, dict]:
        """收集所有启用来源的在播：各名单 + 各账号关注。

        返回 {room_id: info, "source": 来源 token, "uid": ..., ...}
        同一房间命中多个来源时，保留**优先级最高的来源**（按 priority_order）。
        """
        out: dict[int, dict] = {}
        sources: list[str] = []
        # 所有已建名单（数量不限；存在且非空才查）
        self._ensure_list_slots()
        active = self._active_sources
        for kind in list_kinds_all(self.lists_dir):
            slot = (self.lists or {}).get(kind)
            if slot is None:
                continue
            if active and kind not in active:
                continue
            try:
                if self._load_simple_list(kind):
                    sources.append(kind)
            except Exception:
                pass
        # 账号关注
        for aid in (self._acct_apis or {}):
            if active and ("follow:" + aid) not in active:
                continue
            a = (self.accounts or {}).get(aid) or {}
            if not a.get("enabled", True) or not a.get("follow_enabled", True):
                continue
            if (self._acct_apis.get(aid) and
                    (self._acct_apis.get(aid).cookie or "").strip()):
                sources.append("follow:" + aid)
        # 兼容：没有用账号关注时，仍给 follow 一个位置（旧配置没有 accounts 时靠它）
        if (self.cfg.get("accounts") and "follow" not in sources
                and int(self.cfg.get("legacy_follow", 0) or 0) == 1):
            sources.append("follow")
        # 查各来源在播，按 _prio_value 高的优先覆盖
        for src in sources:
            try:
                live = self._source_live(src)
            except Exception as e:
                self.log("[来源] %s 在播查询失败: %s" % (src, e))
                live = {}
            for rid, st in (live or {}).items():
                cur = out.get(rid)
                if cur is None or self._prio_value(src, (st or {}).get("pref") or 0) > \
                        self._prio_value(cur.get("source") or "", cur.get("pref") or 0):
                    out[rid] = dict(st, source=src)
        return out

    def _orphan_alive(self, rooms: dict[int, dict]) -> set[int]:
        """不在名单里的房间用状态接口确认是否还在播，返回确认在播的 room_id。

        只看 `follow`（关注在播列表）不行：用户复播到一半取关后，那个接口就再也
        不返回这个房间，会被判成「已下播」。这里按 uid 批量查一次真实状态，
        查询失败时保守返回全部（宁可多录，别误停）。
        结果缓存 30 秒：controller 15 秒一轮，不必每轮都打接口。
        """
        now = time.time()
        cache_at, cache_alive, cache_known = getattr(
            self, "_orphan_cache", (0.0, set(), set()))
        if now - cache_at < 30 and set(rooms).issubset(cache_known):
            return {rid for rid in rooms if rid in cache_alive}
        uids = sorted({int(st.get("uid") or 0) for st in rooms.values()} - {0})
        if not uids:
            return set(rooms)
        try:
            st = self.api.live_status(uids)
        except Exception as e:
            self.log("[监视] 状态查询失败（暂不做下播判定）: %s" % e)
            return set(rooms)
        if not st:
            # 批量接口整段返回空：最常见的原因是 -412 限流（`live_status` 内部把非 0 code
            # 吞成空 dict，所以既不抛异常、也看不到错误日志）。这里**不能**按「查不到就
            # 保守保留」处理 —— 那样只要接口一挂，已下播的房间就会一直挂着录
            # （2026-12-10 就是这样攒了 10 个，最长的多录了 7 个多小时）。
            # 改用单房接口兜底：每轮少量、轮转，只信「确认已下播」。
            # 用「已知结论」而不是「查不到就算在播」：
            # _recheck_rooms 每轮只查 6 个，没轮到的房间以前会被当成 alive，
            # 于是 60 秒缓存一过期就"复活"→ worker 重开 → 下一轮又被停，
            # 来回抖动（2026-12-10 01:49 实测：同一房间 3 分钟内开了 3 次）。
            # 这里把 10 分钟内确认过的结论一并算进来，只对从没查过的房间保守保留。
            known = {rid: v for rid, v in self._room_probe.items() if rid in rooms}
            dead = {rid for rid, v in known.items()
                    if _probe_dead(v, str((rooms.get(rid) or {}).get("live_key") or ""),
                                   now)}
            dead |= self._recheck_rooms(rooms)
            alive = set(rooms) - dead
            if dead:
                self.log("[监视] 批量状态接口无数据，room_init 兜底确认下播 %d 个"
                         % len(dead))
            # 故意不写 30 秒缓存：接口挂着的时候，缓存只会让兜底轮转更慢
            # （68 个房间 × 6 个/轮 × 30 秒 ≈ 5.7 分钟才转一圈）。
            # `_recheck_rooms` 自己有「同房间 60 秒内不重复查」，请求量不会变多。
            return alive
        alive: set[int] = set()
        for rid, info in rooms.items():
            uid = int(info.get("uid") or 0)
            v = st.get(uid) if uid else None
            if not v or int(v.get("live_status") or 0) == 1:
                alive.add(rid)            # 查不到结果的也保留，别误停
        self._orphan_cache = (now, alive, set(rooms))
        return alive

    def _probe_file(self) -> str:
        return os.path.join(self.base, "data", "room_probe.json")

    def _load_probe(self) -> dict[int, tuple]:
        """读上次的复核结论（room_init 结果）。重启后沿用，避免把已确认下播的房间重开一次。

        元组是 (时间, live_status, live_key, 开播时间)。live_key 用来把「下播」结论绑到具体一场：
        同一场一直有效（不会收尾又被列表开起来），换了新场立刻失效（不漏录）。
        老文件只有前两项，读进来 live_key 记空串、按 60 秒老规则处理。
        """
        try:
            with open(self._probe_file(), encoding="utf-8") as f:
                d = json.load(f) or {}
            out: dict[int, tuple] = {}
            for k, v in d.items():
                try:
                    lk = str(v[2]) if len(v) > 2 else ""
                    st_ts = int(v[3]) if len(v) > 3 and v[3] else 0
                    out[int(k)] = (float(v[0]), int(v[1]), lk, st_ts)
                except (TypeError, ValueError, IndexError):
                    continue
            return out
        except Exception:
            return {}

    def _save_probe(self) -> None:
        try:
            out = {}
            for k, v in list(self._room_probe.items())[-4000:]:
                out[str(k)] = [round(float(v[0]), 1), int(v[1]),
                               (v[2] if len(v) > 2 else ""),
                               (int(v[3]) if len(v) > 3 and v[3] else 0)]
            _atomic_json(self._probe_file(), out)
        except Exception:
            pass

    def _recent_content(self, live_key: str, within: int = CONTENT_GRACE_SEC) -> bool:
        """这场最近有没有「内容事件」（弹幕/礼物/舰长/SC/表情，进场不算）。

        `room_init` 的 `live_status` 也有延迟（实测某个在播房间返回 0）。接口说下播、
        但数据库里最近一分钟还有内容事件 —— 以实际数据为准，别停也别判。
        """
        if not live_key:
            return False
        try:
            now_ms = int(time.time() * 1000)
            rows = self._q("SELECT count(*) FROM events WHERE live_key=? AND ts>? AND type<>4",
                           (str(live_key), now_ms - int(within) * 1000))
            return bool(rows and int(rows[0][0] or 0) > 0)
        except Exception:
            return False

    def _room_probe_info(self, rid: int) -> tuple[bool | None, int]:
        """单房真实开播状态 + 当前场次开播时间（Unix 秒，取不到为 0）。

        返回 (alive, live_start_time)；alive 为 None 表示查不到（风控/网络）。
        先走 room_init（live_status + live_time）；被 -412 风控时退回 getInfoByRoom
        （room_info.live_status + room_info.live_start_time）。
        live_start_time 用于纠正「搜索接口 live_time 是昨天旧场次开播时间」的问题：
        搜到的候选如果是今天新开的一场，搜索返回的 live_time 还停在昨天旧值，
        直接拿它当 server_start，卡片上「开播 昨天 21:36」看着就像昨天的直播间。
        """
        try:
            d = self.api.get(
                "https://api.live.bilibili.com/room/v1/Room/room_init?id=%d" % int(rid),
                retries=1)
            if int(d.get("code") or 0) == 0:
                data = d.get("data") or {}
                ls = data.get("live_status")
                if ls is not None:
                    st = int(ls) == 1
                    lt = to_ts(data.get("live_time")) if st else 0
                    return st, (lt if lt > 0 else 0)
        except Exception:
            pass
        try:
            d = self.api.get(
                "https://api.live.bilibili.com/xlive/web-room/v1/index/getInfoByRoom?room_id=%d"
                % int(rid), retries=1)
            if int(d.get("code") or 0) == 0:
                ri = (d.get("data") or {}).get("room_info") or {}
                ls = ri.get("live_status")
                if ls is not None:
                    st = int(ls) == 1
                    lt = int(ri.get("live_start_time") or 0) if st else 0
                    return st, (lt if lt > 0 else 0)
        except Exception:
            pass
        return None, 0

    def _room_is_alive(self, rid: int) -> bool | None:
        """单房真实开播状态：True/False；查不到（风控/网络）返回 None。"""
        return self._room_probe_info(rid)[0]

    def _recheck_rooms(self, rooms: dict[int, dict], budget: int = 10) -> set[int]:
        """关注在播接口整段被限流时的兜底：用单房接口 room_init 逐个确认。

        为什么需要：`get_status_info_by_uids`（批量）会整段返回 `-412 request was banned`，
        一挂就是几十分钟。这期间 `_follow_live()` 拿空、`_orphan_alive()` 也查不出东西，
        于是**已经下播的房间会一直挂着录**（2026-12-10 攒了 10 个，其中一个录了 7.5 小时）。
        `room_init` 是单房间接口，风控宽得多（实测 0.55 秒一个连查 68 个都正常）。

        三条自我约束：
        · 每轮最多查 `budget`（10）个：静默够久的优先，再按「上次确认时间」轮转；
        · 同一个房间 60 秒内不重复查（结果缓存 `_room_probe`），controller 15 秒一轮；
        · 任何异常 / 非 0 code / 缺字段都**不下结论**（不写缓存、不当下播），宁可多录。

        返回「确认已下播」的 room_id 集合（`live_status != 1`，含 2=轮播：主播已经下播了）。
        """
        now = time.time()
        # 2026-12-31 22:16 修：风控门激活时**不能**直接 return set()。
        # 之前这样写 → room_init 被 -412 时门一直开 → 永不复核 → 下播房永不停。
        # 现在让复核继续：room_init 若 -412 会自动退到 getInfoByRoom（该接口可用）。
        # 风控退避：`room_init` 正常时 0.4 次/秒没问题，但整个 IP 被打进风控后
        # 每个请求都回 -352/-412，继续打只会把冷却时间拖得更长（连 WS 鉴权都会被拒，
        # 表现为「房间在录但一条弹幕也收不到」）。这里一旦连着遇到错误就停 10 分钟。
        if now < float(getattr(self, "_probe_pause_until", 0) or 0):
            return set()
        probe: dict[int, tuple] = getattr(self, "_room_probe", {})
        self._room_probe = probe
        # 排序：**静默够久的房间先查**，再按「上次确认时间」轮转。
        # 只按上次确认时间排队时，刚下播的房间可能排在一堆在播房间后面，
        # 一轮 15 秒 × 60 秒缓存 × 房间数/预算，最坏要等两三分钟才轮到，
        # 现象就是「下播好几分钟才停」（2026-12-13 用户报的正是这个）。
        # 静默判定直接用库里最后一条内容事件，一次 IN 查询，别逐个房间连库。
        quiet: set[int] = set()
        try:
            lks = {int(r): str((rooms.get(r) or {}).get("live_key") or "") for r in rooms}
            want_lk = [x for x in lks.values() if x]
            last: dict[str, int] = {}
            if want_lk:
                rows = self._q(
                    "SELECT live_key, max(ts) FROM events WHERE live_key IN (%s) "
                    "GROUP BY live_key" % ",".join("?" * len(want_lk)), tuple(want_lk))
                last = {str(r[0]): int(r[1] or 0) for r in rows}
            now_ms = int(now * 1000)
            for rid, lk in lks.items():
                if lk and now_ms - last.get(lk, 0) >= CONTENT_GRACE_SEC * 1000:
                    quiet.add(rid)
        except Exception:
            quiet = set()
        # 轮转公平性：主键用「上次复核时间」（最久没查的先查），静默房只作次级优先。
        # 以前静默优先是主键：只要静默房数量 ≥ budget，且它们一直在静默，非静默房
        # 就永远排不进 todo（827096 的 probe 一直是 18:35 的旧结论，开播时间纠正不了）。
        todo = sorted(rooms, key=lambda r: (probe.get(int(r), (0.0, 0))[0],
                                            0 if int(r) in quiet else 1)
                      )[:max(1, budget)]
        dead: set[int] = set()
        ok = 0
        fails = 0
        for rid in todo:
            rid = int(rid)
            ts = (probe.get(rid) or (0.0,))[0]
            if now - ts < 60:
                continue
            lk = str((rooms.get(rid) or {}).get("live_key") or "")
            ls = None
            start_ts = 0
            try:
                d = self.api.get(
                    "https://api.live.bilibili.com/room/v1/Room/room_init?id=%d" % rid,
                    retries=1)
                if int(d.get("code") or 0) != 0:
                    raise ValueError("code=%s" % d.get("code"))
                data = d.get("data") or {}
                if data.get("live_status") is None:
                    raise ValueError("没有 live_status")
                ls = int(data.get("live_status"))
                if ls == 1:
                    start_ts = to_ts(data.get("live_time"))
            except Exception:
                pass
            if ls is None:
                # room_init 被风控（-412 全局）时退回 getInfoByRoom；两者都失败才算查询失败
                alive, got_start = self._room_probe_info(rid)
                if alive is None:
                    fails += 1
                    if fails >= 2:
                        # 连续两次失败基本就是整段被风控了：停 10 分钟，别再火上浇油
                        self._probe_pause_until = now + 600
                        self.log("[状态兜底] 复核连续失败（疑似风控），暂停 10 分钟")
                        break
                    continue                     # 单次失败不下结论，下一轮再试
                ls = 1 if alive else 0
                start_ts = int(got_start or 0)
            else:
                fails = 0
            # 已知的当前场次开播时间：同一场（live_key 相同）沿用上次记录，换了场就丢
            _old_probe = probe.get(rid)
            if (not start_ts) and (_old_probe is not None) and (len(_old_probe) > 3):
                if str(_old_probe[2]) == lk:
                    start_ts = _probe_start(_old_probe)
            # 都拿不到真实值时，退而沿用房间字典里已有的 server_start（worker 回带的场次开播时间）
            if not start_ts:
                start_ts = to_ts((rooms.get(rid) or {}).get("server_start"))
            probe[rid] = (now, ls, lk, int(start_ts if ls == 1 else 0))
            ok += 1
            if ls != 1:
                # 接口说下播、但这场最近一分钟还有内容事件 → 以实际数据为准（record 为准），
                # 记成"在播"，免得每 75 秒判一次下播又被 60 秒静默救回来（日志噪音 + 空指令）。
                if self._recent_content(lk):
                    probe[rid] = (now, 1, lk, 0)
                    self.log(f"[状态兜底] {rid} 接口说下播，但 {CONTENT_GRACE_SEC} 秒内还有内容事件，按在播处理")
                    continue
                dead.add(rid)
        if ok:
            self._save_probe()           # 结论落盘：重启后不用把已下播的房间再开一遍
        if ok and (dead or now - float(getattr(self, "_probe_log_at", 0) or 0) > 300):
            self._probe_log_at = now
            self.log("[状态兜底] room_init 复核 %d 个，确认已下播 %d 个" % (ok, len(dead)))
        return dead

    def _discover_alive(self, rooms: dict[int, dict]) -> tuple[set[int], dict[int, str]]:
        """寻播房间批量查开播状态，返回 (仍确认在播的 room_id, {room_id: 分区})。

        顺便把分区带回来：升级前就在录的老场次 recorder_state 里没有 area，
        用它补上，前端「正在录制」才能显示分区。
        """
        uids = sorted({int(st.get("uid") or 0) for st in rooms.values()} - {0})
        if not uids:
            return set(), {}
        try:
            st = self.api.live_status(uids)
        except Exception as e:
            self.log("[寻播] 状态查询失败（本轮不判下播）: %s" % e)
            return set(rooms), {}      # 查询失败就当都还活着，避免误停
        alive: set[int] = set()
        areas: dict[int, str] = {}
        for rid, info in rooms.items():
            uid = int(info.get("uid") or 0)
            v = st.get(uid) if uid else None
            if not v:
                alive.add(rid)         # 查不到结果，保守保留
                continue
            if int(v.get("live_status") or 0) == 1:
                alive.add(rid)
            area = "/".join(x for x in (v.get("area_v2_parent_name"),
                                        v.get("area_v2_name")) if x)
            if area:
                areas[rid] = area
        return alive, areas

    def _recorded_rooms(self) -> set[int]:
        rows = self._q("SELECT DISTINCT room_id FROM sessions")
        return {int(r[0]) for r in rows if r[0]}

    def _idle_rooms(self) -> set[int]:
        """因「闲置断开」（discover_idle_timeout 无互动）被停过的房间。

        寻播只排除这些房间，不再排除全部历史录过的房间（2026-12-18）。
        内存里维护 `self._idle`（`_load_seen` 载入、`_trim_idle_discover` 写入、
        `_save_seen` 落盘到 `discover_seen.json` 的 `idle` 表）。
        """
        return set(self._idle)

    def _events_sum(self, room_ids: list[int]) -> int:
        ids = [int(r) for r in room_ids if r]
        if not ids:
            return 0
        q = ",".join("?" * len(ids))
        rows = self._q(
            "SELECT count(*) FROM events e JOIN sessions s ON s.live_key=e.live_key "
            "WHERE s.room_id IN (%s) AND s.status='recording'" % q, ids)
        return int(rows[0][0]) if rows else 0

    # ------------------------------------------------------------------ 决策
    def _src_cfg(self, src: str, key: str, default) -> int:
        """来源参数：disc_<src>_<key>，空/非法 → default。"""
        v = self.cfg.get("disc_%s_%s" % (src, key))
        try:
            return int(v) if v not in (None, "") else int(default)
        except (TypeError, ValueError):
            return int(default)

    def _resolve_area_tokens(self, tokens: list[str]) -> list[tuple[int, int, str]]:
        """把分区配置（名字或数字）解析成 (parent_area_id, area_id, 显示名)。

        数字 → 大分区 id（area_id=0）；名字 → 先子分区精确匹配，再大分区精确/
        模糊匹配。目录缓存一天，解析结果按 (词表, 目录时间) 缓存（避免每轮重复
        解析、重复打「没匹配到」日志）；拉不到目录时返回 []，该来源本轮空转。
        """
        tokens = [str(t).strip() for t in (tokens or []) if str(t).strip()]
        if not tokens:
            return []
        now = time.time()
        if self._area_dir is None or now - self._area_dir_at > 86400:
            try:
                self._area_dir = self.api.area_directory() or []
            except Exception as e:
                self.log("[寻播] 分区目录拉取失败: %s" % e)
                self._area_dir = self._area_dir or []
            self._area_dir_at = now
        if not self._area_dir:
            return []
        ck = (tuple(tokens), self._area_dir_at)
        if ck in self._resolved_cache:
            return self._resolved_cache[ck]
        parents: dict[str, int] = {}
        subs: dict[str, tuple[int, int]] = {}
        for cat in self._area_dir:
            if cat.get("name"):
                parents.setdefault(cat["name"], int(cat["id"]))
            for s in cat.get("subs") or []:
                if s.get("name"):
                    subs.setdefault(s["name"], (int(s.get("parent_id") or cat["id"]),
                                                int(s["id"])))
        out: list[tuple[int, int, str]] = []
        for w in tokens:
            if w.isdigit():
                out.append((int(w), 0, "大分区" + w))
            elif w in parents:
                # 父分区优先：「购物」既是父分区名、又是它自己的一个子分区名，
                # 界面上勾父级表示「整个分区」，这里必须解析成 (16, 0) 而不是子分区
                out.append((parents[w], 0, w))
            elif w in subs:
                pid, aid = subs[w]
                out.append((pid, aid, w))
            else:
                sub_hit = [k for k in subs if w in k]
                par_hit = [k for k in parents if w in k]
                if sub_hit:
                    pid, aid = subs[sub_hit[0]]
                    out.append((pid, aid, sub_hit[0]))
                elif par_hit:
                    out.append((parents[par_hit[0]], 0, par_hit[0]))
                else:
                    self.log("[寻播] 分区「%s」没匹配到任何分区，跳过" % w)
        seen2, uniq = set(), []
        for t in out:
            if t[:2] not in seen2:
                seen2.add(t[:2])
                uniq.append(t)
        self._resolved_cache[ck] = uniq
        return uniq

    def _src_items(self, src: str) -> list:
        """来源的条目序列（一轮按顺序走完，条目之间间隔 gap 秒）。

          search      → 关键词（disc_search_kw）
          area_latest → 分区（disc_area_latest_areas）→ [(parent_id, area_id, 名)]
          area_rec    → 分区（disc_area_rec_areas）→ 同上
          rec         → 页码 1..disc_rec_pages
        """
        if src == "search":
            return list(self.disc_search_kw)
        if src == "rec":
            n = self._src_cfg("rec", "pages", 6)
            return list(range(1, max(1, n) + 1))
        toks = self._split_kw(self.cfg.get("disc_%s_areas" % src))
        return self._resolve_area_tokens(toks)

    # ---------------------------------------------------------------- 寻播调度
    def _discover_tick(self, slots: int, want: dict[int, dict]) -> None:
        """寻播调度：四类来源各自独立计时，每 tick 最多发一个请求。

          来源            条目序列            条目间隔        轮间间隔
          search          关键词              10s             1min
          area_latest     分区                10s             1min
          area_rec        分区                10s             1min
          rec             页码 1..N           10s             1min

        到期来源里取「最早该跑的」执行：多来源不会互相饿死，也不会并发刷接口。
        tick 间隔 ≥ poll_interval（默认 15s），天然给 10s 条目间隔兜了底。
        """
        if slots <= 0:
            return
        # 冷却期已过的房间放回候选池（下播重开算新场次）
        self._prune_seen()
        if self._verify_discover_health():
            self.log("[寻播] 上轮的寻播房间确认收到 0 条（疑似鉴权被拒），本轮暂停")
            return
        now = time.time()
        due: list[tuple[float, str]] = []
        for src in self.disc_src_order:
            st = self._sched.setdefault(src, {"cursor": 0, "next_at": 0.0, "round": 0})
            # 没配条目的来源（搜索词为空 / 分区没匹配上 / pages=0）直接挂起，
            # 不占用调度机会——否则它一直最早到期，每 tick 空跑把别的来源饿死
            if not self._src_items(src):
                st["next_at"] = now + max(
                    DISC_ROUND_DEFAULT, self._src_cfg(src, "round", self.discover_interval))
                continue
            if now >= float(st.get("next_at") or 0.0):
                due.append((float(st.get("next_at") or 0.0), src))
        if not due:
            return
        # 只按「最早该跑」排序，next_at 相同时保持 disc_src 里的配置顺序
        # （直接 sort 元组会退化成本源名字母序，把用户配的优先级打乱）
        due.sort(key=lambda x: x[0])
        src = due[0][1]
        try:
            self._discover_one(src, slots, want)
        except Exception as e:
            # 失败也要推进计时：否则网络抖动会让这个来源每 tick 狂重试
            self.log("[寻播] %s 拉取失败: %s" % (DISC_LABEL.get(src, src), e))
            self._sched[src]["next_at"] = now + max(DISC_GAP_DEFAULT, self._src_cfg(src, "gap", DISC_GAP_DEFAULT))
            self._sched[src]["last"] = {
                "at": int(now), "item": "", "cands": 0, "started": 0, "rooms": [],
                "ok": False, "error": str(e)[:160]}

    def _fix_cand_start(self, cands: list[dict], src: str) -> None:
        """纠正候选自带的开播时间（live_time）字段。

        搜索接口给的是 "YYYY-MM-DD HH:MM:SS" 字符串，旧代码直接用 int(live_time or 0)
        会抛 ValueError → 整个寻播来源被当成"拉取失败"重试；统一换成 Unix 秒。
        另外搜索结果的 live_time 可能是主播上一场的开播时间（昨天）：先用 room_probe
        里「当前在播」的真实开播时间兜底（30 分钟内）；没有记录的留给候选复核
        时的 _room_probe_info 补齐真实的 live_start_time。
        """
        probe = getattr(self, "_room_probe", {}) or {}
        now = time.time()
        for c in cands or []:
            try:
                c["live_time"] = to_ts(c.get("live_time"))
            except Exception:
                c["live_time"] = 0
            try:
                rid = int(c.get("room_id") or 0)
            except Exception:
                rid = 0
            if rid > 0:
                v = probe.get(rid)
                if v is not None and int(v[1]) == 1 and now - float(v[0]) <= 1800:
                    st = _probe_start(v)
                    if st > int(c.get("live_time") or 0):
                        c["live_time"] = st

    def _discover_one(self, src: str, slots: int, want: dict[int, dict]) -> None:
        """跑来源的一个条目，结束后安排下一次（还有条目 → gap；走完一轮 → round）。"""
        st = self._sched[src]
        items = self._src_items(src)
        if not items:
            # 没配条目（搜索词为空 / 分区都没匹配上 / pages=0）：挂起，等配置热载
            st["next_at"] = time.time() + max(
                DISC_ROUND_DEFAULT, self._src_cfg(src, "round", self.discover_interval))
            return
        idx = int(st.get("cursor") or 0) % len(items)
        item = items[idx]
        label = DISC_LABEL.get(src, src)
        rnd = int(st.get("round") or 0)
        item_txt = self._item_text(src, item)
        if src == "search":
            cands = self.api.search_live(item, page=1 + (rnd % 2))
        elif src == "rec":
            cands = self.api.discover_candidates(int(item))
        else:
            pid, aid, alabel = item
            sort = "latest" if src == "area_latest" else "rec"
            # 优先真分区列表接口（需要 w_webid）；拿不到/风控冷却时自动退回
            # 推荐流深页 + 分区过滤，页码随轮次轮换
            cands = self.api.area_candidates([(pid, aid)], page=1 + (rnd % 6), sort=sort)
            self._note_area_risk()
        self._fix_cand_start(cands, src)
        started = self._pick_candidates(cands, slots, want, src)
        self.log("[寻播] %s · %s：候选 %d，启动 %d"
                 % (label, item_txt, len(cands or []), len(started)))
        # 记下本次结果：网页「直播」页要显示「成功：获取到 N 个 / 谁被加入录制」
        st["last"] = {
            "at": int(time.time()),
            "item": item_txt,
            "cands": len(cands or []),
            "started": len(started),
            "rooms": [{
                "room_id": int(rid),
                "uid": int((want.get(rid) or {}).get("uid") or 0),
                "uname": (want.get(rid) or {}).get("uname") or "",
                "title": (want.get(rid) or {}).get("title") or "",
                "area": (want.get(rid) or {}).get("area") or "",
            } for rid in started],
            "ok": True,
            "error": "",
        }
        # 安排下一次：条目间 gap 秒；走完一轮 → round 秒后从条目 0 重来
        st["cursor"] = idx + 1
        if st["cursor"] >= len(items):
            st["cursor"] = 0
            st["round"] = rnd + 1
            st["next_at"] = time.time() + max(
                5, self._src_cfg(src, "round", self.discover_interval))
        else:
            st["next_at"] = time.time() + max(1, self._src_cfg(src, "gap", DISC_GAP_DEFAULT))
        # 下一次要跑什么（前端显示「倒计时 N 秒后 …」）
        nidx = int(st["cursor"]) % len(items)
        st["next_item"] = self._item_text(src, items[nidx])
        st["items_n"] = len(items)

    def _item_text(self, src: str, item, rnd: int = 0) -> str:
        """一个条目的中文描述，网页和日志共用（网页「倒计时 N 秒后 搜索关键词「弹唱」」）。"""
        if src == "search":
            return "搜索关键词「%s」" % item
        if src == "rec":
            return "查看推荐流第 %s 页" % item
        try:
            _pid, _aid, alabel = item
        except (TypeError, ValueError):
            return str(item)
        if src == "area_latest":
            return "查看分区「%s」最新开播" % alabel
        return "查看分区「%s」推荐直播" % alabel

    def _sync_disc_sched(self, now: float) -> None:
        """只刷新给网页看的字段（下一次要跑什么、有几个条目），不动调度时间。

        没有空位 / 寻播关闭时 `_discover_tick` 根本不会跑，但网页还是要显示
        「四个来源各自下一次干什么、还有多久」—— 所以在每轮决策末尾无条件同步一次。
        """
        for src in self.disc_src_order:
            st = self._sched.setdefault(src, {"cursor": 0, "next_at": 0.0, "round": 0})
            try:
                items = self._src_items(src)
            except Exception:
                items = []
            st["items_n"] = len(items)
            if items:
                idx = int(st.get("cursor") or 0) % len(items)
                st["next_item"] = self._item_text(src, items[idx])

    def _note_area_risk(self) -> None:
        """分区接口进入风控冷却时提示一次（同一冷却窗口只打一行日志）。"""
        until = float(getattr(self.api, "area_risk_until", 0) or 0)
        if until <= time.time() or int(until) == int(self._area_risk_logged or 0):
            return
        self._area_risk_logged = until
        self.log("[寻播] 分区接口触发风控冷却（-352），%.0f 秒内改走推荐流兜底"
                 % max(0, until - time.time()))

    def _pick_candidates(self, cands, slots: int, want: dict[int, dict],
                         src: str) -> list[int]:
        """过滤 + 打分 + 按名额填 want（每个请求最多启动 3 个，防鉴权风暴）。

        词表用来源自己的（留空继承全局）；黑名单 uid 是全局的。
        返回本次计划启动的 room_id。

        只排除「正在录/刚被选中冷却中/因闲置断开过」的房间（2026-12-18 改）：
          · 以前这里排掉 `SELECT DISTINCT room_id FROM sessions` 里所有历史房间（13299 个，
            其中 12792 个是寻播自己录过的）—— 等于「寻播录过一次就永久拉黑」，
            寻播池被自己吃空、日志满屏「候选 N 启动 0」。现改为只排除因
            `discover_idle_timeout` 无互动被断开的房间（见 `_idle_rooms`）。
          · 同一个正在播的房间不重复加入（rid in want）。
        """
        f = (self._filters or {}).get(src) or (self._filters or {}).get(None) or {}
        idle_rooms = self._idle_rooms()
        scored = []
        for c in cands or []:
            rid = int(c.get("room_id") or 0)
            if rid <= 0 or rid in want or rid in idle_rooms or rid in self._seen:
                continue
            uid = int(c.get("uid") or 0)
            if uid and uid in self.discover_black_uids:
                continue
            title = c.get("title") or ""
            uname = c.get("uname") or ""
            if any(w in title for w in f.get("black_title_kw") or []):
                continue
            if any(w in uname for w in f.get("black_uname_kw") or []):
                continue
            if f.get("black_areas") and self._area_hit(f["black_areas"], c):
                continue
            score, hits = self._score_candidate(title, uname, c, src)
            # 来源本身就是用户偏好（指定分区/指定关键词），给保底分：
            # 容量收敛时不至于排在无命中的随机推荐房前面先被踢。
            if src in ("area_latest", "area_rec") and score < 3:
                score, hits = 3, (hits or "指定分区")
            elif src == "search" and score < 1:
                score, hits = 1, (hits or "搜索词")
            scored.append((score, rid, c, hits))
        if not scored:
            return []
        scored.sort(key=lambda x: (-x[0], str(x[2].get("live_time") or "")))
        # 候选必须是「此刻真的在播」：搜索/分区/推荐接口给的 live_status=1 经常是
        # 残留（实测已下播的房间 search 仍返回 live_status=1，room_init/批量状态
        # 都是 0）。不过滤的话会反复捞回刚被停掉的死房：
        #   捞入 → 下一轮 room_init 判下播 → 停 → 冷却 300s 过期 → 再被捞回。
        # 2026-12-19 实测今天 2348 次命中里有 1013 次是同一批 ~155 个房间被重复捞回
        # （7072933 被命中 46 次、1934304632 44 次）。
        # 真去重：先用本进程已有的复核结论（room_probe），再把筛选后前 8 个候选做
        # 一次 room_init 复核（每 15s 轮询最多 8 次，频率与 _recheck_rooms 同量级）；只排除「明确确认下播」的（live_status!=1），
        # 查询失败/风控一律保守保留（宁可多试，不误杀在播的房）。已确认下播的进
        # 冷却表（_seen）并延长冷却：冷却过期后下轮还会再查一次，真开播了能被捞回。
        # 排序已在上面做过（优先词分高的在前），这里按顺序复核，保证高分候选先被验。
        live_checked: dict[int, dict] = {}
        _cand_map = {int(c.get("room_id") or 0): c for c in (cands or [])}
        probe = getattr(self, "_room_probe", {}) or {}
        now_chk = time.time()
        for _s, rid, c, _h in scored:
            v = probe.get(rid)
            if v is not None and int(v[1]) == 0:
                # room_probe 的「下播」结论：绑在场次上（live_key = "<room>_<开播秒>"）。
                # 2026-12-20：以前只认 1800 秒窗口，30 分钟后同一场（候选 live_time 相同）
                # 的已下播房又被搜索捞回来录一次（1992694920 反复在 11:21/11:56/…/20:36 被选中）。
                # 现在：候选的 live_time（开播时间戳）能对上 probe 的场次 → 结论一直有效；
                # 对不上（新场次）或老格式（没有 live_key）→ 才退回 1800 秒窗口。
                _plk = str(v[2]) if len(v) > 2 else ""
                _cstart = to_ts(c.get("live_time"))
                _same_scene = bool(_plk and _cstart and _plk == f"{int(rid)}_{int(_cstart)}")
                if _same_scene or now_chk - float(v[0]) <= 1800:
                    live_checked[rid] = {"dead": True}
        keep = []
        need = [rid for _s, rid, _c, _h in scored if rid not in live_checked]
        # 2026-12-20：复核名额只有前 8 个（need[:8]），候选多的时候排在后面的
        # 历史「已下播」房（probe 里有结论的）会没轮到复核被直接放行 →
        # 被寻播录几十秒又被状态兜底停掉，冷却 600 秒后又被捞回。
        # 这类「probe 有结论的候选」排到复核队列前面，保证被重新核验。
        if need:
            _pnow = time.time()

            def _has_recent_probe(r):
                v0 = probe.get(int(r))
                try:
                    return (isinstance(v0, (tuple, list)) and len(v0) > 1
                            and _pnow - float(v0[0] or 0) <= 24 * 3600)
                except (TypeError, ValueError):
                    return False
            need.sort(key=lambda r: 0 if _has_recent_probe(r) else 1)
        if need and not getattr(self, "_cand_probe_paused", 0) > now_chk:
            fails = 0
            t0 = time.time()
            for rid in need[:8]:
                if rid in live_checked:
                    continue
                if time.time() - t0 > 8.0:
                    break                       # 时间预算：别把 15s 的 tick 拖太久
                try:
                    alive, live_start = self._room_probe_info(rid)
                    if alive is None:
                        raise ValueError("room_init/getInfoByRoom 均失败")
                    fails = 0
                    _cand_lt = to_ts((_cand_map.get(rid) or {}).get("live_time"))
                    _scene_lk = f"{int(rid)}_{int(_cand_lt or live_start or 0)}" if (_cand_lt or live_start) else ""
                    if not alive:
                        live_checked[rid] = {"dead": True}
                        self._seen[rid] = time.time()
                        self._seen_dirty = True
                        probe[rid] = (now_chk, 0, _scene_lk, 0)
                    else:
                        live_checked[rid] = {"dead": False, "live_start": live_start}
                        probe[rid] = (now_chk, 1, _scene_lk, int(live_start or 0))
                except Exception:
                    fails += 1
                    live_checked[rid] = {"dead": False}   # 查不了：保守保留
                    if fails >= 2:
                        self._cand_probe_paused = now_chk + 600
                        self.log("[寻播] 候选复核连续失败（疑似风控），10 分钟内改用已知结论过滤")
                        break
                finally:
                    try:
                        time.sleep(0.15)          # 小间隔：避免连续 room_init 把 IP 打进风控
                    except Exception:
                        pass
        dead_n = 0
        dead_ids: list[int] = []
        for item in scored:
            _s, rid, _c, _h = item
            if (live_checked.get(rid) or {}).get("dead"):
                dead_n += 1
                dead_ids.append(rid)
                continue
            keep.append(item)
        if dead_n:
            self.log("[寻播] 候选复核：%d 个已下播候选被剔除（%s）"
                     % (dead_n, "、".join(str(r) for r in dead_ids[:6])))
        scored = keep
        if not scored:
            return []
        limit = min(slots, 3)
        started: list[int] = []
        for score, rid, c, hits in scored:
            if len(started) >= limit:
                break
            self._seen[rid] = time.time()
            cand_start = to_ts(c.get("live_time"))
            # 搜索接口返回的 live_time 可能是主播上一场的开播时间（实测 2026-12-19：
            # 827096 今天 15:59 新开播，搜索仍给昨天 22:07 → 卡片「开播 昨天 22:07」）。
            # 候选复核时拿到真实当前场次开播时间（room_init/getInfoByRoom 的
            # live_start_time）就优先用它；拿不到才退回候选自带的 live_time / 发现时刻。
            verified_start = int((live_checked.get(rid) or {}).get("live_start") or 0)
            if verified_start > 0 and cand_start > 0 and verified_start > cand_start:
                # 只接受「比候选自带时间更新」的：避免把旧场次时间当新值
                server_start = verified_start
            elif verified_start > 0 and cand_start <= 0:
                server_start = verified_start
            else:
                server_start = cand_start or verified_start or int(time.time())
            want[rid] = {
                "room_id": rid,
                "uid": int(c.get("uid") or 0),
                "uname": c.get("uname") or "",
                "title": c.get("title") or "",
                # 推荐流条目没有开播时间（live_time 字段缺失），兜底用发现时刻；
                # 分区·最新开播/搜索已在接口层补齐真实开播时间
                "server_start": server_start,
                "source": "discover",
                # 来自哪个寻播来源：重启后按来源词表补算优先词分用
                "via": src,
                # 分区（前端展示 + 回写到 sessions.area）
                "area": "/".join(v for v in (c.get("parent_area_name"),
                                             c.get("area_name")) if v),
                # 优先词分：名额不足时按它决定谁先出局（0 = 没命中任何词）
                "pref": score,
            }
            self._discover_pref[rid] = score
            self._discover_hits[rid] = hits
            started.append(rid)
            area_txt = "/".join(x for x in (c.get("parent_area_name"),
                                            c.get("area_name")) if x)
            if area_txt and self._area_memo.get(rid) != area_txt:
                # 挑选时就把分区记下来：之后即使状态接口限流，前端也能一直显示分区
                self._area_memo[rid] = area_txt
                self._area_memo_dirty = True
            self.log("[寻播] 命中（%s，优先词分 %d%s）%s room %d%s"
                     % (DISC_LABEL.get(src, src), score,
                        ("，" + hits) if hits else "，无命中",
                        c.get("uname") or "", rid,
                        (" 分区 " + area_txt) if area_txt else ""))
        if started:
            self._pending_discover.append((started, time.time()))
            self._seen_dirty = True
        return started

    def _verify_discover_health(self) -> bool:
        """验收到期的寻播批次：确认开了、但 90 秒后仍 0 条 → 判定鉴权被拒。

        返回 True 表示本轮该暂停（鉴权失败时继续狂开只会把 IP 打进风控）。
        关键点：只对「确实已经开起来（出现在 recorder_state）」的房间判定——
        worker 按 6 个/轮限速排队，还没开的批次不能算 0 条。
        """
        if not self._pending_discover:
            return False
        now = time.time()
        _fresh, rec = self._recorder_state()
        still: list[tuple[list[int], float]] = []
        bad = False
        for rooms, at in self._pending_discover:
            if now - at < 90:
                still.append((rooms, at))
                continue
            opened = [r for r in rooms if r in rec]
            if not opened:
                # 一个都没开起来：worker 在排队或不在，不能怪鉴权，这批直接丢弃
                continue
            if self._events_sum(opened) <= 0:
                bad = True
                self.log("[寻播] 批次 %d 个房间开播 %.0f 秒后仍 0 条：%s"
                         % (len(opened), now - at, opened[:6]))
        self._pending_discover = still
        return bad

    def _last_event_ts(self, live_keys: list[str], content_only: bool = True) -> dict[str, int]:
        """live_key → 最后一条事件的时间戳（毫秒）。走 idx_ev_live(live_key, ts)。

        2026-12-31 22:59：默认只算「内容事件」（type != 4 进场）——和 monitor._on_event
        的「内容事件」口径一致（弹幕/礼物/舰长/SC）。进场不算互动：主播下播后观众
        仍会陆续进场、B 站也继续推进场消息，之前没过滤 type=4 → 「10 分钟无互动」
        永远不触发（1967212929_1798626075：21:40 后没弹幕，但进场到 22:58 还有）。
        传 content_only=False 可要旧行为（全类型）。
        """
        out: dict[str, int] = {}
        keys = [k for k in live_keys if k]
        for i in range(0, len(keys), 80):
            chunk = keys[i:i + 80]
            ph = ",".join("?" * len(chunk))
            sql = ("SELECT live_key, MAX(ts) FROM events "
                   "WHERE live_key IN (%s)%s GROUP BY live_key"
                   % (ph, " AND type<>4" if content_only else ""))
            rows = self._q(sql, tuple(chunk))
            for lk, ts in rows:
                out[str(lk)] = int(ts or 0)
        return out

    def _trim_idle_discover(self, want: dict[int, dict],
                            stopped: dict[str, str]) -> None:
        """寻播房连续 N 秒没有任何互动就断开（discover_idle_timeout，默认 600，0=关）。

        10 分钟而不是 3 分钟：刚开播那几分钟常常没人说话，后面才陆续有人，
        窗口太短会把正常但慢热的新房间当死房断掉。

        只针对 source=discover：
          · 关注主播是用户明确要录的，人家挂机不说话也得录，不能按「没弹幕」踢
          · 寻播房是自动捞的，长时间 0 互动基本是挂机/死房/连不上，占名额没价值

        判定基准取 max(最后事件时间, 开播时间)：
          · 刚开播不满一个窗口的房间不判（否则会把「刚起来还没人说话」当成闲置）
          · 有 live_key 才判（还没被 worker 真正打开的房间没有数据，不能凭空断）
        """
        timeout = int(self.cfg.get("discover_idle_timeout", 600) or 0)
        if timeout <= 0:
            return
        now = time.time()
        cands: dict[int, dict] = {}
        for rid, st in want.items():
            if (st.get("source") or "") != "discover":
                continue
            started = int(st.get("server_start") or 0)
            if started <= 0 or now - started < timeout:
                continue          # 开播还不满一个窗口
            if not st.get("live_key"):
                continue          # 还没开起来，无数据可判
            cands[rid] = st
        if not cands:
            return
        last = self._last_event_ts([st.get("live_key") for st in cands.values()])
        dead: list[str] = []
        for rid, st in list(cands.items()):
            lk = st.get("live_key")
            base_ms = max(int(last.get(lk) or 0),
                          int(st.get("server_start") or 0) * 1000)
            idle = now - base_ms / 1000.0
            if idle >= timeout:
                stopped[str(rid)] = "寻播 %d 分钟无互动" % (timeout // 60)
                want.pop(rid, None)
                # 进冷却表：断开的房间 N 秒内不再被寻播捞回（防刚断又开）
                self._seen[rid] = now
                self._seen_dirty = True
                # 记进 idle 表：闲置断开的房间以后不再被寻播选中
                # （2026-12-18：代替「录过就永久排除」的 recorded 过滤）
                self._idle[rid] = now
                dead.append("%s(%s)" % (st.get("uname") or rid, int(idle)))
        if dead:
            self.log("[闲置] 断开 %d 个寻播房（连续 %d 秒无任何互动）：%s"
                     % (len(dead), timeout, ", ".join(dead[:8])))

    def _trim_idle_all(self, want: dict[int, dict],
                       stopped: dict[str, str]) -> None:
        """所有房间连续 N 秒无任何互动就断开（2026-12-31 用户要求，默认 600 秒）。

        规则来源：用户原话「达到十分钟没有任何互动信息的直接断开」。
        与 `_trim_idle_discover`（只管寻播房、并写入永久闲置表）不同：
          · 覆盖所有来源（关注/名单/寻播）—— 24h 监控房（source=watch）不参与
            （它是网页显式加的长期目标，本来就没互动也保持连接）；
          · 断开不写 `_idle` / `_seen` 永久表 —— 关注房下次开播还能被 `_start_room` 选中；
            只在本轮 `stopped` 里给出「N 分钟无互动」原因让 worker 停掉。
        判定基准取 max(最后事件时间, 开播时间)：
          · 刚开播不满一个窗口的房间不判；
          · 有 live_key 才判（还没被 worker 打开的房间没数据，不能凭空断开）。
        """
        timeout = int(self.cfg.get("controller_idle_timeout", CONTROLLER_IDLE_TIMEOUT) or 0)
        if timeout <= 0:
            return
        now = time.time()
        cands: dict[int, dict] = {}
        for rid, st in want.items():
            if (st.get("source") or "") == "watch":
                continue
            started = int(st.get("server_start") or 0)
            if started <= 0 or now - started < timeout:
                continue                    # 开播还不满一个窗口
            if not st.get("live_key"):
                continue                    # 还没开起来，无数据可判
            cands[rid] = st
        if not cands:
            return
        last = self._last_event_ts([st.get("live_key") for st in cands.values()])
        dead: list[str] = []
        for rid, st in list(cands.items()):
            lk = st.get("live_key")
            base_ms = max(int(last.get(lk) or 0),
                          int(st.get("server_start") or 0) * 1000)
            idle = now - base_ms / 1000.0
            if idle >= timeout:
                stopped[str(rid)] = "%d 分钟无互动" % (timeout // 60)
                want.pop(rid, None)
                dead.append("%s(%s)" % (st.get("uname") or rid, int(idle)))
        if dead:
            self.log("[闲置] 断开 %d 个房间（连续 %d 秒无任何互动）：%s"
                     % (len(dead), timeout, ", ".join(dead[:8])))

    # ------------------------------------------------------ 容量收敛（按优先级）
    def _trim_capacity(self, want: dict[int, dict], stopped: dict[str, str]) -> None:
        """超过总容量就收敛：按「优先级从低到高」砍。

        优先级数值 `_prio_value(source, pref)`，越大越高：
          24h 监控(PRIO_WATCH 固定最高) > priority_order 自由排序的中间层
          （名单1/2/3、各账号关注，可任意先后） > 自动寻播(PRIO_DISCOVER 固定最低)。
        同一来源内：寻播按 pref（优先词分）；其它按房间数（更用户显式的来源先保）。
        被砍的寻播房进冷却表，避免下一轮立刻又被寻播捞回来。
        """
        max_rooms = self._max_rooms()
        if max_rooms <= 0 or len(want) <= max_rooms:
            return
        over = len(want) - max_rooms

        def key(kv):
            rid, st = kv
            src = st.get("source") or "follow"
            pref = int(st.get("pref") or 0) if src == "discover" else 0
            pv = self._prio_value(src, pref)
            # 同优先级：更晚开始的先砍（丢已录的最少）；再按 room_id 稳定
            return (pv, -(st.get("server_start") or 0), int(rid))

        cands = sorted(want.items(), key=key)
        cut = 0
        cut_hit = 0
        cut_nohit = 0
        for rid, st in cands:
            if cut >= over:
                break
            src = st.get("source") or "follow"
            if src == "discover":
                pref = int(st.get("pref") or 0)
                if pref > 0:
                    cut_hit += 1
                    stopped[str(rid)] = "超出并发上限（寻播·命中优先词也保不住）"
                else:
                    cut_nohit += 1
                    stopped[str(rid)] = "超出并发上限（寻播·未命中优先词）"
                self._discover_pref.pop(rid, None)
                self._discover_hits.pop(rid, None)
                self._seen[rid] = time.time()
                self._seen_dirty = True
                want.pop(rid, None)
                cut += 1
        if cut < over:
            for rid, st in cands:
                if cut >= over:
                    break
                if rid in want:
                    src = st.get("source") or "follow"
                    stopped[str(rid)] = "超出并发上限（%s 优先度较低）" % (
                        self._list_label(src) or src)
                    want.pop(rid, None)
                    cut += 1
        if cut:
            self.log("[上限] 计划录制 %d 超过 %d，按优先级收敛削减 %d 个"
                     "（寻播未命中 %d / 命中 %d）"
                     % (len(want) + cut, max_rooms, cut, cut_nohit, cut_hit))

    def tick(self, dry: bool = False) -> dict:
        self._reload_cfg()
        now = time.time()
        fresh, rec = self._recorder_state()

        if not fresh and not dry:
            # monitor 不在/卡死：不写期望状态，避免它一上线就被几十条指令同时开房
            self.log("[监视] 还没有本轮 worker 的快照（缺失/过期/仍是上一轮的），本轮不下发")
            return {"at": now, "status": "recorder_down", "want": [], "actual": sorted(rec)}

        # 24h 监控（固定最高，会话/状态由 _watch_live 自己维护）
        watch = self._watch_live()
        # 所有启用来源的在播：名单1~3 + 各账号关注（+ 兼容旧 follow/priority/fill），
        # 按 priority_order 取高优先级来源。此外把全部 uid 合并做一次批量状态查询，
        # 让 status 接口只被「合并后的一次请求/30 秒」消耗（防 -412）。
        src_live: dict[int, dict] = {}
        try:
            # 关注列表在播「轮流爬取」：每 tick 只爬一个账号的关注列表，其余用缓存
            self._crawl_follow_round_robin()
        except Exception as e:
            self.log("[关注] 轮询爬取失败: %s" % e)
        try:
            src_live = self._collect_all_live()
        except Exception as e:
            self.log("[来源] 在播汇总失败: %s" % e)
        try:
            _all_uids = sorted({int(st.get("uid") or 0)
                                for st in (src_live or {}).values()
                                if int(st.get("uid") or 0) > 0})
            if _all_uids:
                self._query_live_batch(_all_uids)
        except Exception:
            pass
        follow = {rid: st for rid, st in src_live.items()
                  if (st.get("source") or "") == "follow"
                  or (st.get("source") or "").startswith("follow:")}
        self._follow_failed = False
        # 兜底：`get_status_info_by_uids` 会整段 -412（一挂几十分钟），且 `live_now`
        # 有延迟——主播刚下播、以及轮播（live_status=2）时它仍会把这个房间算在播。
        # 两者叠加的结果就是「收尾 → 被列表重新开起来 → 再收尾」的死循环
        # （2026-12-10 01:50 实测）。这里每轮用 room_init 复核 10 个（静默房优先、同房 60 秒一次），
        # 结论同时落盘，重启后也认。
        self._dead_fallback = self._recheck_rooms(rec) if rec else set()
        for _rid, _v in list(self._room_probe.items()):
            if _rid in rec and _probe_dead(
                    _v, str((rec.get(_rid) or {}).get("live_key") or ""), now):
                self._dead_fallback.add(int(_rid))
        disc = {rid: st for rid, st in rec.items()
                if (st.get("source") or "") == "discover"
                and rid not in src_live and rid not in watch}
        # 状态查询（兼补分区）：默认 60 秒一次；查不到任何数据（-412 限流）就指数退避，
        # 期间沿用上次结论，既不会把房间误判下播，也不会继续砸接口。
        disc_area: dict[int, str] = {}
        if disc:
            base = max(15, int(self.cfg.get("discover_alive_interval", 60) or 60))
            interval = max(base, int(self._alive_backoff or 0))
            if now - self._alive_at >= interval:
                alive_now, disc_area = self._discover_alive(disc)
                self._alive_at = now
                if disc_area or alive_now != set(disc):
                    self._alive_backoff = 0            # 接口正常 → 回到基础节奏
                else:
                    self._alive_backoff = min(600, max(interval, base) * 2)
                    self.log("[寻播] 状态接口无数据（疑似限流），%.0f 秒内不再查询"
                             % self._alive_backoff)
                self._alive_cache = alive_now
                # 只记录「查过、且确认不在播」的房间；缓存里没有的新房间不能当成下播，
                # 否则刚捞进来的房下一轮就被停、再被重捞（启动/停止来回抖）
                self._alive_dead = set(disc) - alive_now
                for _r, _a in disc_area.items():
                    if _a and self._area_memo.get(_r) != _a:
                        self._area_memo[_r] = _a
                        self._area_memo_dirty = True
            alive_disc = {rid for rid in disc if rid not in self._alive_dead}
        else:
            alive_disc = set()

        want: dict[int, dict] = {}
        # 1) 所有来源的在播（名单1~3 + 各账号关注 + 兼容来源），按优先级统一收进 want；
        #    同一房间命中多个来源时保留优先级最高的那个来源。
        for rid, st in (src_live or {}).items():
            want[rid] = dict(st)
        # 2) 24h 监控覆盖一切（固定最高优先级，同一房间按监控计）
        for rid, st in watch.items():
            want[rid] = dict(st)

        max_rooms = self._max_rooms()
        # 3) 各名单的从属排序：按加入时间（added_at）决定同来源内的先后
        #    （旧 priority/fill 也在这里，保持兼容）
        for _kind in list_kinds_all(self.lists_dir):
            slot = (self.lists or {}).get(_kind)
            if not slot:
                continue
            order = {int(t["uid"]): i for i, t in enumerate(sorted(
                (slot.get("targets") or {}).values(),
                key=lambda x: int(x.get("added_at") or 0)))}
            for rid, st in list(want.items()):
                if (st.get("source") or "") != _kind:
                    continue
                st["_ord"] = order.get(int(st.get("uid") or 0), 1 << 30)

        for rid in alive_disc:
            # 同一房间同时是寻播房、又在任何名单/账号关注里时，按高优先级算，
            # 不能被这里改回 discover（否则容量收敛会先把它砍掉）。
            _have = want.get(rid)
            if _have is not None and (_have.get("source") or "discover") != "discover":
                continue
            st = dict(rec[rid])
            st["source"] = "discover"
            # 老场次没有分区：用备忘（历次状态查询/挑选时记下的）补上，用于前端展示
            if not st.get("area"):
                st["area"] = self._area_memo.get(rid, "")
            # 开播时间纠正：desired_state 里的 server_start 是挑选时记下的（旧数据
            # 可能来自搜索接口的旧 live_time）；room_probe 复核到当前场次真实开播时间
            # 且比现有值更新时，就以它为准（同一场 live_key 的结论有效；live_key 为空
            # 的候选结论用 30 分钟窗口，见 _pick_candidates）。
            _pv = self._room_probe.get(int(rid))
            if _pv and int(_pv[1]) == 1:
                _pstart = _probe_start(_pv)
                _plk = str(_pv[2]) if len(_pv) > 2 else ""
                _cur_lk = str(st.get("live_key") or "")
                _ok_lk = (_plk == "") or (_plk == _cur_lk) or (not _cur_lk)
                if _ok_lk and _pstart > 0 and _pstart > int(st.get("server_start") or 0):
                    st["server_start"] = _pstart
            # 优先词分：本轮刚发现的直接取内存；controller 重启后内存为空 →
            # 用标题/名称重算兜底。重算值是**猜测**（分区命中拿不回来），
            # 只用于本轮排序，不写回字典、不落盘，避免覆盖真实分。
            pref = self._discover_pref.get(rid)
            if pref is None:
                # via 来自上次 desired_state 快照（worker 会原样回带来源）
                pref, _h = self._score_candidate(st.get("title"), st.get("uname"),
                                                 None, st.get("via"))
            st["pref"] = pref
            want[rid] = st

        # 2026-12-20：名单/关注来源的 want 项没有 live_key（来自在播缓存），
        # 但 rec 里回带了 worker 实际在录的 live_key；补进来，让下播结论绑到场上。
        for rid, st in want.items():
            r = rec.get(rid)
            if r and not st.get("live_key") and r.get("live_key"):
                st["live_key"] = r.get("live_key")

        # 2026-12-31 用户要求：-412 时 want 沿用上一轮。
        # 风控门激活说明状态接口刚被 -412/-352 打过，此刻的查询结果不可信
        # （src_live/watch 可能空）——不能因此把在播的房间踢出 want，
        # 否则 worker 会 _stop_room，下一轮接口恢复又 _start_room（停→开→停循环）。
        # 这里只补回「上一轮在 want 里、本轮不在」的房间，保留上一轮的完整资料。
        # 2026-12-31 22:16 修：沿用不能永久（门开着就一直沿用 → 全下播也不踢）。
        # 只允许「连续沿用」最多 WANT_HOLD_MAX 秒；超时后停止沿用、清空 _last_want，
        # 让 want 回到真实查询结果（变少 → 下播房被踢走归档）。
        try:
            _holding = risk_gate_active() and bool(self._last_want)
            if not _holding:
                self._want_hold_since = 0.0
            else:
                if not self._want_hold_since:
                    self._want_hold_since = now
                if now - self._want_hold_since > WANT_HOLD_MAX:
                    # 沿用超时：不再沿用（放弃上一轮快照，让真实查询决定）
                    self._want_hold_since = 0.0
                    self._last_want = {}
                    if now - float(getattr(self, "_want_hold_log_at", 0) or 0) > 60:
                        self._want_hold_log_at = now
                        self.log("[want] 沿用上一轮已超时 %ds，停止沿用（按真实查询结果，允许踢下播房）"
                                 % int(WANT_HOLD_MAX))
            if risk_gate_active() and self._last_want:
                _back = 0
                for _rid, _st in self._last_want.items():
                    if _rid not in want and (_st.get("source") or "") != "discover":
                        want[_rid] = dict(_st)
                        _back += 1
                if _back and now - float(getattr(self, "_want_hold_log_at", 0) or 0) > 60:
                    self._want_hold_log_at = now
                    self.log("[want] 风控门激活，沿用上一轮 %d 个房间（-412 不踢在播房）" % _back)
        except Exception:
            pass
        stopped: dict[str, str] = {}
        # 复核结论兜底：`live_now` 有延迟（刚下播、轮播都还算"在播"），
        # 所以列表里留着的房间不一定真的在播。room_init 说下播的剔掉；
        # 结论绑在 live_key 上——同一场一直有效（否则 60 秒过期就被列表开回来），
        # 换了新场立刻作废（主播重新开播不漏录）。
        # 常驻监控不参与（它是网页上显式加的长期目标，worker 自己会按 watch_live 决定）。
        for rid in [r for r, st in want.items()
                    if (st.get("source") or "") != "watch"]:
            v = self._room_probe.get(int(rid))
            if v and _probe_dead(v, str(want[rid].get("live_key") or ""), now,
                                 room_id=int(rid),
                                 server_start=to_ts(want[rid].get("server_start"))):
                stopped[str(rid)] = "已下播（room_init 复核）"
                want.pop(rid, None)
        # 拉黑兜底：网页「拉黑」写入 discover_black_uids 后，正录着的房间也必须停，
        # 否则 monitor 停了、controller 的期望快照还留着它 → 下一 tick 又被开回来。
        # 关注房同样处理：用户点拉黑就是明确不要这个主播。
        # 常驻监控例外：它是网页上显式添加的长驻目标，优先级高于寻播黑名单
        # （历史上为寻播拉黑的主播，后来专门加了监控，不应被旧黑名单挡住）。
        if self.discover_black_uids:
            for rid in [r for r, st in want.items()
                        if (st.get("source") or "") != "watch"
                        and int(st.get("uid") or 0) in self.discover_black_uids]:
                stopped[str(rid)] = "已拉黑"
                want.pop(rid, None)
        # 不在名单里的房间（取关 / 移除监控）：**不能只看「关注在播」列表**——
        # 取关之后接口就不再返回它，会被误判成「已下播」，每 60 秒发一次停止、
        # worker 复查一次、继续录，来回折腾（2026-12-09「异环」官方直播）。
        # 改成用房间状态接口单独确认：
        #   接口说还在播 → 放回 want，继续录；
        #   接口说已下播 → 记 stopped，worker 那边**等 60 秒没消息**才收尾归档
        #   （下播后观众还在聊天的情况，就靠这 60 秒静默兜着）。
        orphans = {rid: st for rid, st in rec.items() if rid not in want}
        alive_orphan = self._orphan_alive(orphans) if orphans else set()
        alive_orphan -= self._dead_fallback          # room_init 已确认下播的不算在播
        for rid, st in rec.items():
            if rid in want:
                continue
            src = st.get("source") or ""
            # 名单里的房间被删掉（移除名单）：用户移除就是不要录了，
            # 不能靠「接口说还在播」继续留着（否则删名单等于没删）。
            if src in (self.lists or {}) and self.lists[src].get("ok") \
                    and int(st.get("uid") or 0) not in self.lists[src]["targets"]:
                stopped[str(rid)] = "已移出%s" % (self._list_label(src) or src)
                continue
            if rid in alive_orphan:
                want[rid] = dict(st)          # 接口确认还在播：保留
                continue
            if src == "discover":
                # 寻播房被确认下播：进冷却表，冷却期内不再被寻播捞回（否则下播的
                # 房间会「停→冷却过期→又被搜索/分区接口捞回→再停」来回抖）
                self._seen[rid] = time.time()
                self._seen_dirty = True
            stopped[str(rid)] = ("已下播（寻播）" if src == "discover"
                                 else "已下播（常驻监控）" if src == "watch"
                                 else "已下播（%s）" % (self._list_label(src) or src)
                                 if is_list_kind(src) else "已下播")

        # 先断闲置的寻播房，再谈容量：闲置房本来就该出局，先砍掉可能就不超限了
        self._trim_idle_discover(want, stopped)
        self._trim_idle_all(want, stopped)
        self._trim_capacity(want, stopped)

        slots = max_rooms - len(want) if max_rooms > 0 else 0
        # 寻播触发下限与硬上限分离：discover_below=100、max_rooms=150 时，
        # 只在正在录制数 <100 时启动，补到 100 就停，永远给关注主播留 50 个空位。
        target = self._discover_target()
        # 「正在录制数」按 worker 实际在录(rec) ∪ 本轮期望(want) 计算：
        #   · 只按 len(want) 会漏掉「已让停、但 worker 还在 60 秒下播复查 / 重启
        #     恢复保护期内仍占着连接」的房间：实测 worker 重启接回 175 个、want 只有
        #     104 时，网页「录制名额」还显示 170+，寻播却每轮照常启动 3 个
        #     （2026-12-19 反馈「低于 120 才启动没用」）。
        #   · 取并集而不是只看 rec：刚下发还没连上的（在 want 不在 rec）也要占名额。
        live_n = len(set(want) | set(rec))
        disc_slots = target - live_n if target > 0 else 0
        # 在播列表没拿全时不能补寻播：否则「没看到的关注主播」的位置会被寻播房
        # 占掉，等列表恢复又要靠容量收敛把寻播踢掉，来回抖动。
        list_complete = bool(getattr(self.api, "last_live_complete", True))
        # 启动预热：worker 和本进程几乎同时重启，recorder_state.json 头几轮还是
        # 旧进程的快照（里面几十个房间都"在录"），拿它算 pending 会得出 0 →
        # 寻播抢先。等 worker 把真实状态写上来再判断。
        boot_warmup = max(0, int(self.cfg.get("discover_after_boot", 90) or 0))
        booting = (now - self._boot_at) < boot_warmup
        if self.discover and disc_slots > 0 and not list_complete:
            self.log("[寻播] 关注在播列表未拿全（%d/%d），本轮不补寻播"
                     % (len(follow), getattr(self.api, "last_live_total", 0)))
        elif self.discover and disc_slots > 0 and booting:
            if now - self._follow_wait_logged >= 30:
                self._follow_wait_logged = now
                self.log("[寻播] 刚启动 %d 秒，等 worker 把关注房开起来再寻播（预热 %d 秒）"
                         % (int(now - self._boot_at), boot_warmup))
        elif self.discover and disc_slots > 0:
            # 「高优先级来源在播的还没开录」时不寻播：把所有非寻播来源都算进来
            # （名单1~3 + 各账号关注 + 监控），别让寻播房抢走名额/连接。
            pending = self._pending_start(
                rec, {rid: st for rid, st in want.items()
                      if (st.get("source") or "") != "discover"})
            if pending:
                if now - self._follow_wait_logged >= 30:
                    self._follow_wait_logged = now
                    print_pending = ", ".join(str(x) for x in pending[:6])
                    self.log("[寻播] 还有 %d 个高优先级房间待开录（%s），本轮不寻播"
                             % (len(pending), print_pending))
            else:
                # 调度器按来源各自的 gap/round 计时，到期才真正发请求
                self._discover_tick(disc_slots, want)

        # 本轮相对 recorder_state 新增的房间：只对它们补拉一次开播历史弹幕。
        # 快照每轮都会重写，房间一旦出现在 recorder_state 里，标记就自动变 0，
        # 所以 worker 重启后又读到旧快照也不会无脑重复补拉。
        to_start = [rid for rid in want if rid not in rec]
        # 按优先级排序后下发（monitor 每轮最多开 reconcile_start_limit 个，
        # 高优先级先开：24h 监控 > priority_order 中间层 > 寻播）。
        def _want_sort_key(kv):
            rid2, st2 = kv
            src2 = st2.get("source") or "follow"
            return (-self._prio_value(src2, int(st2.get("pref") or 0)),
                    int(st2.get("_ord") or 0), int(rid2))
        _want_ordered = sorted(want.items(), key=_want_sort_key)
        snap = {
            "at": now,
            "pid": os.getpid(),
            "status": STATUS_OK,
            "rooms": [{
                "room_id": rid,
                "uid": w.get("uid") or 0,
                "uname": w.get("uname") or "",
                "title": w.get("title") or "",
                "server_start": w.get("server_start") or 0,
                "source": w.get("source") or "follow",
                "discovered": (w.get("source") == "discover"),
                # 历史弹幕补拉标记（2026-12-18 起 worker 已改为每次连接都补，
                # 此字段仅保留供前端/排查参考，不再作为「是否补拉」的开关）：
                # 历史上仅「本轮新选中」的房间为 1，导致重启后的老房间拿不到补拉。
                "seed_history": 1 if (rid in to_start and not (
                    w.get("source") == "watch" and not int(w.get("watch_live") or 0))) else 0,
                # 常驻监控：1=该目标正在播，0=未开播但保持长连接
                "watch_live": int(w.get("watch_live") or 0) if w.get("source") == "watch" else 0,
                # 来自哪个寻播来源（重启后按来源词表补算优先词分用）
                "via": w.get("via") or "",
                # 分区（前端「正在录制」展示；worker 写进 sessions.area）
                "area": w.get("area") or "",
                # 仅供排查：名额收敛时按它决定谁先出局（worker 忽略该字段）
                "pref": int(w.get("pref") or 0),
                # 多账号：已分配账号的房间会把归属带给 worker（重连/切场时沿用）；
                # 新房间为空串 → worker 现场按负载/容量/熔断自动选号。
                "account": (str((rec.get(rid) or {}).get("account") or "")
                            if self.cfg.get("accounts")
                            else str(w.get("account") or "")),
            } for rid, w in _want_ordered],
            "stopped": stopped,
        }
        # 多账号：快照里带上账号表（不含 cookie）与总容量，worker/网页据此展示
        if self.cfg.get("accounts"):
            safe_accts = [{"uid": a.get("uid"), "name": a.get("name") or a.get("uid"),
                           "enabled": bool(a.get("enabled", True)),
                           "max_rooms": int(a.get("max_rooms") or 0),
                           "follow_enabled": bool(a.get("follow_enabled", True))}
                          for a in (self.accounts or {}).values()]
            snap["accounts"] = safe_accts
            snap["max_rooms_total"] = self._max_rooms()
        if dry:
            self.log("[dry-run] 期望 %d 个 / 实际 %d 个 / 计划停 %d 个"
                     % (len(want), len(rec), len(stopped)))
        else:
            _atomic_json(self.desired_file, snap)
            # 记住本轮 want（-412 时沿用；只记非 discover 的，discover 房不算“自己发现”的）
            try:
                self._last_want = {int(r): dict(w) for r, w in want.items()}
            except Exception:
                pass
            if stopped:
                self.log("[对齐] 计划停止 %d 个：%s"
                         % (len(stopped), ", ".join(list(stopped)[:6])))
            started = to_start
            if started:
                self.log("[对齐] 计划启动 %d 个：%s"
                         % (len(started), ", ".join(str(x) for x in started[:6])))

        try:
            self._sync_disc_sched(now)
        except Exception:
            pass
        # 候选复核写入的 room_probe 结论落盘（重启后仍能过滤已下播候选）
        try:
            if self._room_probe:
                self._save_probe()
        except Exception:
            pass
        decision = {
            "at": now, "status": STATUS_OK,
            "want": sorted(want), "actual": sorted(rec),
            "to_start": sorted(to_start),
            "to_stop": sorted(int(rid) for rid in stopped),
            "follow": len(follow), "watch": len(watch),
            "priority": sum(1 for w in (want or {}).values()
                            if (w.get("source") or "") == "priority"),
            "fill": sum(1 for w in (want or {}).values()
                        if (w.get("source") or "") == "fill"),
            "source_counts": self._source_counts(src_live),
            "priority_order": ["watch"] + list(getattr(self, "priority_order", []) or []) + ["discover"],
            "watch_live": sum(1 for w in watch.values()
                              if int(w.get("watch_live") or 0) == 1),
            "watch_targets": len(self._watch_uids), "discover_alive": len(alive_disc),
            "slots": slots, "discover_target": target, "discover_slots": disc_slots,
            "discover_live": live_n,
            # 调度状态（排查用）：每个来源还差多少秒、走到第几个条目
            "disc_sched": {s: {"next_in": max(0, round(float(st.get("next_at") or 0) - now, 1)),
                               "cursor": int(st.get("cursor") or 0),
                               "round": int(st.get("round") or 0),
                               "next_item": st.get("next_item") or "",
                               "items_n": int(st.get("items_n") or 0),
                               "last": st.get("last") or {}}
                           for s, st in self._sched.items()},
        }
        try:
            _atomic_json(self.decision_file, decision)
        except Exception:
            pass
        # 剪枝：只留还在期望集合里的寻播房，避免 room_id → 分数 的映射无限增长
        keep = {rid for rid, w in want.items() if w.get("source") == "discover"}
        if len(keep) < len(self._discover_pref):
            self._discover_pref = {k: v for k, v in self._discover_pref.items()
                                   if k in keep}
            self._discover_hits = {k: v for k, v in self._discover_hits.items()
                                   if k in keep}
        if not dry:
            self._save_pref()
            self._save_area_memo()
            if self._seen_dirty:
                self._save_seen()
                self._seen_dirty = False
        return decision
    # ------------------------------------------------------------------ 主循环
    def run(self, poll: int = 0, once: bool = False, dry: bool = False) -> None:
        # poll=0 → 每轮用配置里的 poll_interval（_reload_cfg 热载），所以网页改完
        # 「轮询间隔」不用重启本进程，下一次 sleep 就按新值走。
        interval = int(poll or 0)
        pid_path = os.path.join(self.base, "data", "controller.pid")
        if not dry:
            # 网页靠这个文件判断「拆分模式下规则进程在不在」，决定起 worker 还是 standalone
            try:
                with open(pid_path, "w", encoding="utf-8") as f:
                    f.write(str(os.getpid()))
            except Exception:
                pass
        self.log("controller 启动：每 %ss 一轮%s"
                 % (interval or self.poll, "（dry-run）" if dry else ""))
        try:
            while True:
                try:
                    self.tick(dry=dry)
                except Exception as e:
                    self.log("轮询出错：%s: %s" % (type(e).__name__, e))
                if once:
                    return
                time.sleep(interval or self.poll)
        finally:
            if not dry:
                try:
                    os.remove(pid_path)
                except Exception:
                    pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="BiliLiveDanmakuRec 规则进程（决定录哪些）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只算决策并写 controller_state.json，不写 desired_state.json")
    ap.add_argument("--once", action="store_true", help="跑一轮就退出")
    ap.add_argument("--poll", type=int, default=0, help="覆盖轮询间隔（秒）")
    a = ap.parse_args(argv)
    cfg_path = os.path.join(HERE, "config.json")
    # 单实例保护：worker 的守护线程在「以为 controller 挂了」时会再拉一个，
    # 之前就出现过 5 个 controller 同时跑、互相覆盖 desired_state（分区时有时无）。
    # 这里在启动时检查 pid 文件，已有活着的同僚就直接退出。
    if not a.once:
        pid_path = os.path.join(HERE, "data", "controller.pid")
        try:
            other = int(open(pid_path, encoding="utf-8").read().strip() or 0)
        except Exception:
            other = 0
        if other and other != os.getpid() and _pid_alive(other):
            print("[规则] 已有 controller 在运行（pid %d），本进程退出" % other, flush=True)
            return 0
        try:
            os.makedirs(os.path.dirname(pid_path), exist_ok=True)
            with open(pid_path, "w", encoding="utf-8") as f:
                f.write(str(os.getpid()))
        except Exception:
            pass
    c = Controller(cfg_path)
    try:
        c.run(poll=a.poll, once=a.once, dry=a.dry_run)
    except KeyboardInterrupt:
        c.log("收到中断，退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
