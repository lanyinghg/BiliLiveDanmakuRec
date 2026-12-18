#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""体检：环境 + 索引对账 + 抽样核对 + 空间占用，一次跑完。

设计原则（来自 2026-12-07 那次索引写乱的教训）：
  · 只读，不改任何数据 —— 排查工具绝不能有副作用
  · 先横向对账（索引 / 归档 parquet / state.db），再谈修
  · 结论要能直接指向「哪一层脏了」

用法
    python healthcheck.py            # 完整体检
    python healthcheck.py --quick    # 跳过分区级对账（省 20 秒）
    python healthcheck.py --sample 50
"""
from __future__ import annotations

import argparse
import glob
import os
import shutil
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lib.paths import DATA, STATE_DB          # noqa: E402

IDX = os.path.join(DATA, "_index")
DB_PATH = os.path.join(IDX, "danmakus.duckdb")
SESSIONS_PQ = os.path.join(IDX, "sessions.parquet")


def ok(msg: str) -> None:
    print(f"  [OK]   {msg}")


def warn(msg: str) -> None:
    print(f"  [!]    {msg}")


def bad(msg: str) -> None:
    print(f"  [X]    {msg}")


def mb(n: float) -> str:
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.2f} GB"
    return f"{n / 1024 ** 2:.0f} MB"


def dir_size(path: str, limit: int = 200000) -> tuple[int, int]:
    """(字节数, 文件数)。文件太多时只看前 limit 个，够判断量级了。"""
    total = n = 0
    for base, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(base, f))
                n += 1
            except OSError:
                pass
            if n >= limit:
                return total, n
    return total, n


# ------------------------------------------------------------------ 1. 环境
def check_env() -> bool:
    print("\n[1/4] 环境")
    healthy = True
    try:
        from build_index import free_memory_mb
        free = free_memory_mb()
        if free < 0:
            warn("无法读取可用内存（非 Windows）")
        elif free < 1500:
            warn(f"可用内存 {free} MB —— 低于 1.5 GB，全量重建会被内存闸拒绝")
            healthy = False
        else:
            ok(f"可用内存 {free} MB")
    except Exception as e:
        warn(f"内存检查失败：{e}")

    try:
        du = shutil.disk_usage(DATA)
        ratio = du.free / du.total * 100
        (ok if ratio > 10 else warn)(f"磁盘剩余 {mb(du.free)}（{ratio:.0f}%）")
        if ratio <= 10:
            healthy = False
    except Exception as e:
        warn(f"磁盘检查失败：{e}")

    for name, path in (("state.db", STATE_DB), ("索引库", DB_PATH),
                       ("场次表", SESSIONS_PQ)):
        (ok if os.path.exists(path) else bad)(f"{name}：{'存在' if os.path.exists(path) else '缺失'}")
        if not os.path.exists(path):
            healthy = False

    # 录制端 / 网页 是否在跑（端口的占用者就是它们）
    import socket

    def port_open(p: int) -> bool:
        s = socket.socket()
        s.settimeout(0.4)
        try:
            return s.connect_ex(("127.0.0.1", p)) == 0
        finally:
            s.close()

    (ok if port_open(8787) else warn)("网页 8787 " + ("在跑" if port_open(8787) else "没跑（重建索引时本来就该停）"))
    hb = os.path.join(HERE, "recorder", "data", "monitor.heartbeat")
    if os.path.exists(hb):
        try:
            age = time.time() - int(open(hb).read().strip() or 0)
            (ok if age < 120 else warn)(f"录制端心跳 {age:.0f}s 前")
        except Exception:
            warn("录制端心跳文件读不出来")
    else:
        warn("没有录制端心跳文件（可能没在录制）")
    return healthy


# ------------------------------------------------------- 2. 索引 vs 归档 对账
def check_reconcile(quick: bool = False) -> tuple[bool, dict]:
    print("\n[2/4] 索引 vs 归档 对账")
    try:
        import duckdb
    except Exception as e:
        bad(f"duckdb 不可用：{e}")
        return False, {}

    con = duckdb.connect(DB_PATH, read_only=True)
    con.execute("PRAGMA disable_progress_bar")
    idx_total = con.execute("SELECT count(*) FROM events").fetchone()[0]
    idx_sess = con.execute("SELECT count(*) FROM sessions").fetchone()[0]

    t = time.time()
    files = {}
    pq_total = 0
    try:
        for fn, n in con.execute(
                "SELECT file_name, num_rows FROM parquet_file_metadata(?)",
                [os.path.join(DATA, "*", "*", "events.parquet").replace("\\", "/")]).fetchall():
            key = os.path.relpath(fn.replace("/", os.sep), DATA).replace("\\", "/")
            if key.endswith("/events.parquet"):
                key = key[: -len("/events.parquet")]      # 去掉文件名，只留 场次目录
            files[key] = int(n or 0)
            pq_total += int(n or 0)
    except Exception as e:
        warn(f"读 parquet 元数据失败：{type(e).__name__}: {e}")
        files = {}
    meta_sec = time.time() - t

    print(f"  索引 {idx_total:,} 条 / {idx_sess:,} 场")
    if files:
        print(f"  归档 parquet {pq_total:,} 条 / {len(files):,} 个文件（元数据读取 {meta_sec:.1f}s）")
    gap = idx_total - pq_total if files else 0
    gap_pct = (gap / pq_total * 100) if pq_total else 0
    if files:
        # 旧格式场次（只有 jsonl/msgpack、没有 parquet）会天然让索引比 parquet 多，
        # 但量级只有几万条。超过 2% 基本就是「重复分片」——2026-12-07 那次是 20,685 vs 985。
        if gap < 0:
            bad(f"索引比 parquet 少 {-gap:,} 条 —— 有场次没进索引，跑一次 --incremental")
        elif gap_pct <= 2:
            ok(f"索引比 parquet 多 {gap:,} 条（{gap_pct:.1f}%）—— 旧格式场次的正常范围")
        else:
            bad(f"索引比 parquet 多 {gap:,} 条（{gap_pct:.1f}%）—— 超出旧格式场次的正常量级，"
                f"大概率是重复分片，需要全量重建")

    # 幽灵频道：索引里还在、但主播已被删除（移出名单时只删了 events/channel=xxx，
    # 之后一旦有增量把队列里的 live_id 重新索引，分区就复活了）
    ghost = []
    try:
        import sqlite3 as _sq3
        _c = _sq3.connect(f"file:{STATE_DB}?mode=ro", uri=True)
        alive = {r[0] for r in _c.execute("SELECT uid FROM channels")}
        _c.close()
        for ch, n, k in con.execute(
                "SELECT channel, count(*), count(DISTINCT live_key) FROM events GROUP BY 1").fetchall():
            if ch not in alive:
                ghost.append((ch, n, k))
        ghost.sort(key=lambda x: -x[1])
    except Exception as e:
        warn(f"幽灵频道检查失败：{type(e).__name__}")
    result = {"ghost_channels": ghost,
              "ghost_events": sum(n for _, n, _ in ghost),
              "index_total": idx_total, "parquet_total": pq_total,
              "sessions": idx_sess, "gap": gap, "gap_pct": gap_pct,
              "inflated": files and gap_pct > 2}
    if ghost:
        bad(f"{len(ghost)} 个「幽灵频道」：主播已删除但索引里还有 "
            f"{sum(n for _, n, _ in ghost):,} 条（最大 {ghost[0][0]}，{ghost[0][1]:,} 条）")
        print("        → 这些频道在网页上还能搜到；清理方式见 README §8")
    else:
        ok("索引里没有已删主播的残留")

    if quick or not files:
        print("  （--quick：跳过分区级比对）")
        con.close()
        return not result.get("inflated"), result

    # live_key 级：谁的索引条数和归档对不上
    t = time.time()
    idx_by_lk = {r[0]: r[1] for r in con.execute(
        "SELECT live_key, count(*) FROM events GROUP BY 1").fetchall()}
    sess = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT live_key, folder, records FROM sessions").fetchall()}
    con.close()

    # 反查表：folder -> live_key（之前用 next() 逐个扫，2.3 万 × 2.4 万 = 5 亿次比较，
    # 跑不完就等于没查，还假装「全部一致」）
    by_folder = {f: lk for lk, (f, _r) in sess.items() if f}
    bad_rows = []
    for folder, n_pq in files.items():
        hit = by_folder.get(folder)
        if hit is None:
            continue
        n_ix = idx_by_lk.get(hit, 0)
        if n_ix != n_pq:
            bad_rows.append((n_ix - n_pq, folder, n_pq, n_ix, sess[hit][1]))
    bad_rows.sort(key=lambda x: -abs(x[0]))
    result["mismatch"] = len(bad_rows)
    result["mismatch_sec"] = time.time() - t

    if not bad_rows:
        ok("每一场的索引条数都和归档 parquet 一致")
    else:
        bad(f"{len(bad_rows):,} 场条数对不上（按偏差排序，前 10）：")
        for diff, folder, n_pq, n_ix, rec in bad_rows[:10]:
            print(f"        {folder[:44]:<46} parquet {n_pq:>7,} | 索引 {n_ix:>7,} | 差 {diff:+,}")
        print("        → 索引多：旧分片没清干净，全量重建；索引少：跑 --incremental")
    return (len(bad_rows) == 0 and not result.get("inflated")), result


# ------------------------------------------------------------------ 3. 抽样
def check_sample(n: int = 20) -> bool:
    print(f"\n[3/4] 抽样 {n} 场逐条核对（索引 vs parquet 行数）")
    import duckdb
    con = duckdb.connect(DB_PATH, read_only=True)
    con.execute("PRAGMA disable_progress_bar")
    rows = con.execute(
        "SELECT live_key, folder, records FROM sessions "
        "WHERE records > 0 ORDER BY random() LIMIT ?", [n]).fetchall()
    con.close()
    if not rows:
        warn("索引里没有可抽样的场次")
        return True

    q = duckdb.connect()
    q.execute("PRAGMA disable_progress_bar")
    bad_n = 0
    for lk, folder, rec in rows:
        p = os.path.join(DATA, folder or "", "events.parquet").replace("\\", "/")
        if not os.path.exists(p):
            print(f"        {str(folder)[:44]:<46} 无 parquet（旧格式，跳过）")
            continue
        n_pq = q.execute("SELECT count(*) FROM read_parquet(?)", [p]).fetchone()[0]
        c = duckdb.connect(DB_PATH, read_only=True)
        n_ix = c.execute("SELECT count(*) FROM events WHERE live_key=?", [lk]).fetchone()[0]
        c.close()
        same = n_pq == n_ix
        if not same:
            bad_n += 1
        print(f"        {str(folder)[:44]:<46} parquet {n_pq:>7,} | 索引 {n_ix:>7,}  {'一致' if same else '不一致'}")
    if bad_n:
        bad(f"{bad_n}/{len(rows)} 场不一致")
        return False
    ok(f"{len(rows)} 场全部一致")
    return True


# --------------------------------------------------------------- 4. 空间占用
def check_space() -> None:
    print("\n[4/4] 空间占用（这些是可回收的）")

    def show(label: str, pattern: str) -> None:
        paths = glob.glob(pattern)
        if not paths:
            return
        total = 0
        cnt = 0
        for p in paths:
            if os.path.isdir(p):
                b, n = dir_size(p)
                total += b
                cnt += n
            else:
                try:
                    total += os.path.getsize(p)
                    cnt += 1
                except OSError:
                    pass
        flag = "  ← 可删" if label in ("隔离区", "半成品分区", "旧分区", "暂存目录", "旧索引") else ""
        print(f"        {label:<8} {mb(total):>9}  {cnt:>7,} 文件  {pattern.replace(DATA, 'data')}{flag}")

    show("隔离区", os.path.join(IDX, "_quarantine"))
    show("半成品分区", os.path.join(IDX, "events_partial_*"))
    show("旧分区", os.path.join(IDX, "events_old_*"))
    show("暂存目录", os.path.join(IDX, "_staging*"))
    show("旧索引", os.path.join(DATA, "_index.junk*"))
    show("原件归档", os.path.join(DATA, "_archive"))

    idx_b, idx_n = dir_size(os.path.join(IDX, "events"))
    print(f"        {'索引分区':<8} {mb(idx_b):>9}  {idx_n:>7,} 文件  data/_index/events（在用，别删）")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="跳过分区级对账")
    ap.add_argument("--sample", type=int, default=20)
    a = ap.parse_args()

    print("=" * 62)
    print("  BiliLiveDanmakuRec · 体检")
    print(f"  数据目录 {DATA}")
    print("=" * 62)

    t0 = time.time()
    env_ok = check_env()
    rec_ok, stats = check_reconcile(a.quick)
    smp_ok = check_sample(a.sample)
    check_space()

    print("\n" + "=" * 62)
    verdict = env_ok and rec_ok and smp_ok
    if verdict:
        print(f"  结论：健康（{time.time() - t0:.0f}s）")
    else:
        print(f"  结论：有问题，见上面的 [X] / [!]（{time.time() - t0:.0f}s）")
        if stats.get("inflated"):
            print(f"  索引膨胀 {stats.get('gap_pct', 0):.1f}% → 全量重建（python build_index.py）")
        if stats.get("mismatch"):
            print("  索引偏差 → 挑录制低谷跑一次：python build_index.py（会先移走旧分区）")
        if not env_ok:
            print("  环境不足 → 停掉录制端/网页，腾出内存与磁盘再重建")
    print("=" * 62)
    return 0 if verdict else 1


if __name__ == "__main__":
    sys.exit(main())
