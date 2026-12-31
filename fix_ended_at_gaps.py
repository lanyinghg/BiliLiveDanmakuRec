# -*- coding: utf-8 -*-
"""2026-12-31 23:07 用户要求：对「之前收尾的场次」重新判断正确的下播时间。

用户原话：
  「反正这些没判定下播成功的，你都判断一下正确的下播时间」
  「有些是下播了很久的，有些是下播以后很久又开了下一场的，都被你当成没下播过了」

场景（同一 live_key 里塞了多段）：
  A) 下播很久后（几小时后）零星来一两个人打卡 → 应取主体密集段的末条，不看打卡段；
  B) 下播很久后又开了下一场 → 应取「第一场（主体密集段）」的末条作为下播时间（同一 live_key
     其实录了第二场，但只要求下播时间：第一场下播时间 = 主体段末条）。

算法（与 fix_ended_at_today.py 同源，但这里专门处理"有多个密集段"的）：
  1. 只看 type=0 弹幕且 ts >= server_start；
  2. 按 gap > 30 分钟切段；
  3. 剔除「打卡/零星段」：段内 distinct uname <= 1 或条数 < 5；
  4. 在剩下的「有效密集段」里取**第一段**（主体段）的最后一条弹幕 = 正确下播时间；
     （之前 fix_ended_at_today.py 取的是"最后一段"→ 会把第二场/打卡算进去，导致下播时间被拖长）
  5. 只有当 ended_at 比这个时间晚 > 10 分钟才改。

写入：recorder.ended_at / state.db stop_ts / 场次信息.json live.stopDate（与之前脚本一致）。
"""
from __future__ import annotations

import datetime
import json
import os
import sqlite3
import sys
import time
import uuid

ROOT = r"D:\Danmakus"
REC_DB = os.path.join(ROOT, "recorder", "data", "danmakus_local.sqlite3")
STATE_DB = os.path.join(ROOT, "data", "state.db")
DATA_DIR = os.path.join(ROOT, "data")
APPLY = "--apply" in sys.argv
GAP_MS = 30 * 60 * 1000
MIN_SEG = 5
MIN_DISTINCT = 2
GRACE_MS = 10 * 60 * 1000


def fmt(ms: int) -> str:
    return datetime.datetime.fromtimestamp(ms / 1000).strftime("%m-%d %H:%M")


def segs_of(rows):
    if not rows:
        return []
    out, cur = [], [rows[0]]
    for r in rows[1:]:
        if r[0] - cur[-1][0] > GAP_MS:
            out.append(cur); cur = [r]
        else:
            cur.append(r)
    out.append(cur)
    return out


def main() -> int:
    day = int(time.mktime(time.strptime("2026-12-31", "%Y-%m-%d")))
    con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=15)
    # 按「今天收尾」筛而不是「今天开播」：跨天场次（12-30 开播、今天被无互动规则收尾）
    # 也要覆盖（2026-12-31 23:25 发现：1967212929/沐毛Meme 等 12 个都是跨天的，之前漏了）。
    sessions = con.execute(
        "SELECT live_key, room_id, uid, uname, server_start, ended_at, status "
        "FROM sessions WHERE status='closed' AND ended_at >= ? ORDER BY server_start",
        (day * 1000,)).fetchall()
    con.close()
    print("今天 closed 场次:", len(sessions))

    targets = []
    for lk, rid, uid, uname, ss, ended, status in sessions:
        r = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=15)
        rows = r.execute(
            "SELECT ts, uname FROM events WHERE live_key=? AND type=0 AND ts>=? "
            "ORDER BY ts", (lk, int(ss) * 1000)).fetchall()
        r.close()
        if not rows:
            continue
        rows = [(int(x[0]), x[1] or "") for x in rows]
        segs = segs_of(rows)
        valid = [s for s in segs if len(s) >= MIN_SEG and len({x[1] for x in s}) >= MIN_DISTINCT]
        if not valid:
            continue
        first = valid[0]
        stop_ms = first[-1][0]
        if not ended:
            continue
        if int(ended) - stop_ms <= GRACE_MS:
            continue
        # 只有「多个有效段」或「ended 明显晚于主体段」的才处理（避免动正常单段场次）
        is_multi = len(valid) >= 2
        targets.append({
            "live_key": lk, "rid": rid, "uid": uid, "uname": uname,
            "ss": int(ss) * 1000, "ended": int(ended), "new": stop_ms,
            "nseg_valid": len(valid), "nseg_all": len(segs), "multi": is_multi,
            "n": len(rows),
        })
    print("需要按「主体段=第一有效密集段末条」修正的场次:", len(targets))
    for t in targets[:30]:
        print("  %-34s %-10s parts=%d valid=%d n=%d  %s -> %s (差 %d 分) %s" % (
            t["live_key"][:34], t["uname"][:10], t["nseg_all"], t["nseg_valid"], t["n"],
            fmt(t["ended"]), fmt(t["new"]), int((t["ended"] - t["new"]) / 60000),
            "多段" if t["multi"] else ""))
    if not APPLY:
        print("\n（预演；加 --apply 才写入）")
        return 0

    # 1) recorder
    rw = sqlite3.connect(REC_DB, timeout=30)
    for t in targets:
        rw.execute("UPDATE sessions SET ended_at=? WHERE live_key=?", (t["new"], t["live_key"]))
    rw.commit(); rw.close()
    print("→ recorder ended_at 更新 %d 条" % len(targets))

    # 2) state.db + 3) 场次信息.json
    st = sqlite3.connect(STATE_DB, timeout=30)
    n2 = n3 = 0
    for t in targets:
        lid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"recorder-archive:{t['live_key']}"))
        cur = st.execute("UPDATE sessions SET stop_ts=? WHERE live_id=? AND stop_ts>?",
                         (t["new"], lid, t["new"]))
        n2 += cur.rowcount
        row = st.execute("SELECT folder FROM sessions WHERE live_id=?", (lid,)).fetchone()
        if row and row[0]:
            fpath = os.path.join(DATA_DIR, str(t["uid"]), row[0], "场次信息.json")
            if os.path.exists(fpath):
                try:
                    meta = json.load(open(fpath, encoding="utf-8"))
                    meta.setdefault("live", {})["stopDate"] = t["new"]
                    with open(fpath, "w", encoding="utf-8") as f:
                        json.dump(meta, f, ensure_ascii=False, indent=2)
                    n3 += 1
                except Exception as e:
                    print("  ! 写 %s 失败: %s" % (fpath, e))
    st.commit(); st.close()
    print("→ state.db stop_ts 更新 %d 条；场次信息.json stopDate 更新 %d 条" % (n2, n3))
    return 0


if __name__ == "__main__":
    sys.exit(main())
