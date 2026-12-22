#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把录播姬 XML 弹幕文件导入归档库（新建场次 或 合并到已有场次）。

和旧版 import_recorder.py 的区别：那个只会「往已有场次里追加」，
本次遇到的是归档库里没有的场次（例如 11-27 那场），需要**整场创建**。

判定规则
  · 房间号取自 <metadata><room_id>，换成主播 uid（先查 state.db，再问 room2uid）
  · 开播时间 / 标题取自文件名（与 <metadata><live_start_time> 一般只差几秒）
  · 同一场被切成多个文件（20-58 / 21-58 / 22-58）→ 按 5 分钟间隔合并成一场
  · 合并到已有场次时按 (ts, type, uid, message) 去重

用法
    python import_xml.py "C:\\Users\\x\\Downloads\\download"            # 预演
    python import_xml.py "C:\\Users\\x\\Downloads\\download" --apply    # 写入
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sqlite3
import sys
import uuid as _uuid
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lib.paths import DATA, STATE_DB                      # noqa: E402
import import_recorder as IR                              # noqa: E402
import archive_recorder as AR                             # noqa: E402

TZ = timezone(timedelta(hours=8))
TYPE_NAME = {0: "弹幕", 1: "礼物", 2: "舰长", 3: "醒目留言", 4: "进场", 14: "红包"}


def esc_title(t: str) -> str:
    safe = re.sub(r'[\\/:*?"<>|]', "_", (t or "").strip())[:60].strip().strip(".")
    return safe or AR.TITLE_FALLBACK


def key_of(e: dict) -> tuple:
    return (int(e.get("ts") or 0), int(e.get("type") or 0),
            int(e.get("uid") or 0), e.get("message") or "")


def load_folder_rows(folder: str) -> list[dict]:
    """读已有场次的全部事件（gz 优先，退回未压缩 jsonl）。"""
    gz = os.path.join(folder, "records.extra.jsonl.gz")
    jl = os.path.join(folder, "records.extra.jsonl")
    rows: list[dict] = []
    if os.path.exists(gz):
        import gzip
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


