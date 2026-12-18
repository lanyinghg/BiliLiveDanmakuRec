#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 events.parquet / records.extra.jsonl.gz 与「合并后的完整数据」对齐。

背景（2026-12-06 03:2x）：一次批量归档只从录制库拿到残缺事件（几十条），
按那时的数据写了 parquet + gz；下午补录把完整数据只写进了未压缩的
records.extra.jsonl（4,328 条），parquet/gz 停在 61 条。
索引读 load_records（parquet + jsonl 合并）所以是对的，但「数据来源=parquet」时只能看到 61 条。

原则（照 12-07 的教训）：
  · 只增不减：新行数 <= 旧行数直接跳过，绝不因为读失败把数据写小
  · 先写 .part / .new 再 os.replace，中途失败不动原文件
  · 写完立刻回读校验，行数不符就报错并保留旧文件
  · 不碰未压缩的 records.extra.jsonl（它是补录的源，删了就真丢了）

用法
    python resync_parquet.py             # 预演：列出要重同步的场次
    python resync_parquet.py --apply     # 执行
    python resync_parquet.py --live-id <id> --apply
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import duckdb                                    # noqa: E402
from lib.paths import DATA, STATE_DB             # noqa: E402
from build_index import load_records             # noqa: E402
import archive_recorder as AR                    # noqa: E402


def rows_of(pq: str) -> int:
    if not os.path.exists(pq):
        return 0
    try:
        con = duckdb.connect()
        n = con.execute("SELECT count(*) FROM read_parquet(?)", [pq.replace("\\", "/")]).fetchone()[0]
        con.close()
        return int(n)
    except Exception:
        return -1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--live-id", default="")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()

    # 用体检产出的清单，别再全库扫 —— parquet_file_metadata 扫 2.3 万个文件
    # 在录制高峰能卡十几分钟（12-07 实测），而清单只有几十行
    tsv = os.path.join(DATA, "_migrate", "mismatch.tsv")
    if not a.live_id and os.path.exists(tsv):
        import csv as _csv
        want = {r["folder"]: int(r["index"]) for r in
                _csv.DictReader(open(tsv, encoding="utf-8"), delimiter="\t")
                if int(r["diff"]) > 0}
    else:
        want = {}
    if want:
        print(f"清单里有 {len(want)} 场「索引多于 parquet」")
    idx = duckdb.connect(os.path.join(DATA, "_index", "danmakus.duckdb"), read_only=True)
    idx.execute("PRAGMA disable_progress_bar")
    idx_map = {r[0]: r[1] for r in idx.execute(
        "SELECT live_key, count(*) FROM events GROUP BY 1").fetchall()}
    idx.close()

    con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True, timeout=20)
    con.row_factory = sqlite3.Row
    sql = ("SELECT live_id, channel_uid, title, folder, start_ts, stop_ts, "
           "cover_url, total_income, watch_count, max_online, records, live_key "
           "FROM sessions WHERE status='done' AND folder IS NOT NULL")
    args: list = []
    if a.live_id:
        sql += " AND live_id=?"
        args.append(a.live_id)
    rows = con.execute(sql, args).fetchall()
    con.close()

    todo = []
    for r in rows:
        _f0 = (r["folder"] or "").replace("\\", "/")
        folder = os.path.join(DATA, _f0 if "/" in _f0 else os.path.join(str(r["channel_uid"]), _f0))
        if not os.path.isdir(folder):
            continue
        _f = (r["folder"] or "").replace("\\", "/")
        # state.db 里的 folder 可能只是目录名（老场次），索引里是 uid/目录名
        folder_key = _f if "/" in _f else f"{r['channel_uid']}/{_f}"
        if want:
            if folder_key not in want:
                continue
            n_pq = want[folder_key] * 0          # 清单里的 index 值先占位，下面用真实 parquet 行数覆盖
            n_pq = rows_of(os.path.join(folder, "events.parquet"))
        else:
            n_pq = rows_of(os.path.join(folder, "events.parquet"))
        n_ix = idx_map.get(int(r["live_key"] or 0), 0)
        if n_ix <= n_pq:          # 索引不多于 parquet，说明 parquet 是全的
            continue
        try:
            recs = load_records(folder)
        except Exception:
            continue
        if len(recs) <= n_pq:
            continue              # 只增不减
        todo.append((r, folder, n_pq, len(recs)))

    print(f"需要重同步的场次：{len(todo)}（parquet 比合并后的数据少）")
    for r, folder, n_pq, n_new in todo[:15]:
        print(f"  {r['folder'][:44]:<46} parquet {n_pq:>7,} → {n_new:>7,}")
    if len(todo) > 15:
        print(f"  …共 {len(todo)} 场")
    if not todo:
        return 0
    if not a.apply:
        print("\n预演结束，加 --apply 执行（只改 parquet 和 gz，不动未压缩 jsonl）")
        return 0

    if a.limit:
        todo = todo[: a.limit]
    ok = fail = 0
    for i, (r, folder, n_pq, n_new) in enumerate(todo, 1):
        recs = load_records(folder)
        good, msg = AR.write_new_format(
            folder, recs, live_key=AR._live_key(r["live_id"]), live_id=r["live_id"],
            channel_uid=int(r["channel_uid"]), channel_name="", title=r["title"] or "",
            start_ts=int(r["start_ts"] or 0), stop_ts=int(r["stop_ts"] or 0),
            total_income=float(r["total_income"] or 0), cover_url=r["cover_url"] or "",
            watch_count=int(r["watch_count"] or 0), max_online=int(r["max_online"] or 0))
        if not good:
            fail += 1
            print(f"  [X] {r['folder'][:40]} 写入失败：{msg}")
            continue
        back = rows_of(os.path.join(folder, "events.parquet"))
        if back != len(recs):
            fail += 1
            print(f"  [X] {r['folder'][:40]} 校验不符 {len(recs)} → {back}")
            continue
        ok += 1
        if i % 10 == 0 or i <= 3:
            print(f"  [{i}/{len(todo)}] {r['folder'][:40]} {n_pq:,} → {back:,}")
    print(f"\n完成：{ok} 场成功，{fail} 场失败")
    if ok:
        print("索引数字不会变（它本来就取合并后的数据）；但「数据来源=parquet」现在也是全的了。")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
