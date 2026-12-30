#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把录制端（recorder/）已结束的场次归档进 data/ 结构。

为什么需要它：danmakus 源站不会复活了，录制端是唯一持续产生数据的来源。
录制库（sqlite）和备份体系（目录 + 索引）是两套结构，网页靠各种「回退」打补丁。
归档后录制场次成为备份体系的一等公民：统一索引、统一搜索、进排行，不再有来源差别。

做法（幂等，可反复跑）：
  每个 done 场次 → backup/<uid>/<日期 标题>/ 生成
    场次信息.json（liveId = uuid5("recorder-archive:<live_key>")，稳定不重复）
    records.extra.jsonl（从录制库 events 导出）
  并在 state.db 写 sessions / 补 channels。
  已归档（state.db 里已有该 live_id）的场次自动跳过。

用法：
    python archive_recorder.py            # 预演
    python archive_recorder.py --apply    # 归档
"""
from __future__ import annotations

import glob
import json
import subprocess
from lib.paths import DATA, REC_DIR, REC_DB  # 主数据目录 / 录制端（见 lib/paths.py）
import os
import re
import sqlite3
import sys
import time
import uuid as _uuid
from datetime import datetime, timezone, timedelta

TZ = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
BACKUP = DATA
STATE_DB = os.path.join(BACKUP, "state.db")
REC_CONFIG = os.path.join(REC_DIR, "config.json")

TYPE_NAME = {0: "弹幕", 1: "礼物", 2: "舰长", 3: "醒目留言", 4: "进场", 14: "红包"}
TITLE_FALLBACK = "录制场次"

EVENT_COLS_SQL = {"ts": "BIGINT", "type": "SMALLINT", "uid": "BIGINT", "uname": "VARCHAR",
                  "message": "VARCHAR", "price": "DOUBLE", "count": "INTEGER",
                  "emoji": "VARCHAR", "payloadKind": "SMALLINT", "extra": "VARCHAR"}


def _sq(v) -> str:
    return "'" + str(v if v is not None else "").replace("'", "''") + "'"


def write_new_format(folder: str, rows: list[dict], *, live_key, live_id, channel_uid,
                     channel_name, title, start_ts, stop_ts, total_income, cover_url,
                     watch_count=0, max_online=0) -> tuple[bool, str]:
    """归档时直接产出新格式：records.extra.jsonl.gz + events.parquet（自带 11 列元信息）。

    新场次从此不需要事后再跑迁移。失败只记日志、不影响归档本身，
    records.extra.jsonl 仍然是可用的兜底。
    """
    import gzip
    import duckdb

    # 录制库的 live_key 形如 "1764829245_1796400827"，直接 int() 会把下划线
    # 当数字分隔符，拼出一个 20 位数，超出 BIGINT 上限直接崩（2026-12-06 事故）。
    raw_lk = live_key
    try:
        if isinstance(raw_lk, str) and "_" in raw_lk:
            raise ValueError("recorder 风格 live_key")
        lk = int(raw_lk)
        if not (0 < lk < 2 ** 63):
            raise ValueError("超出 BIGINT")
    except Exception:
        lk = _live_key(str(live_id))
    gz = os.path.join(folder, "records.extra.jsonl.gz")
    pq = os.path.join(folder, "events.parquet")
    try:
        with gzip.open(gz + ".part", "wt", encoding="utf-8", compresslevel=6) as f:
            for o in rows:
                f.write(json.dumps({
                    "ts": int(o.get("ts") or 0), "type": int(o.get("type") or 0),
                    "uid": int(o.get("uid") or 0), "uname": o.get("uname") or "",
                    "message": o.get("message") or "", "price": float(o.get("price") or 0),
                    "count": int(o.get("count") or 1), "emoji": o.get("emoji") or "",
                    "payloadKind": int(o.get("payloadKind") or 0),
                    "extra": o.get("extra") if isinstance(o.get("extra"), str) else (json.dumps(o.get("extra"), ensure_ascii=False, separators=(",", ":")) if o.get("extra") else ""),
                }, ensure_ascii=False, separators=(",", ":")) + "\n")
        os.replace(gz + ".part", gz)

        meta = ", ".join([
            f"cast({lk} as BIGINT) as live_key", _sq(live_id) + " as live_id",
            f"cast({int(channel_uid)} as BIGINT) as channel_uid",
            _sq(channel_name) + " as channel_name", _sq(title) + " as title",
            f"cast({int(start_ts or 0)} as BIGINT) as start_ts",
            f"cast({int(stop_ts or 0)} as BIGINT) as stop_ts",
            f"cast({float(total_income or 0)} as DOUBLE) as total_income",
            f"cast({int(watch_count or 0)} as BIGINT) as watch_count",
            f"cast({int(max_online or 0)} as BIGINT) as max_online",
            _sq(cover_url) + " as cover_url",
        ])
        sel = (f"select ts, type, uid, uname, message, coalesce(price,0) price, "
               f"coalesce(\"count\",1) cnt, coalesce(emoji,'') emoji, "
               f"coalesce(payloadKind,0) payload_kind, coalesce(extra,'') extra, {meta} "
               f"from read_json(?, format='newline_delimited', columns={EVENT_COLS_SQL})")
        tmp_pq = pq + ".new.parquet"
        con = duckdb.connect()
        con.execute("set threads=2")
        con.execute(f"copy ({sel}) to {_sq(tmp_pq)} (format parquet, compression zstd)", [gz])
        n = con.execute(f"select count(*) from read_parquet({_sq(tmp_pq)})").fetchone()[0]
        con.close()
        if int(n) != len(rows):
            os.replace(tmp_pq, pq + ".failed")
            return False, f"行数不符 {len(rows)}→{int(n)}"
        os.replace(tmp_pq, pq)
        return True, f"{int(n)} 条"
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:120]}"




def _live_key(live_id: str) -> int:
    h = live_id.replace("-", "")[:12]
    try:
        return int(h, 16)
    except ValueError:
        return abs(hash(live_id)) % (1 << 48)


QUEUE_PATH = os.path.join(DATA, "_index", ".reindex_queue")
ARCHIVE_LOCK = os.path.join(DATA, ".archive.lock")


def _touch_archive_lock() -> None:
    """给归档锁刷新 mtime，当心跳用（判断占用者是不是卡死了）。"""
    try:
        os.utime(ARCHIVE_LOCK, None)
    except OSError:
        pass


def _acquire_archive_lock(wait_sec: int = 300) -> bool:
    """同一时间只允许一个归档进程写库。

    撞车场景很常见：日常维护跑全量 `--apply`，同时某个房间下播、监控用
    `--live-key` 归档那一场；两个进程同时写 `state.db` 会报 database is locked
    （health 里已经攒了 6 次）。这里用 `data/.archive.lock` 排队，
    等到超时还轮不到就退出 —— 漏掉的场次有监控那边的 10 分钟兜底会补。
    """
    import atexit
    deadline = time.time() + wait_sec
    while True:
        try:
            fd = os.open(ARCHIVE_LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            break
        except FileExistsError:
            alive = False
            try:
                pid = int((open(ARCHIVE_LOCK, encoding="utf-8").read() or "0").strip())
                if pid > 0:
                    # Windows 上 os.kill(pid, 0) 不可靠（可能误判活/死），改用 OpenProcess
                    if os.name == "nt":
                        import ctypes as _ct
                        _k = _ct.windll.kernel32
                        _h = _k.OpenProcess(0x1000, False, int(pid))
                        if _h:
                            _c = _ct.c_ulong(0)
                            _ok = _k.GetExitCodeProcess(_h, _ct.byref(_c))
                            _k.CloseHandle(_h)
                            alive = bool(_ok) and _c.value == 259
                    else:
                        os.kill(pid, 0)
                        alive = True
            except (ValueError, OSError):
                alive = False
            if not alive:
                try:
                    os.remove(ARCHIVE_LOCK)     # 上次被强杀的残留锁
                except OSError:
                    pass
                continue
            # 进程还在，但可能卡死在网络/IO 上（2026-12-09 就是这样卡了 6 小时，
            # 把录制库整个锁住）。锁文件超过 15 分钟没心跳就强制接管。
            try:
                if time.time() - os.path.getmtime(ARCHIVE_LOCK) > 900:
                    print(f"! 上一个归档进程（pid {pid}）15 分钟没有心跳，判定卡死，强制接管")
                    os.remove(ARCHIVE_LOCK)
                    continue
            except OSError:
                pass
            if time.time() >= deadline:
                return False
            time.sleep(5)

    def _release():
        try:
            if (open(ARCHIVE_LOCK, encoding="utf-8").read().strip() == str(os.getpid())):
                os.remove(ARCHIVE_LOCK)
        except OSError:
            pass

    atexit.register(_release)
    return True


def queue_reindex(live_id: str) -> None:
    """把被改写过的场次记进待重索引队列，build_index 会消费。"""
    try:
        os.makedirs(os.path.dirname(QUEUE_PATH), exist_ok=True)
        seen = set()
        if os.path.exists(QUEUE_PATH):
            with open(QUEUE_PATH, encoding="utf-8") as f:
                seen = {x.strip() for x in f if x.strip()}
        if live_id in seen:
            return
        with open(QUEUE_PATH, "a", encoding="utf-8") as f:
            f.write(f"{live_id}\n")
    except Exception:
        pass


AUTOINDEX_MIN = 10          # 最少间隔（分钟），避免每次下播都重建
_AUTOINDEX_STAMP = os.path.join(DATA, "_index", ".last_autoindex")
# 「已经有一个延迟索引在排队」的标记：不清掉它，每次归档都会再起一个延迟进程，
# 一天几十场下播能攒出几十个 python 进程各自到点醒来（2026-12-09 实测攒了 3 个）。
_AUTOINDEX_PENDING = os.path.join(DATA, "_index", ".autoindex_pending")


def maybe_autoindex(archived: int) -> None:
    """归档成功后自动跑一次增量索引，用户不用再手动执行。

    节流改成「错峰」而不是「跳过」：
    - 距上次索引已超 10 分钟 → 立刻在后台跑；
    - 不到 10 分钟 → 起一个 `--delay 剩余秒数` 的进程，到点自己跑；
      已经排过一个就只更新 stamp、不再起新的（`.autoindex_pending` 由 build_index
      启动后删掉）。
    以前这里直接 return（只 print「跳过；下次日常维护会补」），用户不跑日常维护
    就等于永远不索引 —— 场次归档了、页面上却搜不到，也没有封面。
    """
    if archived <= 0:
        return
    wait = 0
    try:
        if os.path.exists(_AUTOINDEX_STAMP):
            age = time.time() - os.path.getmtime(_AUTOINDEX_STAMP)
            if age < AUTOINDEX_MIN * 60:
                wait = int(AUTOINDEX_MIN * 60 - age)
    except OSError:
        pass
    if wait > 0:
        # 已经排了一个延迟索引：它到点才扫描 state.db，能看到这批新归档，够了
        try:
            if os.path.exists(_AUTOINDEX_PENDING) \
                    and time.time() - os.path.getmtime(_AUTOINDEX_PENDING) < 20 * 60:
                print("→ 已有一个延后索引在队列里，本次不再重复排（到点会一起建）")
                return
        except OSError:
            pass
    try:
        with open(_AUTOINDEX_STAMP, "w", encoding="utf-8") as f:
            f.write(str(int(time.time())))
        script = os.path.join(HERE, "build_index.py")
        kwargs = {"cwd": HERE}
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000      # CREATE_NO_WINDOW
        cmd = [sys.executable, "-u", script, "--incremental",
               "--clean-staging", "--root", DATA]
        if wait > 0:
            cmd += ["--delay", str(wait)]
            print(f"→ {wait} 秒后自动增量索引（攒够这波下播再建，不影响录制）")
        else:
            print("→ 后台增量索引（约 20-30 秒，不影响录制）")
        subprocess.Popen(cmd, **kwargs)
        if wait > 0:
            try:
                with open(_AUTOINDEX_PENDING, "w", encoding="utf-8") as f:
                    f.write(str(int(time.time())))
            except OSError:
                pass
    except Exception as e:
        print(f"! 自动索引启动失败（不影响归档）：{e}")


def backfill_parquet(apply: bool = False) -> int:
    """给「只有 jsonl.gz、没有 events.parquet」的场次补出 parquet。

    归档时新格式写入失败（例如 live_key 越界那批）会留下这种半成品：
    jsonl.gz 在、parquet 没有。补出来以后索引才能走直读分支。
    """
    import gzip
    dirs = []
    for gz in glob.glob(os.path.join(BACKUP, "*", "*", "records.extra.jsonl.gz")):
        d = os.path.dirname(gz)
        if not os.path.exists(os.path.join(d, "events.parquet")):
            dirs.append(d)
    print(f"缺 parquet 的场次：{len(dirs)}")
    if not dirs:
        return 0
    if not apply:
        for d in dirs[:8]:
            print("  ", os.path.relpath(d, BACKUP)[:70])
        print("预演结束，加 --apply 执行")
        return 0
    ok = fail = 0
    for d in dirs:
        try:
            meta = json.load(open(os.path.join(d, "场次信息.json"), encoding="utf-8"))
        except Exception:
            meta = {}
        live = meta.get("live") or {}
        ch = meta.get("channel") or {}
        rows = []
        with gzip.open(os.path.join(d, "records.extra.jsonl.gz"), "rt", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    rows.append(json.loads(line))
        if not rows:
            continue
        lid = live.get("liveId") or ""
        if not lid:
            print(f"  ! 跳过（无 liveId）{os.path.basename(d)[:40]}")
            fail += 1
            continue
        okk, info = write_new_format(
            d, rows, live_key=_live_key(lid), live_id=lid,
            channel_uid=int(ch.get("uId") or 0), channel_name=ch.get("uName") or "",
            title=live.get("title") or "", start_ts=live.get("startDate") or 0,
            stop_ts=live.get("stopDate") or 0,
            total_income=live.get("totalIncome") or 0, cover_url="")
        if okk:
            ok += 1
        else:
            fail += 1
            print(f"  ! {os.path.basename(d)[:40]}: {info}")
    print(f"补写完成：成功 {ok}，失败 {fail}")
    return 0


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="录制场次归档进备份体系")
    ap.add_argument("--apply", action="store_true", help="真的写入（默认预演）")
    ap.add_argument("--parquet-only", action="store_true",
                    help="只给「有 jsonl.gz 没 parquet」的场次补 parquet")
    ap.add_argument("--live-key", default="",
                    help="只归档录制库里的这一个场次（下播自动触发用）")
    ap.add_argument("--unarchived-only", action="store_true",
                    help="只归档「已结束但还没归档」的场次；不做「条数变多就补归档」"
                         "（录制端启动时补漏用，避免一次重写上千场历史归档）")
    ap.add_argument("--include-recording", action="store_true",
                    help="连正在录制的场次也归档（默认只归档已结束的）")
    a = ap.parse_args(argv)

    if a.parquet_only:
        return backfill_parquet(a.apply)

    if not os.path.exists(REC_DB):
        print("录制库不存在")
        return 1
    # 真写库才排队：预演只读，和别的归档并发也没事
    if a.apply and not _acquire_archive_lock():
        print("另一个归档进程还在跑（等了 5 分钟），本次退出；"
              "监控的 10 分钟兜底或下次日常维护会补上")
        return 0
    try:
        from room2uid import resolve
    except Exception:
        print("无法导入 room2uid")
        return 1

    rec = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=15)
    rec.row_factory = sqlite3.Row
    if a.live_key:
        rows = rec.execute("SELECT * FROM sessions WHERE live_key=?",
                           (a.live_key,)).fetchall()
        if not rows:
            print(f"录制库里没有 live_key={a.live_key} 的场次")
            return 1
    elif a.include_recording:
        rows = rec.execute("SELECT * FROM sessions").fetchall()
    elif a.unarchived_only:
        # 录制端启动补归档：只挑「结束了但 archived 还是 0」的，
        # 跳过已经归档过的（那些即使录制库条数更多也不动，避免一次重写上千年历史）
        rows = rec.execute(
            "SELECT * FROM sessions WHERE status <> 'recording' "
            "AND coalesce(archived,0)=0 AND coalesce(event_count,0)>0").fetchall()
    else:
        rows = rec.execute(
            "SELECT * FROM sessions WHERE status <> 'recording'").fetchall()

    # 事件已被清理掉的场次（store.prune_archived_events 会写 pruned_at）：
    # 库里只剩 event_count 这个数字，真去重写只会把 data/ 里那份好副本覆盖成空目录。
    # 这类场次一律跳过 —— data/ 已经是唯一副本，没有第二次机会。
    _pruned_skipped = 0
    if rows and "pruned_at" in rows[0].keys():
        _kept = [r for r in rows if not r["pruned_at"]]
        _pruned_skipped = len(rows) - len(_kept)
        rows = _kept

    st = sqlite3.connect(STATE_DB, timeout=30)
    st.row_factory = sqlite3.Row
    # 归档完成要往录制库打 archived=1 标记（防主播页重复显示），
    # rec 是只读连接，这里单独开一个可写的
    rw = sqlite3.connect(REC_DB, timeout=30)

    done_before = st.execute(
        "SELECT count(*) FROM sessions WHERE status='done'").fetchone()[0]
    plan, skipped, _rearchive = [], 0, 0
    # (live_id, live_key)：最后一次性写录制库的 archived 标记。
    # 跳过（state.db 已有且条数不差）的场次也要标 —— 以前归档被库锁打断、
    # archived 没写进去，这类场次会永远出现在「待归档」里，每次归档又 skip，
    # 永远收敛不了。
    marks: list[tuple[str, str]] = []
    for r in rows:
        live_key = r["live_key"]
        live_id = str(_uuid.uuid5(_uuid.NAMESPACE_URL, f"recorder-archive:{live_key}"))
        # 幂等：库里已有这条就跳过 —— 但录制库的事件数更多时必须补归档。
        # 2026-12-06 23:39 出现过「连上 7 秒就被判下播」：当时只有 10 条，
        # 归档写成 archived=1，之后这场又继续录到 01:45（985 条）却再没进归档。
        _hit = st.execute("SELECT records FROM sessions WHERE live_id=?",
                          (live_id,)).fetchone()
        if _hit:
            # 什么时候该重写已经有归档的场次？
            #   · `--live-key`（下播触发）：这一场刚结束，库里就是最新数据，直接重写；
            #   · `--unarchived-only`（启动/定期兜底）：能进来就说明 archived=0，
            #     而 archived 只在「又写入了新事件」时被作废（store.add_events），
            #     所以哪怕只多 3 条也必须重写 —— 2% 容差会把这 3 条永远吞掉；
            #   · 全量扫描（日常维护）：才用 2% + 20 条的容差。
            #     否则 event_count（录制端原始条数，含重复）与 records（去重后）
            #     天然差几千分之几，900 多场每次都会被判成「需要补」，白重写一遍。
            if not (a.live_key or a.unarchived_only):
                old_n = int(_hit[0] or 0)
                new_n = int(r["event_count"] or 0)
                if new_n <= old_n * 1.02 + 20:
                    skipped += 1
                    marks.append((live_id, None, live_key))
                    continue
            _rearchive += 1
        uid = resolve(int(r["room_id"] or 0))
        if not uid:
            print(f"  ! room {r['room_id']} 无法解析 uid，跳过「{r['title'] or TITLE_FALLBACK}」")
            continue
        plan.append({"row": r, "live_id": live_id, "uid": int(uid)})

    print(f"录制库场次 {len(rows)} 个：已归档 {skipped}，本次待归档 {len(plan)}"
          + (f"（其中 {_rearchive} 场是补归档：录制库条数比归档多）" if _rearchive else "")
          + (f"；跳过 {_pruned_skipped} 场事件已清理的（data/ 里已是唯一副本）"
             if _pruned_skipped else ""))
    if not plan:
        # 没有要归档的，但可能有「state.db 已有、录制库还标着未归档」的场次
        # （上次归档被库锁打断，archived 没写进去）。这里补一次标记，让它收敛。
        if marks and a.apply:
            try:
                rw.executemany(
                    "UPDATE sessions SET archived=1, archive_live_id=?, "
                    "event_count=coalesce(?, event_count) WHERE live_key=?", marks)
            except sqlite3.OperationalError:
                try:
                    rw.executemany(
                        "UPDATE sessions SET archived=1, "
                        "event_count=coalesce(?, event_count) WHERE live_key=?",
                        [(n, k) for _, k, n in marks])
                except Exception:
                    pass
            rw.commit()
        rw.close(); st.close(); rec.close()
        return 0

    if not a.apply:
        for p in plan[:15]:
            r = p["row"]
            dt = datetime.fromtimestamp(r["server_start"] or 0, TZ)
            print(f"  ＋ {dt:%Y-%m-%d %H:%M} {r['uname'] or p['uid']}「{(r['title'] or TITLE_FALLBACK)[:22]}」"
                  f" {r['event_count'] or 0} 条")
        if len(plan) > 15:
            print(f"  …共 {len(plan)} 场")
        print("（预演，加 --apply 才写入）")
        return 0

    written_events = 0
    converted = 0
    conv_failed = 0
    for p in plan:
        r = p["row"]
        uid = p["uid"]
        live_key = r["live_key"]
        # ⚠️ 单位：录制库 server_start 是**秒**，ended_at 是**毫秒**。
        # 以前两者都 ×1000，导致 stop_ts 变成微秒、场次时长显示上亿小时。
        def _to_ms(v) -> int:
            v = int(v or 0)
            if not v:
                return 0
            return v * 1000 if v < 10 ** 11 else v   # <1e11 视为秒，否则已是毫秒
        start_ms = _to_ms(r["server_start"])
        stop_ms = _to_ms(r["ended_at"])
        dt = datetime.fromtimestamp(r["server_start"] or 0, TZ)
        title = (r["title"] or "").strip()
        safe = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", title)[:60].strip().strip(".").strip() or TITLE_FALLBACK
        base_name = f"{dt:%Y-%m-%d %H-%M-%S} {safe}"
        # 同名目录若装的是同一场（live_id 相同）→ 复用，别开 (2) 副本：
        # 之前归档中途崩溃时目录已写、state.db 没插，重跑开新目录会把
        # 同一场的弹幕写两份进索引（2026-12-03 出过 13 场重复的事故）。
        uid_dir = os.path.join(BACKUP, str(uid))
        folder = os.path.join(uid_dir, base_name)
        n = 2
        while os.path.exists(folder):
            try:
                meta = json.load(open(os.path.join(folder, "场次信息.json"), encoding="utf-8"))
                if (meta.get("live") or {}).get("liveId") == p["live_id"]:
                    break            # 同一场的旧目录，直接复用（重写 jsonl 幂等）
            except Exception:
                pass
            folder = os.path.join(uid_dir, f"{base_name} ({n})")
            n += 1
        os.makedirs(folder, exist_ok=True)

        ev = rec.execute(
            "SELECT * FROM events WHERE live_key=? ORDER BY ts, id",
            (live_key,)).fetchall()
        # 归档前再去一次重：录制库可能残留旧版本写进去的重复行
        # （断流重连反复补历史），同一指纹只留最早的一条。
        #
        # 指纹**必须带 uname**：进场/礼物在部分场次里 uid 是 0（B站没给，
        # 或那场是匿名观众），此时 (ts,type,uid,message) 会把同一毫秒的两个
        # 不同用户判成同一条全部删掉。实测 2026-12-08 无敌小猛兰那场 6,251 条
        # 进场里 2,541 条被误删（同一毫秒「花***」和「y***」各一条）。
        _seen, _uniq = set(), []
        for _e in ev:
            _k = (int(_e["ts"] or 0), int(_e["type"] or 0),
                  int(_e["uid"] or 0), _e["uname"] or "", _e["message"] or "")
            if _k in _seen:
                continue
            _seen.add(_k)
            _uniq.append(_e)
        if len(_uniq) != len(ev):
            print(f"  · 去重 {len(ev) - len(_uniq)} 条（{len(ev)} → {len(_uniq)}）")
        ev = _uniq
        with open(os.path.join(folder, "records.extra.jsonl"), "w", encoding="utf-8") as f:
            for i, e in enumerate(ev):
                f.write(json.dumps({
                    "seq": i, "ts": int(e["ts"] or 0), "type": e["type"],
                    "typeName": TYPE_NAME.get(e["type"], ""),
                    "uid": e["uid"] or 0, "uname": e["uname"] or "", "payloadKind": 0,
                    "message": e["message"] or "", "count": e["cnt"] or 1,
                    "price": e["price"] or 0,
                    # emoji 是表情图床地址，录制库有、以前归档时漏写，导致归档表情只剩文字
                    "emoji": e["emoji"] or "",
                    # extra：红包等事件的结构化附加信息（JSON 文本，老数据为空）
                    "extra": (e["extra"] or "") if "extra" in e.keys() else "",
                }, ensure_ascii=False) + "\n")
        written_events += len(ev)

        n_dm = sum(1 for e in ev if e["type"] == 0)
        # price 已是总价（含数量），直接求和（用 live.totalIncome 校验过：差 0.00）
        paid = round(sum(float(e["price"] or 0) for e in ev if (e["type"] or 0) in (1, 2, 3)), 2)
        now = datetime.now(TZ).isoformat(timespec="seconds")
        meta = {
            "live": {"liveId": p["live_id"], "title": title or TITLE_FALLBACK,
                     "startDate": start_ms, "stopDate": stop_ms,
                     "watchCount": 0, "maxOnlineCount": 0,
                     "totalIncome": paid, "danmakusCount": n_dm},
            "channel": {"uId": uid, "uName": r["uname"] or "",
                        "roomId": r["room_id"]},
            "stats": {"records": len(ev), "danmaku": n_dm, "enter": 0, "paidTotal": paid},
            "source": "recorder-archive",
            "importedAt": now,
        }
        with open(os.path.join(folder, "场次信息.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)

        # 封面：开播瞬间录制端已拉过一份存在录制库里（当时的真实封面），优先用它；
        # 只有老场次（该功能上线前录的）没有时才事后拉直播间当前封面兜底。
        cover_url = ""
        try:
            cover_url = rec.execute(
                "SELECT cover_url FROM sessions WHERE live_key=?", (live_key,)).fetchone()[0] or ""
        except Exception:
            pass
        if not cover_url:
            # 2026-12-31：封面兜底请求曾把整个归档卡死在 -412 风控的域名上
            # （第一场没有 cover_url -> op.open 卡住 -> 1396 场归档一动不动）。
            # 改成子线程 + 总时限 8 秒，拉不到就跳过（封面留空，不影响归档进索引）。
            try:
                import threading as _th
                _res = {}

                def _fetch_cover():
                    try:
                        import urllib.request as _u
                        ck = ""
                        try:
                            ck = json.load(open(REC_CONFIG, encoding="utf-8")).get("cookie", "")
                        except Exception:
                            pass
                        h = {"User-Agent": "Mozilla/5.0",
                             "Referer": f"https://live.bilibili.com/{r['room_id']}"}
                        if ck:
                            h["Cookie"] = ck
                        req = _u.Request(
                            f"https://api.live.bilibili.com/xlive/web-room/v1/index/getInfoByRoom?room_id={r['room_id']}",
                            headers=h)
                        op = _u.build_opener(_u.ProxyHandler({}))
                        with op.open(req, timeout=6) as resp:
                            d = json.loads(resp.read().decode("utf-8", "replace"))
                        if int(d.get("code") or 0) == 0:
                            data = d.get("data") or {}
                            _res["cover"] = (data.get("cover")
                                             or (data.get("room_info") or {}).get("cover") or "")
                    except Exception:
                        pass

                _t = _th.Thread(target=_fetch_cover, daemon=True)
                _t.start()
                _t.join(8.0)
                cover_url = _res.get("cover") or ""
                if cover_url.startswith("//"):
                    cover_url = "https:" + cover_url
            except Exception:
                pass
        time.sleep(0.2)

        # ---- 直接产出新格式（jsonl.gz + parquet），新场次不必再跑迁移 ----
        conv_rows = [{
            "ts": e["ts"], "type": e["type"], "uid": e["uid"], "uname": e["uname"],
            "message": e["message"], "price": e["price"],
            "count": (e["cnt"] or 1) if "cnt" in e.keys() else 1,
            "emoji": e["emoji"] if "emoji" in e.keys() else "", "payloadKind": 0,
            "extra": (e["extra"] or "") if "extra" in e.keys() else "",
        } for e in ev]
        ok, info = write_new_format(
            folder, conv_rows, live_key=_live_key(p["live_id"]), live_id=p["live_id"],
            channel_uid=uid, channel_name=r["uname"] or "", title=title or TITLE_FALLBACK,
            start_ts=start_ms, stop_ts=stop_ms, total_income=paid, cover_url=cover_url)
        if ok:
            converted += 1
        else:
            conv_failed += 1
            print(f"  ! 新格式写入失败 {os.path.basename(folder)[:40]}: {info}")

        if st.execute("SELECT 1 FROM channels WHERE uid=?", (uid,)).fetchone() is None:
            st.execute(
                "INSERT INTO channels(uid, name, room_id, total_lives, status, "
                "last_error, updated_at, wanted, paused, priority) "
                "VALUES(?,?,?,0,'done',NULL,?,0,0,0)",
                (uid, r["uname"] or "", r["room_id"] or 0, now))
        else:
            # 名字自动回填：channels 表里是空名/uid 占位时，用录制库的名字补上。
            # 之前行已存在就跳过，导致早期插了空名的主播永远查不到名字（2026-12-03）。
            cur = st.execute("SELECT name FROM channels WHERE uid=?", (uid,)).fetchone()
            cur_name = ((cur[0] or "") if cur else "").strip()
            if (not cur_name or cur_name == str(uid)) and (r["uname"] or "").strip():
                st.execute(
                    "UPDATE channels SET name=?, room_id=coalesce(NULLIF(room_id,0),?) "
                    "WHERE uid=?",
                    (r["uname"].strip(), r["room_id"] or 0, uid))
        st.execute(
            "UPDATE channels SET total_lives=(SELECT count(*) FROM sessions "
            "WHERE channel_uid=? AND status='done'), updated_at=? WHERE uid=?",
            (uid, now, uid))
        # 标记已归档：查询时录制库不再返回这场，避免与备份索引重复。
        # archive_live_id 用于对账（录制库 live_key ≈ roomId_startTs，两边对不上）。
        #
        # ⚠️ 只收集，**不在循环里 execute**：rw 是长连接，中途 execute 不 commit
        # 会从第一条开始一直持有写事务，把整个录制库锁死。2026-12-09 12:35~12:39
        # 一次 928 场的归档就是这么锁了 4 分钟 —— 录制端那几分钟的弹幕全部
        # 「写库失败：database is locked」直接丢了，下播的场次也关不掉（用户看到的
        # 是「下播 6 小时，重启录制端才发现」）。改成最后一次性 executemany，
        # 锁窗口从「整个归档过程」压缩到毫秒级。
        marks.append((p["live_id"], len(ev), live_key))
        st.execute(
            "INSERT OR REPLACE INTO sessions(live_key, live_id, channel_uid, title, "
            "start_ts, stop_ts, danmakus, total_income, watch_count, max_online, "
            "status, folder, records, updated_at, cover_url) "
            "VALUES(?,?,?,?,?,?,?,?,?,0,'done',?,?,?,?)",
            (_live_key(p["live_id"]), p["live_id"], uid, title or TITLE_FALLBACK,
             start_ms, stop_ms, n_dm, paid, 0,
             os.path.basename(folder), len(ev), now, cover_url))
        queue_reindex(p["live_id"])
        # state.db 也是长连接：每 100 场先落一次盘，别让网页那边的改名/加曾用名
        # 在归档期间一直等锁（WAL 下读不挡，但写要排队）
        if len(marks) % 100 == 0:
            st.commit()
        if len(marks) % 50 == 0:
            _touch_archive_lock()      # 心跳：告诉别人我还活着
    st.commit()
    st.close()
    # 录制库的 archived 标记：一次性写完再 commit，别在循环里拖着事务。
    # 同时把 event_count 改成**去重后**的条数：它原来是录制端的原始计数（含重复），
    # 跟 state.db 的 records 永远差几千分之几，会让这些场次每次都被判成
    # 「录制库条数比归档多」而反复重写。两边对齐之后自然收敛。
    if marks:
        # 归档期间录制可能还在往这些场次写（一场还没下播的长直播、或归档一跑就是几分钟）。
        # 那种情况下标记必须留白：`event_count <= 归档时的条数` 才允许写 archived=1，
        # 否则留在 0，等下一轮兜底再补 —— 不然新写入的那几分钟会被标成「已归档」，
        # 永远进不了 data/（这就是 2026-12-06「7 秒下播、之后又录到 985 条」的成因）。
        fresh = [(lid, n, lk, n) for lid, n, lk in marks if n is not None]
        flag_only = [(lid, lk) for lid, n, lk in marks if n is None]
        try:
            if fresh:
                rw.executemany(
                    "UPDATE sessions SET archived=1, archive_live_id=?, event_count=? "
                    "WHERE live_key=? AND coalesce(event_count,0)<=?", fresh)
            if flag_only:
                rw.executemany(
                    "UPDATE sessions SET archived=1, archive_live_id=? WHERE live_key=?",
                    flag_only)
        except sqlite3.OperationalError:
            # 老库还没加列（未跑过新版 Store 迁移），退化为只标 archived
            try:
                rw.executemany(
                    "UPDATE sessions SET archived=1, "
                    "event_count=coalesce(?, event_count) WHERE live_key=?",
                    [(n, k) for _, k, n in marks])
            except Exception as e:
                print(f"! 标记归档失败（录制库可能被占用）：{e}")
    rw.commit()
    rw.close()
    rec.close()

    done_after = sqlite3.connect(STATE_DB).execute(
        "SELECT count(*) FROM sessions WHERE status='done'").fetchone()[0]
    print(f"已归档 {len(plan)} 场 / {written_events:,} 条事件 → records.extra.jsonl")
    print(f"新格式：{converted:,} 场写出 jsonl.gz + parquet，失败 {conv_failed:,} 场")
    print(f"done 场次 {done_before:,} → {done_after:,}")
    if written_events or converted:
        maybe_autoindex(len(plan))
    else:
        print("没有新归档，索引无需更新")
    return 0


if __name__ == "__main__":
    sys.exit(main())
