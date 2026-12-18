# -*- coding: utf-8 -*-
"""把「跨天被并成一场」的场次按互动密度切开；空壳场次时长改 0。

背景（2026-12-08 审计）：录制器/站点会话长时间没收到「下播」事件，第二天开播继续往
同一个目录写，于是 state.db 里出现 24~66 小时的「一场」，实际是 2~3 场直播。

判定与切法：
1. 事件按时间排序，**相邻两条间隔 > 2 小时**就是一个断点；
2. 断点切出的块里，**≥ 20 条**的才算一场（主播真的播了），**< 20 条的是「零星消息」**
   —— 不单独成场，折进时间上最近的那一场（数据保留，但不影响场次时间窗）；
3. 整场事件不足 20 条（只有个位数）→ 不切，只把 stop 压到「最后一条事件」。

场次时间窗取「核心块的首末事件」，零星消息不参与，避免又把窗口拉长。

用法：
    python _split_long_sessions.py            # 预演
    python _split_long_sessions.py --apply    # 执行
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
import uuid as _uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lib import import_pack as IP                     # noqa: E402
import archive_recorder as AR                         # noqa: E402

from lib.paths import DATA as BACKUP        # 主数据目录 data/（2026-12-08 由 backup/ 改名）
GAP_MS = 2 * 3600 * 1000          # 断点：超过 2 小时没有互动
MIN_BLOCK = 20                    # 一段至少这么多条才算一场
SPAN_MS = 24 * 3600 * 1000        # 只处理时长 > 24h 的
SAVE = os.path.join(BACKUP, "_backups",
                    "split_long_" + time.strftime("%Y%m%d_%H%M%S"))


def T(ms) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(int(ms) / 1000)) if ms else "-"


def load_targets(con) -> list[dict]:
    rows = con.execute(
        "SELECT channel_uid, live_key, live_id, title, start_ts, stop_ts, records, "
        "coalesce(folder,''), coalesce(cover_url,''), coalesce(watch_count,0), "
        "coalesce(max_online,0) FROM sessions "
        "WHERE coalesce(stop_ts,0)-coalesce(start_ts,0) > ? ORDER BY stop_ts-start_ts DESC",
        (SPAN_MS,)).fetchall()
    names = dict(con.execute("SELECT uid, name FROM channels").fetchall())
    out = []
    for uid, lk, lid, title, st, sp, rec, folder, cover, wc, mo in rows:
        out.append({"uid": int(uid), "live_key": int(lk or 0), "live_id": lid,
                    "title": title or "", "start": int(st or 0), "stop": int(sp or 0),
                    "records": int(rec or 0), "folder": folder, "cover_url": cover or "",
                    "watch": int(wc or 0), "max_online": int(mo or 0),
                    "channel_name": names.get(int(uid), "") or ""})
    return out


def has_data(folder: str) -> bool:
    for name in ("events.parquet", "records.extra.jsonl.gz", "records.extra.jsonl",
                 "原始数据.msgpack", "原始数据.msgpack.gz", "原始数据.msgpack.xz"):
        if os.path.exists(os.path.join(folder, name)):
            return True
    return False


def cut(rows: list[dict], orig_start: int = 0) -> list[dict]:
    """按互动密度切成几段。返回 [{win_start, win_end, rows}]（按时间升序）。

    只有一段时返回单元素列表 —— 表示「没切，但窗口要收紧」。
    """
    rows = sorted(rows, key=lambda r: int(r["ts"]))
    if not rows:
        return []
    blocks: list[list[dict]] = [[rows[0]]]
    for a, b in zip(rows, rows[1:]):
        if int(b["ts"]) - int(a["ts"]) > GAP_MS:
            blocks.append([])
        blocks[-1].append(b)

    cores = [b for b in blocks if len(b) >= MIN_BLOCK]
    if not cores:
        # 整场只有个位数事件（录制器开着但基本没互动）：数据留着，时长归零，
        # 否则会显示成「几十小时、3 条弹幕」这种没法看的东西
        at = int(orig_start or rows[0]["ts"])
        return [{"win_start": at, "win_end": at, "rows": rows}]

    segs = [{"win_start": int(c[0]["ts"]), "win_end": int(c[-1]["ts"]), "rows": list(c)}
            for c in cores]

    def dist(blk: list[dict], seg: dict) -> int:
        s, e = int(blk[0]["ts"]), int(blk[-1]["ts"])
        if e < seg["win_start"]:
            return seg["win_start"] - e
        if s > seg["win_end"]:
            return s - seg["win_end"]
        return 0

    for blk in blocks:
        if len(blk) >= MIN_BLOCK:
            continue
        near = min(segs, key=lambda s: dist(blk, s))
        near["rows"] += blk                       # 零星消息折进最近的一场（保留数据）
    for s in segs:
        s["rows"].sort(key=lambda r: int(r["ts"]))
    return segs


def make_live_id(uid: int, room: int, start: int, old_lid: str, used: set) -> str:
    if room:
        lid = str(_uuid.uuid5(_uuid.NAMESPACE_URL, f"recorder:{int(room)}:{int(start)}"))
    else:
        lid = str(_uuid.uuid5(_uuid.NAMESPACE_URL, f"split:{old_lid}:{int(start)}"))
    if lid in used:
        lid = str(_uuid.uuid5(_uuid.NAMESPACE_URL, f"split:{old_lid}:{int(start)}:b"))
    used.add(lid)
    return lid


def folder_for(root: str, uid: int, start: int, title: str) -> str:
    base = time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(start / 1000))
    name = f"{base} {IP._safe_name(title)}" if title else base
    cand, n = name, 2
    while os.path.exists(os.path.join(root, str(uid), cand)):
        cand = f"{name} ({n})"
        n += 1
    return cand


def write_seg(con, s: dict, seg: dict, *, head: bool, room: int, used_lids: set,
              apply: bool) -> dict:
    rows = seg["rows"]
    dan = sum(1 for r in rows if int(r.get("type") or 0) == 0)
    income = round(sum(float(r.get("price") or 0) for r in rows
                       if int(r.get("type") or 0) in (1, 2, 3)), 2)
    start, stop = seg["win_start"], seg["win_end"]
    if head:
        lk, lid = s["live_key"], s["live_id"]
        folder = s["folder"]
    else:
        lid = make_live_id(s["uid"], room, start, s["live_id"], used_lids)
        lk = 0
        folder = folder_for(BACKUP, s["uid"], start, s["title"])
    info = {"folder": folder, "live_id": lid, "start": start, "stop": stop,
            "records": len(rows), "dan": dan, "income": income}
    if not apply:
        return info

    d = os.path.join(BACKUP, str(s["uid"]), folder)
    os.makedirs(d, exist_ok=True)
    ok, msg = AR.write_new_format(
        d, rows, live_key=lk, live_id=lid, channel_uid=s["uid"],
        channel_name=s["channel_name"], title=s["title"],
        start_ts=start, stop_ts=stop, total_income=income,
        cover_url=s["cover_url"], watch_count=s["watch"],
        max_online=s["max_online"])
    if not ok:
        return {"error": msg, **info}

    # 场次信息.json：沿用原文件，改时间与统计
    src_meta = os.path.join(BACKUP, str(s["uid"]), s["folder"], IP.META_NAME)
    meta = {}
    if head and os.path.exists(src_meta):
        try:
            meta = json.load(open(src_meta, encoding="utf-8"))
        except Exception:
            meta = {}
    elif os.path.exists(src_meta):
        try:
            meta = json.load(open(src_meta, encoding="utf-8"))
        except Exception:
            meta = {}
    meta = dict(meta)
    live = dict(meta.get("live") or {})
    live.update({"liveId": lid, "title": s["title"], "startDate": start, "stopDate": stop,
                 "danmakusCount": dan, "totalIncome": income})
    meta["live"] = live
    meta["channel"] = meta.get("channel") or {"uId": s["uid"],
                                              "uName": s["channel_name"],
                                              "roomId": room or s["uid"]}
    meta["stats"] = {"records": len(rows), "danmaku": dan,
                     "enter": sum(1 for r in rows if int(r.get("type") or 0) == 4),
                     "paidTotal": income}
    meta["source"] = meta.get("source") or "split"
    if not head:
        meta["splitFrom"] = s["folder"]
    with open(os.path.join(d, IP.META_NAME), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    # 封面：同一主播同一场次体系，直接复制
    cov = os.path.join(BACKUP, str(s["uid"]), s["folder"], IP.COVER_NAME)
    if os.path.exists(cov):
        try:
            shutil.copyfile(cov, os.path.join(d, IP.COVER_NAME))
        except Exception:
            pass

    lk = IP._register(con, {"live_id": lid, "channel_uid": s["uid"],
                            "channel_name": s["channel_name"], "title": s["title"],
                            "start_ts": start, "stop_ts": stop, "danmakus": dan,
                            "total_income": income, "room_id": room or s["uid"],
                            "watch_count": s["watch"], "max_online": s["max_online"],
                            "cover_url": s["cover_url"], "live_key": lk},
                      folder, len(rows))
    info["live_key"] = lk
    return info



def backup_dir(s: dict) -> None:
    """改写前把原目录整份留底（只留被改写的那几个，几 MB 而已）。"""
    src = os.path.join(BACKUP, str(s["uid"]), s["folder"])
    if not os.path.isdir(src):
        return
    dst = os.path.join(SAVE, str(s["uid"]), s["folder"])
    if os.path.exists(dst):
        return
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copytree(src, dst)
    except Exception as e:
        print("   ! 备份失败", s["folder"], e)


def sync_head_name(con, s: dict, start: int, apply: bool) -> str:
    """把「头场」目录名里的时间对齐到新的开播时间（目录名就是开场时间的展示位）。"""
    want = time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(start / 1000))
    if s["title"]:
        want = f"{want} {IP._safe_name(s['title'])}"
    old = s["folder"]
    if old == want:
        return old
    src = os.path.join(BACKUP, str(s["uid"]), old)
    dst = os.path.join(BACKUP, str(s["uid"]), want)
    if os.path.exists(dst):
        return old                        # 已有同名目录，别覆盖
    if not apply or not os.path.isdir(src):
        return old
    try:
        os.replace(src, dst)
    except OSError as e:
        print("   ! 目录改名失败", old, e)
        return old
    con.execute("UPDATE sessions SET folder=? WHERE live_id=?", (want, s["live_id"]))
    con.commit()
    s["folder"] = want
    return want



def backup_dir(s: dict) -> None:
    """改写前把原目录整份留底（只留被改写的那几个，几 MB 而已）。"""
    src = os.path.join(BACKUP, str(s["uid"]), s["folder"])
    if not os.path.isdir(src):
        return
    dst = os.path.join(SAVE, str(s["uid"]), s["folder"])
    if os.path.exists(dst):
        return
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copytree(src, dst)
    except Exception as e:
        print("   ! 备份失败", s["folder"], e)


def sync_head_name(con, s: dict, start: int, apply: bool) -> str:
    """把「头场」目录名里的时间对齐到新的开播时间（目录名就是开场时间的展示位）。"""
    want = time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(start / 1000))
    if s["title"]:
        want = f"{want} {IP._safe_name(s['title'])}"
    old = s["folder"]
    if old == want:
        return old
    src = os.path.join(BACKUP, str(s["uid"]), old)
    dst = os.path.join(BACKUP, str(s["uid"]), want)
    if os.path.exists(dst):
        return old                        # 已有同名目录，别覆盖
    if not apply or not os.path.isdir(src):
        return old
    try:
        os.replace(src, dst)
    except OSError as e:
        print("   ! 目录改名失败", old, e)
        return old
    con.execute("UPDATE sessions SET folder=? WHERE live_id=?", (want, s["live_id"]))
    con.commit()
    s["folder"] = want
    return want


def main(argv=None) -> int:
    global BACKUP, SAVE
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--root", default=BACKUP)
    a = ap.parse_args(argv)
    BACKUP = os.path.abspath(a.root)
    SAVE = os.path.join(BACKUP, "_backups",
                        "split_long_" + time.strftime("%Y%m%d_%H%M%S"))

    con = sqlite3.connect(os.path.join(BACKUP, "state.db"), timeout=30)
    rooms = {int(u): int(r or 0) for u, r in
             con.execute("SELECT uid, coalesce(room_id,0) FROM channels")}
    targets = load_targets(con)
    print(f"时长 >24h 的场次 {len(targets)} 条\n")

    split_plan, clamp_plan, empty_plan, unreadable = [], [], [], []
    for s in targets:
        d = os.path.join(BACKUP, str(s["uid"]), s["folder"])
        has = bool(s["folder"]) and os.path.isdir(d) and has_data(d)
        rows = IP._read_existing(d) if has else []
        if not has:
            empty_plan.append(s)                 # 真的一个数据文件都没有：空壳
            continue
        if not rows:
            unreadable.append(s)                 # 有数据文件但读不出来：别动它
            continue
        segs = cut(rows, s["start"])
        if len(segs) == 1:
            g0 = segs[0]
            if (abs(s["stop"] - g0["win_end"]) <= 60 * 1000
                    and abs(s["start"] - g0["win_start"]) <= 60 * 1000):
                continue                         # 时长本来就对，不用动
            clamp_plan.append({**s, "seg": segs[0], "n": len(rows)})
        else:
            split_plan.append({**s, "segs": segs, "n": len(rows)})

    print("== 要切开的（互动集中在几段时间里）")
    for s in split_plan:
        print(f"  {s['channel_name'][:12]:14s} {s['title'][:22]:24s} "
              f"{T(s['start'])} → {T(s['stop'])}  {s['n']} 条 → {len(s['segs'])} 场")
        for g in s["segs"]:
            print(f"        {T(g['win_start'])} → {T(g['win_end'])}  {len(g['rows']):5d} 条")
    print("\n== 只收紧结束时间的（事件太少，切不动）")
    for s in clamp_plan:
        print(f"  {s['channel_name'][:12]:14s} {s['title'][:22]:24s} "
              f"{s['n']} 条 | {T(s['stop'])} → {T(s['seg']['win_end'])}")
    print("\n== 有数据但读不出来（不动）")
    for s in unreadable:
        print(f"  {s['channel_name'][:12]:14s} {s['title'][:22]:24s} {T(s['start'])} → {T(s['stop'])}")
    print("\n== 空壳场次：时长改 0")
    for s in empty_plan:
        print(f"  {s['channel_name'][:12]:14s} {s['title'][:22]:24s} "
              f"{T(s['start'])} → {T(s['stop'])}")

    if not a.apply:
        print("\n（预演，未改动。加 --apply 执行）")
        return 0

    touched, errors = [], []
    # 1) 切
    for s in split_plan:
        used = {s["live_id"]} | {r[0] for r in con.execute("SELECT live_id FROM sessions")}
        room = rooms.get(s["uid"], 0)
        backup_dir(s)
        # 头场的开场时间变了 → 目录名跟着改（目录名＝开播时间）
        sync_head_name(con, s, s["segs"][0]["win_start"], True)
        for i, g in enumerate(s["segs"]):
            r = write_seg(con, s, g, head=(i == 0), room=room, used_lids=used, apply=True)
            if r.get("error"):
                errors.append((s["folder"], r["error"]))
                break
            touched.append(r["live_id"])
        else:
            con.execute("UPDATE channels SET total_lives=(SELECT count(*) FROM sessions "
                        "WHERE channel_uid=? AND status='done') WHERE uid=?",
                        (s["uid"], s["uid"]))
            con.commit()
        # 原目录里若还有多余文件（如旧 records.extra.jsonl），不动

    # 2) 收紧
    for s in clamp_plan:
        g = s["seg"]
        backup_dir(s)
        r = write_seg(con, s, g, head=True, room=rooms.get(s["uid"], 0),
                      used_lids={s["live_id"]}, apply=True)
        if r.get("error"):
            errors.append((s["folder"], r["error"]))
        else:
            touched.append(r["live_id"])

    # 3) 空壳：stop = start
    for s in empty_plan:
        d = os.path.join(BACKUP, str(s["uid"]), s["folder"])
        con.execute("UPDATE sessions SET stop_ts=?, updated_at=? WHERE live_key=?",
                    (s["start"], time.strftime("%Y-%m-%dT%H:%M:%S"), s["live_key"]))
        p = os.path.join(d, IP.META_NAME)
        if os.path.exists(p):
            try:
                meta = json.load(open(p, encoding="utf-8"))
                meta.setdefault("live", {})["stopDate"] = s["start"]
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(meta, f, ensure_ascii=False, indent=2)
                os.utime(p, None)
                os.utime(d, None)
            except Exception as e:
                print("   ! meta 改写失败", s["folder"], e)
        touched.append(s["live_id"])
    con.commit()

    for lid in touched:
        try:
            AR.queue_reindex(lid)
        except Exception:
            pass
    print(f"\n完成：切开 {len(split_plan)} 条 → "
          f"{sum(len(s['segs']) for s in split_plan)} 场；收紧 {len(clamp_plan)} 条；"
          f"空壳归零 {len(empty_plan)} 条；失败 {len(errors)}")
    for e in errors:
        print("   !", e)
    print("接着跑：python build_index.py --incremental --root data")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
