#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把迁移/重建留下的旧目录清掉（沙箱会把删除路由到回收站，可恢复）

白名单写死，防止误删主数据：
`data/` 仍是 junction（物理目标是 backup/），`recorder/` 已是真实目录，
两者都绝对不能按名字删。
"""
from __future__ import annotations

import os
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")

TARGETS = [
    os.path.join(DATA, "_index.bak1206"),   # 迁移前的旧索引快照
    os.path.join(DATA, "_index.old2"),      # 重建失败留下的整份副本
    os.path.join(DATA, "_index.junk"),      # 中断的重建
    os.path.join(DATA, "_index.junk2"),     # 中断的重建
    os.path.join(DATA, "_migrate", "orig"),  # 迁移前的源包副本（_archive 已有原件）
    os.path.join(DATA, "_migrate", "stage"), # 抽样预览产物
]

# 绝不允许删的（junction 物理目标 / 主数据）
FORBIDDEN = {os.path.join(ROOT, "backup"), DATA, os.path.join(ROOT, "recorder")}


def guard(p: str) -> None:
    real = os.path.abspath(p)
    if real in FORBIDDEN:
        sys.exit(f"拒绝：{real} 是主数据或联接目标")
    if not real.startswith(DATA + os.sep):
        sys.exit(f"拒绝：{real} 不在 data 下")
    base = os.path.basename(real)
    if not (base.startswith("_index.") or base in ("orig", "stage")):
        sys.exit(f"拒绝：{base} 不在白名单")


def count(root: str) -> tuple[int, int]:
    n = s = 0
    for d, _, fs in os.walk(root):
        for f in fs:
            try:
                s += os.path.getsize(os.path.join(d, f))
                n += 1
            except OSError:
                pass
    return n, s


def main() -> int:
    apply = "--apply" in sys.argv
    plan = []
    total_n = total_s = 0
    for t in TARGETS:
        if not os.path.isdir(t):
            continue
        guard(t)
        n, s = count(t)
        plan.append((t, n, s))
        total_n += n
        total_s += s
        print(f"{'删除' if apply else '待删'}  {t}\n        {n:,} 个文件 {s/2**30:.2f}GB")

    parts = []
    for d, _, fs in os.walk(DATA):
        if "_index." in d or os.sep + "_index" + os.sep in d:
            continue
        for f in fs:
            if f.endswith(".part") or f.endswith(".failed"):
                parts.append(os.path.join(d, f))
    print(f"{'删除' if apply else '待删'}  残留 .part/.failed：{len(parts)} 个")
    print(f"\n合计 {total_n:,} 个文件 + {len(parts)} 个残留 {total_s/2**30:.2f}GB")

    if not apply:
        print("预演结束，加 --apply 执行")
        return 0

    t0 = time.time()
    done = 0
    for t, n, s in plan:
        for d, _, fs in os.walk(t, topdown=False):
            for f in fs:
                try:
                    os.remove(os.path.join(d, f))
                    done += 1
                except OSError:
                    pass
                if done % 500 == 0:
                    print(f"  {done:,}/{total_n:,}  {time.time()-t0:.0f}s", flush=True)
            try:
                os.rmdir(d)
            except OSError:
                pass
        print(f"  完成 {os.path.basename(t)}  存在={os.path.exists(t)}", flush=True)

    for p in parts:
        try:
            os.remove(p)
        except OSError:
            pass

    free = shutil.disk_usage(ROOT).free / 2**30
    print(f"\n完成 {done:,} 个文件，用时 {time.time()-t0:.0f}s，D 盘剩余 {free:.1f}GB")
    print("清空回收站后才会真正释放空间")
    return 0


if __name__ == "__main__":
    sys.exit(main())
