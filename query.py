#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
在索引上做两种查询（适配分区分区索引）
======================================

1) 某主播某一场直播的全部弹幕：
     python query.py --live b2f540d8
     python query.py --live b2f540d8 --uid 2132180406
     python query.py --live b2f540d8 --grep 好听

2) 某个人的弹幕：
     python query.py --user 431410658 --channel 2132180406   # 秒级（分区裁剪）
     python query.py --user 431410658                         # 全库扫描，会提示耗时
     python query.py --user 431410658 --since 2026-11 --out u.csv

其它：
     python query.py --sessions --limit 20
     python query.py --channels                               # 列出频道及场次统计

依赖：duckdb，需先跑 build_index.py
"""

from __future__ import annotations

import argparse
from lib.paths import DATA  # 主数据目录（原 backup/，见 lib/paths.py）
import csv
import json
import os
import sys
import time

try:
    import duckdb
except ImportError:
    sys.stderr.write("缺少依赖：python -m pip install duckdb\n")
    raise

HERE = os.path.dirname(os.path.abspath(__file__))
TYPE_NAMES = {0: "弹幕", 1: "礼物", 2: "舰长", 3: "SC", 4: "进房",
              5: "标题", 6: "分区", 7: "暂停", 8: "继续", 9: "封禁",
              10: "警告", 11: "录制", 12: "中断", 13: "房主", 14: "红包"}


def ts(ms) -> str:
    if not ms:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ms / 1000))


def clip(s: str, n: int) -> str:
    s = str(s or "").replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def emit(rows, headers, widths, args) -> None:
    if args.out:
        if args.out.lower().endswith(".json"):
            with open(args.out, "w", encoding="utf-8") as f:
                json.dump([dict(zip(headers, r)) for r in rows], f, ensure_ascii=False, indent=2)
        else:
            with open(args.out, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(headers)
                w.writerows(rows)
        print(f"已写入 {args.out}（{len(rows)} 行）", file=sys.stderr)
        return
    if args.format == "json":
        print(json.dumps([dict(zip(headers, r)) for r in rows], ensure_ascii=False, indent=2))
        return
    if args.format == "csv":
        w = csv.writer(sys.stdout)
        w.writerow(headers)
        w.writerows(rows)
        return
    print(" | ".join(h.ljust(w) for h, w in zip(headers, widths)))
    print("-+-".join("-" * w for w in widths))
    for r in rows:
        print(" | ".join(clip(v, w).ljust(w) for v, w in zip(r, widths)))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="在 danmakus 分区索引上查询")
    p.add_argument("--root", default=DATA)
    p.add_argument("--live", default="", help="liveId 前缀或文件夹名片段")
    p.add_argument("--user", type=int, default=0, help="uid：查这个人在哪些直播间说了什么")
    p.add_argument("--channel", type=int, default=0, help="频道 uid（强烈建议配合 --user 以启用分区裁剪）")
    p.add_argument("--uid", type=int, default=0, help="配合 --live：只看某个人")
    p.add_argument("--text", default="", help="按内容搜索（关键词，模糊匹配）")
    p.add_argument("--grep", default="", help="--text 的别名")
    p.add_argument("--since", default="")
    p.add_argument("--until", default="")
    p.add_argument("--type", type=int, default=-1)
    p.add_argument("--enter", action="store_true", help="--live 时一并返回进房事件（默认不返回）")
    p.add_argument("--limit", type=int, default=200)
    p.add_argument("--sessions", action="store_true")
    p.add_argument("--channels", action="store_true", help="列出频道")
    p.add_argument("--format", default="table", choices=["table", "json", "csv"])
    p.add_argument("--out", default="")
    args = p.parse_args(argv)
    if not args.text:
        args.text = args.grep

    idx = os.path.join(os.path.abspath(args.root), "_index")
    db_path = os.path.join(idx, "danmakus.duckdb")
    if not os.path.exists(db_path):
        sys.stderr.write(f"找不到索引：{db_path}\n先运行：python build_index.py --root {args.root}\n")
        return 2

    con = duckdb.connect(db_path, read_only=True)
    con.execute("PRAGMA threads=4")
    t0 = time.time()

    def bound(s: str, end: bool = False) -> int:
        if not s:
            return 0
        fmt = "%Y-%m"
        key = s[:7]
        if len(s) >= 10:
            fmt, key = "%Y-%m-%d", s[:10]
        base = int(time.mktime(time.strptime(key, fmt)) * 1000)
        if end and len(s) <= 7:
            base += 31 * 86400 * 1000
        return base

    # ---------- 频道列表
    if args.channels:
        rows = con.execute("""
            SELECT channel_uid, any_value(channel_name) name, count(*) lives,
                   sum(danmaku) danmaku, round(sum(paid_total), 1) paid,
                   sum(records) events
            FROM sessions GROUP BY 1 ORDER BY lives DESC""").fetchall()
        emit([tuple(r) for r in rows], ["频道uid", "主播", "场次", "弹幕", "付费(元)", "事件"],
             [12, 18, 7, 12, 12, 14], args)
        return 0

    # ---------- 场次列表
    if args.sessions:
        where = []
        if args.channel:
            where.append(f"channel_uid = {args.channel}")
        if args.text:
            where.append(f"title ILIKE '%{args.text}%'")
        sql = ("SELECT start_ts, channel_name, title, records, danmaku, paid_total, folder FROM sessions "
               + ("WHERE " + " AND ".join(where) if where else "")
               + f" ORDER BY start_ts DESC LIMIT {args.limit}")
        rows = con.execute(sql).fetchall()
        out = [(ts(r[0]),) + r[1:] for r in rows]
        emit(out, ["开播时间", "主播", "标题", "事件数", "弹幕", "付费(元)", "目录"],
             [19, 14, 34, 8, 7, 9, 40], args)
        print(f"\n{len(rows)} 行，耗时 {(time.time() - t0) * 1000:.0f} ms", file=sys.stderr)
        return 0

    # ---------- 查询 1：某场的全部事件（先解析 live_key，再走分区）
    if args.live:
        hit = con.execute(f"""
            SELECT live_key, live_id, title, channel_uid, channel_name, folder
            FROM sessions
            WHERE live_id ILIKE '{args.live}%' OR folder ILIKE '%{args.live}%'
            ORDER BY start_ts DESC LIMIT 3""").fetchall()
        if not hit:
            print("没有匹配的场次", file=sys.stderr)
            return 1
        if len(hit) > 1:
            print(f"匹配到 {len(hit)} 场，取最近一场：{hit[0][2]}", file=sys.stderr)
        lk, lid, title, ch, ch_name, folder = hit[0]
        cond = [f"live_key = {lk}"]
        if args.uid:
            cond.append(f"uid = {args.uid}")
        if args.text:
            cond.append(f"message ILIKE '%{args.text}%'")
        if args.type >= 0:
            cond.append(f"type = {args.type}")
        elif not args.enter:
            cond.append("type <> 4")   # 默认不刷屏：进房事件通常占一半以上
        rows = con.execute(f"""
            SELECT ts, type, uname, uid, message, price
            FROM events WHERE {' AND '.join(cond)}
            ORDER BY ts LIMIT {args.limit}""").fetchall()
        out = [(ts(r[0]), TYPE_NAMES.get(r[1], r[1]), r[2], r[3], clip(r[4], 80),
                round(r[5], 2) if r[5] else "") for r in rows]
        print(f"# {ch_name}({ch}) · {title}\n# {folder}"
              + ("" if args.enter or args.type >= 0 else "（默认不含进房，加 --enter 显示）"),
              file=sys.stderr)
        emit(out, ["时间", "类型", "昵称", "uid", "内容", "金额"], [19, 5, 16, 12, 80, 8], args)
        print(f"\n{len(rows)} 行，耗时 {(time.time() - t0) * 1000:.0f} ms", file=sys.stderr)
        return 0

    # ---------- 查询 2：某个人的发言（先用 actors 表把范围缩到"他去过的频道"）
    if args.user:
        cond = [f"e.uid = {args.user}"]
        narrowed = False
        if args.channel:
            cond.append(f"e.channel = {args.channel}")
        else:
            chans = channels_for_user(con, args.user)
            if chans:
                if len(chans) <= 3000:
                    cond.append("e.channel IN (" + ",".join(str(c) for c in chans) + ")")
                    narrowed = True
                    print(f"# 该用户出现在 {len(chans)} 个频道，已按 actors 表缩小范围",
                          file=sys.stderr)
                else:
                    print(f"# 该用户出现在 {len(chans)} 个频道（>3000），改为全量扫描",
                          file=sys.stderr)
        if args.text:
            cond.append(f"e.message ILIKE '%{args.text}%'")
        if args.type >= 0:
            cond.append(f"e.type = {args.type}")
        if args.since:
            cond.append(f"e.ts >= {bound(args.since)}")
        if args.until:
            cond.append(f"e.ts <= {bound(args.until, end=True)}")
        where = " AND ".join(cond)
        if not args.channel and not narrowed:
            n_ch = con.execute("SELECT count(DISTINCT channel) FROM events").fetchone()[0]
            print(f"# 未指定 --channel，将扫描 {n_ch} 个频道分区；指定频道可秒回", file=sys.stderr)

        total = con.execute(f"SELECT count(*) FROM events e WHERE {where}").fetchone()[0]
        rows = con.execute(f"""
            SELECT e.ts, s.channel_name, s.title, e.type, e.message, e.price, s.folder
            FROM events e JOIN sessions s USING (live_key)
            WHERE {where}
            ORDER BY e.ts LIMIT {args.limit}""").fetchall()
        out = [(ts(r[0]), r[1], clip(r[2], 22), TYPE_NAMES.get(r[3], r[3]),
                clip(r[4], 60), round(r[5], 2) if r[5] else "") for r in rows]
        emit(out, ["时间", "主播", "场次标题", "类型", "内容", "金额"], [19, 14, 22, 5, 60, 8], args)
        print(f"\n显示 {len(rows)} 行 / 共 {total:,} 行，耗时 {(time.time() - t0) * 1000:.0f} ms",
              file=sys.stderr)
        return 0

    # ---------- 查询 3：按内容搜（可选限定频道 / 时间 / 用户）
    if args.text:
        cond = [f"e.message ILIKE '%{args.text}%'"]
        if args.channel:
            cond.append(f"e.channel = {args.channel}")
        if args.uid:
            cond.append(f"e.uid = {args.uid}")
        if args.type >= 0:
            cond.append(f"e.type = {args.type}")
        if args.since:
            cond.append(f"e.ts >= {bound(args.since)}")
        if args.until:
            cond.append(f"e.ts <= {bound(args.until, end=True)}")
        where = " AND ".join(cond)
        if not args.channel:
            n_ch = con.execute("SELECT count(DISTINCT channel) FROM events").fetchone()[0]
            print(f"# 全库内容搜索：{n_ch} 个频道分区，行数越多越慢；建议加 --channel 或 --since",
                  file=sys.stderr)
        total = con.execute(f"SELECT count(*) FROM events e WHERE {where}").fetchone()[0]
        rows = con.execute(f"""
            SELECT e.ts, s.channel_name, s.title, e.uname, e.uid, e.message
            FROM events e JOIN sessions s USING (live_key)
            WHERE {where}
            ORDER BY e.ts LIMIT {args.limit}""").fetchall()
        out = [(ts(r[0]), r[1], clip(r[2], 20), r[3], r[4], clip(r[5], 60)) for r in rows]
        emit(out, ["时间", "主播", "场次标题", "昵称", "uid", "内容"], [19, 14, 20, 14, 12, 60], args)
        print(f"\n显示 {len(rows)} 行 / 共 {total:,} 行，耗时 {(time.time() - t0) * 1000:.0f} ms",
              file=sys.stderr)
        return 0

    p.print_help()
    return 0


def channels_for_user(con, uid: int) -> list[int] | None:
    """用 actors 表（每频道一份 uid→统计）先定位这个人去过哪些频道。
    有这张表时，跨频道查人从"扫全库"变成"只扫他出现过的频道"。"""
    try:
        rows = con.execute(f"SELECT DISTINCT channel FROM actors WHERE uid = {uid}").fetchall()
        return [int(r[0]) for r in rows]
    except Exception:
        return None


if __name__ == "__main__":
    sys.exit(main())
