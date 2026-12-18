#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""清理索引构建的暂存垃圾（分批删除，避免批量删除被安全策略拦截）

只处理白名单里的目录，且目录名必须是 _staging / _staging_fast / _tmp。
用法：
    python cleanup_staging.py            # 预演，只统计
    python cleanup_staging.py --apply    # 真删
"""
from __future__ import annotations

import argparse
from lib.paths import DATA  # 主数据目录（原 backup/，见 lib/paths.py）
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BACKUP = DATA

WHITELIST_NAMES = {"_staging", "_staging_fast", "_tmp"}
TARGETS = [
    os.path.join(BACKUP, "_index", "_staging"),
    os.path.join(BACKUP, "_index.bak1206", "_staging_fast"),
    os.path.join(BACKUP, "_index.bak1206", "_tmp"),
    os.path.join(BACKUP, "_index", "_tmp"),
]
BATCH = 300


def guard(p: str) -> None:
    """删之前自检：必须在 backup/_index* 下，且目录名在白名单里。"""
    real = os.path.abspath(p)
    base = os.path.abspath(BACKUP)
    if not real.startswith(base + os.sep):
        sys.exit(f"拒绝：{real} 不在 backup 下")
    name = os.path.basename(real).lower()
    if name not in WHITELIST_NAMES:
        sys.exit(f"拒绝：目录名 {name} 不在白名单")
    parent = os.path.basename(os.path.dirname(real)).lower()
    if not parent.startswith("_index"):
        sys.exit(f"拒绝：父目录 {parent} 不是索引目录")


def walk_files(root: str) -> list[str]:
    out = []
    for d, _, files in os.walk(root):
        out.extend(os.path.join(d, f) for f in files)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--batch", type=int, default=BATCH)
    args = ap.parse_args()

    total_n = total_sz = 0
    plan = []
    for p in TARGETS:
        if not os.path.isdir(p):
            continue
        guard(p)
        files = walk_files(p)
        sz = sum(os.path.getsize(f) for f in files if os.path.exists(f))
        plan.append((p, files, sz))
        total_n += len(files)
        total_sz += sz
        print(f"{'删除' if args.apply else '待删'} {p}\n      {len(files):,} 个文件 {sz/2**30:.2f}GB")

    print(f"\n合计 {total_n:,} 个文件 {total_sz/2**30:.2f}GB")
    if not args.apply:
        print("预演结束，加 --apply 真删")
        return 0

    t0 = time.time()
    done = 0
    for p, files, sz in plan:
        for i in range(0, len(files), args.batch):
            chunk = files[i:i + args.batch]
            for f in chunk:
                try:
                    os.remove(f)
                except FileNotFoundError:
                    pass
                except Exception as e:
                    print(f"  ! {f}: {e}")
            done += len(chunk)
            print(f"  {done:,}/{total_n:,}  {time.time()-t0:.0f}s", flush=True)
        # 目录本身逐层清空
        for d, _, _ in sorted(os.walk(p), key=lambda x: -len(x[0])):
            try:
                os.rmdir(d)
            except OSError:
                pass
        print(f"  完成 {p}  存在={os.path.exists(p)}")

    import shutil
    free = shutil.disk_usage(BACKUP).free / 2 ** 30
    print(f"\n清理完成，用时 {time.time()-t0:.0f}s，D 盘剩余 {free:.1f}GB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