def resolve_uid(rid: int, con: sqlite3.Connection) -> tuple[int, str]:
    r = con.execute("SELECT uid, name FROM channels WHERE room_id = ?", (rid,)).fetchone()
    if r and r[0]:
        return int(r[0]), r[1] or ""
    try:
        from room2uid import resolve as _resolve
        uid = int(_resolve(rid) or 0)
        if uid:
            return uid, ""
    except Exception:
        pass
    return 0, ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="+", help="目录或 xml 文件")
    ap.add_argument("--apply", action="store_true", help="真的写入（默认只预演）")
    ap.add_argument("--gap-min", type=int, default=5, help="同场合并的最大间隔（分钟）")
    a = ap.parse_args()
    IR.SAME_SESSION_GAP_SEC = a.gap_min * 60

    files: list[str] = []
    for p in a.path:
        if os.path.isdir(p):
            files += sorted(glob.glob(os.path.join(p, "*.xml")))
        elif p.lower().endswith(".xml"):
            files.append(p)
    if not files:
        print("没有找到 xml 文件")
        return 1

    parsed = []
    for f in files:
        try:
            parsed.append(IR.RecFile(f))
        except Exception as e:
            print(f"  ! 解析失败 {os.path.basename(f)}: {e}")

    groups = IR.group_by_session(parsed)
    con = sqlite3.connect(STATE_DB, timeout=30)

    plan = []
    for g in groups:
        n_dm = sum(1 for e in g["events"] if e["type"] == 0)
        base = {"room": g["room_id"], "title": g["title"], "start": g["start_ms"],
                "files": len(g["files"]), "events": g["events"], "danmaku": n_dm}
        # 没有互动数据也照样建场次：这场直播确实播了，只是没抓到弹幕
        # （录播姬关闭弹幕录制、或该时段无互动）。记录数记为 0。
        uid, name = resolve_uid(g["room_id"], con)
        if not uid:
            plan.append({**base, "action": "跳过", "note": "房间号换不到 uid"})
            continue
        # 认「同一场」的窗口放到 1 小时：回放标题只写到「19点场」，开播却可能是
        # 19:59:59，按整点估出来的时间会差近 1 小时。整点估的只往后放（真实开播
        # 在这小时内），往前留 5 分钟余量，免得把上一场抢过来。
        _st = int(g["start_ms"])
        if _st % 3600000 <= 60000:      # 整点估的（留 1 分钟余量）
            _lo, _hi = _st - 300000, _st + 3600000 + 60000
        else:
            _lo, _hi = _st - 3600000, _st + 3600000
        row = con.execute(
            "SELECT live_id, folder, start_ts, records, stop_ts FROM sessions "
            "WHERE channel_uid = ? AND status = 'done' AND start_ts BETWEEN ? AND ? "
            "ORDER BY abs(start_ts - ?) LIMIT 1",
            (uid, _lo, _hi, _st)).fetchone()
        if row and abs(int(row[2] or 0) - _st) > 120000:
            _hit_t = datetime.fromtimestamp(int(row[2] or 0) / 1000, TZ)
            print(f"  · 按 1 小时窗口认成库里 {_hit_t:%m-%d %H:%M}"
                  f"（差 {abs(int(row[2] or 0) - _st) / 60000:.0f} 分钟）")
        if row:
            folder = os.path.join(DATA, str(uid), row[1] or "")
            old = load_folder_rows(folder) if os.path.isdir(folder) else []
            seen = {key_of(o) for o in old}
            fresh = [e for e in g["events"] if key_of(e) not in seen]
            starts = sorted(f.file_ms or f.start_ms for f in g["files"] if (f.file_ms or f.start_ms))
            gap = (starts[-1] - starts[0]) // max(1, len(starts) - 1) if len(starts) > 1 else 0
            est_stop = max((e["ts"] for e in g["events"]), default=0) or \
                       (starts[-1] + gap if starts else g["start_ms"])
            plan.append({**base, "uid": uid, "name": name, "folder": folder,
                         "old": old, "new": fresh, "live_id": row[0], "stop": est_stop,
                         "action": ("合并" if fresh else
                                    "更新时长" if est_stop > int(row[4] or 0) + 60000
                                    else "已存在")})
        else:
            d = datetime.fromtimestamp(g["start_ms"] / 1000, TZ)
            folder = os.path.join(DATA, str(uid), f"{d:%Y-%m-%d %H-%M-%S} {esc_title(g['title'])}")
            starts = sorted(f.file_ms or f.start_ms for f in g["files"] if (f.file_ms or f.start_ms))
            gap = (starts[-1] - starts[0]) // max(1, len(starts) - 1) if len(starts) > 1 else 0
            plan.append({**base, "uid": uid, "name": name, "folder": folder,
                         "old": [], "new": g["events"], "action": "新建",
                         "stop": max((e["ts"] for e in g["events"]), default=0) or
                                 (starts[-1] + gap if starts else g["start_ms"])})

    print(f"{'场次':<34}{'房间':<12}{'文件':>4}{'事件':>7}  动作")
    for p in plan:
        d = datetime.fromtimestamp(p["start"] / 1000, TZ).strftime("%m-%d %H:%M")
        if p["action"] == "合并":
            extra = f"+{len(p['new'])}"
        elif p["action"] == "新建" and not p["new"]:
            extra = "无互动数据"
        else:
            extra = p.get("note") or ""
        print(f"{d} {p['title'][:22]:<26}{p['room']:<12}{p['files']:>4}"
              f"{p['events'] and len(p['events']) or 0:>7}  {p['action']} {extra}")

    todo = [p for p in plan if p["action"] in ("新建", "合并", "更新时长")]
    print(f"\n共 {len(plan)} 组：新建 {sum(1 for p in plan if p['action']=='新建')}，"
          f"合并 {sum(1 for p in plan if p['action']=='合并')}，"
          f"跳过 {sum(1 for p in plan if p['action']=='跳过')}，"
          f"更新时长 {sum(1 for p in plan if p['action']=='更新时长')}，"
          f"已存在 {sum(1 for p in plan if p['action']=='已存在')}")
    if not a.apply:
        print("预演结束，加 --apply 写入")
        return 0

    ok = fail = 0
    for p in todo:
        try:
            if p["action"] == "更新时长":
                stop_ts = int(p["stop"])
                d = os.path.join(DATA, str(p["uid"]), os.path.basename(p["folder"]))
                mf = os.path.join(d, "场次信息.json")
                if os.path.exists(mf):
                    meta = json.load(open(mf, encoding="utf-8"))
                    meta.setdefault("live", {})["stopDate"] = stop_ts
                    json.dump(meta, open(mf, "w", encoding="utf-8"),
                              ensure_ascii=False, indent=2)
                con.execute("UPDATE sessions SET stop_ts=? WHERE live_id=?",
                            (stop_ts, p["live_id"]))
                con.commit()
                print(f"  ✓ 更新时长 {p['title'][:24]} → "
                      f"{datetime.fromtimestamp(stop_ts/1000, TZ):%H:%M}")
                ok += 1
                continue
            rows = p["old"] + p["new"]
            rows.sort(key=lambda r: (r.get("ts") or 0, r.get("type") or 0))
            folder = p["folder"]
            os.makedirs(folder, exist_ok=True)
            paid = round(sum(float(r.get("price") or 0) for r in rows
                             if int(r.get("type") or 0) in (1, 2, 3)), 2)
            n_dm = sum(1 for r in rows if int(r.get("type") or 0) == 0)
            live_id = p["live_id"] if p["action"] == "合并" else str(
                _uuid.uuid5(_uuid.NAMESPACE_URL, f"xml-import:{p['room']}_{p['start']}"))
            lk = AR._live_key(live_id)
            stop_ts = max((int(r.get("ts") or 0) for r in rows), default=0) or \
                      int(p.get("stop") or p["start"])
            if rows:
                okk, info = AR.write_new_format(
                    folder, rows, live_key=lk, live_id=live_id, channel_uid=p["uid"],
                    channel_name=p["name"] or "", title=p["title"], start_ts=p["start"],
                    stop_ts=stop_ts, total_income=paid, cover_url="")
                if not okk:
                    raise RuntimeError(info)
            else:
                info = "0 条（只建场次，不产事件文件）"
            now = datetime.now(TZ).isoformat(timespec="seconds")
            if p["action"] == "新建":
                meta = {"live": {"liveId": live_id, "title": p["title"],
                                 "startDate": p["start"],
                                 "stopDate": stop_ts,
                                 "watchCount": 0, "maxOnlineCount": 0,
                                 "totalIncome": paid, "danmakusCount": n_dm},
                        "channel": {"uId": p["uid"], "uName": p["name"], "roomId": p["room"]},
                        "stats": {"records": len(rows), "danmaku": n_dm, "paidTotal": paid},
                        "source": "xml-import", "importedAt": now}
                with open(os.path.join(folder, "场次信息.json"), "w", encoding="utf-8") as f:
                    json.dump(meta, f, ensure_ascii=False, indent=2)
            con.execute(
                "INSERT OR REPLACE INTO sessions(live_key, live_id, channel_uid, title, "
                "start_ts, stop_ts, danmakus, total_income, watch_count, max_online, "
                "status, folder, records, updated_at, cover_url) "
                "VALUES(?,?,?,?,?,?,?,?,?,0,'done',?,?,?,?)",
                (lk, live_id, p["uid"], p["title"], p["start"],
                 stop_ts, n_dm, paid, 0,
                 os.path.basename(folder), len(rows), now, ""))
            con.commit()
            print(f"  ✓ {p['action']} {p['title'][:24]} → {len(rows)} 条（{info}）")
            ok += 1
        except Exception as e:
            con.rollback()
            print(f"  ✗ {p['title'][:24]}: {type(e).__name__}: {e}")
            fail += 1
    con.close()
    print(f"\n完成 成功 {ok} 失败 {fail}")
    print("下一步：python build_index.py --incremental  让它们进搜索/查人")
    return 0


if __name__ == "__main__":
    sys.exit(main())
