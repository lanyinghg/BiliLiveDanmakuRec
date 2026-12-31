# -*- coding: utf-8 -*-
"""快速版：一次性扫描今天收尾 closed 场次，修正 ended_at 为「第一有效密集段末条」。

比 fix_ended_at_gaps.py 快（几秒）：不用逐场次查 events，一次 SQL 取全部 type=0 弹幕内存分组。
"""
import json
import os
import sqlite3
import sys
import time
import uuid
from collections import defaultdict

REC_DB = r"D:\Danmakus\recorder\data\danmakus_local.sqlite3"
STATE_DB = r"D:\Danmakus\data\state.db"
DATA_DIR = r"D:\Danmakus\data"
APPLY = "--apply" in sys.argv
GAP = 30 * 60 * 1000


def segs(rs):
    out, c = [], [rs[0]]
    for r in rs[1:]:
        if r[0] - c[-1][0] > GAP:
            out.append(c); c = [r]
        else:
            c.append(r)
    out.append(c)
    return out


def main():
    con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=60)
    day = int(time.mktime(time.strptime("2026-12-31", "%Y-%m-%d"))) * 1000
    rows = con.execute(
        "SELECT live_key, uname, ended_at, server_start, uid FROM sessions "
        "WHERE status='closed' AND ended_at>=?", (day,)).fetchall()
    keys = {r[0] for r in rows}
    buf = defaultdict(list)
    for lk, ts, un in con.execute("SELECT live_key, ts, uname FROM events WHERE type=0 ORDER BY live_key, ts"):
        if lk in keys:
            buf[lk].append((int(ts), un or ""))
    con.close()

    targets = []
    for lk, uname, et, ss, uid in rows:
        rs = [x for x in buf.get(lk, []) if x[0] >= ss * 1000]
        if not rs:
            continue
        valid = [s for s in segs(rs) if len(s) >= 5 and len({x[1] for x in s}) >= 2]
        if not valid:
            continue
        stop = valid[0][-1][0]
        if et and et - stop > 10 * 60 * 1000:
            targets.append((lk, uname, et, stop, uid))
    print("待修:", len(targets))
    for t in targets[:20]:
        print("  ", t[0][:34], t[1][:12],
              time.strftime("%H:%M", time.localtime(t[2] / 1000)), "->",
              time.strftime("%H:%M", time.localtime(t[3] / 1000)))
    if not APPLY or not targets:
        return 0

    rw = sqlite3.connect(f"file:{REC_DB}?mode=rw", uri=True, timeout=30)
    for lk, _, _, stop, _ in targets:
        rw.execute("UPDATE sessions SET ended_at=? WHERE live_key=?", (stop, lk))
    rw.commit(); rw.close()
    st = sqlite3.connect(f"file:{STATE_DB}?mode=rw", uri=True, timeout=30)
    n2 = n3 = 0
    for lk, _, _, stop, uid in targets:
        lid = str(uuid.uuid5(uuid.NAMESPACE_URL, "recorder-archive:" + lk))
        n2 += st.execute("UPDATE sessions SET stop_ts=? WHERE live_id=? AND stop_ts>?",
                         (stop, lid, stop)).rowcount
        row = st.execute("SELECT folder FROM sessions WHERE live_id=?", (lid,)).fetchone()
        if row and row[0]:
            fp = os.path.join(DATA_DIR, str(uid), row[0], "场次信息.json")
            if os.path.exists(fp):
                try:
                    m = json.load(open(fp, encoding="utf-8"))
                    m.setdefault("live", {})["stopDate"] = stop
                    json.dump(m, open(fp, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
                    n3 += 1
                except Exception as e:
                    print("json fail", fp, e)
    st.commit(); st.close()
    print("→ 更新 recorder %d / state %d / json %d" % (len(targets), n2, n3))
    return 0


if __name__ == "__main__":
    sys.exit(main())
