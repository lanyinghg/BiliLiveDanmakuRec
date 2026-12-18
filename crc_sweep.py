#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把「UID=xxxxxxxx（crc码）」的占位弹幕，按当前字典再反查一遍。

为什么要有这个
  回放导入时反查不到的人写成 uid=0、名字留成 crc 码。这个「不知道是谁」是
  **自锁**的：字典是用归档里 uid>0 的记录建的，没人知道他的 uid，他就永远不进字典，
  也就永远解不开。唯一的破法是等新数据带来他的 uid —— 以后再录到 / 再导入到
  这个人，他的 crc 就能算出来，这些老行也就跟着能补上。

  所以这个脚本的定位是「反复跑」：每次有新场次入库就扫一遍，能解多少解多少，
  解不开的原样留着，等下一轮。幂等，随时可跑。

用法
    python crc_sweep.py --uid 1298779265 --apply   # 只修一个主播
    python crc_sweep.py --apply                   # 所有有占位的主播
    python crc_sweep.py                           # 预演（不写）
    python crc_sweep.py --list                    # 只看谁有占位，不动数据
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import replay_import_web as RI          # noqa: E402

OUT = os.path.join(HERE, "data", "_replay_import")
LOCK = os.path.join(OUT, "crc_sweep.lock")
LOG = os.path.join(OUT, "crc_sweep.log")


def _log(msg: str):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line)
    try:
        os.makedirs(OUT, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _lock() -> bool:
    """同一时间只跑一个，免得两个进程同时重写同一场。"""
    try:
        if os.path.exists(LOCK):
            age = time.time() - os.path.getmtime(LOCK)
            if age < 1800:
                return False
        os.makedirs(OUT, exist_ok=True)
        with open(LOCK, "w", encoding="utf-8") as f:
            f.write(f"{os.getpid()} {time.time()}")
        return True
    except Exception:
        return True


def _unlock():
    try:
        os.remove(LOCK)
    except Exception:
        pass


def channels_with_folders() -> list[int]:
    con = sqlite3.connect(RI.STATE_DB, timeout=30)
    rows = con.execute(
        "select distinct channel_uid from sessions "
        "where folder is not null and folder<>'' and coalesce(channel_uid,0)>0").fetchall()
    con.close()
    return [int(r[0]) for r in rows]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--uid", type=int, action="append", default=[], help="只处理这些主播（可重复）")
    ap.add_argument("--apply", action="store_true", help="真写（默认只预演）")
    ap.add_argument("--list", action="store_true", help="只列出有占位的主播")
    args = ap.parse_args()

    if not _lock():
        _log("已有另一个 sweep 在跑，退出")
        return 0
    try:
        uids = args.uid or channels_with_folders()
        mark_all = fix_all = sess_all = written = 0
        t0 = time.time()
        for uid in uids:
            try:
                scan = RI.fix_scan_all(uid, with_fans=False)
            except Exception as e:
                _log(f"uid={uid} 扫描失败 {type(e).__name__}: {e}")
                continue
            todo = [s for s in scan["sessions"] if s["fix"] > 0]
            if not scan["mark"]:
                continue
            line = (f"uid={uid} 占位 {scan['mark']:,} | 可补 {scan['fix']:,} | "
                    f"涉及 {len(scan['sessions'])} 场 | 字典 {scan['dict_size']:,}")
            if args.list or not todo:
                _log(line)
                mark_all += scan["mark"]; fix_all += scan["fix"]
                continue
            sess_all += len(todo)
            mark_all += scan["mark"]; fix_all += scan["fix"]
            _log(line + f" → 准备写 {len(todo)} 场")
            if args.apply:
                for i in range(0, len(todo), 20):
                    chunk = todo[i:i + 20]
                    r = RI.fix_apply_many(uid, [c["folder"] for c in chunk],
                                          with_fans=False)
                    written += r.get("fixed") or 0
                    bad = [x for x in r.get("items") or [] if not x["ok"]]
                    _log(f"   写回 {r.get('fixed',0):,} 条 / {len(chunk)} 场"
                         + (f"，失败 {len(bad)} 场（{bad[0]['note'][:40]}）" if bad else ""))
        tail = (f"合计：占位 {mark_all:,} | 可补 {fix_all:,} | 待写 {sess_all} 场"
                f" | 实写 {written:,} 条 | {time.time()-t0:.0f}s"
                + ("" if args.apply else "（预演，加 --apply 才写）"))
        _log(tail)
        if written:
            _log("提示：站点索引会在下次增量索引时更新，也可以手动跑 build_index.py --incremental")
        return 0
    finally:
        _unlock()


if __name__ == "__main__":
    raise SystemExit(main())
