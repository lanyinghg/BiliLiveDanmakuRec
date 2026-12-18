# -*- coding: utf-8 -*-
"""录制库的写操作闸门。

背景（2026-12-09）：归档曾经在循环里开事务、最后才 commit，把整个录制库锁了
6 小时，那段录制端写不进任何弹幕。归档侧已经改成毫秒级事务，但**录制库的写者
不止归档** —— 导入、补礼物、修时间戳、按 uid 删除，这些手动脚本如果正在录的时候
跑，同样会长时间占写锁。

所以统一在这里加一道闸门：动录制库之前先看有没有 `status='recording'` 的场次，
有就拒绝执行（除非显式 --force）。宁可让手动脚本晚点跑，也别再把热库锁住。
"""
from __future__ import annotations

import os
import sqlite3

REC_DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "recorder", "data", "danmakus_local.sqlite3")


class RecordingBusy(RuntimeError):
    """录制库正在被录制端写，拒绝执行写操作。"""


def recording_sessions(db_path: str = REC_DB, uid: int | None = None) -> list[tuple]:
    """返回正在录制的场次（live_key, uname, event_count）。库不存在时返回空。"""
    if not os.path.exists(db_path):
        return []
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    except Exception:
        return []
    try:
        sql = ("SELECT live_key, coalesce(uname,''), coalesce(event_count,0) "
               "FROM sessions WHERE status='recording'")
        args: tuple = ()
        if uid:
            sql += " AND uid=?"
            args = (int(uid),)
        return con.execute(sql + " ORDER BY event_count DESC", args).fetchall()
    except Exception:
        return []
    finally:
        con.close()


def assert_idle(db_path: str = REC_DB, uid: int | None = None,
                force: bool = False, action: str = "写录制库") -> None:
    """有场次正在录就抛 RecordingBusy；force=True 时只警告不拦。"""
    live = recording_sessions(db_path, uid)
    if not live:
        return
    names = "、".join(f"{u or k}（{n} 条）" for k, u, n in live[:5])
    more = f" 等 {len(live)} 场" if len(live) > 5 else ""
    msg = (f"现在有 {len(live)} 个场次正在录制：{names}{more}。\n"
           f"{action}会长时间占用录制库的写锁，导致录制端丢弹幕。\n"
           f"请等它们下播后再跑，或加 --force 强制执行（可能丢数据）。")
    if force:
        print("⚠️  " + msg.replace("\n", "\n   "))
        return
    raise RecordingBusy(msg)
