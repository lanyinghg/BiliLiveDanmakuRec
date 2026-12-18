# -*- coding: utf-8 -*-
"""把「没有名字」的主播补上真名（channels.name 为空 / 是 uid 占位的那种）。

名字从 B站 拿（直播间主播信息 → 用户名片，和网页头像同一个接口）；
拿到就当成一次正常改名写进库里 + 主播信息.json，和网页「改昵称」完全一样。

    python _fill_missing_names.py            # 直接补
    python _fill_missing_names.py --dry      # 只看要补哪些，不写
    python _fill_missing_names.py --limit 5  # 先试 5 个
"""
from __future__ import annotations

import sys
import time

import webapp as W


def main(argv=None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    dry = "--dry" in argv
    limit = 0
    if "--limit" in argv:
        try:
            limit = int(argv[argv.index("--limit") + 1])
        except (IndexError, ValueError):
            limit = 0

    db = W.Db(W.DATA)
    rows = db.con.execute(
        "SELECT uid, COALESCE(name,''), COALESCE(room_id,0) FROM channels").fetchall()
    bad = [(int(r[0]), str(r[1] or ""), int(r[2] or 0)) for r in rows
           if not str(r[1] or "").strip() or str(r[1] or "").strip().isdigit()]
    if limit:
        bad = bad[:limit]
    print(f"没有名字的主播：{len(bad)} 个")
    done = skipped = 0
    for uid, old, room in bad:
        info = W.face_lookup(uid, room)
        nm = str(info.get("uname") or "").strip()
        if not nm or nm.isdigit():
            print(f"  - {uid}: 查不到名字，跳过")
            skipped += 1
            time.sleep(0.8)
            continue
        if dry:
            print(f"  ~ {uid}: {old or '(空)'} → {nm}")
            done += 1
            time.sleep(0.8)
            continue
        try:
            db.set_channel_name(uid, nm, room_id=room)
            print(f"  ✓ {uid}: {old or '(空)'} → {nm}")
            done += 1
        except Exception as e:
            print(f"  ! {uid}: 写入失败 {type(e).__name__}: {e}")
            skipped += 1
        time.sleep(0.8)          # 别把 B站 接口打急了（-352 风控）
    print(f"完成：补了 {done} 个，跳过 {skipped} 个" + ("（--dry 没有写盘）" if dry else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
