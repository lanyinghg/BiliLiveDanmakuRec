#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""回填「uid=0」的弹幕：名单更新后，按名字里的 crc 码重新反查。

回放导入时反查不到的人，会被写成
    uid="0"  user="UID=1a2b3c4d（crc码）"
等 danmakus 的观众名单涨了、或者 bilifansmedal 把粉丝补齐了，
跑一遍这个脚本，就能把那些弹幕的 uid/uname 补成真身。

判定与写回
  · 只处理 uname 匹配 ^UID=([0-9a-f]{8})（crc码）$ 的弹幕（旧的 crc_xxxxxxxx 也认）
  · 用「该主播当前的全部归档观众 + 粉丝牌库」重建字典反查
  · 命中就改 uid/uname；一场里有任何改动，就整场按新格式重写（原子写）
  · 没命中就原样留着，下次名单再涨还能再来一遍

用法
    python replay_fixuid.py                    # 预演：只统计能补多少
    python replay_fixuid.py --apply            # 真写
    python replay_fixuid.py --uid 1298779265   # 只处理一个主播
    python replay_fixuid.py --uid 1298779265 --limit 5 --apply
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import archive_recorder as AR          # noqa: E402
import replay_import_web as R          # noqa: E402
from lib.paths import DATA, STATE_DB   # noqa: E402

MARK_RE = re.compile(r"^(?:UID=([0-9a-fA-F]{8})(?:（crc码）)?|crc_([0-9a-fA-F]{8}))$")


def read_rows(folder: str) -> list[dict]:
    gz = os.path.join(folder, "records.extra.jsonl.gz")
    jl = os.path.join(folder, "records.extra.jsonl")
    if os.path.exists(gz):
        f = gzip.open(gz, "rt", encoding="utf-8")
    elif os.path.exists(jl):
        f = open(jl, encoding="utf-8")
    else:
        return []
    out = []
    with f:
        for line in f:
            if line.strip():
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--uid", type=int, help="只处理这个主播")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--apply", action="store_true", help="真的写回（默认只预演）")
    ap.add_argument("--folder", help="只处理这一个场次目录（调试/单场修复）")
    a = ap.parse_args(argv)

    sql = ("select live_id, channel_uid, folder, title, start_ts, stop_ts, "
           "coalesce(total_income,0), coalesce(cover_url,'') from sessions "
           "where status='done' and folder is not null")
    args: list = []
    if a.uid:
        sql += " and channel_uid=?"
        args.append(a.uid)
    sql += " order by start_ts desc"

    con = sqlite3.connect(STATE_DB, timeout=30)
    rows = con.execute(sql, args).fetchall()
    names = dict(con.execute("select uid, coalesce(name,'') from channels").fetchall())
    con.close()

    if a.folder:
        # 目录形如 .../data/<uid>/<场次>/，uid 从上一层取
        d = os.path.abspath(a.folder)
        try:
            cuid = int(os.path.basename(os.path.dirname(d)))
        except ValueError:
            cuid = int(a.uid or 0)
        rows = [(f"replay:{cuid}:{os.path.basename(d)}", cuid, d, os.path.basename(d),
                 0, 0, 0, "")]
    if a.limit:
        rows = rows[:a.limit]

    print(f"扫描 {len(rows)} 个场次")
    dic_cache: dict[int, dict] = {}
    tot_mark = tot_fix = 0
    touched = 0
    t0 = time.time()

    for i, (live_id, cuid, folder, title, start_ts, stop_ts, income, cover) in enumerate(rows, 1):
        d = folder if os.path.isabs(folder) else os.path.join(DATA, str(cuid), folder)
        if not os.path.isdir(d):
            continue
        recs = read_rows(d)
        if not recs:
            continue
        marks = []
        for r in recs:
            m = MARK_RE.match((r.get("uname") or "").strip())
            if m:
                marks.append((r, int(m.group(1) or m.group(2), 16)))
        if not marks:
            continue

        dic = dic_cache.get(cuid)
        if dic is None:
            dic = R.build_dict(cuid)[0]
            dic_cache[cuid] = dic

        fixed = 0
        for r, crc in marks:
            who = dic.get(crc)
            if who:
                r["uid"], r["uname"] = int(who[0]), who[1] or ""
                fixed += 1
        tot_mark += len(marks)
        tot_fix += fixed
        rate = fixed * 100 // max(len(marks), 1)
        print(f"  [{i}/{len(rows)}] {str(title)[:26]:28s} 标记 {len(marks):5d} 可补 {fixed:5d} ({rate}%)")
        if not fixed:
            continue

        if a.apply:
            paid = round(sum(float(x.get("price") or 0) for x in recs
                             if int(x.get("type") or 0) in (1, 2, 3)), 2)
            ok, info = AR.write_new_format(
                d, recs, live_key=AR._live_key(live_id), live_id=live_id,
                channel_uid=int(cuid), channel_name=names.get(cuid, ""),
                title=title or "", start_ts=int(start_ts or 0),
                stop_ts=int(stop_ts or 0), total_income=paid or income or 0,
                cover_url=cover or "")
            if ok:
                touched += 1
                print(f"      ✓ 已重写（{info}）")
            else:
                print(f"      ! 重写失败：{info}")

    print(f"\n标记弹幕 {tot_mark} 条，可补 {tot_fix} 条"
          f"（{tot_fix * 100 // max(tot_mark, 1)}%），用时 {time.time() - t0:.1f}s")
    if a.apply:
        print(f"重写场次 {touched} 个")
    else:
        print("预演结束，加 --apply 写入")
    return 0


if __name__ == "__main__":
    sys.exit(main())
