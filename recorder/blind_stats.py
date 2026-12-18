#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盲盒盈亏统计：查 gift_records 表。

口径：
  gift_value = 礼物价值（主播分成口径，B 站按开出物价值给主播结算）
  paid_value = 用户实付（盲盒时=盲盒价）
  盈亏 = gift_value - paid_value
    正数 = 开出物比用户实付值钱（主播赚 / 用户运气好）
    负数 = 开出物不如实付（平台赚）

用法：
  python blind_stats.py                 # 全库汇总 + 本场 TOP
  python blind_stats.py --live <live_key>   # 单场：汇总 + 用户盈亏榜
  python blind_stats.py --user <uid>        # 某用户在所有场的盲盒盈亏
  python blind_stats.py --recent 10         # 最近 10 个有盲盒的场次
"""
from __future__ import annotations

import argparse
from lib.paths import DATA  # 主数据目录（原 backup/，见 lib/paths.py）
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "data", "danmakus_local.sqlite3")


def fmt(coin: int) -> str:
    return f"¥{coin / 1000:,.2f}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", help="单场 live_key")
    ap.add_argument("--user", type=int, help="用户 uid")
    ap.add_argument("--recent", type=int, default=0, help="最近 N 个有盲盒的场次")
    ap.add_argument("--source", choices=["archive", "recorder"], help="只看历史回填/实时录制")
    ap.add_argument("--top-users", type=int, default=0, help="用户盲盒盈亏榜 TOP N")
    a = ap.parse_args(argv)

    if not os.path.exists(DB):
        raise SystemExit(f"找不到录制库：{DB}")
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    src = f" AND source='{a.source}'" if a.source else ""
    # 历史场次在 backup/state.db（live_id 为主键），ATTACH 进来才能显示主播名
    bak = os.path.join(DATA, "state.db")
    have_bak = os.path.exists(bak)
    if have_bak:
        con.execute(f"ATTACH ? AS bak", (bak,))

    if a.user:
        rows = con.execute(
            "SELECT g.live_key, s.uname AS streamer, s.title, count(*) c, "
            "sum(g.gift_value_coin) gv, sum(g.paid_value_coin) pv "
            "FROM gift_records g LEFT JOIN sessions s ON s.live_key=g.live_key "
            "WHERE g.is_blind=1 AND g.uid=? GROUP BY g.live_key ORDER BY g.ts DESC", (a.user,)).fetchall()
        if not rows:
            print(f"用户 {a.user} 没有盲盒记录")
            return 0
        name = con.execute("SELECT uname FROM gift_records WHERE uid=? LIMIT 1", (a.user,)).fetchone()
        print(f"用户 {name['uname'] if name else a.user}（uid {a.user}）盲盒记录：")
        tg = tp = 0
        print(f"{'场次':<28} {'次数':>4} {'开出价值':>10} {'实付':>10} {'盈亏':>10}")
        for r in rows:
            tg += r["gv"]; tp += r["pv"]
            print(f"{str(r['streamer'] or '')[:10] + ' ' + str(r['title'] or '')[:14]:<28} "
                  f"{r['c']:>4} {fmt(r['gv']):>10} {fmt(r['pv']):>10} {fmt(r['gv'] - r['pv']):>10}")
        print(f"\n合计：{len(rows)} 场 开出 {fmt(tg)} / 实付 {fmt(tp)} / 盈亏 {fmt(tg - tp)}")
        return 0

    if a.live:
        r = con.execute(
            "SELECT count(*) c, coalesce(sum(gift_value_coin),0) gv, coalesce(sum(paid_value_coin),0) pv "
            "FROM gift_records WHERE is_blind=1 AND live_key=?", (a.live,)).fetchone()
        s = con.execute("SELECT uname, title FROM sessions WHERE live_key=?", (a.live,)).fetchone()
        if not s and have_bak:
            s = con.execute(
                "SELECT c.name AS uname, bs.title FROM bak.sessions bs "
                "LEFT JOIN bak.channels c ON c.uid=bs.channel_uid WHERE bs.live_id=?", (a.live,)).fetchone()
        print(f"场次 {a.live}  {s['uname'] if s else ''}「{s['title'] if s else ''}」")
        if not r["c"]:
            print("  本场没有盲盒记录")
            return 0
        print(f"  盲盒 {r['c']} 次 | 开出价值 {fmt(r['gv'])} | 用户实付 {fmt(r['pv'])} | "
              f"盈亏 {fmt(r['gv'] - r['pv'])}")
        print("\n用户盲盒盈亏：")
        print(f"{'用户':<18} {'次数':>4} {'开出价值':>10} {'实付':>10} {'盈亏':>10}")
        for u in con.execute(
                "SELECT uid, uname, count(*) c, sum(gift_value_coin) gv, sum(paid_value_coin) pv "
                "FROM gift_records WHERE is_blind=1 AND live_key=? GROUP BY uid "
                "ORDER BY (sum(gift_value_coin)-sum(paid_value_coin)) DESC", (a.live,)):
            print(f"{str(u['uname'])[:16]:<18} {u['c']:>4} {fmt(u['gv']):>10} "
                  f"{fmt(u['pv']):>10} {fmt(u['gv'] - u['pv']):>10}")
        return 0

    # 默认：全库汇总 + 最近场次
    tot = con.execute(
        f"SELECT count(*) c, coalesce(sum(gift_value_coin),0) gv, coalesce(sum(paid_value_coin),0) pv, "
        f"count(DISTINCT live_key) n FROM gift_records WHERE is_blind=1{src}").fetchone()
    allg = con.execute(
        f"SELECT count(*) c, coalesce(sum(gift_value_coin),0) gv FROM gift_records WHERE 1=1{src}").fetchone()
    print("=== 全库 ===")
    print(f"  礼物总数 {allg['c']:,} 条 / 总价值 {fmt(allg['gv'])}")
    print(f"  其中盲盒 {tot['c']:,} 次 / 涉及 {tot['n']} 场")
    print(f"  盲盒开出价值 {fmt(tot['gv'])} | 用户实付 {fmt(tot['pv'])} | "
          f"净盈亏 {fmt(tot['gv'] - tot['pv'])}")

    if a.top_users:
        print(f"\n=== 用户盲盒盈亏榜 TOP {a.top_users} ===")
        print(f"{'用户':<18} {'次数':>5} {'开出价值':>12} {'实付':>12} {'盈亏':>12}")
        for u in con.execute(
                f"SELECT uid, uname, count(*) c, sum(gift_value_coin) gv, sum(paid_value_coin) pv "
                f"FROM gift_records WHERE is_blind=1{src} GROUP BY uid "
                f"ORDER BY (sum(gift_value_coin)-sum(paid_value_coin)) DESC LIMIT ?",
                (a.top_users,)):
            print(f"{str(u['uname'])[:16]:<18} {u['c']:>5} {fmt(u['gv']):>12} "
                  f"{fmt(u['pv']):>12} {fmt(u['gv'] - u['pv']):>12}")
        print(f"\n=== 亏得最多的 {min(a.top_users, 10)} 人 ===")
        print(f"{'用户':<18} {'次数':>5} {'开出价值':>12} {'实付':>12} {'盈亏':>12}")
        for u in con.execute(
                f"SELECT uid, uname, count(*) c, sum(gift_value_coin) gv, sum(paid_value_coin) pv "
                f"FROM gift_records WHERE is_blind=1{src} GROUP BY uid "
                f"ORDER BY (sum(gift_value_coin)-sum(paid_value_coin)) ASC LIMIT ?",
                (min(a.top_users, 10),)):
            print(f"{str(u['uname'])[:16]:<18} {u['c']:>5} {fmt(u['gv']):>12} "
                  f"{fmt(u['pv']):>12} {fmt(u['gv'] - u['pv']):>12}")
    print("\n=== 最近有盲盒的场次 ===")
    join_sql = ("LEFT JOIN bak.sessions bs ON bs.live_id=g.live_key "
                "LEFT JOIN bak.channels bc ON bc.uid=bs.channel_uid "
                "LEFT JOIN sessions s ON s.live_key=g.live_key") if have_bak else \
               "LEFT JOIN sessions s ON s.live_key=g.live_key"
    name_sql = "coalesce(bc.name, s.uname)" if have_bak else "s.uname"
    title_sql = "coalesce(bs.title, s.title)" if have_bak else "s.title"
    rows = con.execute(
        f"SELECT g.live_key, {name_sql} AS uname, {title_sql} AS title, count(*) c, "
        f"sum(g.gift_value_coin) gv, sum(g.paid_value_coin) pv "
        f"FROM gift_records g {join_sql} "
        f"WHERE g.is_blind=1{src.replace('source', 'g.source')} GROUP BY g.live_key "
        f"ORDER BY max(g.ts) DESC LIMIT ?", (a.recent or 10,)).fetchall()
    print(f"{'主播':<14} {'盲盒':>4} {'开出价值':>11} {'实付':>10} {'盈亏':>10}")
    for r in rows:
        print(f"{str(r['uname'])[:12]:<14} {r['c']:>4} {fmt(r['gv']):>11} "
              f"{fmt(r['pv']):>10} {fmt(r['gv'] - r['pv']):>10}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
