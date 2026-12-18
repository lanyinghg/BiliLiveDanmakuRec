#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""直播回放投稿 · 弹幕可用性体检。

用途
  在决定「用主播主页的自动回放补历史场次弹幕」之前，先量化这条数据源到底值不值。
  一次体检回答四个问题：

    1. 该主播有没有公开的直播回放投稿（全站搜索搜不到，只在空间投稿列表里）
    2. 回放里的弹幕是「直播原弹幕迁移」还是「回放观众二次发的视频弹幕」
       —— 看 p[4]（发送时间戳）是否落在直播时段内
    3. 弹幕池上限（maxlimit）与实际条数，能不能覆盖当场的真实弹幕量
    4. crc32(uid) 能用本地观众名单反查出多少 —— 用 state.db 历史观众 + 粉丝牌库

用法
    python replay_probe.py --uid 25807627            # 列该主播全部回放并逐条体检
    python replay_probe.py --bvid BV1yFC6z2E8d       # 只体检一条
    python replay_probe.py --uid 25807627 --limit 3
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "recorder"))

import wbi  # noqa: E402

TZ = timezone(timedelta(hours=8))
CFG = os.path.join(HERE, "recorder", "config.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
REPLAY_RE = re.compile(r"直播回放|直播录像|录播|直播全程")
TITLE_TIME_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日(\d{1,2})点")


def cookie() -> str:
    try:
        return json.load(open(CFG, encoding="utf-8")).get("cookie", "")
    except Exception:
        return ""


def _hdr(ref: str) -> dict:
    return {"User-Agent": UA, "Referer": ref, "Cookie": cookie(),
            "Accept-Encoding": "identity"}


def jget(url: str, ref: str = "https://space.bilibili.com/") -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers=_hdr(ref)), timeout=20) as f:
        return json.loads(f.read().decode("utf-8"))


def bget(url: str, ref: str = "https://www.bilibili.com/") -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=_hdr(ref)), timeout=60) as f:
        return f.read()


def dm_xml(cid: int) -> str:
    """弹幕 XML：服务端可能 deflate 原始块，也可能不压缩。"""
    b = bget(f"https://api.bilibili.com/x/v1/dm/list.so?oid={cid}")
    for w in (-15, 15):
        try:
            return zlib.decompress(b, w).decode("utf-8", "replace")
        except Exception:
            pass
    return b.decode("utf-8", "replace")


def crc32_of(uid: int) -> int:
    return zlib.crc32(str(uid).encode()) & 0xFFFFFFFF


def ts2s(t: int) -> str:
    return datetime.fromtimestamp(t, TZ).strftime("%Y-%m-%d %H:%M")


# ───────────────────────── 回放列表 ─────────────────────────

def _secs(length) -> int:
    """B 站 length 是 "MM:SS" 或 "H:MM:SS"，分钟位可以超过 60（如 314:38）。"""
    try:
        parts = [int(x) for x in str(length).split(":")]
    except Exception:
        return 0
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return 0


def list_series(uid: int) -> list[dict]:
    """空间「系列」列表。直播回放不是普通投稿，全站搜索和 arc/search 都搜不到。"""
    d = jget(f"https://api.bilibili.com/x/space/series/list?mid={uid}&page_num=1&page_size=20")
    out = []
    for s in ((d.get("data") or {}).get("list") or []):
        m = s.get("meta") or {}
        out.append({"series_id": m.get("series_id"), "name": m.get("name") or "",
                    "total": m.get("total") or 0, "creator": m.get("creator") or ""})
    return out


def series_archives(uid: int, sid: int, pn: int = 1, ps: int = 30) -> list[dict]:
    d = jget(f"https://api.bilibili.com/x/series/archives?mid={uid}&series_id={sid}"
             f"&only_normal=true&sort=desc&pn={pn}&ps={ps}")
    return ((d.get("data") or {}).get("archives") or [])


