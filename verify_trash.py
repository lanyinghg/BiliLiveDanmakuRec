#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""删除前的严格校验：临时目录里的**每一条事件**都必须已经存在于索引。

为什么不能只看条数（2026-12-07 用户指出的关键点）：
  条数相同不代表内容相同；条数少也不代表是子集。
  唯一可靠的标准是「集合包含」：temp 的每条 (live_key,ts,type,uid,message)
  都要能在索引里找到同一条。

做法：先按 live_key 聚合「去重后的指纹数 + 指纹和」，快速定位可疑场次；
      只对这些场次做 EXCEPT 逐条核对（全量 EXCEPT 太慢）。
"""
from __future__ import annotations

import glob
import os
import sys
import time

import duckdb

from lib.paths import DATA

TRASH = os.path.join(DATA, "_trash_20261207")
SUBS = ["_quarantine", "events_partial_20261207", "events_old_20261207_113656",
        "events_old_20261207_115430", "events_old_20261207_120136",
        "events_old_20261207_123014"]


def fp(col_ts="ts", col_type="type", col_uid="uid", col_msg="message") -> str:
    return (f"md5(concat_ws('|', {col_ts}::VARCHAR, {col_type}::VARCHAR, "
            f"{col_uid}::VARCHAR, coalesce({col_msg},'')))")


def check_sub(q, sub: str) -> tuple[int, int, list]:
    files = glob.glob(os.path.join(TRASH, sub, "**", "*.parquet"), recursive=True)
    if not files:
        return 0, 0, []
    g = "[" + ",".join("'" + f.replace(os.sep, "/") + "'" for f in files) + "]"
    t0 = time.time()
    q.execute(f"""CREATE OR REPLACE TEMP TABLE t AS
        SELECT live_key, count(DISTINCT h) c, sum(DISTINCT hash(h)) s
        FROM (SELECT live_key, {fp()} AS h FROM read_parquet({g})) GROUP BY 1""")
    q.execute(f"""CREATE OR REPLACE TEMP TABLE i AS
        SELECT live_key, count(DISTINCT h) c, sum(DISTINCT hash(h)) s
        FROM (SELECT live_key, {fp()} AS h FROM ix.events
              WHERE live_key IN (SELECT live_key FROM t)) GROUP BY 1""")
    miss = q.execute("SELECT t.live_key,t.c FROM t LEFT JOIN i USING(live_key) "
                     "WHERE i.live_key IS NULL").fetchall()
    cand = q.execute("SELECT t.live_key,t.c,i.c FROM t JOIN i USING(live_key) "
                     "WHERE t.c<>i.c OR t.s<>i.s").fetchall()
    bad = []
    for lk, tc, ic in cand:
        n = q.execute(f"""SELECT count(*) FROM (
                SELECT DISTINCT ts,type,uid,coalesce(message,'') m
                FROM read_parquet({g}) WHERE live_key=?
                EXCEPT
                SELECT DISTINCT ts,type,uid,coalesce(message,'') m
                FROM ix.events WHERE live_key=?)""", [lk, lk]).fetchone()[0]
        if n:
            bad.append((lk, n, tc, ic))
    n_keys = q.execute("SELECT count(*) FROM t").fetchone()[0]
    print(f"  {sub:<34} {len(files):>6} 文件 / {n_keys:>6} 场 / 可疑 {len(cand):>4} / "
          f"确缺 {len(bad):>3} / 缺场 {len(miss):>2}  ({time.time()-t0:.0f}s)")
    for lk, n, tc, ic in bad[:5]:
        print(f"       ! live_key={lk} 临时有 {n} 条索引没有（临时 {tc} / 索引 {ic}）")
    for lk, c in miss[:5]:
        print(f"       ! live_key={lk} 整场不在索引（{c} 条）")
    return len(bad), len(miss), bad


def main() -> int:
    if not os.path.isdir(TRASH):
        print("没有回收目录，无需校验")
        return 0
    q = duckdb.connect()
    q.execute("PRAGMA disable_progress_bar")
    q.execute("SET memory_limit='2500MB'")
    q.execute(f"SET temp_directory='{os.path.join(DATA, '_migrate', '_dq_tmp').replace(chr(92), '/')}'")
    q.execute(f"ATTACH '{os.path.join(DATA, '_index', 'danmakus.duckdb')}' AS ix (READ_ONLY)")

    total_bad = total_miss = 0
    print("按指纹集合校验（temp ⊆ index）：")
    for sub in SUBS:
        if not os.path.isdir(os.path.join(TRASH, sub)):
            continue
        b, m, _ = check_sub(q, sub)
        total_bad += b
        total_miss += m
    print()
    if total_bad or total_miss:
        print(f"结论：不可全删 —— {total_miss} 场整场缺失、{total_bad} 场有事件缺失")
        print("建议：先 python salvage_trash.py 把这些场次捞回归档，再删")
        return 1
    print("结论：临时目录里的每一条事件都已在索引中，可以安全删除")
    return 0


if __name__ == "__main__":
    sys.exit(main())
