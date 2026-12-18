#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""清理 SQLite 实时库里「历史秒级版 vs 实时毫秒版」的重复弹幕。

背景（2026-12-18）：
  B站 gethistory 返回的 ts 是秒级（×1000 后末尾恒为 000，且不带 emoji），
  实时 WS 返回真实毫秒。0.7.90 之后每次开播/重连都会补历史，于是同一条弹幕
  在库里存两份：一条实时毫秒版（可能有 emoji）、一条历史秒级裸版。
  store.py 的入库去重已改成按「秒」对齐指纹（重启后生效，不再新增重复），
  本脚本用于清掉此前已经写进去的存量重复。

判定（严格，避免误删真实弹幕）：
  同一 live_key、同一秒（ts//1000）、同 type/uid/uname/message，
  且组内恰好有一条 ts 末尾 3 位为 000（历史版）——删掉这条裸秒级版，
  保留毫秒版（信息更全）。两条都是毫秒或都是秒级的不动，防止误伤真实同秒弹幕。

用法
    python dedupe_live_sqlite.py                 # 预演，只统计
    python dedupe_live_sqlite.py --apply          # 真的删除（建议先停后台）
    python dedupe_live_sqlite.py --apply --backup # 删除前先做一致性备份
"""
from __future__ import annotations

import argparse
import collections
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "recorder", "data", "danmakus_local.sqlite3")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正删除（默认只预演）")
    ap.add_argument("--backup", action="store_true", help="删除前用 sqlite backup API 做一致性备份")
    args = ap.parse_args()

    if not os.path.exists(DB):
        print("库不存在:", DB)
        return

    if args.apply and args.backup:
        bak = DB + ".bak_dedup"
        if os.path.exists(bak):
            print("备份已存在，跳过:", bak)
        else:
            s = sqlite3.connect(DB)
            d = sqlite3.connect(bak)
            s.backup(d)
            d.close()
            s.close()
            print("已备份 ->", bak, round(os.path.getsize(bak) / 1024 / 1024, 1), "MB")

    con = sqlite3.connect(DB)
    rows = con.execute(
        "SELECT id, live_key, ts, type, uid, uname, message FROM events"
    ).fetchall()

    groups = collections.defaultdict(list)
    for rid, lk, ts, typ, uid, uname, msg in rows:
        key = (lk, int(ts) // 1000, typ, uid, uname or "", msg or "")
        groups[key].append((rid, int(ts)))

    to_delete: list[int] = []
    affected_lk: set[str] = set()
    for (lk, _sec, _typ, _uid, _uname, _msg), members in groups.items():
        if len(members) < 2:
            continue
        # 只删「裸秒级版」：ts 末尾 000；且组内还有非秒级(毫秒)版才动
        bare = [m for m in members if m[1] % 1000 == 0]
        ms = [m for m in members if m[1] % 1000 != 0]
        if bare and ms:
            for m in bare:
                to_delete.append(m[0])
                affected_lk.add(lk)

    print("全库事件总数:", len(rows))
    print("判定为历史裸秒级版、待删除:", len(to_delete))
    print("涉及场次:", len(affected_lk))
    if not args.apply:
        print("（预演，未改动；确认后加 --apply --backup）")
        con.close()
        return

    if to_delete:
        for i in range(0, len(to_delete), 500):
            batch = to_delete[i:i + 500]
            con.execute(
                "DELETE FROM events WHERE id IN (%s)" % ",".join("?" * len(batch)),
                batch)
        for lk in affected_lk:
            c = con.execute(
                "SELECT count(*) FROM events WHERE live_key=?", (lk,)).fetchone()[0]
            con.execute("UPDATE sessions SET event_count=? WHERE live_key=?", (c, lk))
        con.commit()
        print("已删除", len(to_delete), "行，重算", len(affected_lk), "个场次计数")
    else:
        print("无重复，未改动")
    con.close()


if __name__ == "__main__":
    main()
