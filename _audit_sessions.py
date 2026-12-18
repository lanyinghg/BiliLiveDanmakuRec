# -*- coding: utf-8 -*-
"""场次一致性体检：一条命令查完「场次身份」的五处是否对齐。

对应 `docs/05-场次新增与合并-规矩与验收.md` §6。检查项：
  1. start ≤ stop，时长 ≤ 24h
  2. state.db.records = 目录 events.parquet 行数
  3. 索引事件行数 = 目录行数（查「增量构建写重」）
  4. 索引场次表 = state.db（条数/起止），且没有 db 里不存在的「幽灵场次」
  5. folder 在磁盘上存在

退出码：0 = 全过；1 = 有 ❌。正在录的场次（20 分钟内有过更新）只报 ⚠，不算失败。

用法：
    python _audit_sessions.py                # 全量
    python _audit_sessions.py --limit 20     # 每类只列前 N 条
"""
from __future__ import annotations

import argparse
import glob
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
from lib.paths import DATA as BACKUP   # 主数据目录 data/（见 lib/paths.py）
SPAN_MS = 24 * 3600 * 1000
RECENT = 20 * 60          # 秒：这么久内更新过的场次算「正在录」


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=BACKUP)
    ap.add_argument("--limit", type=int, default=8)
    a = ap.parse_args(argv)
    root = os.path.abspath(a.root)
    os.chdir(HERE)

    import duckdb
    d = duckdb.connect()
    d.execute("set threads=4")
    con = sqlite3.connect(os.path.join(root, "state.db"), timeout=30)

    now = time.time()
    rows = con.execute(
        "select live_key, channel_uid, coalesce(folder,''), coalesce(start_ts,0), "
        "coalesce(stop_ts,0), coalesce(records,0), coalesce(updated_at,'') "
        "from sessions where status='done' and records is not null").fetchall()
    db = {int(r[0]): {"uid": int(r[1]), "folder": r[2], "start": int(r[3]),
                      "stop": int(r[4]), "records": int(r[5]), "upd": r[6],
                      "recent": False} for r in rows}
    for v in db.values():
        try:
            ts = time.mktime(time.strptime(v["upd"][:19], "%Y-%m-%dT%H:%M:%S"))
            v["recent"] = (now - ts) < RECENT
        except Exception:
            pass
        # 还在录的场次：db 的 updated_at 可能没跟上（录制端结束时才写），
        # 用「下播时间就在刚才」再兜一层，免得把正在长的场次报成不一致
        if not v["recent"] and v["stop"] and now * 1000 - v["stop"] < RECENT * 1000 * 3:
            v["recent"] = True
    names = dict(con.execute("select uid, name from channels").fetchall())

    fails: list[str] = []
    warns: list[str] = []

    def rep(bad: bool, title: str, items: list[str], recent_ok=False):
        bad = bool(items) and bad
        tag = "❌" if bad else "✓"
        print(f"{tag} {title}: {len(items)}")
        for x in items[:a.limit]:
            print("     " + x)
        if len(items) > a.limit:
            print(f"     …… 还有 {len(items)-a.limit} 条")
        if bad:
            fails.append(title)

    # 1. 时间：stop<start 一定错；>24h 的再看「内部有没有 >2 小时的断点」
    inv = [f"{k} {names.get(v['uid'],v['uid'])} start={v['start']} stop={v['stop']} "
           f"{v['folder'][:34]}" for k, v in db.items()
           if v["start"] and v["stop"] and v["stop"] < v["start"]]
    rep(True, "stop < start", inv)
    long_ok, long_bad = [], []
    for k, v in db.items():
        if not (v["start"] and v["stop"] and v["stop"] - v["start"] > SPAN_MS):
            continue
        line = (f"{k} {names.get(v['uid'],v['uid'])} {(v['stop']-v['start'])/3600000:7.1f}h "
                f"{v['folder'][:34]}")
        path = os.path.join(root, str(v["uid"]), v["folder"], "events.parquet")
        gap = 0
        if os.path.exists(path):
            try:
                g = d.execute("select max(gap)/3600000.0 from (select ts - lag(ts) over "
                              "(order by ts) gap from read_parquet(?))", [path]).fetchone()[0]
                gap = float(g or 0)
            except Exception:
                gap = 0
        (long_bad if gap > 2 else long_ok).append(f"{line} 最大空档 {gap:.1f}h")
    rep(True, ">24h 且内部有 >2 小时断点（该切开）", long_bad)
    if long_ok:
        print(f"⚠ >24h 但事件连续（真长场次，人工确认后可忽略）: {len(long_ok)}")
        for x in long_ok[:a.limit]:
            print("     " + x)

    # 2. folder 存在（老数据里 folder 可能带「<uid>\」前缀，不算错但要报）
    def split_prefix(uid, folder):
        for sep in ("\\", "/"):
            pre = f"{uid}{sep}"
            if folder.startswith(pre):
                return folder[len(pre):], True
        return folder, False

    import re as _re
    miss, prefixed, dup = [], [], []
    for k, v in db.items():
        if not (v["records"] and v["folder"]):
            continue
        f2, had = split_prefix(v["uid"], v["folder"])
        line = f"{k} {names.get(v['uid'],v['uid'])} {v['folder'][:40]}"
        if os.path.isdir(os.path.join(root, str(v["uid"]), f2)):
            if had:
                prefixed.append(line)
            continue
        # 重名时建过「xxx (2)」，后来目录被并掉了 —— 数据在无 (2) 的同名目录里，不是丢了
        if os.path.isdir(os.path.join(root, str(v["uid"]), _re.sub(r" \(\d+\)$", "", f2))):
            dup.append(line)
            continue
        miss.append(line)
    rep(True, "目录缺失", miss)
    if dup:
        print(f"⚠ 重复登记的场次（数据在无「(2)」的同名目录里）: {len(dup)}")
        for x in dup[:a.limit]:
            print("     " + x)
    if prefixed:
        print(f"⚠ folder 带了「<uid>\\」前缀（老数据，多一层子目录）: {len(prefixed)}")
        for x in prefixed[:a.limit]:
            print("     " + x)

    # 3. 目录行数 vs db.records
    now_s = time.time()
    files = [p for p in glob.glob(os.path.join(root, "*", "*", "events.parquet"))
             if not os.path.relpath(p, root).split(os.sep)[0].startswith(("_", "."))
             and now_s - os.path.getmtime(p) > 120]      # 正在录的文件不读
    fl = "[" + ",".join("'" + p.replace("'", "''") + "'" for p in files) + "]"
    fmap = {int(k): int(c) for k, c in
            d.execute(f"select live_key, count(*) c from read_parquet({fl}, union_by_name=true) "
                      "group by 1").fetchall()}
    diff, odd, stale_rec, no_pq = [], [], [], 0
    for k, v in db.items():
        if not v["records"]:
            continue
        n = fmap.get(k)
        if n is None:
            # 目录里没有 events.parquet（老格式只有 msgpack / 目录本身缺失）
            p2 = os.path.join(root, str(v["uid"]),
                              split_prefix(v["uid"], v["folder"])[0] if v["folder"] else "")
            if os.path.isdir(p2):
                no_pq += 1
            continue
        if n is None:
            continue
        if v["records"] > n and (v["records"] > n * 5 and v["records"] - n > 1000):
            # 离谱倍数（11,274 vs 970 那种）一定是错的；小差额是历史去重没回写 records
            (warns if v["recent"] else diff).append(
                f"{k} {names.get(v['uid'],v['uid'])} db={v['records']} ≫ 目录={n} {v['folder'][:30]}")
        elif v["records"] > n:
            stale_rec.append(f"{k} db={v['records']} 目录={n} {v['folder'][:28]}")
        elif v["records"] != n:
            # records 在历史上还有「只记弹幕数」的语义，不算错，但列出来
            odd.append(f"{k} db={v['records']} 目录={n} {v['folder'][:30]}")
    rep(True, "db.records ≫ 目录行数（差 5 倍以上，明显算错）", diff)
    if stale_rec:
        print(f"⚠ db.records 比目录多（历史去重后没回写 records，以目录为准）: {len(stale_rec)}")
    if odd:
        print(f"ℹ db.records 与目录行数不同（历史上 records 还有「只记弹幕」的语义）: {len(odd)}")
        for x in odd[:a.limit]:
            print("     " + x)
    if no_pq:
        print(f"ℹ 只有旧格式数据（无 events.parquet）的场次: {no_pq}，条数未核对")
    if warns:
        print(f"⚠ 正在录制（20 分钟内更新，可能是瞬时差）: {len(warns)}")
        for x in warns[:a.limit]:
            print("     " + x)

    # 4. 索引事件行数
    imap = {int(k): int(c) for k, c in
            d.execute(f"select live_key, count(*) c from read_parquet("
                      f"'{root}/_index/events/**/*.parquet') group by 1").fetchall()}
    idx_bad = [f"{k} 目录={fmap.get(k)} 索引={imap.get(k)} {names.get(db[k]['uid'],'')} "
               f"{db[k]['folder'][:32]}" for k in fmap
               if k in imap and fmap[k] != imap[k]
               and not (k in db and db[k]["recent"])]
    rep(True, "索引事件行数 ≠ 目录行数", idx_bad)
    all_keys = {int(r[0]) for r in con.execute("select live_key from sessions")}
    orphan = sorted(set(imap) - all_keys)
    rep(True, "索引里有、state.db 没有的 live_key（幽灵事件）",
        [f"{k} {imap[k]} 行" for k in orphan[:a.limit]] + [])
    notidx = [k for k in fmap if k not in imap]
    print(f"ℹ 目录 {len(fmap):,} 个 live_key / {sum(fmap.values()):,} 行 · "
          f"索引 {len(imap):,} 个 / {sum(imap.values()):,} 行")
    print(f"ℹ 目录有、索引还没有的场次: {len(notidx)}"
          f"（正在录的会一直有，等自动增量索引即可）")

    # 5. 索引场次表
    st = os.path.join(root, "_index", "sessions.parquet")
    if os.path.exists(st):
        ix = {int(r[0]): (int(r[1] or 0), int(r[2] or 0), int(r[3] or 0), r[4])
              for r in d.execute(f"select live_key, records, start_ts, stop_ts, folder "
                                 f"from read_parquet('{st}')").fetchall()}
        ghost = [f"{k} {v[0]} 条 {str(v[3])[:40]}" for k, v in ix.items() if k not in db]
        rep(True, "场次表里 db 已不存在的幽灵场次", ghost)
        mism = []
        for k, v in ix.items():
            if k not in db:
                continue
            e = db[k]
            if (v[0], v[1], v[2]) != (e["records"], e["start"], e["stop"]):
                if e["recent"]:
                    continue
                mism.append(f"{k} 表={v[0]}/{v[1]}/{v[2]} db={e['records']}/{e['start']}/{e['stop']}"
                            f" {e['folder'][:28]}")
        rep(True, "场次表与 db 的条数/起止不一致", mism)
        print(f"ℹ 场次表 {len(ix):,} 行 / state.db {len(db):,} 场")

    print()
    if fails:
        print("❌ 有问题的项： " + "；".join(fails))
        print("   修表： `python _resync_index.py --apply`（事件）/ "
              "`python _resync_sessions.py --apply`（场次表）")
        con.close()
        return 1
    print("✓ 全部通过")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
