#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""重拉回放，修正归档里写坏的 crc 占位弹幕的 uid。

背景
  · 回放导入时按 B 站 XML 第 7 位的 crc32 反查 uid，查不到就写
    `uid=0, uname="UID=xxxxxxxx（crc码）"`，等名单涨了再补。
  · 但早期那批记录的「码」并不是发送者 uid 的 crc32（同一个码对应几十上百个
    不同的人），字典涨多少都补不回来 —— `crc32 回填` 对它们恒为 0。
  · 所以只能重拉一次回放：现在的抓取逻辑拿到的 crc 是对的，用它把每条弹幕的
    uid 反查出来，再按「同一句话 + 时间最接近」对齐回归档里的占位行。

做什么
  1. 对每个有占位的场次，找出它对应的回放（标题整点 + ±90 分钟认场）
  2. 拉回放弹幕（按 cid 落盘缓存，重跑不重复下载）
  3. 用当前字典把 crc 反查成 uid，得到 (文本 → [(ts, uid, uname)])
  4. 占位行按文本找候选、取时间最近且未被占用的一条写回 uid/uname
  5. 一场有改动就整场原子重写（records.extra.jsonl.gz + events.parquet）

用法
    python fix_replay_uid.py                      # 预演，只统计
    python fix_replay_uid.py --uid 1298779265     # 只处理一个主播
    python fix_replay_uid.py --apply              # 真写
    python fix_replay_uid.py --apply --limit 5    # 先拿 5 场试试
    python fix_replay_uid.py --tol 8000           # 放宽对齐窗口（毫秒）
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
import replay_import_web as RI         # noqa: E402

MARK_RE = re.compile(r"^(?:UID=([0-9a-fA-F]{8})(?:（crc码）)?|crc_([0-9a-fA-F]{8}))$")
CACHE = os.path.join(HERE, "data", "_replay_import", "dmcache")
_orig_dm_xml = RI.dm_xml          # 打补丁前留一份，否则缓存函数会自己调自己


# ───────────────────────── 弹幕抓取（带磁盘缓存） ─────────────────────────

def _cached_dm_xml(cid: int) -> str:
    os.makedirs(CACHE, exist_ok=True)
    p = os.path.join(CACHE, f"{cid}.xml.gz")
    if os.path.exists(p):
        with gzip.open(p, "rt", encoding="utf-8") as f:
            return f.read()
    x = _orig_dm_xml(cid)
    if x and "<d " in x:
        tmp = p + ".part"
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            f.write(x)
        os.replace(tmp, p)
    return x


# ───────────────────────── 对齐 ─────────────────────────

def _fresh_index(rows):
    """collect 的结果 → 文本 → [(ts, uid, uname)]，只留反查成功的。"""
    idx: dict[str, list[tuple[int, int, str]]] = {}
    for ts, uid, uname, msg, _crc in rows:
        if uid:
            idx.setdefault(msg, []).append((int(ts), int(uid), uname or ""))
    for v in idx.values():
        v.sort()
    return idx


def _nearest(lst, ts, used, tol):
    """同文本候选里挑时间最近、没被用过的一条。"""
    best, bd = -1, tol + 1
    for j, (t, _u, _n) in enumerate(lst):
        if used[j]:
            continue
        d = abs(t - ts)
        if d < bd:
            best, bd = j, d
        elif t > ts + tol and d > bd:
            break
    return best


