#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""去掉某场里的「完全重复」事件（同一毫秒 + 同类型 + 同 uid + 同内容）。

为什么需要它：断流重连会让历史弹幕被重复补拉，同一毫秒、同一用户、同一内容的行
会堆好几条。以前网页上有「删除单条弹幕」（写墓碑清单），但那是按内容指纹删的，
两条一模一样的共用一个指纹，删一条等于两条全没；而且墓碑只在查询时过滤，
数据还留着。2026-12-09 删掉墓碑后，处理重复只有这一条路：
**把重复行真的去掉**（重写该场 parquet / jsonl.gz + 索引），同一指纹只留一条。

用法
    python dedupe_session.py --live-id <live_id>            # 预演，列出重复情况
    python dedupe_session.py --live-id <live_id> --apply    # 真的去重
    python dedupe_session.py --channel <uid> --apply        # 整个主播批量去重
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lib.paths import DATA, STATE_DB          # noqa: E402
import archive_recorder as AR                 # noqa: E402


def key_of(r: dict) -> tuple:
    return (int(r.get("ts") or 0), int(r.get("type") or 0),
            int(r.get("uid") or 0), (r.get("message") or "").strip())


def load_rows(folder: str, prefer_raw: bool = True) -> list[dict]:
    """prefer_raw=True 时优先读 records.extra.jsonl（未压缩原件）。

    它是去重前的原始快照，write_new_format 从不改写它 —— 所以规则改错了还能重来。
    """
    gz = os.path.join(folder, "records.extra.jsonl.gz")
    jl = os.path.join(folder, "records.extra.jsonl")
    rows: list[dict] = []
    if prefer_raw and os.path.exists(jl) and os.path.getsize(jl) > 0:
        with open(jl, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    rows.append(json.loads(line))
        if rows:
            return rows
    if os.path.exists(gz):
        with gzip.open(gz, "rt", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    rows.append(json.loads(line))
    elif os.path.exists(jl):
        with open(jl, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    rows.append(json.loads(line))
    return rows


def dedupe(rows: list[dict], max_pairs: int = 10) -> tuple[list[dict], dict]:
    """只去掉**开头那一段**成对的重复弹幕（历史弹幕被写两遍的特征）。

    断流重连时「先写一次历史弹幕」，于是会话最前面会出现
    [A,A,B,B,C,C,...] 这样的连续成对结构（详见 2026-12-07 复盘）。

    规则刻意收得很窄：
      · 只从第 0 行开始，遇到第一处不是成对的地方立刻停止 —— 后面的内容一律不动
      · 只看弹幕（type=0）；礼物/舰长/SC/进场完全不碰
        （ts 只到秒，同一秒连送 3 个同样的礼物是正常的，合并就是删真钱）
      · 最多去掉 max_pairs 对，防止把某段真的连续重复内容误删
    """
    rows = sorted(rows, key=lambda r: (int(r.get("seq") or 0), int(r.get("ts") or 0)))
    out: list[dict] = []
    dup: dict[tuple, int] = {}
    i = 0
    pairs = 0
    while i < len(rows) and pairs < max_pairs:
        a = rows[i]
        if (i + 1 < len(rows) and int(a.get("type") or 0) == 0
                and key_of(a) == key_of(rows[i + 1])):
            out.append(a)                      # 留一条
            dup[key_of(a)] = dup.get(key_of(a), 1) + 1
            i += 2                             # 跳过重复的那条
            pairs += 1
            continue
        break                                  # 开头这段结束了，余下原样保留
    out.extend(rows[i:])
    return out, dup


def process_one(sess: dict, apply: bool) -> tuple[int, int, int]:
    """返回 (原始条数, 去重后条数, 删除条数)。"""
    uid = str(sess["channel_uid"])
    folder = os.path.join(DATA, uid, sess["folder"] or "")
    if not os.path.isdir(folder):
        print(f"  跳过（目录不存在）{sess['folder']}")
        return 0, 0, 0
    rows = load_rows(folder)
    if not rows:
        return 0, 0, 0
    uniq, dup = dedupe(rows)
    gone = len(rows) - len(uniq)
    title = (sess.get("title") or "")[:28]
    if not gone:
        return len(rows), len(uniq), 0
    top = sorted(dup.items(), key=lambda x: -x[1])[:3]
    detail = " ".join(f"{c}×「{(k[3] or '')[:10]}」" for k, c in top)
    print(f"  {title:<30} {len(rows):>6} → {len(uniq):>6}（-{gone}）  最多重复 {detail}")
    if not apply:
        return len(rows), len(uniq), gone

    live_id = sess["live_id"]
    start = int(sess.get("start_ts") or 0)
    stop = int(sess.get("stop_ts") or 0) or max(int(r.get("ts") or 0) for r in uniq)
    paid = round(sum(float(r.get("price") or 0) for r in uniq
                     if int(r.get("type") or 0) in (1, 2, 3)), 2)
    n_dm = sum(1 for r in uniq if int(r.get("type") or 0) == 0)
    ok, info = AR.write_new_format(
        folder, uniq, live_key=AR._live_key(live_id), live_id=live_id,
        channel_uid=int(sess["channel_uid"]), channel_name=sess.get("channel_name") or "",
        title=sess.get("title") or "", start_ts=start, stop_ts=stop,
        total_income=paid, cover_url=sess.get("cover_url") or "")
    if not ok:
        print(f"  ! 写入失败 {title}: {info}")
        return len(rows), len(uniq), 0

    con = sqlite3.connect(STATE_DB, timeout=30)
    con.execute("UPDATE sessions SET records=?, danmakus=?, total_income=? WHERE live_id=?",
                (len(uniq), n_dm, paid, live_id))
    con.commit()
    con.close()
    try:
        AR.queue_reindex(live_id)
    except Exception:
        pass
    return len(rows), len(uniq), gone


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live-id", default="")
    ap.add_argument("--since", default="", help="起始日期 YYYY-MM-DD（按开播时间）")
    ap.add_argument("--until", default="", help="结束日期 YYYY-MM-DD（含当天）")
    ap.add_argument("--channel", type=int, default=0, help="整主播批量")
    ap.add_argument("--limit", type=int, default=0, help="最多处理几场")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()

    con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True, timeout=15)
    con.row_factory = sqlite3.Row
    sql = ("SELECT s.live_id, s.channel_uid, s.title, s.folder, s.start_ts, s.stop_ts, "
           "s.cover_url, s.records, c.name AS channel_name "
           "FROM sessions s LEFT JOIN channels c ON c.uid = s.channel_uid "
           "WHERE s.status='done'")
    args: list = []
    if a.live_id:
        sql += " AND s.live_id=?"
        args.append(a.live_id)
    elif a.since or a.until:
        import datetime as _dt
        _tz = _dt.timezone(_dt.timedelta(hours=8))
        if a.since:
            lo = _dt.datetime.fromisoformat(a.since).replace(tzinfo=_tz)
            sql += " AND s.start_ts >= ?"
            args.append(int(lo.timestamp() * 1000))
        if a.until:
            hi = _dt.datetime.fromisoformat(a.until).replace(tzinfo=_tz) + _dt.timedelta(days=1)
            sql += " AND s.start_ts < ?"
            args.append(int(hi.timestamp() * 1000))
        if a.channel:
            sql += " AND s.channel_uid=?"
            args.append(a.channel)
    elif a.channel:
        sql += " AND s.channel_uid=?"
        args.append(a.channel)
    sql += " ORDER BY s.start_ts DESC"
    if a.limit:
        sql += f" LIMIT {int(a.limit)}"
    rows = con.execute(sql, args).fetchall()
    con.close()
    if not rows:
        print("没有匹配的场次")
        return 1

    print(f"检查 {len(rows)} 场…")
    tot_before = tot_after = tot_gone = 0
    hits = 0
    for r in rows:
        b, af, g = process_one({k: r[k] for k in r.keys()}, a.apply)
        tot_before += b
        tot_after += af
        tot_gone += g
        if g:
            hits += 1
    print(f"\n共 {hits} 场有重复：{tot_before:,} → {tot_after:,} 条（可去掉 {tot_gone:,}）")
    if not a.apply and tot_gone:
        print("预演结束，加 --apply 执行（会重写该场 jsonl.gz + parquet，并排队重索引）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
