#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
列式索引（面向几千个直播间）
============================

分区策略（关键）：
    _index/events/channel=<uid>/year=<yyyy>/part-*.parquet

- 按频道 + 年份分区，DuckDB 查询时靠目录裁剪，**只读命中的那几个文件**
- 分区内按 (live_key, ts) 排序，单场查询进一步靠 row group 的 min/max 跳过
- 事件表不放 live_id 字符串（36 字节/行太贵），只放 48 位 live_key，与 sessions 表 join

为什么不像上一版那样全局按 uid 排序：几千个频道 = 几十亿行，单个文件既建不动也查不动。
分频道后，单频道查询是毫秒级；跨频道查某个用户是一次离线扫描（取决于总量）。

用法：
    python build_index.py --root ./backup                 # 全量重建
    python build_index.py --root ./backup --incremental   # 只补新增场次
    python build_index.py --root ./backup --with-actors   # 额外生成每频道用户表
"""

from __future__ import annotations

import argparse
from lib.paths import DATA  # 主数据目录（原 backup/，见 lib/paths.py）
import collections
import glob
import json
import os
import shutil
import sqlite3
import sys
import time

try:
    import duckdb
except ImportError:
    sys.stderr.write("缺少依赖：python -m pip install duckdb\n")
    raise

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from lib.event import decode_full, read_raw  # noqa: E402


def live_key(live_id: str) -> int:
    """UUID → 稳定 48 位整数（原在 backup_many，已内联：该文件已归档到 _unused）。"""
    h = (live_id or "").replace("-", "")[:12]
    try:
        return int(h, 16)
    except ValueError:
        return abs(hash(live_id)) % (1 << 48)


def log(msg: str) -> None:
    print(msg, flush=True)


def _sq(path: str) -> str:
    """SQL 字符串字面量转义（Windows 目录名可能含单引号）。"""
    return "'" + str(path).replace("'", "''") + "'"


def find_sessions_from_db(root: str) -> list[str] | None:
    """用 state.db 列场次目录（毫秒级），比 os.walk 快 100 倍。

    只在增量模式用：全量重建仍然走 find_sessions，保证能捡到 state.db 里没有的孤儿目录。
    """
    db = os.path.join(root, "state.db")
    if not os.path.exists(db):
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
        rows = con.execute(
            "SELECT channel_uid, folder, updated_at FROM sessions "
            "WHERE folder IS NOT NULL AND folder <> '' AND status = 'done'").fetchall()
        rows2 = rows
        con.close()
    except Exception:
        return None
    # 不做 os.path.isdir 过滤：2.3 万次 stat 在这台机器上要 25 秒，
    # 目录不存在时 session_row() 会返回 None，下游天然跳过。
    out = sorted(os.path.join(root, str(uid), folder) for uid, folder, _up in rows2)
    # 顺带把 updated_at 带出来：判断「这场有没有改过」不必再 stat 一次文件
    from datetime import datetime as _dt
    hint = {}
    for uid, folder, up in rows2:
        try:
            hint[f"{uid}/{folder}"] = _dt.fromisoformat(up).timestamp() if up else 0.0
        except Exception:
            hint[f"{uid}/{folder}"] = 0.0
    return out, hint


def find_sessions(root: str) -> list[str]:
    out = []
    for base, dirs, files in os.walk(root):
        # 跳过 _index / _archive / _migrate / _trash_bat 等内部目录，
        # 它们不是场次，混进来会污染索引（曾把 stage 的预览产物当成场次）
        dirs[:] = [d for d in dirs if not d.startswith("_")]
        has_raw = ("互动数据.json" in files
                   or any(f.startswith("原始数据.msgpack") for f in files)
                   or "records.extra.jsonl" in files
                   or "events.parquet" in files          # 新归档格式
                   or "records.extra.jsonl.gz" in files)  # 新归档格式（真值）
        # 只要有 场次信息.json 就算一场：0 条事件的场次也是真播过的，
        # 之前要求「必须有事件文件」，导致空场次和 xml 导入的空场进不了索引。
        if "场次信息.json" in files or "events.parquet" in files or has_raw:
            out.append(base)
    out.sort()
    return out


TYPE_NAME = {0: "弹幕", 1: "礼物", 2: "舰长", 3: "醒目留言", 4: "进场", 14: "红包"}


def _merge_extra(folder: str, records: list[dict]) -> list[dict]:
    """合并 import_recorder.py 补进来的 records.extra.jsonl。

    录播姬的数据比站点 API 那份更全（它一开始就在录），
    但那些数据不在原始 msgpack 里，只能单独存一份再在索引阶段并进来。
    """
    p = os.path.join(folder, "records.extra.jsonl")
    if not os.path.exists(p):
        return records
    seen = {(r.get("uid") or 0, r.get("ts") or 0, (r.get("message") or "")[:60])
            for r in records}
    out = list(records)
    seq = max((int(r.get("seq") or 0) for r in out), default=-1)
    try:
        with open(p, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                k = (e.get("uid") or 0, e.get("ts") or 0, (e.get("message") or "")[:60])
                if k in seen:
                    continue
                seen.add(k)
                seq += 1
                e.setdefault("seq", seq)
                e.setdefault("typeName", TYPE_NAME.get(e.get("type"), ""))
                e.setdefault("payloadKind", 0)
                out.append(e)
    except Exception:
        return records
    out.sort(key=lambda x: x.get("ts") or 0)
    return out


def load_records(folder: str) -> list[dict]:
    """读场次记录。

    优先级：互动数据.json > 原始数据.msgpack.gz > records.extra.jsonl。
    原始数据可能因为当年下载中断而残缺（Unpack failed: incomplete input），
    那样也不能直接放弃——录播姬导入的 extra 数据照样要进索引，
    一个人坏不该连累另一份。
    """
    # 新归档格式：先读 events.parquet，再把 records.extra.jsonl 合进来。
    # 之前快路径只读 parquet，XML 导入补进 extra 的弹幕会整个漏掉。
    pq = os.path.join(folder, "events.parquet")
    if os.path.exists(pq) and os.path.getsize(pq) > 500:
        try:
            import duckdb as _dd
            _c = _dd.connect()
            cur = _c.execute(
                f"SELECT * FROM read_parquet('{pq.replace(chr(92), '/')}')")
            cols = [d[0] for d in cur.description]
            records = []
            for r in cur.fetchall():
                d = dict(zip(cols, r))
                d["count"] = d.pop("cnt", 0)
                d["payloadKind"] = d.pop("payload_kind", 0)
                records.append(d)
            _c.close()
        except Exception:
            records = []
        return _merge_extra(folder, records)

    # 优先 records.extra.jsonl：纯 JSONL 读取，比解压 msgpack 快几十倍。
    # （之前把 extra 放最后兜底，导致全量重建要解压上万个 msgpack，耗时数小时）
    xp = os.path.join(folder, "records.extra.jsonl")
    if os.path.exists(xp) and os.path.getsize(xp) > 0:
        try:
            with open(xp, encoding="utf-8") as f:
                recs = [json.loads(line) for line in f if line.strip()]
            if recs:
                return recs
        except Exception:
            pass

    records: list[dict] = []
    jp = os.path.join(folder, "互动数据.json")
    if os.path.exists(jp):
        try:
            with open(jp, encoding="utf-8") as f:
                records = json.load(f).get("records") or []
        except Exception:
            records = []
    else:
        try:
            records = decode_full(read_raw(folder), include_enter=True)["danmakus"]
        except FileNotFoundError:
            records = []     # 纯录播姬导入的场次没有原始包，直接用 extra，属正常
        except Exception as e:
            print(f"  ! 原始数据损坏（改用补充数据）{os.path.basename(folder)}: {e}")
            records = []
    return _merge_extra(folder, records)


def _row_from_parquet(folder: str, root: str) -> dict | None:
    """events.parquet 自带 11 列元信息，原件归档走也不影响索引。"""
    pq = os.path.join(folder, "events.parquet")
    if not os.path.exists(pq):
        return None
    try:
        con = duckdb.connect()
        r = con.execute(f"""
            SELECT any_value(live_key), any_value(live_id), any_value(channel_uid),
                   any_value(channel_name), any_value(title), any_value(start_ts),
                   any_value(stop_ts), any_value(total_income), any_value(watch_count),
                   any_value(max_online), count(*),
                   sum(CASE WHEN type=0 THEN 1 ELSE 0 END),
                   sum(CASE WHEN type=4 THEN 1 ELSE 0 END),
                   sum(CASE WHEN type IN (1,2,3) THEN price ELSE 0 END)
            FROM read_parquet({_sq(pq)})""").fetchone()
        con.close()
    except Exception:
        return None
    if not r or not r[0]:
        return None
    start = int(r[5] or 0)
    return {
        "live_key": int(r[0]), "live_id": r[1] or "", "channel_uid": int(r[2] or 0),
        "channel_name": r[3] or "", "title": r[4] or "",
        "start_ts": start, "stop_ts": int(r[6] or 0),
        "folder": os.path.relpath(folder, root).replace("\\", "/"),
        "records": int(r[10] or 0), "danmaku": int(r[11] or 0), "enter": int(r[12] or 0),
        "paid_total": round(float(r[13] or 0), 2),
        "watch_count": int(r[8] or 0), "max_online": int(r[9] or 0),
        "is_merged": False, "version_count": 0,
        "_year": time.strftime("%Y", time.localtime(start / 1000)) if start else "unknown",
    }


def session_row(folder: str, root: str) -> dict | None:
    mp = os.path.join(folder, "场次信息.json")
    if not os.path.exists(mp):
        return _row_from_parquet(folder, root)
    try:
        with open(mp, encoding="utf-8") as f:
            meta = json.load(f)
    except Exception:
        return _row_from_parquet(folder, root)
    live = meta.get("live") or {}
    ch = meta.get("channel") or {}
    st = meta.get("stats") or {}
    lid = live.get("liveId") or os.path.basename(folder)
    start = live.get("startDate") or 0
    return {
        "live_key": live_key(lid),
        "live_id": lid,
        "channel_uid": ch.get("uId") or 0,
        "channel_name": ch.get("uName") or "",
        "title": live.get("title") or "",
        "start_ts": start,
        "stop_ts": live.get("stopDate") or 0,
        "folder": os.path.relpath(folder, root).replace("\\", "/"),
        "records": int(st.get("records") or 0),
        "danmaku": int(st.get("danmaku") or live.get("danmakusCount") or 0),
        "enter": int(st.get("enter") or 0),
        "paid_total": float(st.get("paidTotal") or live.get("totalIncome") or 0),
        "watch_count": int(live.get("watchCount") or 0),
        "max_online": int(live.get("maxOnlineCount") or 0),
        "is_merged": bool((meta.get("chosenVersion") or {}).get("isMerged")),
        "version_count": int((meta.get("chosenVersion") or {}).get("versionCount") or 0),
        "_year": time.strftime("%Y", time.localtime(start / 1000)) if start else "unknown",
    }


EVENT_COLS = {
    "uid": "BIGINT", "ts": "BIGINT", "live_key": "BIGINT", "type": "TINYINT",
    "payload_kind": "TINYINT", "seq": "INTEGER", "uname": "VARCHAR",
    "message": "VARCHAR", "price": "DOUBLE", "count": "INTEGER",
}

SESSION_COLS = ["live_key", "live_id", "channel_uid", "channel_name", "title", "start_ts",
                "stop_ts", "folder", "records", "danmaku", "enter", "paid_total",
                "watch_count", "max_online", "is_merged", "version_count"]


# ---------------------------------------------------------------- 分区合并
# 增量写入原来是「再加一个 part-<时间戳>.parquet」，同一场被重复索引就写两份，
# 视图 glob 到会翻倍（2026-12-06 连续踩了三次，最多一场变 2727 条）。
# 现在统一收敛成「一个分区一个 part-000.parquet」：写完就把该目录所有 part 合并，
# 有 live_key IN (...) 的旧行先剔掉再并，天然幂等。

def free_memory_mb() -> int:
    """当前可用物理内存（MB）。Windows 用 GlobalMemoryStatusEx；失败返回 -1。"""
    if os.name != "nt":
        return -1
    try:
        import ctypes

        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        st = _MS()
        st.dwLength = ctypes.sizeof(_MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
        return int(st.ullAvailPhys / 1024 / 1024)
    except Exception:
        return -1


def prune_staging(idx_dir: str, keep: str = "", max_age_sec: int = 6 * 3600) -> int:
    """删掉 _staging 下过期的 run-* 目录。

    每跑一次增量就会建一个 run-<时间戳>，以前默认保留 —— 结果一夜堆了 119 个目录、
    14 GB 的 .jsonl（2026-12-08 体检发现）。这里只删「超过 max_age 且不是本次」的，
    并发跑的另一轮因为目录是新的，不会被误删。
    """
    import glob as _g
    import shutil as _sh
    root = os.path.join(idx_dir, "_staging")
    if not os.path.isdir(root):
        return 0
    now = time.time()
    n = 0
    for d in _g.glob(os.path.join(root, "run-*")):
        if keep and os.path.abspath(d) == os.path.abspath(keep):
            continue
        try:
            if now - os.path.getmtime(d) < max_age_sec:
                continue
            _sh.rmtree(d, ignore_errors=True)
            n += 1
        except OSError:
            pass
    return n


_PENDING_DROPS: list[str] = []


def _drop_later(path: str) -> None:
    """把一个文件移出 *.parquet 视图：立即改名 .dropped。

    2026-12-22 的重复事故里，_PENDING_DROPS 攒到 flush_drops()（脚本结尾）才改名；
    索引进程在合并后、flush_drops 前被杀（或同一连接里 glob 缓存没刷新），
    新写的 part-<stamp>-json.parquet 就永久留在分区里，v_events 行数翻倍。
    现在先改 .dropped，被占用改名失败（Windows 共享冲突）就退回落队，结尾再试。
    """
    try:
        if os.path.exists(path):
            os.replace(path, path + ".dropped")
            return
    except OSError:
        pass
    _PENDING_DROPS.append(path)


def flush_drops() -> int:
    """把本轮没改成的旧分片再试一次（.dropped，不再被 *.parquet 视图读到）。

    正常路径在 _drop_later() 已经改掉了，这里只是兜底：dup 被占用的文件
    如果始终改不掉，调用方要把它当「分区仍是多文件」处理（见 audit_partitions）。
    """
    n = 0
    for f in list(_PENDING_DROPS):
        try:
            if os.path.exists(f):
                os.replace(f, f + ".dropped")
                n += 1
        except OSError:
            continue
    _PENDING_DROPS.clear()
    return n


def audit_partitions(events_dir: str) -> list[tuple[str, int]]:
    """自检：列出所有 *.parquet 文件数 > 1 的分区（视图会重复读）。"""
    import glob as _g
    bad = []
    for d in sorted(_g.glob(os.path.join(events_dir, "channel=*", "year=*"))):
        if not os.path.isdir(d):
            continue
        n = len(_g.glob(os.path.join(d, "*.parquet")))
        if n > 1:
            bad.append((d, n))
    return bad


def consolidate_partition(con, part_dir: str, affected=(), new_files=(),
                          keep="part-000.parquet") -> tuple[bool, str]:
    """把一个分区收敛成单个 part-000.parquet。

    affected  = 本次重新索引到的 live_key（旧文件里这些行要剔掉，避免重复）
    new_files = 本次刚写出的文件（原样保留，不受 affected 过滤）

    affected 为空时（--consolidate 清理存量），把分区内全部旧文件按
    (uid,ts,live_key,type,message,seq) 去重合并，保住新数据也不翻倍。
    """
    import glob as _g
    files = sorted(_g.glob(os.path.join(part_dir, "*.parquet")))
    if not files:
        return False, "空目录"
    target = os.path.join(part_dir, keep).replace("\\", "/")
    news = {os.path.abspath(f) for f in new_files}
    olds = [f for f in files if os.path.abspath(f) not in news]
    news_l = [f for f in files if os.path.abspath(f) in news]
    if len(files) == 1 and os.path.abspath(files[0]) == os.path.abspath(target):
        return False, "已是单文件"
    keys = [int(k) for k in affected if k]

    # 只剔「这次真的写出来了」的场次：如果某个场次在 todo 里但读出来 0 条
    # （data 临时读失败、目录被改名、parquet 正被其它进程重写…），把它的旧行留在
    # 原位，最多是旧一点，绝不能凭空删掉（2026-12-08 01:52 整片分区被抹成 0 行）。
    if news_l:
        try:
            got = {int(r[0]) for r in con.execute(
                "SELECT DISTINCT live_key FROM read_parquet(["
                + ",".join(_sq(f) for f in news_l) + "])").fetchall()}
            keys = [k for k in keys if k in got]
        except Exception:
            pass
    if news_l and not keys:
        # 新批次没写出任何受影响场次：旧数据原样保留，但这次新写的空文件必须移出
        # 视图 —— 否则它会和 part-000 并存，虽然内容为空也占一次 glob/读取，
        # 且下次再合并时它的 mtime 还是旧的，排查时误以为是有效分片。
        for f in news_l:
            if os.path.abspath(f) != os.path.abspath(target):
                _drop_later(f)
        return False, "新批次 0 条，跳过合并（保留旧数据）"

    # 全分区去重键（同一场写了两份文件时，逐行去重）：只在 affected 为空时兜底
    # （--consolidate 清理存量、或 news_l 为空的全量合并）。正常增量走 affected
    # 过滤，不会误删同秒真实连送。
    dedupe_cols = None
    if not keys:
        try:
            cols = [r[0] for r in con.execute(
                "DESCRIBE SELECT * FROM read_parquet([" + ",".join(_sq(f) for f in files)
                + "], union_by_name=true)").fetchall()]
            if {"uid", "ts", "live_key", "type", "message", "seq"} <= set(cols):
                dedupe_cols = ["uid", "ts", "live_key", "type", "message", "seq"]
        except Exception:
            dedupe_cols = None

    parts = []
    if olds:
        where = ("WHERE live_key NOT IN (" + ",".join(str(k) for k in keys) + ")") if keys else ""
        parts.append(f"SELECT * FROM read_parquet([{','.join(_sq(f) for f in olds)}], union_by_name=true) {where}")
    if news_l:
        parts.append(f"SELECT * FROM read_parquet([{','.join(_sq(f) for f in news_l)}], union_by_name=true)")
    if not parts:
        return False, "无可合并内容"

    body = " UNION ALL ".join(parts)
    if dedupe_cols:
        # 去重：同分区重复文件之间只留一行（用 row_number 而不是 DISTINCT，
        # 因为 parquet 的列类型可能小有差异）。
        part_expr = "PARTITION BY " + ", ".join(dedupe_cols)
        body = (f"SELECT * EXCLUDE (_rn) FROM (SELECT *, row_number() OVER ({part_expr}) AS _rn "
                f"FROM ({body})) WHERE _rn = 1")

    tmp = target + ".tmp"
    try:
        con.execute(f"COPY (SELECT * FROM ({body}) ORDER BY live_key, ts) "
                    f"TO {_sq(tmp)} (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 200000)")
        for _ in range(5):
            try:
                os.replace(tmp, target)
                break
            except PermissionError:
                time.sleep(0.3)
        else:
            raise PermissionError("target 被占用，重试 5 次仍失败")
    except Exception as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        # 合并失败：这次新写的分片如果留在 *.parquet 里就会和 part-000 重复，
        # 立即把它移出视图（哪怕 target 是旧的，至少不翻倍）。
        for f in list(files):
            if os.path.abspath(f) != os.path.abspath(target):
                _drop_later(f)
        return False, f"{type(e).__name__}: {str(e)[:80]}"
    # 合并完把旧分片「移出视图」而不是删除：
    #   ① 删除是这套系统里最容易失败的操作（被占用、被安全策略拦，一次删多了还会中断整个进程）
    #   ② 视图 glob 的是 *.parquet，改名为 .dropped 后立刻不再被读到
    #   ③ 真要回收空间，`cleanup_dropped.py` 按批删，不会撞阈值
    # 返回 "清理 N" 表示已移出视图的数量，日志里仍然直观。
    gone = 0
    for f in files:
        if os.path.abspath(f) == os.path.abspath(target):
            continue
        _drop_later(f)
        gone += 1
    return True, f"合并 {len(files)}→1，清理 {gone}"


def consolidate_all(con, events_dir: str, apply: bool) -> int:
    dirs = sorted(d for d in __import__("glob").glob(os.path.join(events_dir, "channel=*", "year=*"))
                  if os.path.isdir(d))
    multi = [d for d in dirs if len(__import__("glob").glob(os.path.join(d, "*.parquet"))) > 1]
    log(f"分区 {len(dirs)} 个，其中多文件 {len(multi)} 个")
    if not apply:
        for d in multi[:10]:
            log("  " + os.path.relpath(d, events_dir))
        log("预演结束，加 --apply 执行")
        return 0
    ok = 0
    for i, d in enumerate(multi, 1):
        changed, msg = consolidate_partition(con, d)
        if changed:
            ok += 1
        if i % 100 == 0:
            log(f"  {i}/{len(multi)}")
    log(f"合并完成（旧分片已改名 .dropped）：{ok} 个分区")
    return 0



def _acquire_index_lock(idx_dir: str) -> bool:
    """同一时间只允许一个索引进程。

    2026-12-09 12:12 踩过：日常维护的 build_index 和下播归档触发的自动索引
    同时跑，两个进程都走了「把 events 整目录改名成 events_old_<时间戳>、再重建」
    这条路，结果 events 只剩 994 个频道 / 858 万条（原 5,405 个 / 5,215 万条），
    数据没丢但索引废了。这里用 _index/.build.lock 做互斥，抢不到就直接退出。
    """
    import atexit
    lock = os.path.join(idx_dir, ".build.lock")
    os.makedirs(idx_dir, exist_ok=True)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
    except FileExistsError:
        alive = False
        try:
            pid = int((open(lock, encoding="utf-8").read() or "0").strip())
            if pid > 0:
                os.kill(pid, 0)        # 只看进程还在不在，不发信号
                alive = True
        except (ValueError, OSError):
            alive = False
        if alive:
            return False
        try:
            os.remove(lock)            # 残留锁（上次被杀），清掉重抢
        except OSError:
            return False
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
        except OSError:
            return False

    def _release():
        try:
            if (open(lock, encoding="utf-8").read().strip()
                    == str(os.getpid())):
                os.remove(lock)
        except OSError:
            pass

    atexit.register(_release)
    return True


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="构建分区分列式索引")
    p.add_argument("--root", default=DATA)
    p.add_argument("--incremental", action="store_true")
    p.add_argument("--only-channel", type=int, default=0, help="只重建某个频道")
    p.add_argument("--with-actors", action="store_true", help="额外生成每频道用户表")
    p.add_argument("--keep-staging", action="store_true", help="（兼容旧参数，现已默认保留）")
    p.add_argument("--clean-staging", action="store_true", help="删掉 _index/_staging 暂存文件")
    p.add_argument("--skip-events", action="store_true", help="只重建场次表")
    p.add_argument("--consolidate", action="store_true",
                   help="只做分区合并：把多文件分区收敛成 part-000.parquet")
    p.add_argument("--apply", action="store_true",
                   help="配合 --consolidate 使用：真的执行合并（默认预演）")
    p.add_argument("--delay", type=int, default=0,
                   help="等 N 秒再开始（archive_recorder 触发的自动索引用它错峰，"
                        "避免每场下播都立刻重建一次）")
    args = p.parse_args(argv)

    if args.delay > 0:
        # 上限 10 分钟：调用方按「距上次索引的剩余时间」算 delay，
        # 睡太久没意义（期间又会有新的归档进来）
        wait = min(int(args.delay), 600)
        log(f"延迟 {wait} 秒后开始（等这一波下播归档攒齐再建，避免反复重建）")
        time.sleep(wait)

    # 互斥：两个索引进程并发跑会把 events 分区互相改名/覆盖（2026-12-09 出过事）
    if not _acquire_index_lock(os.path.join(args.root, "_index")):
        log("已有另一个索引进程在跑，本次退出（并发索引会把 events 分区改坏）")
        return 0
    # 拿到锁就说明「排队的那个索引」开始跑了，清掉 pending 标记，
    # 让下次归档可以再排一个（见 archive_recorder.maybe_autoindex）
    try:
        os.remove(os.path.join(args.root, "_index", ".autoindex_pending"))
    except OSError:
        pass

    if args.consolidate:
        idx0 = os.path.join(args.root, "_index")
        ev0 = os.path.join(idx0, "events")
        if not os.path.isdir(ev0):
            log("没有 events 目录")
            return 1
        c0 = duckdb.connect()
        c0.execute("PRAGMA threads=4")
        n = consolidate_all(c0, ev0, args.apply)
        c0.close()
        return n

    root = os.path.abspath(args.root)
    idx = os.path.join(root, "_index")
    # 内存不足不做全量重建：跑到一半 OOM 会留下半套分区，
    # 而且旧分区已经被移走，索引直接残废（2026-12-07 就踩过，只能手工搬回来）。
    if not args.incremental:
        free = free_memory_mb()
        if 0 < free < 1500:
            log(f"可用内存只有 {free} MB，全量重建至少需要 1.5 GB")
            log("→ 先停掉录制端/网页，或改用 --incremental 只补增量")
            return 1
        if free > 0:
            log(f"可用内存 {free} MB")

    events_dir = os.path.join(idx, "events")
    # 全量重建必须先把旧分区挪走：以前只重写 part-000，增量留下的
    # part-<时间戳>.parquet 全都还在，视图 glob 到就重复计数
    # （2026-12-07：一场 985 条被算成 20,685 条，全库 4,600 万变 6,377 万）。
    if (not args.incremental and not args.only_channel
            and os.path.isdir(events_dir)):
        aside = events_dir + time.strftime("_old_%Y%m%d_%H%M%S")
        try:
            os.rename(events_dir, aside)
            log(f"旧分区已移开：{os.path.basename(aside)}")
        except OSError as e:
            log(f"! 旧分区移不开（{type(e).__name__}），本次结果可能含重复")
    # 每次运行用独立暂存目录：以前固定在 _index/_staging，上一轮残留的
    # live_key.jsonl 会被 `if exists: continue` 复用，导致把旧数据当新数据写进分区
    # （2026-12-07 复核时发现：同一场反复写 10 条，越写越多份）。
    staging = os.path.join(idx, "_staging", time.strftime("run-%Y%m%d_%H%M%S"))
    os.makedirs(events_dir, exist_ok=True)
    os.makedirs(staging, exist_ok=True)

    t0 = time.time()
    folders = None
    _hint = None
    if args.incremental:
        got = find_sessions_from_db(root)
        if got:
            folders, _hint = got
            log(f"发现 {len(folders):,} 个场次目录（来自 state.db）")
    if not folders:
        folders = find_sessions(root)
        log(f"发现 {len(folders):,} 个场次目录")
    if not os.path.exists(os.path.join(root, "state.db")):
        pass

    # 增量模式：目录没改过的场次直接沿用上次的行，不必重新解析。
    # 之前每次增量都要把 2.3 万个场次目录重新解析一遍（实测 105 秒），
    # 而这批场次里真正新增的往往只有几十个。
    old_rows: dict[str, dict] = {}
    _sess_pq = os.path.join(idx, "sessions.parquet").replace("\\", "/")
    if args.incremental and os.path.exists(_sess_pq):
        try:
            import duckdb as _dd
            _c = _dd.connect()
            _c.execute("PRAGMA threads=2")
            _m = os.path.getmtime(_sess_pq)
            for r in _c.execute(f"SELECT * FROM read_parquet('{_sess_pq}')").fetchall():
                d = dict(zip([x[0] for x in _c.description], r))
                _f = str(d.get("folder") or "")
                # sessions.parquet 里的 folder 是相对路径（uid/目录名），
                # 而 xml 导入写的是纯目录名，两种都要能对上
                if "/" not in _f and "\\" not in _f:
                    _f = f"{d.get('channel_uid')}/{_f}"
                old_rows[_f.replace("\\", "/")] = d
            _c.close()
            log(f"沿用上次场次行 {len(old_rows):,} 条（改过的才重解析）")
        except Exception as e:
            log(f"  ! 读旧场次表失败，退回全量解析：{type(e).__name__}")
            old_rows = {}
            _m = 0
    else:
        _m = 0

    def _row(folder: str) -> dict | None:
        # 目录名是「日期 标题」，理论上不同主播可能撞名，所以用 uid/目录 定位
        uid = os.path.basename(os.path.dirname(folder))
        key = f"{uid}/{os.path.basename(folder)}".replace("\\", "/")
        if old_rows:
            hit = old_rows.get(key)
            if hit and (not uid.isdigit() or int(hit.get("channel_uid") or 0) == int(uid)):
                # 用 state.db 的 updated_at 判断是否改过，避免 2.3 万次 stat（37 秒）
                up = (_hint or {}).get(key)
                if up is None:
                    try:
                        up = os.path.getmtime(folder)
                    except OSError:
                        return hit
                if up <= _m:
                    if "_year" not in hit:      # 旧场次行没有内部字段，补上
                        _st = int(hit.get("start_ts") or 0)
                        hit = dict(hit)
                        hit["_year"] = (time.strftime("%Y", time.localtime(_st / 1000))
                                        if _st else "unknown")
                    return hit
        globals()["_PARSE_N"] = globals().get("_PARSE_N", 0) + 1
        return session_row(folder, root)

    _t = time.time()
    rows = [r for r in (_row(f) for f in folders) if r]
    log(f"  解析元数据耗时 {time.time()-_t:.1f}s（真正重解析 {globals().get('_PARSE_N',0)} 场）")
    # 注意：曾经这里按 live_key 去重，理由是「同一场有两个目录」。
    # 2026-12-07 复核发现站不住 —— 扫了 2.4 万个 场次信息.json，liveId 重复 0 组，
    # 真正撞号的是老数据里 parquet 存的 live_key（站点时代的键规则不同）。
    # 按 live_key 去重会把两场真直播合成一场、并把另一场从场次表里抹掉，风险太大，撤掉。
    # 要检查目录重复，看「场次信息.json 的 liveId」而不是 live_key。

    if args.only_channel:
        rows = [r for r in rows if r["channel_uid"] == args.only_channel]
    log(f"解析元数据 {len(rows):,} 场")

    con = duckdb.connect()
    con.execute("PRAGMA threads=4")

    sessions_path = os.path.join(idx, "sessions.parquet").replace("\\", "/")
    known: dict[int, int] = {}
    if args.incremental and os.path.exists(sessions_path):
        for lk, rec in con.execute(
                f"SELECT live_key, records FROM read_parquet('{sessions_path}')").fetchall():
            known[int(lk)] = int(rec or 0)
        log(f"增量模式：已收录 {len(known):,} 场")

    # 除了新场次，还要重索引「归档文件被改写过」的场次。
    # 归档程序（archive_recorder）每次写完会往 .reindex_queue 里追加 live_key，
    # 这里消费掉 —— 比全量比对条数精确（老场次的 records 列本来就是 0，比不了）。
    stale: set[int] = set()
    if args.incremental and known:
        q = os.path.join(idx, ".reindex_queue")
        if os.path.exists(q):
            try:
                with open(q, encoding="utf-8") as f:
                    stale = {x.strip() for x in f if x.strip()}
                log(f"  归档改过的场次 {len(stale):,} 个，需重索引")
            except Exception as e:
                log(f"  ! 待重索引队列读取失败：{type(e).__name__}")

    todo = [r for r in rows
            if r["live_key"] not in known or r.get("live_id") in stale]
    _re = sum(1 for r in todo if r["live_key"] in known)
    log(f"待索引 {len(todo):,} 场" + (f"（其中 {_re} 场是条数变了，需重索引）" if _re else ""))

    # ---------------- 事件：按 (channel, year) 分组写分区文件
    if not args.skip_events and todo:
        groups: dict[tuple, list[dict]] = collections.defaultdict(list)
        for r in todo:
            groups[(r["channel_uid"], r["_year"])].append(r)

        total_events = 0
        fast_sessions = 0
        for gi, ((ch, year), items) in enumerate(sorted(groups.items()), 1):
            log(f"  → [{gi}/{len(groups)}] channel={ch} year={year} 开始（{len(items)} 场）")
            part_dir = os.path.join(events_dir, f"channel={ch}", f"year={year}")
            os.makedirs(part_dir, exist_ok=True)
            gstage = os.path.join(staging, f"{ch}_{year}")
            os.makedirs(gstage, exist_ok=True)

            # 新归档格式（events.parquet）直接进 duckdb，跳过 Python 解析
            pq_paths, slow_items = [], []
            for r in items:
                p = os.path.join(root, r["folder"], "events.parquet")
                xp = os.path.join(root, r["folder"], "records.extra.jsonl")
                # 有 extra 补录的场次必须走 load_records（parquet + extra 合并），
                # 否则快路径只读 parquet，会把 XML 导入的弹幕漏掉。
                has_extra = os.path.exists(xp) and os.path.getsize(xp) > 0
                if os.path.exists(p) and os.path.getsize(p) > 500 and not has_extra:
                    pq_paths.append(p)
                else:
                    slow_items.append(r)

            n_ev = 0
            stamp = int(time.time())
            files_written = []
            pcon = duckdb.connect()
            pcon.execute("PRAGMA threads=4")

            if pq_paths:
                name = f"part-{stamp}-pq.parquet" if args.incremental else "part-000.parquet"
                target = os.path.join(part_dir, name).replace("\\", "/")
                lst = "[" + ",".join(_sq(p) for p in pq_paths) + "]"
                pcon.execute(f"""
                    COPY (
                        SELECT uid, ts, live_key, type,
                               coalesce(payload_kind, 0) AS payload_kind,
                               CAST(0 AS INTEGER) AS seq,
                               coalesce(uname, '') AS uname,
                               coalesce(message, '') AS message,
                               coalesce(price, 0) AS price,
                               coalesce(cnt, 0) AS "count"
                        FROM read_parquet({lst}, union_by_name=true)
                        ORDER BY live_key, ts
                    ) TO {_sq(target)} (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 200000)
                """)
                n_ev += pcon.execute(
                    f"SELECT count(*) FROM read_parquet({_sq(target)})").fetchone()[0]
                fast_sessions += len(pq_paths)
                files_written.append(target)

            if slow_items:
                for r in slow_items:
                    sp = os.path.join(gstage, f"{r['live_key']}.jsonl")
                    if os.path.exists(sp) and os.path.getsize(sp) > 0:
                        continue
                    try:
                        recs = load_records(os.path.join(root, r["folder"]))
                    except Exception as e:
                        log(f"  ! 读取失败 {r['folder']}: {e}")
                        continue
                    with open(sp, "w", encoding="utf-8") as f:
                        for ev in recs:
                            f.write(json.dumps({
                                "uid": ev.get("uid") or 0, "ts": ev.get("ts") or 0,
                                "live_key": r["live_key"], "type": ev.get("type") or 0,
                                "payload_kind": ev.get("payloadKind") or 0,
                                "seq": ev.get("seq") or 0, "uname": ev.get("uname") or "",
                                "message": ev.get("message") or "",
                                "price": float(ev.get("price") or 0),
                                "count": int(ev.get("count") or 0),
                            }, ensure_ascii=False) + "\n")
                    n_ev += len(recs)

                sfiles = [os.path.join(gstage, f) for f in os.listdir(gstage) if f.endswith(".jsonl")]
                if sfiles:
                    name = (f"part-{stamp}-json.parquet" if args.incremental
                            else ("part-001.parquet" if pq_paths else "part-000.parquet"))
                    target = os.path.join(part_dir, name).replace("\\", "/")
                    cols = ", ".join(f"'{k}': '{v}'" for k, v in EVENT_COLS.items())
                    pcon.execute(f"""
                        COPY (
                            SELECT uid, ts, live_key, type, payload_kind, seq, uname, message, price, "count"
                            FROM read_json({_sq(os.path.join(gstage.replace(chr(92), '/'), '*.jsonl'))},
                                           format='newline_delimited', columns={{{cols}}})
                            ORDER BY live_key, ts
                        ) TO {_sq(target)} (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 200000)
                    """)
                    files_written.append(target)

            if not files_written:
                pcon.close()
                continue
            total_events += n_ev
            # 写完立刻把该分区收敛成单文件：重复索引也不会产生第二份。
            # 注意 pcon 必须还活着 —— 之前 pcon.close() 写在这段前面，
            # 合并永远抛异常被 except 吞掉，于是每次增量都在攒重复分片（2026-12-07 的 21 倍）。
            try:
                _ch, _msg = consolidate_partition(
                    pcon, part_dir, [it["live_key"] for it in items], files_written)
                # 删不掉旧分片 = 索引会重复计数，必须喊出来（2026-12-07 就是这么悄悄涨到 21 倍的）
                if _ch and "清理 0" in str(_msg) and not str(_msg).startswith("合并 1→1"):
                    log(f"  ! {os.path.basename(part_dir)} 旧分片没删掉（{_msg}），"
                        f"索引会重复，请手动清理或跑 --consolidate")
                if not _ch and "已是单文件" not in str(_msg):
                    log(f"  ! 分区合并失败 {part_dir}: {_msg}")
            except Exception as _e:
                log(f"  ! 分区合并失败 {part_dir}: {type(_e).__name__}: {_e}")
            pcon.close()
            # 合并成功后新分片已被删掉（这才是正常的），统计时跳过不存在的
            sz = sum(os.path.getsize(t) for t in files_written if os.path.exists(t)) / 1024 / 1024
            log(f"  [{gi}/{len(groups)}] channel={ch} {year}: {len(items)} 场 "
                f"(parquet {len(pq_paths)}/旧格式 {len(slow_items)}) / {n_ev:,} 条 → {sz:.1f} MB")
        log(f"事件写入完成：{total_events:,} 条（其中 {fast_sessions:,} 场走 parquet 直读）")
        # 消费完就清空队列：以前没人清，1,428 个 live_id 在队列里越堆越多，
        # 于是每一轮增量都把同一批场次重写一次 —— 每次都多一次「读失败把分区抹掉」的机会。
        if args.incremental and stale:
            qp = os.path.join(idx, ".reindex_queue")
            try:
                open(qp, "w", encoding="utf-8").close()
                log(f"  重索引队列已清空（本轮消费 {len(stale):,} 个）")
            except OSError as e:
                log(f"  ! 队列清空失败（{type(e).__name__}），下轮还会重索引同一批")
        # 暂存目录可能上千个文件，批量删除容易被安全策略拦下并中断整个重建；
        # 默认保留，需要清理时显式传 --clean-staging。
        # 暂存目录不在这里自动删：一次 rmtree 动辄上千个文件，会触发
        # 「批量删除需确认」的保护（安全策略直接中断整个重建，2026-12-07 踩过）。
        # 要清理用 cleanup_staging.py（它按批删，不会撞阈值），维护菜单.bat 的日常维护里已接。
        if args.clean_staging:
            try:
                shutil.rmtree(staging, ignore_errors=True)
            except BaseException as e:
                log(f"  ! 暂存目录未清理（{type(e).__name__}），用 cleanup_staging.py")
        _pruned = prune_staging(idx, keep=staging if not args.clean_staging else "")
        if _pruned:
            log(f"  已清掉 {_pruned} 个过期的暂存目录（_staging/run-*，6 小时前）")

    # ---------------- 场次表
    if rows and not args.skip_events:
        con.execute("""CREATE OR REPLACE TABLE s (live_key BIGINT, live_id VARCHAR, channel_uid BIGINT,
                       channel_name VARCHAR, title VARCHAR, start_ts BIGINT, stop_ts BIGINT,
                       folder VARCHAR, records INTEGER, danmaku INTEGER, enter INTEGER,
                       paid_total DOUBLE, watch_count INTEGER, max_online INTEGER,
                       is_merged BOOLEAN, version_count INTEGER)""")
        _t = time.time()
        _vals = [tuple(r[c] for c in SESSION_COLS) for r in rows]
        _ph = "(" + ",".join("?" * len(SESSION_COLS)) + ")"
        for _i in range(0, len(_vals), 500):
            _chunk = _vals[_i:_i + 500]
            con.execute("INSERT INTO s VALUES " + ",".join([_ph] * len(_chunk)),
                        [x for t in _chunk for x in t])
        log(f"  场次表插入耗时 {time.time()-_t:.1f}s")
        if args.incremental and os.path.exists(sessions_path):
            con.execute(f"""
                COPY (SELECT * FROM s UNION ALL
                      SELECT * FROM read_parquet('{sessions_path}')
                      WHERE live_key NOT IN (SELECT live_key FROM s)
                      ORDER BY start_ts DESC)
                TO '{sessions_path}.tmp' (FORMAT PARQUET, COMPRESSION ZSTD)""")
            os.replace(sessions_path + ".tmp", sessions_path)
        else:
            con.execute(f"COPY (SELECT * FROM s ORDER BY start_ts DESC) TO '{sessions_path}' "
                        f"(FORMAT PARQUET, COMPRESSION ZSTD)")
        log(f"场次表：{len(rows):,} 行")

    # ---------------- 每频道用户表（可选）
    ev_glob = os.path.join(events_dir, "**", "*.parquet").replace("\\", "/")
    if args.with_actors and os.path.isdir(events_dir):
        adir = os.path.join(idx, "actors")
        os.makedirs(adir, exist_ok=True)
        for ch in sorted({r["channel_uid"] for r in rows}):
            g = os.path.join(events_dir, f"channel={ch}", "**", "*.parquet").replace("\\", "/")
            con.execute(f"""
                COPY (
                    SELECT channel, uid, arg_max(uname, ts) uname, count(*) events,
                           sum(CASE WHEN type=0 THEN 1 ELSE 0 END) messages,
                           min(ts) first_ts, max(ts) last_ts, count(DISTINCT live_key) live_count
                    FROM read_parquet('{g}', hive_partitioning=true, union_by_name=true)
                    WHERE uid > 0 GROUP BY channel, uid
                ) TO '{os.path.join(adir, f'channel={ch}.parquet').replace(chr(92), '/')}'
                (FORMAT PARQUET, COMPRESSION ZSTD)""")
        log("用户表（分频道）写入完成")

    # ---------------- DuckDB 视图
    db_path = os.path.join(idx, "danmakus.duckdb")
    if os.path.exists(db_path):
        os.remove(db_path)
    db = duckdb.connect(db_path)
    db.execute(f"CREATE VIEW sessions AS SELECT * FROM read_parquet('{sessions_path}')")
    # union_by_name 会让 duckdb 逐文件统一 schema，实测多花 ~900ms/查询；
    # 索引文件由本脚本按固定 10 列写出，schema 一致，默认不开。
    extra = ", hive_partitioning=true"
    try:
        db.execute(f"SELECT * FROM read_parquet({_sq(ev_glob)}{extra}) LIMIT 0")
    except Exception:
        extra += ", union_by_name=true"
        log("! events 分区 schema 不一致，已回退 union_by_name")
    db.execute(f"CREATE VIEW events AS SELECT * FROM read_parquet({_sq(ev_glob)}{extra})")
    db.execute("""CREATE VIEW v_events AS
                  SELECT e.*, s.live_id, s.title, s.channel_name, s.folder
                  FROM events e JOIN sessions s USING (live_key)""")
    if os.path.isdir(os.path.join(idx, "actors")):
        db.execute(f"CREATE VIEW actors AS SELECT * FROM read_parquet("
                   f"'{os.path.join(idx, 'actors', '*.parquet').replace(chr(92), '/')}', "
                   f"hive_partitioning=true, union_by_name=true)")
    n_ev = db.execute("SELECT count(*) FROM events").fetchone()[0]
    n_ch = db.execute("SELECT count(DISTINCT channel) FROM events").fetchone()[0]
    n_s = db.execute("SELECT count(*) FROM sessions").fetchone()[0]
    db.close()
    _dn = flush_drops()
    if _dn:
        log(f"  合并出的旧分片已移出视图 {_dn:,} 个（.dropped，可用 cleanup 脚本回收）")
    # 自检：视图 glob 的是 *.parquet，一个分区里多于一个文件 = 同一场事件会被读两遍。
    # 2026-12-22 实测 901 个 part-*-json.parquet 与 part-000 100% 重叠、v_events 放大 0.5%。
    # 这里只报警不自动处理（合并/改名需要单独确认），别让重复悄悄留在库里。
    _bad = audit_partitions(events_dir)
    if _bad:
        log(f"  ! 自检：{len(_bad):,} 个分区仍是多文件（v_events 会重复计数），"
            f"跑 build_index.py --consolidate --apply 清理")
        for _d, _n in _bad[:5]:
            log(f"      {os.path.relpath(_d, events_dir)}：{_n} 个 parquet")
    log(f"索引完成：{n_ev:,} 条事件 / {n_ch:,} 个频道 / {n_s:,} 场，耗时 {time.time() - t0:.0f}s")
    log(f"索引目录：{idx}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
