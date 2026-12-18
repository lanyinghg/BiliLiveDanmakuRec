#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""房间号 → 主播 UID 解析工具。

为什么需要：录播姬的 XML 只有 roomid，而备份库按 channel_uid 组织场次，
两者之间没有现成的映射关系，必须先换算出 uid 才能匹配。

解析顺序（命中即返回，全部结果本地缓存，第二次起不再发请求）：
  1. 本地缓存 room_uid_cache.json
  2. 录制库 recorder（它同时存 room_id 和 uid）
  3. 备份库 state.db（个别场次档案里带 room 信息）
  4. B 站房间信息接口（免登录）

用法：
    python room2uid.py 1741186414                 # 单个
    python room2uid.py 1741186414 673 1000        # 多个
    python room2uid.py --dir "E:/bili"            # 扫描「房间号-昵称」目录名
    python room2uid.py --dir "E:/bili" --json     # 输出 JSON
    python room2uid.py --stats                    # 看看缓存里有多少
"""
from __future__ import annotations

import json
from lib.paths import DATA  # 主数据目录（原 backup/，见 lib/paths.py）
import os
import re
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_PATH = os.path.join(HERE, "room_uid_cache.json")
REC_DB = os.path.join(HERE, "recorder", "data", "danmakus_local.sqlite3")
STATE_DB = os.path.join(DATA, "state.db")

# 目录名形如 1741186414-迟早Chihaya 或 1034740--ky0-
FOLDER_RE = re.compile(r"^(\d{2,})-(.*)$")

# 进程内解析失败的房间号：导入探测一次可能扫几百场、上百个房间，
# 解析不出的（已删/隐私房）不能每场都打一次接口，否则探测会卡住。
_NOUID: set[int] = set()


def load_cache() -> dict[str, int]:
    if not os.path.exists(CACHE_PATH):
        return {}
    try:
        with open(CACHE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return {str(k): int(v) for k, v in (data or {}).items() if str(v).isdigit()}
    except Exception:
        return {}


def save_cache(cache: dict[str, int]) -> None:
    tmp = CACHE_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, CACHE_PATH)
    except Exception:
        pass


def _from_recorder(room_id: int) -> int:
    if not os.path.exists(REC_DB):
        return 0
    try:
        con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=8)
        row = con.execute(
            "SELECT uid FROM sessions WHERE room_id=? AND uid>0 LIMIT 1", (room_id,)).fetchone()
        con.close()
        return int(row[0]) if row else 0
    except Exception:
        return 0


def _from_backup(room_id: int) -> int:
    """备份库没有 room_id 列，但部分场次信息的标题里带房间号，作为弱线索。"""
    if not os.path.exists(STATE_DB):
        return 0
    try:
        con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True, timeout=8)
        row = con.execute(
            "SELECT channel_uid FROM sessions WHERE title LIKE ? LIMIT 1",
            (f"%{room_id}%",)).fetchone()
        con.close()
        return int(row[0]) if row else 0
    except Exception:
        return 0


def _api_profile(room_id: int, timeout: int = 12) -> tuple[int, str]:
    """网页版接口 → (uid, 主播名)。两个接口都失败返回 (0, '')。

    注意：`room/v1/Room/get_info` 现在对这台机器一律返回 412（IP 被风控），
    而 `xlive/web-room/v1/index/getInfoByRoom` 和 `room_init` 仍正常，
    所以不要换回 get_info。
    """
    import urllib.request
    def _uid_name(d):
        data = d.get("data") or {}
        room_info = data.get("room_info") or {}
        anchor = ((data.get("anchor_info") or {}).get("base_info") or {})
        return (data.get("uid") or room_info.get("uid") or 0,
                anchor.get("uname") or room_info.get("uname") or "")
    apis = [
        ("https://api.live.bilibili.com/xlive/web-room/v1/index/getInfoByRoom"
         f"?room_id={room_id}", _uid_name),
        (f"https://api.live.bilibili.com/room/v1/Room/room_init?id={room_id}",
         lambda d: ((d.get("data") or {}).get("uid") or 0, "")),
    ]
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 国内服务直连
    for url, pick in apis:
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Referer": f"https://live.bilibili.com/{room_id}",
                "Accept": "application/json, text/plain, */*",
            })
            with op.open(req, timeout=timeout) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
            if int(d.get("code") or 0) == 0:
                uid, uname = pick(d)
                if uid:
                    return int(uid), str(uname or "")
        except Exception:
            continue
    return 0, ""


def _from_api(room_id: int, timeout: int = 12) -> int:
    """网页版接口取 uid（保留给 resolve 用）。"""
    return _api_profile(room_id, timeout)[0]


def resolve_info(room_id: int, name_hint: str = "", use_api: bool = True,
                 verbose: bool = False) -> tuple[int, str, str]:
    """房间号 → (uid, 主播名, 来源)，供导入链路调用。

    和 resolve() 的区别：① 返回主播名和来源，探测结果能直接展示；
    ② 本地命中时也把名字带出来（用 name_hint 兜底），③ API 命中顺手写缓存。
    全失败返回 (0, name_hint, '')，调用方据此决定是否跳过。
    """
    rid = int(room_id or 0)
    name = str(name_hint or "")
    if rid <= 0:
        return 0, name, ""
    if rid in _NOUID:
        return 0, name, ""
    cache = load_cache()
    key = str(rid)
    if cache.get(key):
        return int(cache[key]), name, "缓存"
    uid = _from_recorder(rid)
    if uid:
        cache[key] = uid
        save_cache(cache)
        return uid, name, "录制库"
    uid = _from_backup(rid)
    if uid:
        cache[key] = uid
        save_cache(cache)
        return uid, name, "备份库"
    if use_api:
        uid, api_name = _api_profile(rid)
        if uid:
            cache[key] = uid
            save_cache(cache)
            if verbose:
                print(f"  {rid} → {uid}（B站接口）")
            return uid, api_name or name, "B站接口"
        _NOUID.add(rid)
    return 0, name, ""


def resolve(room_id: int, cache: dict[str, int] | None = None,
            use_api: bool = True, verbose: bool = False) -> int:
    """返回 uid；解析不到返回 0。会顺手写缓存。"""
    rid = int(room_id)
    if rid <= 0:
        return 0
    cache = cache if cache is not None else load_cache()
    key = str(rid)
    if key in cache:
        return cache[key]

    uid = _from_recorder(rid)
    src = "录制库"
    if not uid:
        uid = _from_backup(rid)
        src = "备份库"
    if not uid and use_api:
        uid = _from_api(rid)
        src = "B站接口"

    if uid:
        cache[key] = uid
        save_cache(cache)
        if verbose:
            print(f"  {rid} → {uid}（{src}）")
    elif verbose:
        print(f"  {rid} → 解析失败")
    return uid


def room_of_uid(uid: int, state_db: str = "") -> tuple[int, str]:
    """主播 UID → (房间号, 主播名)，纯本地、不联网。

    24 小时监控名单常只填了 UID（房间号 0），而按 UID 查开播状态的接口
    会被 -412 风控。这时靠本地库反查房间号，让监控照常能连上房间。
    查找顺序：room_uid_cache.json（存的是 room→uid，这里反查）、state.db
    的 channels、录制库 sessions。
    """
    u = int(uid or 0)
    if u <= 0:
        return 0, ""
    rid_from_cache = 0
    # 1) 缓存反查（只拿房间号，名字继续查库补全）
    for rid, cached_uid in load_cache().items():
        if cached_uid == u:
            rid_from_cache = int(rid)
            break
    # 2) 主库 channels
    db = state_db or STATE_DB
    if os.path.exists(db):
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=8)
            try:
                row = con.execute(
                    "SELECT room_id, name FROM channels WHERE uid=? LIMIT 1", (u,)).fetchone()
                nm = (row[1] if row else "") or ""
                if nm:
                    # 网页改过名的，按网页的当前名走，别把旧名写进监控名单/归档
                    try:
                        from lib import channel_names as _cn
                        nm = _cn.display(con, u, nm)
                    except Exception:
                        pass
            finally:
                con.close()
            if row:
                rid_db = int(row[0] or 0)
                if rid_db > 0:
                    return rid_db, nm
                if rid_from_cache and nm:
                    return rid_from_cache, nm
        except Exception:
            pass
    if rid_from_cache:
        return rid_from_cache, ""
    # 3) 录制库按 uid 取最近用过的房间号
    if os.path.exists(REC_DB):
        try:
            con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=8)
            try:
                row = con.execute(
                    "SELECT room_id, uname FROM sessions WHERE uid=? AND coalesce(room_id,0)>0 "
                    "ORDER BY started_at DESC LIMIT 1", (u,)).fetchone()
            finally:
                con.close()
            if row:
                return int(row[0]), row[1] or ""
        except Exception:
            pass
    return 0, ""


def resolve_map(room_ids: list[int], use_api: bool = True) -> dict[int, int]:
    cache = load_cache()
    out = {}
    for i, rid in enumerate(room_ids, 1):
        uid = resolve(rid, cache, use_api=use_api, verbose=False)
        out[int(rid)] = uid
        if use_api and i % 20 == 0:
            time.sleep(0.3)      # 别把接口打急
    return out


def scan_folders(root: str, recursive: bool = False) -> list[dict]:
    """扫描「房间号-昵称」目录，返回 [{room_id, name, path}]。"""
    out = []
    if not os.path.isdir(root):
        return out
    entries = [os.path.join(root, d) for d in os.listdir(root)]
    if recursive:
        for dirpath, dirnames, _ in os.walk(root):
            for d in dirnames:
                entries.append(os.path.join(dirpath, d))
    for p in entries:
        if not os.path.isdir(p):
            continue
        m = FOLDER_RE.match(os.path.basename(p))
        if not m:
            continue
        out.append({"room_id": int(m.group(1)), "name": m.group(2).strip("-").strip(),
                    "path": p})
    return out


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="房间号 → 主播 UID")
    ap.add_argument("rooms", nargs="*", type=int, help="一个或多个房间号")
    ap.add_argument("--dir", default="", help="扫描「房间号-昵称」目录")
    ap.add_argument("--recursive", action="store_true", help="递归扫描")
    ap.add_argument("--no-api", action="store_true", help="不联网，只用本地数据")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--stats", action="store_true", help="查看缓存统计")
    a = ap.parse_args(argv)

    if a.stats:
        cache = load_cache()
        print(f"缓存 {len(cache)} 条")
        for k in list(cache)[:10]:
            print(f"  {k} → {cache[k]}")
        return 0

    rooms = list(a.rooms)
    if a.dir:
        found = scan_folders(a.dir, a.recursive)
        if not found:
            print(f"在 {a.dir} 下没找到「房间号-昵称」目录")
            return 1
        rooms += [x["room_id"] for x in found]
        print(f"扫描到 {len(found)} 个目录")
    if not rooms:
        ap.print_help()
        return 1

    uniq = sorted({int(r) for r in rooms})
    result = resolve_map(uniq, use_api=not a.no_api)
    ok = sum(1 for v in result.values() if v)
    if a.json:
        print(json.dumps({str(k): v for k, v in result.items()}, ensure_ascii=False, indent=1))
        return 0
    for rid in uniq:
        uid = result[rid]
        print(f"{rid} → {uid if uid else '解析失败'}")
    print(f"\n成功 {ok}/{len(uniq)}")
    if ok < len(uniq):
        print("失败的通常是被删房间或隐私房间，导入时会自动跳过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
