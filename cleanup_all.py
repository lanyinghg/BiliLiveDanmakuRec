# -*- coding: utf-8 -*-
"""清理项目垃圾（双击「维护菜单.bat」选 5 会调用本脚本）。

只动可重建 / 一次性的临时目录，**绝不碰场次数据**：
  data/_index/_staging            索引构建的中间 jsonl（每次构建都会重建）
  data/_index/events/**/*.dropped 合并分区后移出视图的旧分片
  data/_import/*                  中断的上传暂存
  data/_index/events_old_*        旧索引快照
  data/_index/_stale_shards_*     失效分片
  _xml_import_*                     一次性导入用的临时 xml
  根目录的 _trim_app.js 等测试残留（--with-test-files）

用法：
    python cleanup_all.py               # 预演（只统计，问你确认）
    python cleanup_all.py --yes         # 直接开删（bat 用这个）
    python cleanup_all.py --with-test-files --yes
    python cleanup_all.py --dry         # 只看计划
"""
from __future__ import annotations

import argparse
import glob
import os
import shutil
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = HERE
BACKUP = os.path.join(ROOT, "data")   # 主数据目录（2026-12-08 由 backup/ 改名为 data/，见 lib/paths.py）
BATCH = 300

DIR_TARGETS = [
    (os.path.join(BACKUP, "_index", "_staging"), "_staging", "索引构建暂存"),
    (os.path.join(BACKUP, "_import"), "_import", "中断的上传暂存"),
]
GLOB_TARGETS = [
    (os.path.join(BACKUP, "_index", "events_old_*"), "events_old_", "旧索引快照"),
    (os.path.join(BACKUP, "_index", "_stale_shards_*"), "_stale_shards_", "失效分片"),
    (os.path.join(ROOT, "_xml_import_*"), "_xml_import_", "一次性导入临时目录"),
]
TEST_FILES = ["_trim_app.js", "_smoke_up.js", "_t8799.log", "_clean_staging.log",
              "_clean_junk.log", "_audit.log"]


def human(n: float) -> str:
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} PB"


REPARSE = 0x400      # FILE_ATTRIBUTE_REPARSE_POINT：目录联接/符号链接


def is_link(p: str) -> bool:
    """目录联接（junction）或符号链接。rmdir 对联接只删链接、不动目标 —— 但它会消失。"""
    try:
        st = os.stat(p, follow_symlinks=False)
        return bool(getattr(st, "st_file_attributes", 0) & REPARSE) or os.path.islink(p)
    except OSError:
        return False


def walk_files(path: str) -> list[str]:
    out = []
    for d, dirs, files in os.walk(path):
        dirs[:] = [x for x in dirs if not is_link(os.path.join(d, x))]
        out.extend(os.path.join(d, f) for f in files)
    return out


def under(p: str, base: str) -> bool:
    p, base = os.path.abspath(p), os.path.abspath(base)
    return p == base or p.startswith(base + os.sep)


def collect(with_test_files: bool) -> list[tuple[str, list[str], str]]:
    jobs: list[tuple[str, list[str], str]] = []
    for path, must, label in DIR_TARGETS:
        if not os.path.isdir(path):
            continue
        if os.path.basename(path) != must or not under(path, BACKUP):
            print(f"  ! 跳过（不在白名单）：{path}")
            continue
        jobs.append((path, walk_files(path), label))
    for pattern, prefix, label in GLOB_TARGETS:
        for path in sorted(glob.glob(pattern)):
            if (os.path.isdir(path) and os.path.basename(path).startswith(prefix)
                    and (under(path, BACKUP) or under(path, ROOT))):
                jobs.append((path, walk_files(path), label))
    if with_test_files:
        files = [os.path.join(ROOT, f) for f in TEST_FILES
                 if os.path.isfile(os.path.join(ROOT, f))]
        if files:
            jobs.append((ROOT, files, "根目录测试残留"))
    dropped = glob.glob(os.path.join(BACKUP, "_index", "events", "**", "*.dropped"),
                        recursive=True)
    if dropped:
        jobs.append((os.path.join(BACKUP, "_index", "events"), dropped, "旧分片 .dropped"))
    return jobs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true", help="不再询问，直接删")
    ap.add_argument("--dry", action="store_true", help="只打印计划")
    ap.add_argument("--with-test-files", action="store_true")
    a = ap.parse_args(argv)

    if not os.path.isdir(BACKUP):
        print(f"✗ 找不到数据目录：{BACKUP}")
        return 1

    print("扫描中…（十几万个小文件，大约 30 秒）", flush=True)
    t0 = time.time()
    jobs = collect(a.with_test_files)
    total_n = total_sz = 0
    print()
    for path, files, label in jobs:
        sz = 0
        for f in files:
            try:
                sz += os.path.getsize(f)
            except OSError:
                pass
        total_n += len(files)
        total_sz += sz
        print(f"  [{label}] {len(files):>6,} 个文件  {human(sz):>10}   {path}")
    print(f"\n合计 {total_n:,} 个文件 / {human(total_sz)}（扫描 {time.time()-t0:.0f}s）")
    free0 = shutil.disk_usage(ROOT).free / 2 ** 30
    print(f"当前 D 盘剩余 {free0:.1f} GB，清理后预计 {free0 + total_sz/2**30:.1f} GB")

    if not jobs:
        print("\n没有需要清理的东西。")
        return 0
    if a.dry:
        return 0
    if not a.yes:
        try:
            ans = input("\n确认清理？（输入 y 回车继续，其它键取消）").strip().lower()
        except EOFError:
            ans = ""
        if ans != "y":
            print("已取消，什么都没删。")
            return 0

    print()
    done = 0
    failed = 0
    for path, files, label in jobs:
        for i in range(0, len(files), BATCH):
            chunk = files[i:i + BATCH]
            for f in chunk:
                try:
                    os.remove(f)
                    done += 1
                except FileNotFoundError:
                    done += 1
                except OSError:
                    failed += 1
            if done and (done % 3000 < BATCH):
                print(f"  … 已删 {done:,}/{total_n:,}（{time.time()-t0:.0f}s）", flush=True)
        root_abs = os.path.abspath(path)
        keep = {root_abs, os.path.abspath(ROOT), os.path.abspath(BACKUP)}
        for d, _dirs, _files in sorted(os.walk(path), key=lambda x: -len(x[0])):
            if os.path.abspath(d) in keep or is_link(d):
                continue          # 绝不 rmdir 根目录 / 目录联接（2026-12-08 把 data 删没的就是这里）
            try:
                os.rmdir(d)
            except OSError:
                pass
        print(f"  ✓ [{label}] 完成，目录存在={os.path.exists(path)}", flush=True)

    free1 = shutil.disk_usage(ROOT).free / 2 ** 30
    print(f"\n清理完成：删除 {done:,} 个文件，失败 {failed} 个，用时 {time.time()-t0:.0f}s")
    print(f"D 盘剩余 {free0:.1f} GB → {free1:.1f} GB（+{free1-free0:.1f} GB）")
    if failed:
        print("有文件被占用（多半是正在录制的进程），关掉网页/录制后重跑一次即可。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断。")
        sys.exit(1)
    except Exception:
        traceback.print_exc()
        print("\n[!] 出错了，把上面的信息发给助手。")
        sys.exit(1)
