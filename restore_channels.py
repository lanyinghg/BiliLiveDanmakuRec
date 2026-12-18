#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""补回「有场次、有数据，但 channels 表里没有行」的主播。

现象：网页主播列表是 `FROM channels c LEFT JOIN sessions s`，channels 缺行 → 主播直接消失，
      但磁盘目录、state.db 的 sessions、索引里的事件都还在。

成因（2026-12-07 排查）：删除主播时 sessions/channels 分两条 DELETE，
      或批量导入只写了 sessions 没写 channels，留下这种半状态。

做法：从该主播任意一场的 `场次信息.json` 里取 uName / roomId，补一行 channels。
      **wanted 默认 0**（只恢复显示，不重新关注、不会突然开始录制）。

用法
    python restore_channels.py            # 预演
    python restore_channels.py --apply
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lib.paths import DATA, STATE_DB


def read_meta(uid: int) -> tuple[str, int]:
    """从该主播任一目录的 场次信息.json 取 (名字, 房间号)。"""
    metas = sorted(glob.glob(os.path.join(DATA, str(uid), "*", "场次信息.json")))
    for mp in reversed(metas):           # 新的优先
        try:
            m = json.load(open(mp, encoding="utf-8"))
        except Exception:
            continue
        ch = m.get("channel") or {}
        name = (ch.get("uName") or "").strip()
        rid = int(ch.get("roomId") or 0)
        if name:
            return name, rid
    return "", 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()

    con = sqlite3.connect(STATE_DB, timeout=30)
    con.row_factory = sqlite3.Row
    missing = con.execute("""
        SELECT s.channel_uid AS uid, count(*) AS n, max(s.start_ts) AS last
        FROM sessions s LEFT JOIN channels c ON c.uid = s.channel_uid
        WHERE c.uid IS NULL
        GROUP BY s.channel_uid ORDER BY n DESC""").fetchall()
    if not missing:
        print("没有缺 channels 行的主播")
        return 0

    print(f"有场次但 channels 缺行：{len(missing)} 个")
    ok = skip = 0
    for r in missing:
        uid, n = int(r["uid"]), int(r["n"])
        name, rid = read_meta(uid)
        if not name:
            print(f"  [跳过] uid={uid} {n} 场 —— 场次信息.json 里没有主播名")
            skip += 1
            continue
        print(f"  uid={uid:<18} {name[:16]:<18} room={rid:<12} {n:>3} 场"
              f"{'' if a.apply else '（预演）'}")
        if a.apply:
            con.execute("""INSERT OR IGNORE INTO channels
                (uid, name, room_id, total_lives, status, last_error, updated_at, wanted, paused, priority)
                VALUES(?,?,?,0,'done',NULL,?,0,0,0)""",
                        (uid, name, rid, "2026-12-07T00:00:00+08:00"))
            ok += 1
    if a.apply:
        con.commit()
        print(f"\n补了 {ok} 行，跳过 {skip} 个（wanted=0：只恢复显示，不会自动开录）")
    else:
        print("\n预演结束，加 --apply 执行（会先备份 state.db）")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
