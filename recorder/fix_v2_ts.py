#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""修复 INTERACT_WORD_V2 解析 bug 造成的「未来时间」进场记录。

背景：proto.py 早期版本用了 protobuf field 8 当时间戳，但它偶发是别的值
（实测 +3.8h / +5.9h / +549h）。field 7(秒级) 才是稳定的。已改为优先 field 7。

本脚本修复存量：events 表里 ts 在未来（> now）的记录。
原理：events.id 是自增主键，插入顺序 == 实时到达顺序（可靠）。
对每个场次内连续的异常段，取其前后最近的正常记录时间为锚点，按 id 线性插值。

用法：
    python fix_v2_ts.py            # 预演（只打印，不写库）
    python fix_v2_ts.py --apply    # 执行
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "data", "danmakus_local.sqlite3")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--force", action="store_true",
                    help="有场次正在录制也强制跑（会长时间占录制库写锁，可能丢弹幕）")
    a = ap.parse_args(argv)

    # 闸门：录制中写录制库会长时间占写锁，录制端会丢弹幕（2026-12-09 事故）
    import sys as _sys
    _sys.path.insert(0, os.path.dirname(HERE))
    from lib import rec_guard
    try:
        rec_guard.assert_idle(DB, force=a.force, action="修正事件时间戳")
    except rec_guard.RecordingBusy as e:
        print(e)
        return 1

    now = int(time.time() * 1000)
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row

    bad_keys = [r[0] for r in con.execute(
        "SELECT DISTINCT live_key FROM events WHERE ts > ?", (now,)).fetchall()]
    total_bad = con.execute("SELECT count(*) FROM events WHERE ts > ?", (now,)).fetchone()[0]
    print(f"当前时间: {time.strftime('%Y-%m-%d %H:%M:%S')} | 异常记录 {total_bad} 条 / {len(bad_keys)} 场")

    updates: list[tuple[int, int]] = []      # (new_ts, id)
    preview = []
    seg_count = 0

    for lk in bad_keys:
        evs = con.execute(
            "SELECT id, ts FROM events WHERE live_key=? ORDER BY id", (lk,)).fetchall()
        n = len(evs)
        bad_idx = [i for i, e in enumerate(evs) if int(e["ts"]) > now]
        if not bad_idx:
            continue
        # 切成连续段
        segments = []
        s = prev = bad_idx[0]
        for i in bad_idx[1:]:
            if i == prev + 1:
                prev = i
            else:
                segments.append((s, prev))
                s = prev = i
        segments.append((s, prev))

        for (s, e) in segments:
            seg_count += 1
            A = evs[s - 1] if s > 0 else None
            B = evs[e + 1] if e + 1 < n else None
            if A is not None and B is not None:
                a_id, a_ts = int(A["id"]), int(A["ts"])
                b_id, b_ts = int(B["id"]), int(B["ts"])
                span = b_id - a_id
                for i in range(s, e + 1):
                    eid = int(evs[i]["id"])
                    new_ts = a_ts + (b_ts - a_ts) * (eid - a_id) / span if span > 0 else a_ts
                    new_ts = int(min(new_ts, now))
                    updates.append((new_ts, eid))
                    if len(preview) < 8:
                        preview.append((lk, eid, int(evs[i]["ts"]), new_ts))
            elif A is not None:          # 末尾段：顺着 A 之后每秒一条，钳到 now
                a_ts = int(A["ts"])
                for j, i in enumerate(range(s, e + 1)):
                    new_ts = min(a_ts + (j + 1) * 1000, now)
                    updates.append((new_ts, int(evs[i]["id"])))
                    if len(preview) < 8:
                        preview.append((lk, int(evs[i]["id"]), int(evs[i]["ts"]), new_ts))
            elif B is not None:          # 开头段：倒推，每秒一条
                b_ts = int(B["ts"])
                for j, i in enumerate(range(s, e + 1)):
                    k = e - i                # 距离 B 的条数
                    updates.append((b_ts - (k + 1) * 1000, int(evs[i]["id"])))
                    if len(preview) < 8:
                        preview.append((lk, int(evs[i]["id"]), int(evs[i]["ts"]), b_ts - (k + 1) * 1000))

    print(f"异常连续段 {seg_count} 段，待修正 {len(updates)} 条")
    print("\n-- 预演样例（场次 / id / 原错误ts / 修正后）--")
    for lk, eid, old, new in preview:
        print(f"  {lk}  id={eid}  {time.strftime('%m-%d %H:%M:%S', time.localtime(old/1000))}"
              f" → {time.strftime('%m-%d %H:%M:%S', time.localtime(new/1000))}")

    if not a.apply:
        print("\n（预演，未写库。加 --apply 执行）")
        con.close()
        return 0

    con.executemany("UPDATE events SET ts=? WHERE id=?", updates)
    con.commit()
    left = con.execute("SELECT count(*) FROM events WHERE ts > ?", (now,)).fetchone()[0]
    con.close()
    print(f"\n完成：修正 {len(updates)} 条，仍为未来时间的记录 {left} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
