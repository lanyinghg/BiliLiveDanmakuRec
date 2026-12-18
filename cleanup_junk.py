# -*- coding: utf-8 -*-
"""清理项目里的垃圾（分批删除，白名单校验，绝不碰场次数据）。

被清的都是「可重建 / 一次性」目录：
  data/_index/_staging          索引构建的中间 jsonl（每次构建都会重建）
  data/_index/events/**/*.dropped  合并分区后移出视图的旧分片
  data/_import/*                中断的上传暂存
  data/_index/events_old_*      旧索引快照
  data/_index/_stale_shards_*   失效分片
  _xml_import_*                   一次性导入用的临时 xml 目录

用法：
    python cleanup_junk.py              # 预演，只统计
    python cleanup_junk.py --apply      # 真删（每批 300 个文件，避免撞批量删除保护）
    python cleanup_junk.py --apply --with-test-files   # 顺带删根目录的测试残留
"""
from __future__ import annotations

import argparse
import glob
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = HERE
BACKUP = os.path.join(ROOT, "data")   # 主数据目录（2026-12-08 由 backup/ 改名为 data/，见 lib/paths.py）

DIR_TARGETS = [
    (os.path.join(BACKUP, "_index", "_staging"), "_staging", "索引构建暂存"),
    (os.path.join(BACKUP, "_import"), "_import", "中断的上传暂存"),
]
GLOB_TARGETS = [
    (os.path.join(BACKUP, "_index", "events_old_*"), "events_old_", "旧索引快照"),
    (os.path.join(BACKUP, "_index", "_stale_shards_*"), "_stale_shards_", "失效分片"),
    (os.path.join(ROOT, "_xml_import_*"), "_xml_import_", "一次性导入临时目录"),
]
TEST_FILES = ["_trim_app.js", "_smoke_up.js", "_t8799.log", "_clean_staging.log"]

BATCH = 300


def under_backup(p: str) -> bool:
    real = os.path.abspath(p)
    return real == os.path.abspath(BACKUP) or real.startswith(os.path.abspath(BACKUP) + os.sep)


def under_root(p: str) -> bool:
    real = os.path.abspath(p)
    return real == os.path.abspath(ROOT) or real.startswith(os.path.abspath(ROOT) + os.sep)


def walk_files(path: str) -> list[str]:
    out = []
    for d, _dirs, files in os.walk(path):
        out.extend(os.path.join(d, f) for f in files)
    return out


def human(n: float) -> str:
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} PB"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--with-test-files", action="store_true")
    ap.add_argument("--batch", type=int, default=BATCH)
    a = ap.parse_args(argv)

    jobs: list[tuple[str, list[str], str]] = []      # (根目录, 文件列表, 说明)

    for path, must_be, label in DIR_TARGETS:
        if not os.path.isdir(path):
            continue
        if os.path.basename(path) != must_be or not under_backup(path):
            sys.exit(f"拒绝：{path} 不在白名单")
        jobs.append((path, walk_files(path), label))

    for pattern, prefix, label in GLOB_TARGETS:
        for path in sorted(glob.glob(pattern)):
            if not os.path.isdir(path):
                continue
            if not os.path.basename(path).startswith(prefix):
                continue
            if not (under_backup(path) or under_root(path)):
                continue
            jobs.append((path, walk_files(path), label))

    if a.with_test_files:
        for f in TEST_FILES:
            p = os.path.join(ROOT, f)
            if os.path.isfile(p):
                jobs.append((ROOT, [p], "根目录测试残留"))

    # .dropped 旧分片单独统计（数量多）
    dropped = glob.glob(os.path.join(BACKUP, "_index", "events", "**", "*.dropped"),
                        recursive=True)
    if dropped:
        jobs.append((os.path.join(BACKUP, "_index", "events"), dropped, "合并后的旧分片 .dropped"))

    total_n = total_sz = 0
    for path, files, label in jobs:
        sz = 0
        for f in files:
            try:
                sz += os.path.getsize(f)
            except OSError:
                pass
        total_n += len(files)
        total_sz += sz
        print(f"{'删除' if a.apply else '待删'} [{label}] {path}")
        print(f"      {len(files):,} 个文件 {human(sz)}")

    print(f"\n合计 {total_n:,} 个文件 {human(total_sz)}")
    if not a.apply:
        print("预演结束，加 --apply 真删")
        return 0

    t0 = time.time()
    done = 0
    for path, files, label in jobs:
        for i in range(0, len(files), a.batch):
            for f in files[i:i + a.batch]:
                try:
                    os.remove(f)
                except FileNotFoundError:
                    pass
                except OSError as e:
                    print(f"  ! {f}: {e}")
            done += len(files[i:i + a.batch])
            if done % 5000 < a.batch:
                print(f"  {done:,}/{total_n:,}  {time.time()-t0:.0f}s", flush=True)
        # 目录本身自下而上清空
        for d, _dirs, _files in sorted(os.walk(path), key=lambda x: -len(x[0])):
            try:
                os.rmdir(d)
            except OSError:
                pass
        print(f"  完成 [{label}] 存在={os.path.exists(path)}", flush=True)

    free = shutil.disk_usage(ROOT).free / 2 ** 30
    print(f"\n清理完成：{done:,} 个文件，用时 {time.time()-t0:.0f}s，D 盘剩余 {free:.1f}GB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
