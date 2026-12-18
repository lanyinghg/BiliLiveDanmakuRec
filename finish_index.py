#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""补齐索引：场次表 / actors / duckdb 视图

build_index.py 的事件阶段完成后，用它补剩下的部分（逻辑与 build_index 一致）。
也支持 --views-only 只重建 duckdb 视图（改视图定义时用）。

用法：
    python finish_index.py --root data --with-actors
    python finish_index.py --views-only
"""
from __future__ import annotations

import argparse
from lib.paths import DATA  # 主数据目录（原 backup/，见 lib/paths.py）
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import duckdb  # noqa: E402
from build_index import SESSION_COLS, _sq, find_sessions, session_row  # noqa: E402


def build_views(idx: str, events_dir: str, sessions_path: str) -> tuple[int, int, int]:
    ev_glob = os.path.join(events_dir, "**", "*.parquet").replace("\\", "/")
    db_path = os.path.join(idx, "danmakus.duckdb")
    if os.path.exists(db_path):
        os.remove(db_path)
    db = duckdb.connect(db_path)
    db.execute(f"CREATE VIEW sessions AS SELECT * FROM read_parquet({_sq(sessions_path)})")
    # union_by_name 会让 duckdb 逐文件统一 schema，实测多花 ~900ms/查询；
    # 索引文件按固定 10 列写出，schema 一致，所以默认不开，只在真的不一致时回退。
    extra = ", hive_partitioning=true"
    try:
        db.execute(f"SELECT * FROM read_parquet({_sq(ev_glob)}{extra}) LIMIT 0")
    except Exception:
        extra += ", union_by_name=true"
        print("! events 分区 schema 不一致，已回退 union_by_name")
    db.execute(f"CREATE VIEW events AS SELECT * FROM read_parquet({_sq(ev_glob)}{extra})")
    db.execute("""CREATE VIEW v_events AS
                  SELECT e.*, s.live_id, s.title, s.channel_name, s.folder
                  FROM events e JOIN sessions s USING (live_key)""")
    if os.path.isdir(os.path.join(idx, "actors")):
        ap_glob = os.path.join(idx, "actors", "*.parquet").replace("\\", "/")
        try:
            db.execute(f"CREATE VIEW actors AS SELECT * FROM read_parquet({_sq(ap_glob)}, "
                       f"hive_partitioning=true, union_by_name=true)")
        except Exception as e:
            # actors 是可选增强表，文件可能因中断而残缺；不阻塞主视图
            print(f"! actors 视图跳过（{str(e)[:80]}），可跑 build_index.py --with-actors 重建")
    n_ev = db.execute("SELECT count(*) FROM events").fetchone()[0]
    n_ch = db.execute("SELECT count(DISTINCT channel) FROM events").fetchone()[0]
    n_s = db.execute("SELECT count(*) FROM sessions").fetchone()[0]
    db.close()
    return n_ev, n_ch, n_s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=DATA)
    ap.add_argument("--with-actors", action="store_true")
    ap.add_argument("--views-only", action="store_true", help="只重建 duckdb 视图")
    args = ap.parse_args()
    root = os.path.abspath(args.root)
    idx = os.path.join(root, "_index")
    events_dir = os.path.join(idx, "events")
    sessions_path = os.path.join(idx, "sessions.parquet").replace("\\", "/")
    t0 = time.time()

    if args.views_only:
        print("只重建视图")
        n_ev, n_ch, n_s = build_views(idx, events_dir, sessions_path)
        print(f"视图完成：{n_ev:,} 条事件 / {n_ch:,} 频道 / {n_s:,} 场，"
              f"耗时 {time.time()-t0:.0f}s")
        return 0

    folders = find_sessions(root)
    rows = [r for r in (session_row(f, root) for f in folders) if r]
    print(f"场次目录 {len(folders):,} → 元数据 {len(rows):,} 场")

    con = duckdb.connect()
    con.execute("PRAGMA threads=4")
    con.execute("""CREATE OR REPLACE TABLE s (live_key BIGINT, live_id VARCHAR, channel_uid BIGINT,
                   channel_name VARCHAR, title VARCHAR, start_ts BIGINT, stop_ts BIGINT,
                   folder VARCHAR, records INTEGER, danmaku INTEGER, enter INTEGER,
                   paid_total DOUBLE, watch_count INTEGER, max_online INTEGER,
                   is_merged BOOLEAN, version_count INTEGER)""")
    con.executemany("INSERT INTO s VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [tuple(r[c] for c in SESSION_COLS) for r in rows])
    con.execute(f"COPY (SELECT * FROM s ORDER BY start_ts DESC) TO {_sq(sessions_path)} "
                f"(FORMAT PARQUET, COMPRESSION ZSTD)")
    print(f"场次表写入 {len(rows):,} 行")

    if args.with_actors and os.path.isdir(events_dir):
        adir = os.path.join(idx, "actors")
        os.makedirs(adir, exist_ok=True)
        chans = sorted({r["channel_uid"] for r in rows})
        for i, ch in enumerate(chans, 1):
            g = os.path.join(events_dir, f"channel={ch}", "**", "*.parquet").replace("\\", "/")
            out = os.path.join(adir, f"channel={ch}.parquet").replace("\\", "/")
            try:
                con.execute(f"""
                    COPY (
                        SELECT channel, uid, arg_max(uname, ts) uname, count(*) events,
                               sum(CASE WHEN type=0 THEN 1 ELSE 0 END) messages,
                               min(ts) first_ts, max(ts) last_ts,
                               count(DISTINCT live_key) live_count
                        FROM read_parquet({_sq(g)}, hive_partitioning=true, union_by_name=true)
                        WHERE uid > 0 GROUP BY channel, uid
                    ) TO {_sq(out)} (FORMAT PARQUET, COMPRESSION ZSTD)""")
            except Exception as e:
                print(f"  ! actors 跳过 {ch}: {str(e)[:80]}")
            if i % 400 == 0:
                print(f"  actors {i}/{len(chans)}", flush=True)
        print("用户表（分频道）完成")

    n_ev, n_ch, n_s = build_views(idx, events_dir, sessions_path)
    print(f"索引完成：{n_ev:,} 条事件 / {n_ch:,} 个频道 / {n_s:,} 场，"
          f"耗时 {time.time()-t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
