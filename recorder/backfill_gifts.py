#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把历史录播（backup 里的 msgpack）中的礼物回填进 gift_records。

数据来源：backup/<uid>/<场次>/原始数据.msgpack.gz → danmakus_backup.decode_full
msgpack 的礼物 payload(kind=3) 已含盲盒字段：
    message / count / price(礼物价值) / mysteryBoxName / mysteryBoxPrice(实付)

写入 danmakus_local/data/danmakus_local.sqlite3 的 gift_records：
    live_key = 备份库的 live_id（archive 场次标识）
    gift_value_coin  = price × 1000 × count
    paid_value_coin  = (mysteryBoxPrice 或 price) × 1000 × count
    is_blind         = 1 if mysteryBoxName 存在
    source           = 'archive'

用法：
    python backfill_gifts.py            # 预演（统计有多少可回填）
    python backfill_gifts.py --apply    # 执行
    python backfill_gifts.py --apply --workers 8
"""
from __future__ import annotations

import argparse
from lib.paths import DATA  # 主数据目录（原 backup/，见 lib/paths.py）
import glob
import json
import os
import sqlite3
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BACKUP = DATA
DB = os.path.join(HERE, "data", "danmakus_local.sqlite3")
sys.path.insert(0, ROOT)
from lib import event as DBB  # noqa: E402


def scan_folder(meta_path: str) -> tuple[str, list[tuple]]:
    """解析一个场次，返回 (live_id, [(ts,uid,uname,gift_id,name,num,gv,pv,is_blind)...])"""
    folder = os.path.dirname(meta_path)
    try:
        meta = json.load(open(meta_path, encoding="utf-8"))
    except Exception:
        return "", []
    live = meta.get("live") or {}
    live_id = live.get("liveId") or ""
    room_id = (meta.get("channel") or {}).get("roomId") or 0
    if not live_id:
        return "", []
    try:
        raw = DBB.read_raw(folder)
        d = DBB.decode_full(raw, include_enter=False)
    except Exception:
        return live_id, []
    rows = []
    for it in d.get("danmakus") or []:
        if it.get("type") != 1:
            continue
        price = float(it.get("price") or 0)
        num = int(it.get("count") or 1)
        blind = it.get("mysteryBoxName") or ""
        paid = it.get("mysteryBoxPrice")
        # msgpack 的 price 已是**总价**（含数量，用 live.totalIncome 校验过差 0.00），
        # 不能再乘 num，否则批量送礼（num 可达 520）金额放大数百倍。
        gv = int(round(price * 1000))
        pv = int(round((float(paid) if paid else price) * 1000))
        rows.append((
            live_id, int(room_id), int(it.get("ts") or 0), int(it.get("uid") or 0),
            it.get("uname") or "", 0, it.get("message") or "", num,
            gv, pv, 1 if blind else 0, "archive",
            time.strftime("%Y-%m-%d %H:%M:%S"),
        ))
    return live_id, rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--workers", type=int, default=max(2, (os.cpu_count() or 4) - 1))
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 个场次（调试）")
    ap.add_argument("--force", action="store_true",
                    help="有场次正在录制也强制跑（会长时间占录制库写锁，可能丢弹幕）")
    a = ap.parse_args(argv)

    # 闸门：录制中写录制库会长时间占写锁，录制端会丢弹幕（2026-12-09 事故）
    from lib import rec_guard
    try:
        rec_guard.assert_idle(DB, force=a.force, action="补回礼物明细")
    except rec_guard.RecordingBusy as e:
        print(e)
        return 1

    metas = glob.glob(os.path.join(BACKUP, "*", "*", "场次信息.json"))
    if a.limit:
        metas = metas[:a.limit]
    print(f"场次总数 {len(metas):,}，进程 {a.workers}")

    con = sqlite3.connect(DB, timeout=60)
    done = con.execute("SELECT count(DISTINCT live_key) FROM gift_records WHERE source='archive'").fetchone()[0]
    print(f"已回填场次 {done:,}（可重复运行，会跳过已处理的 live_key）")
    exist = {r[0] for r in con.execute(
        "SELECT DISTINCT live_key FROM gift_records WHERE source='archive'")} if done else set()

    t0 = time.time()
    total_rows = blind_rows = sess = 0
    batch: list[tuple] = []
    BATCH = 5000

    def flush():
        nonlocal batch
        if batch:
            con.executemany(
                "INSERT INTO gift_records(live_key, room_id, ts, uid, uname, gift_id, gift_name, "
                "num, gift_value_coin, paid_value_coin, is_blind, source, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
            con.commit()
            batch = []

    with ProcessPoolExecutor(max_workers=a.workers) as ex:
        futs = [ex.submit(scan_folder, m) for m in metas]
        for i, fut in enumerate(as_completed(futs), 1):
            try:
                live_id, rows = fut.result()
            except Exception:
                continue
            if not rows or live_id in exist:
                continue
            sess += 1
            total_rows += len(rows)
            blind_rows += sum(1 for r in rows if r[10] == 1)
            if a.apply:
                batch.extend(rows)
                if len(batch) >= BATCH:
                    flush()
            if i % 2000 == 0:
                el = time.time() - t0
                print(f"  [{i}/{len(metas)}] 场次 {sess:,} 礼物 {total_rows:,} 盲盒 {blind_rows:,} "
                      f"耗时 {el:.0f}s", flush=True)
    if a.apply:
        flush()

    print(f"\n{'已写入' if a.apply else '可回填'}：{sess:,} 场 / 礼物 {total_rows:,} 条 / 盲盒 {blind_rows:,} 条")
    if not a.apply:
        print("（预演，未写库。加 --apply 执行）")
    else:
        n = con.execute("SELECT count(*) FROM gift_records WHERE source='archive'").fetchone()[0]
        nb = con.execute("SELECT count(*) FROM gift_records WHERE source='archive' AND is_blind=1").fetchone()[0]
        print(f"表内 archive 记录：{n:,} 条（盲盒 {nb:,}）")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