def list_replays(uid: int, limit: int = 200) -> list[dict]:
    """按「系列」取回放；没有系列时退回投稿列表按标题筛。"""
    series = [s for s in list_series(uid) if REPLAY_RE.search(s["name"] or "") or s["total"]]
    out: list[dict] = []
    for s in series:
        if not REPLAY_RE.search(s["name"] or ""):
            continue
        pn = 1
        while len(out) < limit:
            batch = series_archives(uid, s["series_id"], pn=pn, ps=30)
            if not batch:
                break
            out += [{"bvid": v["bvid"], "title": v.get("title") or "",
                     "length": str(v.get("duration") or 0), "series": s["name"]}
                    for v in batch]
            pn += 1
            time.sleep(0.4)
    if out:
        return out[:limit]

    # 兜底：少数主播把回放混在投稿里
    wi = jget("https://api.bilibili.com/x/web-interface/nav")["data"]["wbi_img"]
    for pn in (1, 2):
        q = wbi.sign({"mid": uid, "ps": 50, "pn": pn, "order": "pubdate",
                      "platform": "web", "web_location": 1550101},
                     wi["img_url"], wi["sub_url"])
        d = jget(f"https://api.bilibili.com/x/space/wbi/arc/search?{q}")
        for v in (((d.get("data") or {}).get("list") or {}).get("vlist") or []):
            if REPLAY_RE.search(v.get("title") or "") and _secs(v.get("length")) >= 1200:
                out.append(v)
        time.sleep(0.4)
    return out


def replay_base(v: dict) -> int | None:
    """标题里的「YYYY年MM月DD日HH点场」→ 当天 HH:00 的时间戳（误差 ≤1h）。"""
    m = TITLE_TIME_RE.search(v.get("title") or "")
    if not m:
        return None
    try:
        dt = datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4]), tzinfo=TZ)
        return int(dt.timestamp())
    except ValueError:
        return None


# ───────────────────────── 本地字典 ─────────────────────────

def build_crc_dict(uid: int) -> dict[int, tuple[int, str]]:
    """crc32 → (uid, uname)。两个来源：本项目归档的历史观众 + 粉丝牌库。"""
    d: dict[int, tuple[int, str]] = {}

    # 1) danmakus 归档：该频道所有出现过的人
    try:
        import duckdb
        con = sqlite3.connect(os.path.join(HERE, "data", "state.db"), timeout=20)
        folders = [r[0] for r in con.execute(
            "select folder from sessions where channel_uid=? and folder is not null "
            "and status='done'", (uid,))]
        con.close()
        # folder 只是「日期 标题」这一段，真实路径是 data/<channel_uid>/<folder>/
        paths = []
        for f in folders:
            p = f if os.path.isabs(f) else os.path.join(HERE, "data", str(uid), f, "events.parquet")
            if os.path.exists(p):
                paths.append(p.replace("\\", "/"))
        if paths:
            dk = duckdb.connect()
            rows = dk.execute(
                f"select distinct uid, any_value(uname) from read_parquet({paths!r}, union_by_name=true) "
                f"where uid>0 group by uid").fetchall()
            for u, n in rows:
                if u:
                    d[crc32_of(int(u))] = (int(u), n or "")
    except Exception as e:  # duckdb 缺失 / parquet 坏 → 不影响主流程
        print(f"  [warn] 归档字典构建失败: {type(e).__name__} {e}")

    # 2) 粉丝牌库（bilifansmedal）
    fdb = r"D:\bilifansmedal\fan_medal.sqlite3"
    if os.path.exists(fdb):
        try:
            con = sqlite3.connect(f"file:{fdb}?mode=ro", uri=True, timeout=20)
            rows = con.execute(
                "select v.uid, coalesce(v.name,'') from fan_medal m left join viewer v "
                "on v.uid=m.viewer_uid where m.streamer_uid=?", (uid,)).fetchall()
            con.close()
            for u, n in rows:
                if u:
                    d.setdefault(crc32_of(int(u)), (int(u), n or ""))
        except Exception as e:
            print(f"  [warn] 粉丝库读取失败: {type(e).__name__} {e}")
    return d


