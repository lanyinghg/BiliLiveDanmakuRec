#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""从归档记录里补出「表情名 → 图」的历史。

为什么要它
  主播会换表情包：同一个名字（`pnq`、`打call`）昨天指向 A 图、今天指向 B 图。
  只存「最新一张」的话，看老弹幕、做两源对照时会拿新图去配老弹幕，图就错了。

  归档里每条带 emoji 的记录（录制端写的 message=名字 + emoji=图床地址）
  本身就是一份「当时这张图是什么」的证据，按时间排一遍就能还原切换点。

用法
    python emoji_history_backfill.py --uid 3546379116874105          # 预演，只打印
    python emoji_history_backfill.py --uid 3546379116874105 --apply  # 写进 learned.json
    python emoji_history_backfill.py --all --apply                   # 所有主播（慢）
    python emoji_history_backfill.py --uid 123 --apply --force        # 覆盖已有的历史
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lib import emoji_map as EM          # noqa: E402
from lib.paths import DATA, STATE_DB     # noqa: E402

MAX_IV = 24          # 每个名字最多留这么多段


def fmt_ms(ms: int, end: bool = False) -> str:
    if not ms:
        return "现在" if end else "最早"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000))


def name_of(msg: str, emoji_url: str) -> str:
    """从记录里抽表情名：优先方括号里的名字，其次裸名字（房间表情那批就长这样）。"""
    m = (msg or "").strip()
    if not m:
        return ""
    if m.startswith("[") and m.endswith("]") and "http" not in m:
        return m.strip("[]").strip()
    if len(m) <= EM.BARE_MAX_LEN and "http" not in m and not m.startswith("["):
        return m
    return ""


def collect(uid: int) -> dict[str, list[tuple[int, str]]]:
    """这个主播所有场次里「名字 → [(ts, url)]」，按 ts 排序。"""
    con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True, timeout=20)
    folders = [r[0] for r in con.execute(
        "select folder from sessions where channel_uid=? and folder is not null and folder<>''",
        (uid,))]
    con.close()
    out: dict[str, list[tuple[int, str]]] = {}
    for f in folders:
        p = os.path.join(DATA, str(uid), f, "records.extra.jsonl.gz")
        if not os.path.exists(p):
            continue
        try:
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                for line in fh:
                    if '"emoji"' not in line:
                        continue
                    try:
                        e = json.loads(line)
                    except Exception:
                        continue
                    if int(e.get("type") or 0) != 0:
                        continue
                    url = EM.norm_url(e.get("emoji") or "")
                    if not url:
                        continue
                    nm = name_of(e.get("message") or "", url)
                    if not nm:
                        continue
                    out.setdefault(nm, []).append((int(e.get("ts") or 0), url))
        except (OSError, EOFError, UnicodeDecodeError):
            continue
    for v in out.values():
        v.sort()
    return out


def build_intervals(hits: list[tuple[int, str]]) -> list[list]:
    """[(ts,url)] → [[from,to,url]]，只在 url 变了的时候切段。"""
    iv: list[list] = []
    for ts, url in hits:
        if not ts:
            continue
        if not iv:
            iv.append([0, 0, url])
            continue
        if iv[-1][2] == url:
            continue
        iv[-1][1] = ts
        iv.append([ts, 0, url])
    if len(iv) > MAX_IV:
        iv = iv[-MAX_IV:]
        iv[0][0] = 0
    return iv


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--uid", type=int, action="append", default=[])
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--force", action="store_true", help="覆盖已有的历史段")
    args = ap.parse_args()

    if args.all:
        con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True, timeout=20)
        uids = [int(r[0]) for r in con.execute(
            "select distinct channel_uid from sessions where folder is not null and folder<>''")]
        con.close()
    else:
        uids = args.uid
    if not uids:
        print("要么 --uid，要么 --all")
        return 2

    learned = EM._read_learned()
    hist = learned.setdefault("history", {})
    rooms_all = learned.setdefault("rooms", {})
    total_new = total_sw = total_seed = 0
    seed_by_uid: dict[str, dict] = {}
    for uid in uids:
        hits = collect(uid)
        if not hits:
            continue
        room = hist.setdefault(str(uid), {})
        learned_room = rooms_all.setdefault(str(uid), {})
        # 顺手把「确认是本房间专属表情」的名字记进 rooms：这样裸名字（记录里
        # message=名字、emoji=图）才会被当成表情渲染，而不是普通弹幕。
        cat = EM.catalog()
        cat_room = ((cat.get("rooms") or {}).get(str(uid)) or {})
        cat_glob = cat.get("global") or {}
        for name, lst in hits.items():
            if not name or not lst:
                continue
            if name not in learned_room:
                learned_room[name] = lst[-1][1]
                total_seed += 1
            # 目录里没有的也补进去（不然裸名字折算不出来、渲染成普通文字）
            if name not in cat_room and name not in cat_glob:
                seed_by_uid.setdefault(str(uid), {})[name] = lst[-1][1]
        changed = []
        for name, lst in hits.items():
            iv = build_intervals(lst)
            if len(iv) < 2 and not args.force:
                continue                     # 没换过图，不用记（最新那张本来就有）
            if room.get(name) and not args.force:
                continue                     # 已有历史，别覆盖（可能是现场学习记的更准）
            room[name] = iv
            changed.append((name, iv))
        if not changed:
            continue
        changed.sort(key=lambda x: -len(x[1]))
        print(f"\nuid {uid}：{len(changed)} 个表情换过图")
        for name, iv in changed[:12]:
            total_sw += len(iv) - 1
            print(f"  {name}")
            for a, b, u in iv:
                print(f"     {fmt_ms(a)} → {fmt_ms(b, end=True)}   {u}")
        total_new += len(changed)

    if not args.apply:
        print(f"\n预演：{total_new} 个表情有历史（{total_sw} 次切换）"
              f"，新登记 {total_seed} 个房间表情名，加 --apply 才写")
        return 0
    if not (total_new or total_seed or seed_by_uid):
        print("没有要写的")
        return 0
    EM._atomic_json(EM.LEARNED, learned)
    if seed_by_uid:
        EM._patch_catalog({}, seed_by_uid)      # 让站点立刻能查到这些房间表情
    patch_n = sum(len(v) for v in seed_by_uid.values())
    print(f"\n已写入 {EM.LEARNED}：{total_new} 个表情 / {total_sw} 次切换"
          f"，新登记 {total_seed} 个房间表情名，补进目录 {patch_n} 条")
    print("站点会按 mtime 自动重载，不用重启")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
