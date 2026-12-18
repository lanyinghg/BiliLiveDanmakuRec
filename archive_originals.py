#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把「原始数据包」移入 backup/_archive/，保留原有目录结构（只移动，不删除）

新归档（events.parquet + records.extra.jsonl.gz）已经覆盖全部可解事件后，
原始的 原始数据.msgpack* / records.extra.jsonl 就不必留在工作目录里了。
这里只是把它们**搬到隔壁**，路径结构 <uid>/<场次>/<原文件名> 原样保留，
随时可以搬回，磁盘占用不变（同盘 rename）。

只搬「已有 events.parquet 的场次」；没有 parquet 的（空包、损坏、刚归档）
原样留在原地，否则数据就真的没入口了。

保留不动的：场次信息.json、封面.jpg、异常标记.json、events.parquet、records.extra.jsonl.gz

用法：
    python archive_originals.py              # 预演
    python archive_originals.py --apply      # 执行
"""
from __future__ import annotations

import argparse
from lib.paths import DATA  # 主数据目录（原 backup/，见 lib/paths.py）
import json
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BACKUP = DATA
ARCH = os.path.join(BACKUP, "_archive")
STATE_DB = os.path.join(BACKUP, "state.db")

RAW_NAMES = ("原始数据.msgpack", "原始数据.msgpack.gz", "原始数据.msgpack.xz",
             "records.extra.jsonl", "互动数据.json", "弹幕数据.xml", "观众榜单.xml")
KEEP = ("场次信息.json", "封面.jpg", "异常标记.json", "events.parquet",
        "records.extra.jsonl.gz")


def plan() -> tuple[list[tuple[str, str, str]], list[dict]]:
    con = sqlite3.connect(STATE_DB)
    rows = con.execute("select live_key,channel_uid,folder from sessions "
                       "where status='done' and folder is not null").fetchall()
    moves, skipped = [], []
    seen = set()
    for lk, uid, fold in rows:
        key = (uid, fold)
        if key in seen:
            continue
        seen.add(key)
        src = os.path.join(BACKUP, str(uid), fold)
        if not os.path.isdir(src):
            skipped.append({"folder": fold, "reason": "目录不存在"})
            continue
        pq = os.path.join(src, "events.parquet")
        if not (os.path.exists(pq) and os.path.getsize(pq) > 500):
            skipped.append({"folder": fold, "reason": "没有 events.parquet（数据入口不足，保留原件）"})
            continue
        for name in RAW_NAMES:
            f = os.path.join(src, name)
            if os.path.exists(f):
                moves.append((os.path.join(str(uid), fold), name,
                              os.path.join(ARCH, str(uid), fold, name)))
    return moves, skipped


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    t0 = time.time()
    moves, skipped = plan()
    total = sum(os.path.getsize(m[0] and os.path.join(BACKUP, m[0], m[1]))
                for m in moves if os.path.exists(os.path.join(BACKUP, m[0], m[1])))
    print(f"{'执行' if args.apply else '预演'}：移动 {len(moves):,} 个原始文件 "
          f"{total/2**30:.2f}GB，涉及 {len({m[0] for m in moves}):,} 个场次")
    print(f"      保留原件（无 parquet）的场次 {len(skipped):,} 个")
    for s in skipped[:5]:
        print(f"        · {s['folder'][:46]:<48}{s['reason']}")

    if not args.apply:
        print("\n预演结束，加 --apply 执行（只 rename，不删任何文件）")
        return 0

    os.makedirs(ARCH, exist_ok=True)
    man_path = os.path.join(ARCH, "_manifest.jsonl")
    done = errs = 0
    with open(man_path, "a", encoding="utf-8") as man:
        for rel, name, dst in moves:
            src = os.path.join(BACKUP, rel, name)
            try:
                size = os.path.getsize(src)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if os.path.exists(dst):
                    os.replace(dst, dst + ".dup")
                os.rename(src, dst)
                man.write(json.dumps({"uid_folder": rel, "file": name, "bytes": size,
                                      "ts": int(time.time())}, ensure_ascii=False) + "\n")
                done += 1
                if done % 2000 == 0:
                    man.flush()
                    print(f"  {done:,}/{len(moves):,}  {time.time()-t0:.0f}s", flush=True)
            except Exception as e:
                errs += 1
                print(f"  ! {rel}/{name}: {type(e).__name__}: {e}")

    free = __import__("shutil").disk_usage(BACKUP).free / 2**30
    print(f"\n完成 {done:,}，失败 {errs:,}，用时 {time.time()-t0:.0f}s")
    print(f"归档目录：{ARCH}（{sum(1 for _ in open(man_path, encoding='utf-8')):,} 条清单）")
    print(f"D 盘剩余 {free:.1f}GB（同盘移动不改变占用）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