def find_session(uid: int, base: int) -> tuple[int, str] | None:
    """就近匹配归档里的场次（±2h），用来把小时级时间收紧到秒级。"""
    con = sqlite3.connect(os.path.join(HERE, "data", "state.db"), timeout=20)
    # sessions.start_ts 是毫秒，base 是秒
    r = con.execute(
        "select start_ts, folder from sessions where channel_uid=? and status='done' "
        "and abs(start_ts/1000.0-?) < 7200 order by abs(start_ts/1000.0-?) limit 1",
        (uid, base, base)).fetchone()
    con.close()
    return (int(r[0]) // 1000, r[1] or "") if r else None


# ───────────────────────── 体检 ─────────────────────────

def probe(v: dict, uid: int, dic: dict[int, tuple[int, str]]) -> dict:
    bvid = v["bvid"]
    title = v.get("title") or ""
    base = replay_base(v)
    pl = jget(f"https://api.bilibili.com/x/player/pagelist?bvid={bvid}")
    pages = pl.get("data") or []
    if not pages:
        print(f"  ✗ {bvid} 取不到分P")
        return {}

    print(f"\n■ {bvid}  {title}")
    print(f"  投稿时长 {pages[0].get('duration', 0)//60} 分钟 / {len(pages)} 个分P"
          + (f" ｜ 标题起点 {ts2s(base)}（仅到小时）" if base else " ｜ 标题里没有日期"))
    tot = hit_u = 0
    for p in pages[:6]:
        x = dm_xml(int(p["cid"]))
        ds = re.findall(r'<d p="([^"]+)">(.*?)</d>', x)
        if not ds:
            print(f"  P{p['page']} cid={p['cid']} 弹幕 0 条")
            continue
        fs = [a.split(",") for a, _ in ds]
        ts = [int(f[4]) for f in fs if len(f) > 6]
        rel = [float(f[0]) for f in fs]
        maxlim = re.search(r"<maxlimit>(\d+)", x)
        # 关键判据：B 站把直播弹幕迁进回放时，会把 p[4] 统一写成迁移那一刻，
        # 于是「发送时间戳的唯一值」会塌缩到个位数；而观众二次发的弹幕，每条都不同。
        uniq = len(set(ts))
        span = max(rel) - min(rel) if rel else 0
        hits = sum(1 for f in fs if len(f) > 6 and int(f[6], 16) in dic)
        tot += len(ds)
        hit_u += hits
        print(f"  P{p['page']} cid={p['cid']} 弹幕 {len(ds):5d} 条 (池上限 {maxlim.group(1) if maxlim else '?'})"
              f" 相对秒 {min(rel):.0f}~{max(rel):.0f} (铺满 {span * 100 // max(int(p.get('duration') or 1), 1)}%)")
        print(f"        p[4] 唯一值 {uniq} 个"
              f" ｜ 发送时刻 {ts2s(min(ts))}~{ts2s(max(ts))}"
              f" ｜ crc32 命中 {hits} 条 ({hits * 100 // max(len(ds), 1)}%)")
        if uniq <= max(10, len(ds) // 20):
            print(f"        → 判定：直播原弹幕批量迁移（p[4] 已塌缩成迁移时刻，不可用）")
        else:
            print(f"        → 判定：观众看回放时二次发的视频弹幕（含直播原弹幕的可能性低）")
        if len(ds) >= 9000:
            print(f"        ⚠ 已触顶：弹幕池上限约 9600 条/分P，且只保留「尾部」。"
                  f"该场真实弹幕多于此数，回放只能补到每段末尾那一段。")
    print(f"  合计弹幕 {tot} 条，crc32 命中 {hit_u} 条 ({hit_u * 100 // max(tot, 1)}%)")

    s = find_session(uid, base) if base else None
    if s:
        print(f"  归档里有对应场次：start={ts2s(s[0])} 目录={os.path.basename(s[1])}")
        print(f"    → 可用 start_ts 替换小时级起点，时间误差从 ≤3600s 收到「回放延迟」量级")
    else:
        print("    → 归档里没有同场次，只能用小时级起点（绝对时间误差 ≤1h）")
    return {"bvid": bvid, "total": tot, "hit": hit_u, "base": base, "session": s}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--uid", type=int)
    ap.add_argument("--bvid")
    ap.add_argument("--limit", type=int, default=3)
    a = ap.parse_args(argv)

    if a.bvid:
        v = jget(f"https://api.bilibili.com/x/web-interface/view?bvid={a.bvid}")["data"]
        uid = v["owner"]["mid"]
        print(f"UP: {v['owner']['name']} ({uid})")
        print(f"构建本地 crc32 字典…", end=" ")
        dic = build_crc_dict(uid)
        print(f"{len(dic)} 个 uid")
        probe({"bvid": a.bvid, "title": v["title"], "length": str(v["duration"])}, uid, dic)
        return 0

    if not a.uid:
        ap.error("要么 --uid，要么 --bvid")

    reps = list_replays(a.uid, limit=max(a.limit, 30))
    print(f"直播回放 {len(reps)} 条（来自空间「系列」，不是投稿列表）")
    if not reps:
        print("  该主播没有公开的自动回放 —— 这条数据源对 ta 无效")
        return 0
    dic = build_crc_dict(a.uid)
    print(f"本地 crc32 字典 {len(dic)} 个 uid（归档观众 + 粉丝牌库）")
    for v in reps[:a.limit]:
        probe(v, a.uid, dic)
        time.sleep(0.6)
    return 0


if __name__ == "__main__":
    sys.exit(main())
