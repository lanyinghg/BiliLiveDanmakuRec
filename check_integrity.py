#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""全量体检：哪些场次的原始数据真的解不开。

Unpack failed: incomplete input = gzip 能解开但 msgpack 流中途截断
（当年源站断流/提前结束，写盘不完整，db 的 records 却按"声称"记了）。
多进程扫描，损坏的和有救的分别输出。
"""
import glob, gzip, json, os, sys
from lib.paths import DATA  # 主数据目录（原 backup/，见 lib/paths.py）
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))

def check(path):
    folder = os.path.dirname(path)
    rel = os.path.relpath(folder, DATA)
    has_extra = os.path.exists(os.path.join(folder, "records.extra.jsonl"))
    try:
        with gzip.open(path, "rb") as f:
            raw = f.read()
        import msgpack
        msgpack.unpackb(raw, raw=False, strict_map_key=False)
        return None
    except Exception as e:
        return {"folder": rel, "has_extra": has_extra, "err": str(e)[:60],
                "size": os.path.getsize(path)}

if __name__ == "__main__":
    paths = glob.glob(os.path.join(DATA, "*", "*", "原始数据.msgpack.gz"))
    print(f"待检 {len(paths)} 个场次", flush=True)
    bad_rescue, bad_lost, n = [], [], 0
    with ProcessPoolExecutor(max_workers=min(12, os.cpu_count() or 4)) as ex:
        for r in ex.map(check, paths, chunksize=16):
            n += 1
            if n % 3000 == 0:
                print(f"  已检 {n}/{len(paths)}", flush=True)
            if r:
                (bad_rescue if r["has_extra"] else bad_lost).append(r)
    print(f"\n损坏 {len(bad_rescue) + len(bad_lost)} 个")
    print(f"  有录播姬数据可救: {len(bad_rescue)}")
    print(f"  无补充（丢失）: {len(bad_lost)}")
    with open(os.path.join(HERE, "损坏场次清单.json"), "w", encoding="utf-8") as f:
        json.dump({"可救": bad_rescue, "丢失": bad_lost}, f, ensure_ascii=False, indent=1)
    print("清单: 损坏场次清单.json")