def fix_one(uid: int, sess: dict, replays: list[dict], dic: dict, tol: int):
    """修一场：返回 (改了几条, 详情)。不改数据，调用方决定要不要写。"""
    d = os.path.join(HERE, "data", str(uid), sess["folder"])
    recs = RI.read_folder_rows(d)
    if not recs:
        return 0, {"skip": "没有 records 文件"}, None
    marks = []
    for r in recs:
        m = MARK_RE.match((r.get("uname") or "").strip())
        if m:
            marks.append((r, (m.group(1) or m.group(2)).lower()))
    if not marks:
        return 0, {"skip": "没有占位行"}, None

    # 这场可能对上多条回放（同晚多个整点会吸附到同一场），都试一遍取命中多的
    best = None
    for v in replays:
        try:
            got = RI.collect(v, int(sess["start"]) // 1000, dic, "")   # list_sessions 给的是毫秒
        except Exception as e:                       # 单条回放拉失败就换下一条
            print(f"      ! {v['bvid']} 拉取失败 {type(e).__name__}: {e}")
            continue
        idx = _fresh_index(got["rows"])
        used: dict[str, list[bool]] = {k: [False] * len(x) for k, x in idx.items()}
        pairs = []
        for r, _code in marks:
            msg = (r.get("message") or "").strip()
            lst = idx.get(msg)
            if not lst:
                continue
            j = _nearest(lst, int(r.get("ts") or 0), used[msg], tol)
            if j >= 0:
                used[msg][j] = True
                pairs.append((r, lst[j]))
        if not best or len(pairs) > len(best[1]):
            best = (v, pairs, idx)

    if not best:
        return 0, {"skip": "没有可用回放"}, None
    v, pairs, _idx = best
    detail = {"bvid": v["bvid"], "title": (v.get("title") or "")[:40],
              "mark": len(marks), "fix": len(pairs), "replay_rows": None}
    if not pairs:
        return 0, detail, None

    for r, (ts, u, un) in pairs:
        r["ts"] = int(ts)                 # 顺手把时间也校正成回放的原值
        r["uid"] = int(u)
        r["uname"] = un or ""
    code_of = {id(r): c for r, c in marks}
    detail["samples"] = [{"code": code_of.get(id(r), ""), "uid": int(u),
                          "uname": un, "msg": (r.get("message") or "")[:24]}
                         for r, (_ts, u, un) in pairs[:8]]
    return len(pairs), detail, recs


def write_back(uid: int, sess: dict, recs: list[dict], fixed: int) -> tuple[bool, str]:
    d = os.path.join(HERE, "data", str(uid), sess["folder"])
    paid = round(sum(float(x.get("price") or 0) for x in recs
                     if int(x.get("type") or 0) in (1, 2, 3)), 2)
    return AR.write_new_format(
        d, recs, live_key=AR._live_key(sess["live_id"]), live_id=sess["live_id"],
        channel_uid=int(uid), channel_name=sess.get("name") or "",
        title=sess.get("title") or "", start_ts=int(sess["start"] or 0),
        stop_ts=int(sess["stop"] or 0),
        total_income=paid or sess.get("income") or 0, cover_url=sess.get("cover") or "")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--uid", type=int, default=0, help="只处理一个主播（默认：所有有占位的主播）")
    ap.add_argument("--apply", action="store_true", help="真写库（默认只预演）")
    ap.add_argument("--limit", type=int, default=0, help="最多处理几场（试水用）")
    ap.add_argument("--tol", type=int, default=5000, help="对齐时间窗（毫秒），默认 5000")
    ap.add_argument("--min-fix", type=int, default=1, help="低于这个补回率就不写（百分比）")
    ap.add_argument("--only", default="", help="只处理目录名含这个串的场次（试跑用）")
    args = ap.parse_args()

    RI.dm_xml = _cached_dm_xml          # 让 collect 用缓存版本

    con = sqlite3.connect(RI.STATE_DB, timeout=30)
    if args.uid:
        uids = [args.uid]
    else:
        uids = [r[0] for r in con.execute(
            "select distinct channel_uid from sessions where folder is not null and folder<>''")]
    con.close()

    grand = {"mark": 0, "fix": 0, "sessions": 0, "written": 0, "skipped": 0}
    for uid in uids:
        t0 = time.time()
        scan = RI.fix_scan_all(uid, with_fans=False)
        todo = [s for s in scan["sessions"] if s["mark"] > 0 and s["fix"] == 0]
        if args.only:
            todo = [s for s in todo if args.only in s["folder"]]
        if not todo:
            continue
        dic, _st = RI.build_dict(uid, with_fans=False)
        sessions = {s["folder"]: s for s in RI.list_sessions(uid)}
        con = sqlite3.connect(RI.STATE_DB, timeout=30)
        name = (con.execute("select coalesce(name,'') from channels where uid=?", (uid,)).fetchone() or [""])[0]
        con.close()
        for s in sessions.values():
            s["name"] = name
        # 回放 → 场次：拿标题整点去吸附
        reps = RI.list_replays(uid)
        starts = RI.session_starts(uid)
        by_folder: dict[str, list[dict]] = {}
        for v in reps:
            _st, fd, _ms = RI.suggest_start(v["title"], starts)
            if fd:
                by_folder.setdefault(fd, []).append(v)

        print(f"\n== uid {uid} {name or ''} | 待修 {len(todo)} 场 | 回放 {len(reps)} 条 "
              f"| 字典 {len(dic):,}")
        n = 0
        for item in todo:
            if args.limit and n >= args.limit:
                break
            n += 1
            folder = item["folder"]
            sess = sessions.get(folder)
            if not sess:
                continue
            cands = by_folder.get(folder) or []
            if not cands:
                print(f"  - {folder[:46]}  ✗ 找不到对应回放")
                grand["skipped"] += 1
                continue
            try:
                fixed, detail, recs = fix_one(uid, sess, cands, dic, args.tol)
            except Exception as e:
                import traceback
                traceback.print_exc()
                print(f"  - {folder[:46]}  ✗ {type(e).__name__}: {e}")
                grand["skipped"] += 1
                continue
            mark = detail.get("mark", item["mark"])
            rate = fixed * 100.0 / max(mark, 1)
            tag = "可写" if (fixed and rate >= args.min_fix) else "跳过"
            print(f"  - {folder[:46]}  占位 {mark:5d} → 补回 {fixed:5d} ({rate:5.1f}%) "
                  f"{'' if 'bvid' not in detail else detail['bvid']}  {tag}")
            if detail.get("samples"):
                for sp in detail["samples"][:3]:
                    print(f"        {sp['code']} → {sp['uid']} {sp['uname']}  「{sp['msg']}」")
            grand["mark"] += mark
            grand["fix"] += fixed
            grand["sessions"] += 1
            if args.apply and fixed and rate >= args.min_fix:
                ok, info = write_back(uid, sess, recs, fixed)
                grand["written"] += 1 if ok else 0
                print(f"        写回{'成功' if ok else '失败：' + str(info)}")
        print(f"  用时 {time.time() - t0:.0f}s")

    print("\n合计：场次 %d | 占位 %d | 补回 %d (%s) | 写回 %d | 跳过 %d" % (
        grand["sessions"], grand["mark"], grand["fix"],
        "预演" if not args.apply else "已写", grand["written"], grand["skipped"]))
    if grand["written"]:
        print("索引请跑：python build_index.py --incremental")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
