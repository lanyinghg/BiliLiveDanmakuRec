# -*- coding: utf-8 -*-
"""索引体检与修复：把 `data/_index` 与 `data/<uid>/<场次>/events.parquet` 对齐。

增量构建（`build_index.py --incremental`）有个毛病：**被改写过的场次会「写重」** ——
同一个 live_key 在索引里变成目录的 2~3 倍行数（重写 parquet 后旧行没被替换掉）。
本脚本按 live_key 逐场比对，把不一致的场次从目录 parquet 重建，并清掉库里已不存在的
孤儿 live_key。

用法：
    python _resync_index.py              # 只体检
    python _resync_index.py --apply      # 修复
"""
from __future__ import annotations

import argparse
import glob
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
BACKUP = os.path.join(HERE, "data")   # 主数据目录（2026-12-08 由 backup/ 改名为 data/，见 lib/paths.py）

COLS = ("uid, ts, {lk} as live_key, type, coalesce(payload_kind,0) as payload_kind, "
        "row_number() over (order by ts)::int as seq, uname, message, "
        "coalesce(price,0) as price, coalesce(cnt,1) as count, {ch} as channel, '{yr}' as year")


def pdir(ch: int, yr: str) -> str:
    return os.path.join(BACKUP, "_index", "events", f"channel={ch}", f"year={yr}")


def rewrite_partition(d, ch: int, yr: str, drop: set[int], add: list[tuple[int, str]]) -> tuple[int, int]:
    """重写一个分区：去掉 drop 里的 live_key，再从目录 parquet 补 add 里的 (live_key, path)。"""
    p = pdir(ch, yr)
    files = sorted(glob.glob(os.path.join(p, "*.parquet")))
    if not files:
        return 0, 0
    fl = "[" + ",".join("'" + f.replace("'", "''") + "'" for f in files) + "]"
    before = d.execute(f"select count(*) from read_parquet({fl}, union_by_name=true)").fetchone()[0]
    cond = f"where live_key not in ({','.join(str(k) for k in drop)})" if drop else ""
    parts = [f"select * from read_parquet({fl}, union_by_name=true) {cond}"]
    for lk, path in add:
        parts.append("select " + COLS.format(lk=lk, ch=ch, yr=yr) +
                     f" from read_parquet('{path.replace(chr(39), chr(39)*2)}')")
    tmp = os.path.join(p, "part-000.parquet.tmp")
    d.execute(f"copy ({' union all '.join(parts)}) to '{tmp}' "
              "(format parquet, compression zstd, row_group_size 200000)")
    os.replace(tmp, os.path.join(p, "part-000.parquet"))
    for f in files:
        if os.path.abspath(f) == os.path.abspath(os.path.join(p, "part-000.parquet")):
            continue
        try:
            os.replace(f, f + ".dropped")
        except OSError:
            pass
    after = d.execute(f"select count(*) from read_parquet('{p}/*.parquet')").fetchone()[0]
    return before - after, len(add)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--root", default=BACKUP)
    a = ap.parse_args(argv)
    root = os.path.abspath(a.root)

    import duckdb
    d = duckdb.connect()
    d.execute("set threads=4")
    con = sqlite3.connect(os.path.join(root, "state.db"), timeout=30)

    print("读目录 parquet …")
    # 跳过 `_` 开头的目录（_archive/_index/_backups/_migrate 等）：它们不是场次，
    # 里面可能留着同名 live_key，混进来会算成「索引少了」
    files = [p for p in glob.glob(os.path.join(root, "*", "*", "events.parquet"))
             if not os.path.relpath(p, root).split(os.sep)[0].startswith(("_", "."))]
    fl = "[" + ",".join("'" + p.replace("'", "''") + "'" for p in files) + "]"
    f = d.execute(f"select live_key, count(*) c from read_parquet({fl}, union_by_name=true) "
                  "group by 1").fetchall()
    fmap = {int(k): int(c) for k, c in f}
    print(f"   {len(files):,} 个场次文件")
    print("读索引 …")
    i = d.execute(f"select live_key, count(*) c from read_parquet('{root}/_index/events/**/*.parquet') "
                   "group by 1").fetchall()
    imap = {int(k): int(c) for k, c in i}

    meta = {}
    for lk, uid, folder, st in con.execute(
            "select live_key, channel_uid, coalesce(folder,''), coalesce(start_ts,0) from sessions"):
        meta[int(lk)] = (int(uid), folder, int(st or 0))

    bad = [(lk, fmap[lk], imap[lk]) for lk in fmap if lk in imap and fmap[lk] != imap[lk]]
    orphans = [lk for lk in imap if lk not in meta]
    missing = [lk for lk in fmap if lk not in imap]
    print(f"\n目录 {sum(fmap.values()):,} 行 / 索引 {sum(imap.values()):,} 行")
    print(f"条数不一致 {len(bad)} 场（多 {sum(i-c for _, c, i in bad):+,} 行）· "
          f"索引有但库里没有 {len(orphans)} 个 · 目录有但索引没有 {len(missing)} 个")
    for lk, c, i2 in sorted(bad, key=lambda x: -abs(x[2] - x[1]))[:8]:
        print(f"   {lk} 目录 {c:6d} 索引 {i2:6d}  {meta[lk][1][:34]}")

    if not a.apply:
        print("\n（体检，未改动。加 --apply 修复）")
        return 0

    # 分组到分区
    groups: dict[tuple[int, str], dict] = {}
    add_total = drop_total = 0
    for lk, _c, _i in bad + [(k, fmap.get(k, 0), imap.get(k, 0)) for k in missing]:
        if lk not in meta:
            continue
        uid, folder, st = meta[lk]
        yr = time.strftime("%Y", time.localtime(st / 1000)) if st else "unknown"
        path = os.path.join(root, str(uid), folder, "events.parquet")
        g = groups.setdefault((uid, yr), {"drop": set(), "add": []})
        g["drop"].add(lk)
        if os.path.exists(path) and lk in fmap:
            g["add"].append((lk, path))
    # 孤儿：按它现在的分区就地删
    for lk in orphans:
        rows = d.execute(f"select distinct channel, year from "
                         f"read_parquet('{root}/_index/events/**/*.parquet') where live_key={lk}").fetchall()
        for ch, yr in rows:
            groups.setdefault((int(ch), str(yr)), {"drop": set(), "add": []})["drop"].add(lk)

    for (ch, yr), g in groups.items():
        if not g["add"] and not g["drop"]:
            continue
        delta, added = rewrite_partition(d, ch, yr, g["drop"], g["add"])
        drop_total += delta
        add_total += added
        print(f"  分区 {ch}/{yr}: 去掉 {len(g['drop'])} 个场次、重建 {added} 个")
    print(f"\n完成：重建 {add_total} 场，行数净变化 {-drop_total:+,}")
    print("接着跑：python build_index.py --incremental --root data（可选，补齐场次表元信息）")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
