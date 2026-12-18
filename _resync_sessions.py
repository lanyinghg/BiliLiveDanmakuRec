# -*- coding: utf-8 -*-
"""用 `state.db` 重建 `data/_index/sessions.parquet`（场次表）。

为什么需要：`build_index.py` 的增量构建**只插入/更新、从不删除** ——
回滚或删掉场次后，场次表里会留下「幽灵场次」（记录着已经不存在的场次与条数，
列表里能看到 12,219 小时的怪物）；而且它靠「目录 mtime > 场次表 mtime 才重解析」
做缓存，目录被改写但不 touch 时，条数会一直是旧的。

做法：以 state.db 的 done 场次为准，`records / danmakus / start_ts / stop_ts / folder`
全部取自 db；`enter / is_merged / version_count` 这类 db 里没有的字段从旧场次表沿用。

用法：
    python _resync_sessions.py            # 只体检
    python _resync_sessions.py --apply    # 重建
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BACKUP = os.path.join(HERE, "data")   # 主数据目录（2026-12-08 由 backup/ 改名为 data/，见 lib/paths.py）


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--root", default=BACKUP)
    a = ap.parse_args(argv)
    root = os.path.abspath(a.root)
    sp = os.path.join(root, "_index", "sessions.parquet")

    import duckdb
    d = duckdb.connect()
    old = {}
    if os.path.exists(sp):
        for r in d.execute(f"select * from read_parquet('{sp}')").fetchall():
            old[int(r[0])] = r
    con = sqlite3.connect(os.path.join(root, "state.db"), timeout=30)
    names = dict(con.execute("select uid, name from channels").fetchall())
    rows = con.execute(
        "select live_key, live_id, channel_uid, title, start_ts, stop_ts, "
        "coalesce(folder,''), coalesce(records,0), coalesce(danmakus,0), "
        "coalesce(total_income,0), coalesce(watch_count,0), coalesce(max_online,0) "
        "from sessions where status='done' and records is not null").fetchall()

    out = []
    for lk, lid, uid, title, st, sp_, folder, rec, dan, paid, wc, mo in rows:
        o = old.get(int(lk))
        out.append({
            "live_key": int(lk), "live_id": lid or "", "channel_uid": int(uid),
            "channel_name": (names.get(int(uid)) or (o[3] if o else "") or ""),
            "title": title or "", "start_ts": int(st or 0), "stop_ts": int(sp_ or 0),
            "folder": folder or "", "records": int(rec or 0), "danmaku": int(dan or 0),
            "enter": int(o[10] or 0) if o else 0, "paid_total": float(paid or 0),
            "watch_count": float(wc or 0), "max_online": int(mo or 0),
            "is_merged": int(o[14] or 0) if o else 0,
            "version_count": float(o[15] or 0) if o else 0.0,
        })
    ghost = [k for k in old if k not in {int(r[0]) for r in rows}]
    print(f"state.db done 场次 {len(rows):,} · 旧场次表 {len(old):,} · 幽灵 {len(ghost)}")
    bad = [r for r in out if r["records"] and r["stop_ts"] - r["start_ts"] > 86400000]
    print(f"新表里 >24h 的场次：{len(bad)}")
    for r in sorted(bad, key=lambda x: -(x["stop_ts"] - x["start_ts"]))[:6]:
        print(f"   {(r['stop_ts']-r['start_ts'])/3600000:8.1f}h {r['title'][:22]:24s} {r['records']}")

    if not a.apply:
        print("\n（体检，未改动。加 --apply 重建）")
        return 0

    tmp = tempfile.mktemp(suffix=".jsonl")
    with open(tmp, "w", encoding="utf-8") as f:
        for r in out:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    d.execute(
        "copy (select live_key::BIGINT as live_key, live_id::VARCHAR as live_id, "
        "channel_uid::BIGINT as channel_uid, channel_name::VARCHAR as channel_name, "
        "title::VARCHAR as title, start_ts::BIGINT as start_ts, "
        "stop_ts::BIGINT as stop_ts, folder::VARCHAR as folder, "
        "records::INTEGER as records, danmaku::INTEGER as danmaku, "
        "enter::INTEGER as enter, paid_total::DOUBLE as paid_total, "
        "watch_count::DOUBLE as watch_count, max_online::INTEGER as max_online, "
        "is_merged::INTEGER as is_merged, version_count::DOUBLE as version_count "
        f"from read_json('{tmp}', format='newline_delimited')) "
        f"to '{sp}.tmp' (format parquet, compression zstd)")
    os.replace(sp + ".tmp", sp)
    os.remove(tmp)
    n = d.execute(f"select count(*) from read_parquet('{sp}')").fetchone()[0]
    print(f"重建完成：{n:,} 行（幽灵已清 {len(ghost)} 条）· {time.strftime('%H:%M:%S')}")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
