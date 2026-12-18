#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""表情目录构建器 —— 把「文字形式的表情名」映射到「图床 URL」。

背景（为什么要这张表）
----------------------
同一条表情在不同来源里有三种形态：

    站点 msgpack      message = "[https://i0.hdslb.com/bfs/garb/xxx.png]"
    原版客户端 outbox message = "[星音表情包_打call]" + roomEmojiUrl
    录播姬导入        message = "[星音表情包_打call]"   ← 没有 URL，页面只能显示文字

B 站的表情至少分四类，命名规则各不相同：

    通用表情        [比心] / [dog] / [捂脸]           大部分全局唯一
    直播间专属表情  [哭] / [哈哈2]                     同名不同图，必须按直播间区分
    UP主大表情      [UPOWER_<主播uid>_疑问]            名称里带主播 uid
    装扮/收藏集     [星音表情包_打call] / [..._OK]      名称里带包名

所以「名称 → URL」不能只做一张全局字典（这正是上一版的毛病：同名不同图会配错）。
本模块按 (名称, 主播uid) 落库，全库只有一个 URL 的名称才进 global 兜底。

数据来源（都可增量、可重跑）
--------------------------
1. offline  备份里同时有 msgpack 和 records.extra.jsonl 的场次：同 (ts, uid)
            的一条是 URL、一条是名称，直接配对 —— 真实使用过的地面真值。
