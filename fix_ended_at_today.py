# -*- coding: utf-8 -*-
"""把今天（2026-12-31）异常连接场次的下播时间改成「最后一条弹幕」的时间。

用户诉求（2026-12-31 22:28）：
  「现在把今天异常连接的直播间，场次信息全部更新一下，下播时间改成最后一条弹幕的时间。
    （如果弹幕密度出现多个密集区间，可能是开了两场。如果冷清很久以后又有一两个人发弹幕，
     可能是主播下播以后来打卡的。）」

算法：
  · 只看当天的「弹幕」（type=0），且 ts >= server_start（排除历史补拉 seed 进来的旧弹幕）；
  · 按 gap > 30 分钟切成若干段；
  · 丢弃「零星打卡段」：段内 distinct uname <= 1 或条数 < 5 的段视为打卡/冷清（用户说的打卡）；
  · 剩下「有效密集段」取**最后一段的最后一条弹幕 ts**作为正确下播时间；
  · 如果最后一个有效段之后还有打卡段，也忽略（取有效段的末条）。
  · 只有当 ended_at 明显晚于这个时间（> 10 分钟）时才修（避免改正常场次）。

更新位置：
  1) recorder/data/danmakus_local.sqlite3  sessions.ended_at（毫秒）
  2) data/state.db  sessions.stop_ts（毫秒，按 live_id 匹配）
  3) data/<uid>/<folder>/场次信息.json 的 live.stopDate（毫秒）
"""
from __future__ import annotations

import datetime
import json
import os
import sqlite3
import sys
import uuid

ROOT = r"D:\Danmakus"
REC_DB = os.path.join(ROOT, "recorder", "data", "danmakus_local.sqlite3")
STATE_DB = os.path.join(ROOT, "data", "state.db")
DATA_DIR = os.path.join(ROOT, "data")
APPLY = "--apply" in sys.argv
GAP_MS = 30 * 60 * 1000      # 30 分钟切段
MIN_SEG = 5                  # 段内最少条数
MIN_DISTINCT = 2             # 段内最少不同人数
GRACE_MS = 10 * 60 * 1000    # ended_at 比正确值晚超过 10 分钟才修


def fmt(ms: int) -> str:
    return datetime.datetime.fromtimestamp(ms / 1000).strftime("%m-%d %H:%M:%S")


def compute_stop(rows: list[tuple[int, str]]) -> tuple[int, str]:
    """rows: [(ts_ms, uname)] 按 ts 升序。返回 (正确下播 ms, 说明)。"""
    if not rows:
        return 0, "无弹幕"
    segs: list[list[tuple[int, str]]] = []
    cur = [rows[0]]
    for r in rows[1:]:
        if r[0] - cur[-1][0] > GAP_MS:
            segs.append(cur)
            cur = [r]
        else:
            cur.append(r)
    segs.append(cur)
    valid = []
    for s in segs:
        unames = {x[1] for x in s}
        if len(s) >= MIN_SEG and len(unames) >= MIN_DISTINCT:
            valid.append(s)
    if not valid:
        # 没有有效密集段：退回所有弹幕的最后一条
        return rows[-1][0], "无有效密集段→退回全量最后一条"
    last = valid[-1]
    return last[-1][0], "有效密集段 %d 段，末段 %d 条/%d 人 %s~%s" % (
        len(valid), len(last), len({x[1] for x in last}),
        fmt(last[0][0]), fmt(last[-1][0]))


def main() -> int:
    day = time_mktime("2026-12-31")
    con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=15)
    sessions = con.execute(
        "SELECT live_key, room_id, uid, uname, server_start, ended_at, status "
        "FROM sessions WHERE server_start >= ? AND status='closed' ORDER BY server_start",
        (day,)).fetchall()
    con.close()
    print("今天 closed 场次:", len(sessions))

    targets = []
    for lk, rid, uid, uname, ss, ended, status in sessions:
        rec = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=15)
        rows = rec.execute(
            "SELECT ts, uname FROM events WHERE live_key=? AND type=0 AND ts>=? "
            "ORDER BY ts", (lk, int(ss) * 1000)).fetchall()
        rec.close()
        if not rows:
            continue
        stop_ms, why = compute_stop([(int(r[0]), r[1] or "") for r in rows])
        if ended and (int(ended) - stop_ms) > GRACE_MS:
            targets.append({
                "live_key": lk, "rid": rid, "uid": uid, "uname": uname,
                "server_start": int(ss) * 1000, "ended_at": int(ended),
                "new_stop": stop_ms, "why": why, "n": len(rows),
            })
    print("需要修正的场次:", len(targets))
    for t in targets[:15]:
        print("  %s %s n=%d  %s -> %s (差 %d 分钟) %s" % (
            t["live_key"][:30], t["uname"][:10], t["n"],
            fmt(t["ended_at"]), fmt(t["new_stop"]),
            int((t["ended_at"] - t["new_stop"]) / 60000), t["why"][:60]))
    if not APPLY:
        print("\n（预演；加 --apply 才写入）")
        return 0

    # 1) recorder db
    rw = sqlite3.connect(REC_DB, timeout=30)
    for t in targets:
        rw.execute("UPDATE sessions SET ended_at=? WHERE live_key=?",
                   (t["new_stop"], t["live_key"]))
    rw.commit()
    rw.close()
    print("→ recorder ended_at 更新 %d 条" % len(targets))

    # 2) state.db
    st = sqlite3.connect(STATE_DB, timeout=30)
    n2 = 0
    for t in targets:
        lid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"recorder-archive:{t['live_key']}"))
        cur = st.execute("UPDATE sessions SET stop_ts=? WHERE live_id=? AND stop_ts>?",
                         (t["new_stop"], lid, t["new_stop"]))
        n2 += cur.rowcount
    st.commit()
    st.close()
    print("→ state.db stop_ts 更新 %d 条" % n2)

    # 3) 场次信息.json（按 uid 目录 + liveId 找）
    n3 = 0
    for t in targets:
        uid_dir = os.path.join(DATA_DIR, str(t["uid"]))
        if not os.path.isdir(uid_dir):
            continue
        # 从 state.db 找 folder 名
        st2 = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True, timeout=15)
        lid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"recorder-archive:{t['live_key']}"))
        row = st2.execute("SELECT folder FROM sessions WHERE live_id=?", (lid,)).fetchone()
        st2.close()
        if not row or not row[0]:
            continue
        fpath = os.path.join(uid_dir, row[0], "场次信息.json")
        if not os.path.exists(fpath):
            continue
        try:
            meta = json.load(open(fpath, encoding="utf-8"))
            live = meta.setdefault("live", {})
            live["stopDate"] = t["new_stop"]
            with open(fpath, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
            n3 += 1
        except Exception as e:
            print("  ! 写 %s 失败: %s" % (fpath, e))
    print("→ 场次信息.json stopDate 更新 %d 条" % n3)
    return 0


def time_mktime(s: str) -> int:
    import time as _t
    return int(_t.mktime(_t.strptime(s, "%Y-%m-%d")))


if __name__ == "__main__":
    sys.exit(main())
