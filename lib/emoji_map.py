# -*- coding: utf-8 -*-
"""表情归一化：把「表情名字」和「图床 URL」折算成同一个键。

为什么需要
----------
同一条表情在不同来源里是三种写法（详见 emoji_catalog.py 头注释）：

    message="[https://i0.hdslb.com/bfs/live/xxx.png]"   ← 原站 msgpack
    message="[星音表情包_打call]" + emoji=图床 URL      ← 录制端 / 原版客户端
    message="[打call]"                                   ← 录播姬 XML

两份数据一边只有 URL、一边只有名字时，直接比 message 永远配不上，
两源对照里就变成「仅库里 + 仅 XML」两条；导入合并也会当成两条插进去。
本模块把三种写法统一折算成 **图床 URL**（https、去 query、去掉末尾空白），
折算不出来的才退回原文 —— 名字对不上图时宁可配不上，也不张冠李戴。

名字 → URL 查 data/_emoji_catalog.json（emoji_catalog.py 构建），
按「本直播间 → 全局唯一」两级查，所以 [哭] 这种同名不同图不会配错。

命名口径（用户确认过）
----------------------
    有方括号的 [包名_表情]   通用 / 充电 / 装扮收藏集 → **全局**
    没方括号的 打call         直播间专属表情           → **只对这个主播生效**

学到的东西往哪放
----------------
data/_emoji_sources/learned.json
    {version, global:{名:url}, rooms:{uid:{名:url}}, rooms_meta:{uid:ts}, log:[...]}

对照页手工配的对、对比时现场抓到的直播间面板都写这里，写完立刻覆盖进
_emoji_catalog.json（网页按 mtime 热加载，不用重启）。
emoji_catalog.py --merge 也会把它当最高优先级来源重放一遍，重建目录不会丢。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
CATALOG = os.path.join(DATA, "_emoji_catalog.json")
SRC_DIR = os.path.join(DATA, "_emoji_sources")
LEARNED = os.path.join(SRC_DIR, "learned.json")

URL_IN_MSG = re.compile(r"^\[(https?://[^\]]+)\]$")
NAME_IN_MSG = re.compile(r"^\[([^\[\]]{1,80})\]$")
# 客户端/录播姬会把装扮里的表情写成「[upower_[包名_表情]]」——多套了一层方括号，
# 用上面的 NAME_IN_MSG 匹配不到（里面还有方括号），于是整条被当普通文字。
UPOWER_MSG = re.compile(r"^\[upower_\[([^\[\]]{1,120})\]\]$", re.I)
UPOWER_BARE = re.compile(r"^upower_\[([^\[\]]{1,120})\]$", re.I)
ANY_URL = re.compile(r"^https?://", re.I)

KEY_PREFIX = "\x00emoji:"
BARE_MAX_LEN = 12          # 裸名字只有这么短才可能是表情（和网页渲染规则一致）

_LOCK = threading.Lock()
_PROVIDER = None
_OWN = {"mtime": -1, "cat": None}


# ---------------------------------------------------------------- 基础判断

def norm_url(u: str) -> str:
    """图床地址归一：http→https、去 query/fragment、去空白。

    同一张图在站点和客户端里可能带 `?x-oss-process=...` 或 `@100w.png` 后缀，
    不归一就会当成两张图。
    """
    u = (u or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    u = u.replace("http://", "https://", 1) if u.lower().startswith("http://") else u
    try:
        p = urllib.parse.urlsplit(u)
    except Exception:
        return u
    if not p.scheme or not p.netloc:
        return u
    host = (p.hostname or "").lower()
    path = p.path or ""
    return f"https://{host}{path}"


def is_url_message(msg: str) -> bool:
    return bool(URL_IN_MSG.match((msg or "").strip()))


def is_name_message(msg: str) -> bool:
    m = (msg or "").strip()
    if is_url_message(m):
        return False
    return bool(NAME_IN_MSG.match(m) or UPOWER_MSG.match(m) or UPOWER_BARE.match(m))


def name_of(msg: str) -> str:
    """一条表情弹幕 → 表情名（不含方括号）。认不出就返回空串。

    `[打call]` / `[upower_[包名_表情]]` / `upower_[包名_表情]` 都算。
    """
    m = (msg or "").strip()
    if not m or is_url_message(m):
        return ""
    mm = NAME_IN_MSG.match(m)
    if mm:
        return mm.group(1)
    mm = UPOWER_MSG.match(m) or UPOWER_BARE.match(m)
    if mm:
        return mm.group(1)
    return ""


def _cand_names(msg: str) -> list[str]:
    """折算时可能用到的名字候选：外层去掉，以及原样带 upower_ 前缀的写法。"""
    m = (msg or "").strip()
    mm = UPOWER_MSG.match(m) or UPOWER_BARE.match(m)
    if mm:
        inner = mm.group(1)
        return [inner, "upower_[" + inner + "]"]
    nm = name_of(m)
    if nm:
        return [nm]
    if m and len(m) <= BARE_MAX_LEN and not m.startswith("["):
        return [m]              # 裸名字：可能是房间专属表情，也可能是普通词
    return []


def _atomic_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


# ---------------------------------------------------------------- 目录读取

def set_catalog_provider(fn) -> None:
    """网页把自己的热加载目录注进来，免得同一个 19MB JSON 在内存里存两份。"""
    global _PROVIDER
    _PROVIDER = fn


def _load_own() -> dict:
    try:
        mt = os.path.getmtime(CATALOG)
    except OSError:
        return {"global": {}, "rooms": {}, "aliases": {}, "amb": set()}
    if _OWN["cat"] is not None and _OWN["mtime"] == mt:
        return _OWN["cat"]
    try:
        with open(CATALOG, encoding="utf-8") as f:
            d = json.load(f)
        cat = {"global": d.get("global") or {},
               "rooms": d.get("rooms") or {},
               "aliases": d.get("aliases") or {},
               "amb": set(d.get("ambiguous") or [])}
    except Exception:
        cat = {"global": {}, "rooms": {}, "aliases": {}, "amb": set()}
    _OWN.update({"mtime": mt, "cat": cat})
    return cat


def catalog() -> dict:
    if _PROVIDER is not None:
        try:
            return _PROVIDER()
        except Exception:
            pass
    return _load_own()


def lookup(names, uid=None) -> dict[str, str]:
    """名称 → 图床 URL。按「本直播间 → 全局唯一」降级，ambiguous 不走全局。"""
    cat = catalog()
    room = (cat.get("rooms") or {}).get(str(uid)) or {}
    amb = cat.get("amb") or set()
    glob = cat.get("global") or {}
    aliases = cat.get("aliases") or {}
    out = {}
    for n in names:
        if not n:
            continue
        u = room.get(n)
        if not u and n not in amb:
            u = glob.get(n)
        if not u and n not in amb and n in aliases:
            u = (aliases.get(n) or [""])[0]
        if u:
            out[n] = norm_url(u)
    return out


def room_scoped(name: str, uid) -> bool:
    """这个名字在本直播间是不是「房间专属」（同一个名字的图与通用图不同）。"""
    cat = catalog()
    ru = ((cat.get("rooms") or {}).get(str(uid)) or {}).get(name)
    if not ru:
        return False
    default = (cat.get("global") or {}).get(name) or ((cat.get("aliases") or {}).get(name) or [None])[0]
    return norm_url(ru) != norm_url(default or "")


_EXP = {"mtime": -1.0, "map": {}}


def explicit_names(uid) -> set[str]:
    """这个直播间「确认过是表情」的裸名字（来自 learned.json 的 rooms）。

    为什么需要它：`room_scoped()` 只在「本房间的图和全局默认图不一样」时才算房间专属，
    可很多房间表情（`贴`/`啾`/`喝`）恰好和通用表情同图 —— 这时候裸名字按保守规则
    不折算，于是「库里 [URL] ↔ XML 里裸名字」永远配不上（用户手工配对过一次也没用）。
    手工配对/面板抓取过的名字记在 learned.json 里，这里直接信任：看到就折算。
    """
    try:
        mt = os.path.getmtime(LEARNED)
    except OSError:
        return set()
    if _EXP["mtime"] != mt:
        try:
            with open(LEARNED, encoding="utf-8") as f:
                d = json.load(f)
            _EXP["map"] = {str(k): set((v or {}).keys())
                           for k, v in (d.get("rooms") or {}).items()}
            _EXP["mtime"] = mt
        except Exception:
            return _EXP["map"].get(str(uid)) or set()
    return _EXP["map"].get(str(uid)) or set()


# ---------------------------------------------------------------- 折算成键

def canon(msg: str, uid=None, emoji: str = "", mp: dict | None = None,
          explicit: set | None = None) -> str:
    """一条弹幕 → 配对用的键。

    - emoji 列有图就用它（录制端/客户端归档最可靠）；
    - 整条是 [URL] → 归一后的 URL；
    - 整条是 [名称] / [upower_[包名_表情]] → 查本房间/全局的图，查到用图；
    - 裸名字（房间专属表情）→ 同上，但必须确认是本房间专属，否则当普通文字；
    - 其他 → 原文（首尾空白已去掉，和 merge_rows 口径一致）。
    """
    m = (msg or "").strip()
    if explicit is None and uid:
        explicit = explicit_names(uid)      # 单行调用时自己取（批量走 canon_batch，只取一次）
    if emoji:
        u = norm_url(emoji)
        if u:
            return KEY_PREFIX + u
    mm = URL_IN_MSG.match(m)
    if mm:
        return KEY_PREFIX + norm_url(mm.group(1))
    if not m:
        return ""
    cands = _cand_names(m)
    if not cands:
        return m
    have = mp or {}
    miss = [n for n in cands if n not in have]
    if miss:
        have = dict(have)
        have.update(lookup(miss, uid))
    bracketed = m.startswith("[")
    for n in cands:
        u = have.get(n)
        if not u:
            continue
        # 带方括号的一定是表情；裸名字只有「确认是本房间专属」或「学习过」才认，
        # 别把普通弹幕当表情（`花` 这种既是通用表情又是普通词）
        if bracketed or room_scoped(n, uid) or (explicit and n in explicit):
            return KEY_PREFIX + u
    return m


# ---------------------------------------------------------------- 历史（换过表情）

_HIST = {"mtime": -1.0, "rooms": {}, "glob": {}, "meta": {}}


def _history() -> tuple[dict, dict, dict]:
    """读 learned.json 里的表情历史，按 mtime 热加载。

    返回 (rooms, glob)：rooms[uid][name] = [[from,to,url], ...]，glob[name] = 同结构。
    """
    try:
        mt = os.path.getmtime(LEARNED)
    except OSError:
        return _HIST["rooms"], _HIST["glob"], _HIST["meta"]
    if mt != _HIST["mtime"]:
        try:
            with open(LEARNED, encoding="utf-8") as f:
                d = json.load(f) or {}
            _HIST["rooms"] = d.get("history") or {}
            _HIST["glob"] = d.get("history_global") or {}
            _HIST["meta"] = d.get("rooms_meta") or {}
            _HIST["mtime"] = mt
        except Exception:
            pass
    return _HIST["rooms"], _HIST["glob"], _HIST["meta"]


def img_key(url: str) -> str:
    """同一张图可能挂在两个桶上（/bfs/live/ 与 /bfs/garb/，文件名是 md5 相同）。

    比历史时按文件名比，别为了桶名不同就切一段 —— 那不是换图。
    渲染仍然用完整 URL（哪个桶都能访问）。
    """
    u = (url or "").split("?")[0].rstrip("/")
    return u.rsplit("/", 1)[-1] if u else ""


def collapse(iv: list, min_ms: int = 60_000) -> list:
    """收拾区间：同一张图合并、太短的抖动丢掉。

    实测噪音有两种：
      1. 同图两个桶（live / garb）交替出现 → 按 img_key 合并；
      2. 几秒钟的来回切（换面板时缓存没同步）→ 短于 min_ms 的段并进上一段。
    """
    if not iv:
        return iv
    out: list[list] = []
    for a, b, u in iv:
        k = img_key(u)
        if out and img_key(out[-1][2]) == k:
            out[-1][1] = b
            out[-1][2] = u
            continue
        if out and b and a and (b - a) < min_ms:
            out[-1][1] = b          # 太短：当作抖动，让上一段接着用
            continue
        out.append([a, b, u])
    if out:
        out[0][0] = 0
        out[-1][1] = 0
    return out


def _pick_interval(iv, ts: int) -> str:
    """在一串 [from,to,url] 里挑 ts 时刻生效的那张图。"""
    if not iv:
        return ""
    for a, b, u in iv:
        if a <= ts and (not b or ts < b):
            return u
    return iv[0][2] if ts < iv[0][0] else iv[-1][2]


def lookup_at(names, uid, ts) -> dict[str, str]:
    """名称 → 那个时刻的图。没历史的走正常 lookup()（快路径）。"""
    names = list(names or [])
    if not names:
        return {}
    out = lookup(names, uid)
    try:
        ts = int(ts or 0)
    except (TypeError, ValueError):
        ts = 0
    if not ts:
        return out
    rooms, glob, metas = _history()
    rh = (rooms.get(str(uid)) or {}) if uid else {}
    meta = int(metas.get(str(uid)) or 0) * 1000
    for n in names:
        iv = rh.get(n) or glob.get(n)
        if not iv:
            continue
        u = _pick_interval(iv, ts)
        # 历史最后一段是「还在用」的开区间，目录里的图可能比它更新（面板抓得更晚）
        # 也可能更旧（目录是几天前建的）。用 rooms_meta 的时间戳判断谁更新。
        if (iv[-1][1] == 0 and ts >= iv[-1][0] and out.get(n)
                and out[n] != iv[-1][2] and meta > iv[-1][0]):
            u = out[n]
        if u:
            out[n] = u
    return out


def _push_history(table: dict, name: str, url: str, ts: int) -> None:
    """把「这个时刻这个名字是这张图」记进历史；同一张图不重复记。"""
    iv = table.get(name)
    if not iv:
        table[name] = [[0, 0, url]]
        return
    cur = iv[-1][2]
    if cur == url:
        return
    if not iv[-1][1]:
        iv[-1][1] = ts          # 上一张到此为止
    if iv[-1][0] >= ts:         # 时间倒挂（补历史数据）时别把区间写坏
        iv[-1][1] = 0
        return
    iv.append([ts, 0, url])
    if len(iv) > 24:
        del iv[:len(iv) - 24]


def canon_batch(msgs, emojis=None, uid=None, tss=None) -> list[str]:
    """批量折算（一次补齐名字→图的映射，避免逐条查目录）。

    `tss` 给了每行的时间戳（毫秒）时，会按「那个时刻这张表情是哪张图」来折算 ——
    主播换过表情包之后，老弹幕不能拿新图去配。
    """
    msgs = list(msgs or [])
    emojis = list(emojis or [""] * len(msgs))
    if len(emojis) < len(msgs):
        emojis += [""] * (len(msgs) - len(emojis))
    want = set()
    for i, m in enumerate(msgs):
        if emojis[i]:
            continue
        m = (m or "").strip()
        if not m or URL_IN_MSG.match(m):
            continue
        want.update(_cand_names(m))
    mp = lookup(want, uid) if want else {}
    exp = explicit_names(uid) if uid else set()
    if not tss:
        return [canon(m, uid, emojis[i], mp, exp) for i, m in enumerate(msgs)]
    rooms, glob, _metas = _history()
    rh = (rooms.get(str(uid)) or {}) if uid else {}
    if not rh and not glob:
        return [canon(m, uid, emojis[i], mp, exp) for i, m in enumerate(msgs)]
    out, per = [], {}
    for i, m in enumerate(msgs):
        ts = int(tss[i] or 0) if i < len(tss) else 0
        if not ts:
            out.append(canon(m, uid, emojis[i], mp, exp))
            continue
        key = (ts,)
        hit = per.get(key)          # 同一毫秒只要算一次 map
        if hit is None:
            cands = _cand_names((m or "").strip())
            mm = dict(mp)
            for n in cands:
                iv = rh.get(n) or glob.get(n)
                if iv:
                    u = _pick_interval(iv, ts)
                    if u:
                        mm[n] = u
            hit = per[key] = mm
        out.append(canon(m, uid, emojis[i], hit, exp))
    return out


def canon_rows(rows, uid=None, msg_key="message", emoji_key="emoji") -> list[str]:
    """给 dict 行列表折算（导入合并用）。"""
    rows = list(rows or [])
    return canon_batch([r.get(msg_key) or "" for r in rows],
                       [r.get(emoji_key) or "" for r in rows], uid,
                       [r.get("ts") or 0 for r in rows])


# ---------------------------------------------------------------- 学习落盘

def _read_learned() -> dict:
    try:
        with open(LEARNED, encoding="utf-8") as f:
            d = json.load(f) or {}
    except Exception:
        d = {}
    d.setdefault("version", 1)
    d.setdefault("global", {})
    d.setdefault("rooms", {})
    d.setdefault("rooms_meta", {})
    d.setdefault("log", [])
    # 名字 → 图 的历史：主播换过表情之后，老弹幕得按当时的图渲染，
    # 不能拿最新那张糊上去（对照/搜索里会张冠李戴）。
    #   history[uid][name] = [[from_ms, to_ms, url], ...]，to_ms=0 表示现在还在用
    d.setdefault("history", {})
    d.setdefault("history_global", {})
    return d


def _patch_catalog(glob_add: dict, rooms_add: dict) -> None:
    """把学到的映射立刻盖进表情目录（网页 mtime 热加载，无需重启）。"""
    try:
        with open(CATALOG, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        d = {"version": 3, "global": {}, "rooms": {}, "aliases": {},
             "ambiguous": [], "stats": {}}
    if glob_add:
        d.setdefault("global", {}).update(glob_add)
        amb = [n for n in (d.get("ambiguous") or []) if n not in glob_add]
        d["ambiguous"] = amb
    for uid, m in (rooms_add or {}).items():
        if not m:
            continue
        d.setdefault("rooms", {}).setdefault(str(uid), {}).update(m)
    st = d.setdefault("stats", {})
    st["learned_global"] = len(d.get("global") or {})
    st["learned_at"] = int(time.time())
    _atomic_json(CATALOG, d)


def learn_items(items: list[dict], src: str = "manual") -> dict:
    """学一批「名称 → 图」。

    items: [{"name": "打call", "url": "...", "bracketed": False, "uid": 123}, ...]
        bracketed=True  → 全局（通用 / 充电 / 装扮收藏集）
        bracketed=False → 只记到这个 uid 的房间表（uid 缺就跳过）
    """
    glob_add, rooms_add, done, skip = {}, {}, [], []
    meta_ts = int(time.time())
    for it in items or []:
        name = (it.get("name") or "").strip().strip("[]").strip()
        url = norm_url(it.get("url") or "")
        uid = str(it.get("uid") or "").strip()
        bracketed = bool(it.get("bracketed"))
        if not name or not url or not ANY_URL.match(url):
            skip.append({"name": name, "url": url, "why": "名字或图无效"})
            continue
        if bracketed:
            glob_add[name] = url
            done.append({"name": name, "url": url, "scope": "global"})
        else:
            if not uid or uid == "0":
                skip.append({"name": name, "url": url, "why": "房间表情但没有直播间 uid"})
                continue
            rooms_add.setdefault(uid, {})[name] = url
            done.append({"name": name, "url": url, "scope": "room", "uid": uid})
    if not done:
        return {"learned": [], "skipped": skip}

    with _LOCK:
        d = _read_learned()
        ts_ms = int(time.time() * 1000)
        for name, url in glob_add.items():
            _push_history(d.setdefault("history_global", {}), name, url, ts_ms)
            d["global"][name] = url
        for uid, m in rooms_add.items():
            rh = d.setdefault("history", {}).setdefault(str(uid), {})
            for name, url in m.items():
                _push_history(rh, name, url, ts_ms)
            d["rooms"].setdefault(uid, {}).update(m)
            d["rooms_meta"][uid] = meta_ts
        for x in done:
            d["log"].append({"at": meta_ts, "src": src, **x})
        if len(d["log"]) > 5000:
            d["log"] = d["log"][-5000:]
        _atomic_json(LEARNED, d)
        try:
            _patch_catalog(glob_add, rooms_add)
        except Exception:
            pass
        if _PROVIDER is None:
            _OWN["mtime"] = -1          # 自己那份缓存作废
    return {"learned": done, "skipped": skip}


def learn_pair(a_row, b_row, uid, src: str = "manual") -> dict:
    """对照页手工配好的一对 → 学一条「名称 ↔ 图」。

    a_row / b_row 是 [_cmp_rows] 生成的数组（也接受 dict）：
        [ts, type, uid, uname, message, count, price, emoji]
    两边哪边是 URL、哪边是名字都行；两边都是名字或都是图就学不到东西。
    """
    items = _pair_items(a_row, b_row, uid)
    if not items:
        return {"learned": [], "skipped": [{"why": "两边不是「一条图 + 一条名字」"}]}
    return learn_items(items, src=src)


def learn_pairs(pairs, uid, src: str = "compare-manual") -> dict:
    """一次学一批手工配对（只写一次盘、只重建一次目录）。"""
    items = []
    for p in pairs or []:
        if not isinstance(p, dict):
            continue
        items.extend(_pair_items(p.get("a"), p.get("b"), uid))
    return learn_items(items, src=src) if items else {"learned": [], "skipped": []}


def _pair_items(a_row, b_row, uid) -> list[dict]:
    """从一对行里抽出「名称 + 图」，抽不出来就返回空。"""
    def g(row, key, idx):
        if isinstance(row, dict):
            return row.get(key) or ""
        if row and len(row) > idx:
            return row[idx] or ""
        return ""

    def side(row):
        msg = (g(row, "message", 4) or "").strip()
        em = g(row, "emoji", 7)
        u = norm_url(em) if em else (norm_url(URL_IN_MSG.match(msg).group(1))
                                     if URL_IN_MSG.match(msg) else "")
        if u:
            return {"url": u, "name": ""}
        nm = name_of(msg)
        if nm:
            # 有方括号 = 通用/充电/装扮收藏集（全局）；裸名字 = 房间专属
            return {"url": "", "name": nm, "bracketed": msg.startswith("[")}
        if msg and len(msg) <= BARE_MAX_LEN:
            return {"url": "", "name": msg, "bracketed": False}
        return {"url": "", "name": ""}

    sa, sb = side(a_row), side(b_row)
    if sa["url"] and sb["name"]:
        return [{"name": sb["name"], "url": sa["url"],
                 "bracketed": sb.get("bracketed", False), "uid": uid}]
    if sb["url"] and sa["name"]:
        return [{"name": sa["name"], "url": sb["url"],
                 "bracketed": sa.get("bracketed", False), "uid": uid}]
    return []


def room_meta(uid) -> int:
    """这个直播间上次现场抓面板的时间（0 = 没抓过）。"""
    try:
        return int((_read_learned().get("rooms_meta") or {}).get(str(uid)) or 0)
    except Exception:
        return 0


def mark_room(uid, ts: int | None = None) -> None:
    """记一笔「这个直播间抓过了」——即使一条都没学到，也别每次都去请求接口。"""
    uid = str(uid or "").strip()
    if not uid or uid == "0":
        return
    with _LOCK:
        d = _read_learned()
        d.setdefault("rooms_meta", {})[uid] = int(ts or time.time())
        _atomic_json(LEARNED, d)