2. client   client-archive/*.jsonl 的 roomEmojiName + roomEmojiUrl。
3. global   B 站「我的表情面板」：通用表情 + 本账号拥有的装扮。
4. rooms    逐直播间 GetEmoticons：通用 / 房间专属 / UP主大表情 / 该房间装扮。
5. stock    录制端实时积累的 emoticons 表。

同名冲突怎么裁决
----------------
- 同一直播间里一个名称对上多张图（例如「打call」既有官方版又有房间专属版），
  用该直播间历史上真实出现过的 [url] 频次投票，投不出来的按包优先级
  （房间专属 > UP主大表情 > 通用 > 官方 > 装扮）。
- 跨直播间仍是多张图的名称标记为 ambiguous，只走房间表，不进 global。

输出
----
backup/_emoji_catalog.json
    {
      "version": 3,
      "global":   {"比心": "https://..."},              # 全库唯一
      "rooms":    {"3546934885222789": {"哭": "..."}},  # 按主播 uid
      "aliases":  {"打call": ["url1", "url2"]},         # 搜索反查用（全部候选）
      "ambiguous": ["打call", ...],
      "stats": {...}
    }

用法
----
    python emoji_catalog.py --offline --client --global   # 离线三件套（快）
    python emoji_catalog.py --rooms --limit 300           # 逐直播间（慢，可断点续）
    python emoji_catalog.py --merge --report              # 合并 + 覆盖率
"""
from __future__ import annotations

import argparse
from lib.paths import DATA  # 主数据目录（原 backup/，见 lib/paths.py）
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import urllib.parse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
BACKUP = DATA
STATE_DB = os.path.join(BACKUP, "state.db")
INDEX_DB = os.path.join(BACKUP, "_index", "danmakus.duckdb")
REC_DB = os.path.join(HERE, "recorder", "data", "danmakus_local.sqlite3")
SRC_DIR = os.path.join(BACKUP, "_emoji_sources")
ROOMS_DIR = os.path.join(SRC_DIR, "rooms")
OUT = os.path.join(BACKUP, "_emoji_catalog.json")

URL_RE = re.compile(r"^\[(https?://[^\]]+)\]$")
NAME_RE = re.compile(r"^\[([^\[\]]{1,80})\]$")
UPOWER_RE = re.compile(r"^upower_\[(.+)\]$")

# 同一房间内同名表情撞车时的优先级（数字越大越优先）
RANK_EVIDENCE = 9     # 真实使用记录（offline 配对 / 客户端归档）
RANK_ROOM = 5         # 房间专属表情
RANK_UPLOADER = 4     # UP主大表情
RANK_COMMON = 3       # 通用/official
RANK_OLD_EMOJI = 2    # 老的 emoji 包
RANK_PANEL = 1        # 全局面板 / 装扮

sys.path.insert(0, HERE)


# ---------------------------------------------------------------- 小工具

def _clean(name: str) -> str:
    return (name or "").strip().strip("[]").strip()


def _atomic_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def _load_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def channel_maps() -> tuple[dict[int, int], dict[int, int]]:
    """返回 (uid -> room_id, room_id -> uid)。"""
    m1, m2 = {}, {}
    try:
        con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True, timeout=10)
        for uid, rid in con.execute("SELECT uid, room_id FROM channels"):
            if uid and rid:
                m1[int(uid)] = int(rid)
                m2[int(rid)] = int(uid)
        con.close()
    except Exception:
        pass
    return m1, m2


# ---------------------------------------------------------------- 1. 离线配对

def _scan_folder(folder: str) -> list[tuple[str, str]]:
    """同 (ts, uid) 上把 [URL] 与 [名称] 配对。"""
    xp = os.path.join(folder, "records.extra.jsonl")
    mp = os.path.join(folder, "原始数据.msgpack.gz")
    if not (os.path.exists(xp) and os.path.exists(mp)):
        return []
    try:
        from lib import event as D
        recs = D.decode_full(D.read_raw(folder), include_enter=False)["danmakus"]
    except Exception:
        return []
    urls: dict[tuple, str] = {}
    for r in recs:
        m = r.get("message") or ""
        mm = URL_RE.match(m)
        if mm:
            urls[(r.get("ts"), r.get("uid"))] = mm.group(1)
    if not urls:
        return []
    pairs = []
    try:
        with open(xp, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                m = e.get("message") or ""
                mm = NAME_RE.match(m)
                if not mm:
                    continue
                u = urls.get((e.get("ts"), e.get("uid")))
                if u:
                    pairs.append((_clean(mm.group(1)), u))
    except Exception:
        return []
    return pairs


def _folder_uid(folder: str) -> int:
    try:
        with open(os.path.join(folder, "场次信息.json"), encoding="utf-8") as f:
            return int((json.load(f).get("channel") or {}).get("uId") or 0)
    except Exception:
        return 0


def build_offline(workers: int = 10) -> dict:
    folders = []
    for ch in os.listdir(BACKUP):
        p = os.path.join(BACKUP, ch)
        if not os.path.isdir(p) or ch.startswith("_"):
            continue
        for d in os.listdir(p):
            f = os.path.join(p, d)
            if os.path.isdir(f) and os.path.exists(os.path.join(f, "records.extra.jsonl")):
                folders.append(f)
    print(f"[offline] 候选场次 {len(folders)}")
    acc: dict[str, Counter] = defaultdict(Counter)
    room_acc: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    done = 0
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for folder, pairs in zip(folders, ex.map(_scan_folder, folders, chunksize=4)):
            done += 1
            if pairs:
                uid = _folder_uid(folder)
                for name, url in pairs:
                    acc[name][url] += 1
                    if uid:
                        room_acc[str(uid)][name][url] += 1
            if done % 500 == 0:
                print(f"   {done}/{len(folders)}", flush=True)
    out = {
        "pairs": {n: dict(c) for n, c in acc.items()},
        "rooms": {u: {n: dict(c) for n, c in d.items()} for u, d in room_acc.items()},
    }
    _atomic_json(os.path.join(SRC_DIR, "offline.json"), out)
    print(f"[offline] 名称 {len(acc)}，房间 {len(room_acc)}")
    return out


# ---------------------------------------------------------------- 2. 客户端归档

def build_client() -> dict:
    root = os.path.join(HERE, "client-archive")
    if not os.path.isdir(root):
        print("[client] 无 client-archive，跳过")
        return {}
    _, room2uid = channel_maps()
    acc: dict[str, Counter] = defaultdict(Counter)
    room_acc: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    n = 0
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            if not fn.endswith(".jsonl"):
                continue
            try:
                fh = open(os.path.join(dirpath, fn), encoding="utf-8")
            except Exception:
                continue
            with fh:
                for line in fh:
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    da = d.get("data") or {}
                    url = (da.get("roomEmojiUrl") or "").replace("http://", "https://")
                    if not url:
                        continue
                    msg = _clean(da.get("message"))
                    uniq = da.get("roomEmojiName") or ""
                    names = set()
                    if msg:
                        names.add(msg)
                    mu = UPOWER_RE.match(uniq)
                    if mu:
                        names.add(_clean(mu.group(1)))
                    n += 1
                    uid = room2uid.get(int(d.get("roomId") or 0))
                    for name in names:
                        if not name:
                            continue
                        acc[name][url] += 1
                        if uid:
                            room_acc[str(uid)][name][url] += 1
    out = {
        "pairs": {k: dict(v) for k, v in acc.items()},
        "rooms": {u: {k: dict(v) for k, v in d.items()} for u, d in room_acc.items()},
    }
    _atomic_json(os.path.join(SRC_DIR, "client.json"), out)
    print(f"[client] 表情记录 {n}，名称 {len(acc)}，房间 {len(room_acc)}")
    return out


# ---------------------------------------------------------------- 3/4. 在线接口

def _client():
    sys.path.insert(0, os.path.join(HERE, "recorder"))
    import bili_api as B
    cfg = _load_json(os.path.join(HERE, "recorder", "config.json"), {})
    return B.BiliApi(cookie=cfg.get("cookie", ""), proxy=cfg.get("proxy", ""), timeout=20)


def build_global_panel(cli=None) -> dict:
    cli = cli or _client()
    acc: dict[str, Counter] = defaultdict(Counter)
    try:
        d = cli.get("https://api.bilibili.com/x/emote/user/panel/web?business=reply",
                    referer="https://www.bilibili.com/")
        pkgs = ((d.get("data") or {}).get("packages") or [])
    except Exception as e:
        print(f"[global] 失败 {e}")
        return {}
    for p in pkgs:
        for e in p.get("emote") or []:
            raw = e.get("text") or ""
            url = (e.get("url") or "").replace("http://", "https://")
            if not url.startswith("http"):
                continue
            name = _clean(raw)
            if name:
                acc[name][url] += 1
            mu = UPOWER_RE.match(name)
            if mu:
                acc[_clean(mu.group(1))][url] += 1
    out = {"pairs": {k: dict(v) for k, v in acc.items()}, "rooms": {}}
    _atomic_json(os.path.join(SRC_DIR, "global.json"), out)
    print(f"[global] 包 {len(pkgs)}，名称 {len(acc)}")
    return out


_PKG_RANK = {
    "房间专属表情": RANK_ROOM,
    "UP主大表情": RANK_UPLOADER,
    "通用表情": RANK_COMMON,
    "emoji": RANK_OLD_EMOJI,
    "装扮表情": RANK_PANEL,
}


def _room_panel_names(uid: int, data: dict) -> dict[str, dict]:
    """把一个 GetEmoticons 返回体拆成 {名称: {"u": url, "r": rank}}。"""
    out: dict[str, dict] = {}

    def put(name: str, url: str, rank: int) -> None:
        name = _clean(name)
        if not name or len(name) > 80:
            return
        cur = out.get(name)
        if cur is None or rank > cur["r"]:
            out[name] = {"u": url, "r": rank}

    for p in data.get("data") or []:
        pkg = p.get("pkg_name") or ""
        rank = _PKG_RANK.get(pkg, RANK_PANEL)
        for e in p.get("emoticons") or []:
            url = (e.get("url") or "").replace("http://", "https://")
            if not url.startswith("http"):
                continue
            emoji = _clean(e.get("emoji"))
            desc = _clean(e.get("descript"))
            uniq = e.get("emoticon_unique") or ""
            if pkg == "装扮表情":
                # 装扮的弹幕文本是包名+表情名，unique 形如 upower_[星音表情包_打call]
                mu = UPOWER_RE.match(uniq)
                if mu:
                    put(mu.group(1), url, rank)
                continue
            put(emoji, url, rank)
            put(desc, url, rank)
            mu = UPOWER_RE.match(uniq)
            if mu:
                put(mu.group(1), url, rank)
            if pkg == "UP主大表情" and (emoji or desc):
                # 弹幕里是 [UPOWER_<主播uid>_<名称>]
                put(f"UPOWER_{uid}_{emoji or desc}", url, rank)
    return out


def build_rooms(limit: int = 0, gap: float = 1.2, skip_fresh_days: int = 7) -> None:
    os.makedirs(ROOMS_DIR, exist_ok=True)
    uid2room, _ = channel_maps()
    if not uid2room:
        print("[rooms] state.db 里没有 channels")
        return
    todo = []
    now = time.time()
    for uid, rid in uid2room.items():
        p = os.path.join(ROOMS_DIR, f"{uid}.json")
        if os.path.exists(p) and now - os.path.getmtime(p) < skip_fresh_days * 86400:
            continue
        todo.append((uid, rid))
    order = _emoji_weight_by_uid()
    todo.sort(key=lambda x: -order.get(x[0], 0))
    if limit:
        todo = todo[:limit]
    print(f"[rooms] 待抓 {len(todo)} 个直播间")
    cli = _client()
    fail = 0
    for i, (uid, rid) in enumerate(todo, 1):
        try:
            d = cli.get("https://api.live.bilibili.com/xlive/web-ucenter/v2/emoticon/"
                        f"GetEmoticons?platform=pc&room_id={rid}",
                        referer="https://live.bilibili.com/")
            if d.get("code") != 0:
                fail += 1
                print(f"   ! {uid} code={d.get('code')} {d.get('message')}")
            else:
                names = _room_panel_names(uid, d.get("data") or {})
                _atomic_json(os.path.join(ROOMS_DIR, f"{uid}.json"),
                             {"uid": uid, "room_id": rid, "fetched_at": int(time.time()),
                              "names": names})
                fail = 0
        except Exception as e:
            fail += 1
            print(f"   ! {uid} {type(e).__name__}: {e}")
        if fail >= 5:
            print("[rooms] 连续失败太多，可能碰上风控，先停；稍后重跑会接着抓。")
            return
        if i % 20 == 0:
            print(f"   {i}/{len(todo)}", flush=True)
        time.sleep(gap)


def _emoji_weight_by_uid() -> dict[int, int]:
    """按「文字表情条数」给直播间排序，优先抓量大的。"""
    try:
        import duckdb
        con = duckdb.connect(INDEX_DB, read_only=True)
        rows = con.execute(
            "select channel, count(*) c from events where type=0 "
            "and message like '[%' and message not like '[http%' group by 1").fetchall()
        con.close()
        return {int(c): int(n) for c, n in rows if c}
    except Exception:
        return {}


# ---------------------------------------------------------------- 6. 装扮/表情包目录（公开接口）

# 这两类表情（装扮、收藏集奖励的独立表情包）不在直播间面板里，但只要知道包名，
# 就能从 B 站装扮商城公开接口枚举出来 —— 不需要拥有、也不需要登录：
#   搜索   /x/garb/v2/mall/home/search?key_word=
#   详情   /x/garb/v2/mall/suit/detail?item_id=
#          suit_items.emoji_package[].items[]  （装扮里的表情包）
#          suit_items.emoji[]                  （独立表情包商品，part_id=5）
# 表情条目的 name 就是弹幕里显示的 "[包名_表情名]"。
_SUFFIXES = ("动态表情包", "静态表情包", "表情包", "表情", "动态", "静态")


def _pack_kw(prefix: str) -> list[str]:
    """把 "随一动态表情包" 变成可搜的关键词候选。"""
    out = []
    base = prefix
    for s in _SUFFIXES:
        if base.endswith(s):
            base = base[: -len(s)]
            break
    for kw in (base, prefix, base.split("·")[0], base.split("_")[0]):
        kw = kw.strip()
        if kw and kw not in out:
            out.append(kw)
    return out


def _unresolved_names(threshold: int = 1) -> tuple[Counter, dict[str, int]]:
    """对照当前目录，从索引里找出还解析不了的文字表情名，以及它们按包前缀的归类。"""
    cat = _load_json(OUT, {})
    glob = cat.get("global") or {}
    rooms = cat.get("rooms") or {}
    amb = set(cat.get("ambiguous") or {})
    import duckdb
    con = duckdb.connect(INDEX_DB, read_only=True)
    rows = con.execute(
        "select channel, message, count(*) c from events where type=0 "
        "and message like '[%' and message not like '[http%' group by 1,2").fetchall()
    con.close()
    miss: Counter = Counter()
    for ch, msg, c in rows:
        m = NAME_RE.match(msg or "")
        if not m:
            continue
        name = _clean(m.group(1))
        if name in (rooms.get(str(ch)) or {}) or (name not in amb and name in glob):
            continue
        miss[name] += c
    pref: Counter = Counter()
    for n, c in miss.items():
        if "_" in n and not n.startswith("UPOWER_"):
            pref[n.rsplit("_", 1)[0]] += c
    return miss, {p: c for p, c in pref.items() if c >= threshold}


def _detail_emoji(item_id: int) -> dict[str, str]:
    """取一个装扮/表情包商品里的全部表情：名称 → 图片。"""
    cli = _client()
    d = cli.get("https://api.bilibili.com/x/garb/v2/mall/suit/detail"
                f"?item_id={item_id}&part=suit", referer="https://www.bilibili.com/")
    items = []
    si = ((d.get("data") or {}).get("suit_items") or {})
    for p in si.get("emoji_package") or []:
        items.extend(p.get("items") or [])
    items.extend(si.get("emoji") or [])
    out = {}
    for e in items:
        name = _clean(e.get("name"))
        url = ((e.get("properties") or {}).get("image") or "").replace("http://", "https://")
        if name and url.startswith("http"):
            out[name] = url
    return out


def build_packs(threshold: int = 10, gap: float = 1.2, limit: int = 0,
                refresh: bool = False) -> dict:
    """按包名去商城搜装扮/表情包，把里面所有表情名+图补进目录。可断点续跑。"""
    path = os.path.join(SRC_DIR, "packs.json")
    data = _load_json(path, {"names": {}, "done": {}})
    names = data.setdefault("names", {})
    done = data.setdefault("done", {})

    miss, pref = _unresolved_names(threshold)
    todo = [(p, c) for p, c in sorted(pref.items(), key=lambda kv: -kv[1])
            if refresh or p not in done]
    if limit:
        todo = todo[:limit]
    print(f"[packs] 未解析 {len(miss)} 个名称 / {sum(miss.values())} 条；"
          f"待搜包前缀 {len(todo)} 个")
    if not todo:
        return data

    cli = _client()
    detail_cache: dict[int, dict[str, str]] = {}   # 同一个装扮可能被多个前缀搜到
    for i, (p, cnt) in enumerate(todo, 1):
        got = {}
        for kw in _pack_kw(p):
            found_any = False
            try:
                q = urllib.parse.quote(kw)
                d = cli.get("https://api.bilibili.com/x/garb/v2/mall/home/search"
                            f"?key_word={q}&ps=10&pn=1", referer="https://www.bilibili.com/")
                lst = ((d.get("data") or {}).get("list") or [])
            except Exception as e:
                print(f"   ! 搜索失败 {p}: {type(e).__name__}")
                lst = []
            # 只翻前几个候选：真正命中的装扮通常在结果最前面
            for it in lst[:4]:
                if it.get("part_id") not in (5, 6):
                    continue
                iid = it.get("item_id")
                if not iid:
                    continue
                if iid not in detail_cache:
                    try:
                        detail_cache[iid] = _detail_emoji(iid)
                    except Exception:
                        detail_cache[iid] = {}
                hit = {n: u for n, u in detail_cache[iid].items() if n in miss}
                if hit:
                    got.update(hit)
                    found_any = True
            if found_any:
                break
        time.sleep(gap)          # 每个前缀只歇一次，不在关键词之间反复歇
        names.update(got)
        done[p] = int(time.time())
        if i % 10 == 0 or got:
            print(f"   {i}/{len(todo)}  {p}  +{len(got)}", flush=True)
        _atomic_json(path, data)
    print(f"[packs] 累计补充名称 {len(names)}")
    return data


# ---------------------------------------------------------------- 5. 录制端字典

def build_stock() -> dict:
    acc: dict[str, Counter] = defaultdict(Counter)
    try:
        con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=10)
        for name, url, cnt in con.execute("SELECT name, url, count FROM emoticons"):
            name = _clean(name)
            url = (url or "").replace("http://", "https://")
            if name and url.startswith("http"):
                acc[name][url] += max(1, int(cnt or 1))
        con.close()
    except Exception as e:
        print(f"[stock] 跳过 {e}")
    return {"pairs": {k: dict(v) for k, v in acc.items()}, "rooms": {}}


# ---------------------------------------------------------------- 房间 URL 频次

def room_url_freq(force: bool = False) -> dict[str, Counter]:
    """每个直播间里各 [url] 出现过多少次 —— 同房间同名撞车时的裁决依据。"""
    cache = os.path.join(SRC_DIR, "room_url_freq.json")
    if os.path.exists(cache) and not force:
        raw = _load_json(cache, None)
        if raw:
            return {k: Counter(v) for k, v in raw.items()}
    out: dict[str, Counter] = {}
    try:
        import duckdb
        con = duckdb.connect(INDEX_DB, read_only=True)
        rows = con.execute(
            "select channel, message, count(*) c from events where type=0 "
            "and message like '[http%' group by 1,2").fetchall()
        con.close()
        for ch, msg, c in rows:
            mm = URL_RE.match(msg or "")
            if mm and ch:
                out.setdefault(str(ch), Counter())[mm.group(1)] += int(c)
    except Exception as e:
        print(f"[freq] 读索引失败 {e}")
        return {}
    _atomic_json(cache, {k: dict(v) for k, v in out.items()})
    return out


# ---------------------------------------------------------------- 合并

def merge() -> dict:
    sources = {}
    for fn in ("offline.json", "client.json", "global.json", "stock.json"):
        p = os.path.join(SRC_DIR, fn)
        if os.path.exists(p):
            sources[fn[:-5]] = _load_json(p, {})
    # 装扮商城枚举来的表情包（build_packs）
    pk = os.path.join(SRC_DIR, "packs.json")
    if os.path.exists(pk):
        d = _load_json(pk, {})
        if d.get("names"):
            sources["packs"] = {"pairs": {n: {u: 1} for n, u in d["names"].items()},
                                "rooms": {}}

    rooms_raw: dict[str, dict] = {}
    if os.path.isdir(ROOMS_DIR):
        for fn in os.listdir(ROOMS_DIR):
            if fn.endswith(".json"):
                d = _load_json(os.path.join(ROOMS_DIR, fn), {})
                if d.get("names"):
                    rooms_raw[str(d.get("uid"))] = d["names"]

    freq = room_url_freq()

    url_acc: dict[str, Counter] = defaultdict(Counter)          # 名称 → 全部候选 url
    room_cand: dict[tuple, dict[str, dict]] = defaultdict(dict)  # (uid,name) → url → {w, r}

    def add_room(uid: str, name: str, url: str, w: int, r: int) -> None:
        if not uid or not name or not url:
            return
        slot = room_cand[(uid, name)].setdefault(url, {"w": 0, "r": 0})
        slot["w"] += int(w)
        slot["r"] = max(slot["r"], int(r))

    for _src, d in sources.items():
        for name, urls in (d.get("pairs") or {}).items():
            for u, c in urls.items():
                url_acc[name][u] += int(c)
        for uid, names in (d.get("rooms") or {}).items():
            for name, urls in names.items():
                for u, c in urls.items():
                    add_room(uid, name, u, c, RANK_EVIDENCE)
    # 面板素材按档位分流（2026-12-19 优化重复保存）：
    #   rank5 房间专属 → 只进 rooms（不同房可同名不同图，不能进全局）
    #   rank4 UP主大表情（充电）→ 真正弹幕文本是 UPOWER_<uid>_<名>，全局唯一，
    #                              只收这个别名进全局；裸名各房不同不收
    #   rank1/2/3 装扮·通用·旧通用 → 全站同一张图（1073 个面板 URL 100% 一致），
    #                              只进全局候选，不再按房间 add_room
    # 以前所有档位都 add_room + url_acc，于是每个房间都存了一份全站通用/装扮表情。
    for uid, names in rooms_raw.items():
        for name, info in names.items():
            if isinstance(info, dict):
                u, r = info.get("u"), int(info.get("r") or 0)
            else:
                u, r = info, RANK_PANEL
            if not u:
                continue
            if r == RANK_ROOM:
                add_room(uid, name, u, 1, r)
            elif r == RANK_UPLOADER:
                if str(name).upper().startswith("UPOWER_"):
                    url_acc[name][u] += 1
            else:
                url_acc[name][u] += 1

    glob, rooms, ambiguous, aliases = {}, {}, [], {}
    for name, urls in url_acc.items():
        if len(urls) == 1:
            glob[name] = next(iter(urls))
        else:
            # 多版本的名称才需要记全部候选（搜索反查 / 排查配错图）
            aliases[name] = sorted(urls, key=lambda u: (-urls[u], u))
            ambiguous.append(name)

    for (uid, name), cand in room_cand.items():
        f = freq.get(uid) or Counter()
        best = sorted(cand.items(),
                      key=lambda kv: (-f.get(kv[0], 0), -kv[1]["r"], -kv[1]["w"], kv[0]))[0][0]
        rooms.setdefault(uid, {})[name] = best

    # 学到的东西（对照页手工配对 / 对比时现场抓的直播间面板）：最高优先级。
    # 不写这一步，重建目录就会把手工配的对冲掉。
    learned = _load_json(os.path.join(SRC_DIR, "learned.json"), {})
    lg = learned.get("global") or {}
    lr = learned.get("rooms") or {}
    amb_set = set(ambiguous)
    for n, u in lg.items():
        glob[n] = u
        amb_set.discard(n)
    for uid, m in lr.items():
        rooms.setdefault(str(uid), {}).update(m)
    # 收口：房间条目若与全局同名同 URL，就是通用/包/充电表情的重复保存，删掉；
    # 同名但 URL 不同才是房间专属覆盖（主播自定义同名表情），保留。
    for uid in list(rooms):
        m = rooms[uid]
        for n in [n for n, u in m.items() if glob.get(n) == u]:
            m.pop(n, None)
        if not m:
            rooms.pop(uid, None)
    ambiguous = sorted(amb_set)

    stats = {
        "names_total": len(url_acc),
        "global": len(glob),
        "ambiguous": len(ambiguous),
        "room_uid": len(rooms),
        "room_entries": sum(len(v) for v in rooms.values()),
        "sources": {k: len((v.get("pairs") or {})) for k, v in sources.items()},
        "rooms_fetched": len(rooms_raw),
        "learned": {"global": len(lg), "rooms": len(lr)},
    }
    out = {
        "version": 3,
        "built_at": int(time.time()),
        "global": glob,
        "rooms": rooms,
        "aliases": aliases,
        "ambiguous": sorted(ambiguous),
        "stats": stats,
    }
    _atomic_json(OUT, out)
    size = os.path.getsize(OUT) / 1048576
    print(f"[merge] {json.dumps(stats, ensure_ascii=False)}  ({size:.1f} MB)")
    return out


# ---------------------------------------------------------------- 覆盖率报告

def report() -> None:
    cat = _load_json(OUT, {})
    glob = cat.get("global") or {}
    rooms = cat.get("rooms") or {}
    amb = set(cat.get("ambiguous") or [])
    try:
        import duckdb
        con = duckdb.connect(INDEX_DB, read_only=True)
        rows = con.execute(
            "select channel, message, count(*) c from events where type=0 "
            "and message like '[%' and message not like '[http%' group by 1,2").fetchall()
        con.close()
    except Exception as e:
        print("读索引失败:", e)
        return
    tot = hit = 0
    miss: Counter = Counter()
    for ch, msg, c in rows:
        mm = NAME_RE.match(msg or "")
        if not mm:
            continue
        name = _clean(mm.group(1))
        tot += c
        if name in (rooms.get(str(ch)) or {}) or (name not in amb and name in glob):
            hit += c
        else:
            miss[name] += c
    print(f"文字表情 {tot} 条，可解析 {hit} 条（{hit / tot:.1%}）")
    if miss:
        print("缺图 TOP15：")
        for n, c in miss.most_common(15):
            print(f"  {c:6d}  {n}")


def main() -> None:
    ap = argparse.ArgumentParser(description="构建表情名称→图床地址目录")
    ap.add_argument("--all", action="store_true", help="离线三件套（offline+client+global）")
    ap.add_argument("--offline", action="store_true", help="从双源场次配对")
    ap.add_argument("--client", action="store_true", help="从客户端归档提取")
    ap.add_argument("--global", dest="g", action="store_true", help="B 站表情面板")
    ap.add_argument("--rooms", action="store_true", help="逐直播间 GetEmoticons")
    ap.add_argument("--packs", action="store_true",
                    help="按包名搜装扮/表情包（补直播间面板拿不到的装扮与收藏集表情）")
    ap.add_argument("--threshold", type=int, default=10,
                    help="--packs 只处理出现次数 ≥ N 的包前缀（默认 10）")
    ap.add_argument("--refresh-packs", action="store_true", help="--packs 忽略已抓记录重跑")
    ap.add_argument("--limit", type=int, default=0, help="--rooms 最多抓几个直播间")
    ap.add_argument("--gap", type=float, default=1.2, help="--rooms 请求间隔（秒）")
    ap.add_argument("--merge", action="store_true", help="只合并已抓取的分片")
    ap.add_argument("--report", action="store_true", help="对照索引算覆盖率")
    ap.add_argument("--clean", action="store_true", help="清空 _emoji_sources 后重建")
    args = ap.parse_args()

    if args.clean and os.path.isdir(SRC_DIR):
        shutil.rmtree(SRC_DIR)
        print("已清空", SRC_DIR)

    if not any([args.all, args.offline, args.client, args.g, args.rooms, args.packs,
                args.merge, args.report]):
        args.all = True

    if args.all or args.offline:
        build_offline()
    if args.all or args.client:
        build_client()
    if args.all or args.g:
        _atomic_json(os.path.join(SRC_DIR, "stock.json"), build_stock())
        build_global_panel()
    if args.rooms:
        build_rooms(limit=args.limit, gap=args.gap)
    if args.packs:
        build_packs(threshold=args.threshold, gap=args.gap, limit=args.limit,
                    refresh=args.refresh_packs)
    if args.all or args.offline or args.client or args.g or args.rooms or args.packs \
            or args.merge:
        merge()
    if args.report:
        report()


if __name__ == "__main__":
    main()
