#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""僵尸场次巡检：把「DB 里还是 recording、但 B 站说已下播」的场次停掉。

背景
----
monitor.py 运行时，寻播（source=discover）房间的下播判定走
`api.live_status([st["uid"] ...])`；而 `_live` 里没存 uid（已在 2026-12-05
修好，但需重启才生效），导致判定整段被跳过，寻播房间永久停在 recording。

本脚本从**外部**补上这个判定：扫描 -> 确认下播 -> 往 monitor 的指令通道
`data/stop_rooms.jsonl` 追加 `{"room_id": X}`（**不写 uid，避免进寻播黑名单**）。
monitor 的 `_stop_watcher` 2 秒内消费，调 `_stop_room` 正常收尾+触发归档，
**不影响其他正在录的房间**。

用法
----
    python watch_zombies.py              # 跑一次
    python watch_zombies.py --loop 180   # 常驻，每 180 秒一轮
    python watch_zombies.py --dry-run    # 只看不写
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "data", "danmakus_local.sqlite3")
STOP = os.path.join(HERE, "data", "stop_rooms.jsonl")
LOG = os.path.join(HERE, "data", "watch_zombies.log")
MIN_AGE = 180          # 开播不足 3 分钟不判，防误停刚开播的
BATCH = 8              # 每批下发条数（归档子进程别太密）


def log(msg: str) -> None:
    line = "[%s] %s" % (time.strftime("%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def scan(api):
    """返回 (僵尸列表[(room_id, uname)], 在播数, recording 总数)。"""
    import sqlite3
    con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    rows = con.execute(
        "SELECT room_id, uid, uname, server_start FROM sessions "
        "WHERE status='recording'").fetchall()
    con.close()
    if not rows:
        return [], 0, 0

    live_now, _ = api.live_now()
    inlive = {int(x.get("room_id") or 0) for x in live_now}
    rest = [r for r in rows if r[0] not in inlive]
    st = api.live_status([r[1] for r in rest if r[1]]) if rest else {}

    now = time.time()
    zomb = []
    for rid, uid, uname, ss in rest:
        info = st.get(int(uid)) if uid else None
        if not info:
            continue                                    # 查不到不判（保守）
        if int(info.get("live_status") or 0) == 1:
            continue                                    # B 站说在播
        if now - int(ss or 0) < MIN_AGE:
            continue                                    # 刚开播，先放过
        zomb.append((rid, uname))
    return zomb, len(inlive), len(rows)


def one_round(api, dry: bool) -> int:
    zomb, inlive, total = scan(api)
    if not zomb:
        log("recording %d / 在播 %d / 僵尸 0" % (total, inlive))
        return 0
    log("recording %d / 在播 %d / 僵尸 %d: %s"
        % (total, inlive, len(zomb),
           ", ".join("%s(%s)" % (rid, str(u)[:10]) for rid, u in zomb[:6])))
    if dry:
        log("dry-run，不写指令")
        return len(zomb)
    for i in range(0, len(zomb), BATCH):
        batch = zomb[i:i + BATCH]
        with open(STOP, "a", encoding="utf-8") as f:
            for rid, _ in batch:
                f.write(json.dumps({"room_id": rid, "at": int(time.time())},
                                   ensure_ascii=False) + "\n")
        log("  下发 %d 条" % len(batch))
        time.sleep(12)
    return len(zomb)


def acquire_lock() -> bool:
    """单实例：进程活着就别再跑一份。"""
    lock = os.path.join(HERE, "data", "watch_zombies.lock")
    try:
        if os.path.exists(lock):
            with open(lock, encoding="utf-8") as f:
                pid = int(f.read().strip() or 0)
            if pid:
                try:
                    os.kill(pid, 0)          # 探测存活
                    return False
                except OSError:
                    pass
        with open(lock, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        return True
    except Exception:
        return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", type=int, default=0, metavar="SEC",
                    help="常驻模式，每 SEC 秒一轮；0=只跑一次")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    sys.path.insert(0, HERE)
    from bili_api import BiliApi

    cfg = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))
    api = BiliApi(cookie=cfg.get("cookie", ""), timeout=15)

    if a.loop and not acquire_lock():
        log("已有巡检进程在跑，本进程退出")
        return 0

    if not a.loop:
        one_round(api, a.dry_run)
        return 0

    log("巡检启动：每 %d 秒一轮%s" % (a.loop, "（dry-run）" if a.dry_run else ""))
    try:
        while True:
            try:
                one_round(api, a.dry_run)
            except Exception as e:
                log("本轮出错：%s: %s" % (type(e).__name__, e))
            time.sleep(a.loop)
    except KeyboardInterrupt:
        log("巡检退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
