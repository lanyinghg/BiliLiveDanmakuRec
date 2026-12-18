# -*- coding: utf-8 -*-
"""整场打包导出：把一场（或多场）直播整理成「能被导入器整场吃回去」的目录结构。

为什么要单独一个模块：以前 `webapp.api_export` 只能一次发一个文件，
表情、封面、场次信息各自散落，收文件的人得自己拼目录才能用。
这里把「一场」当成一个包裹（package）来组装：

    2026-12-06 23-38-21 好久不见u！/
        场次信息.json          ← 元信息（live/channel/stats，导入时优先读它）
        封面.jpg               ← 可选
        records.extra.jsonl.gz ← 互动数据（默认）
        events.parquet         ← 互动数据（默认，带 11 列元信息）
        原始数据.msgpack.gz     ← 互动数据（默认，官方格式，表情是图）
        互动数据.csv / .txt / .xml  ← 可选，给人看的

产物两种形态：写到磁盘目录（Server 在本机，直接落盘最快），或打成 zip 下载。
目录名/文件名与 `backup/<uid>/<场次目录>/` 完全一致 —— 导出的文件夹可以原样
搬回 backup 里，也能被 `lib/import_pack.py` 自动识别。
"""
from __future__ import annotations

import io
import json
import os
import re
import time
import zipfile

from lib.event import TYPE_NAMES, encode_full

# ---- 可选的数据格式（顺序即界面上的顺序）
FORMATS: dict[str, str] = {
    "msgpack": "msgpack（官方格式·表情带图）",
    "jsonlgz": "JSONL.GZ（归档同款）",
    "parquet": "Parquet（索引同款）",
    "jsonl": "JSONL（明文）",
    "csv": "CSV（Excel）",
    "txt": "纯文本",
    "xml": "XML（录播姬兼容）",
}
DEFAULT_FORMATS = ("msgpack", "jsonlgz", "parquet")

# 包裹里各成员的标准文件名（与 backup 目录一致，导入器按这个认）
NAME_META = "场次信息.json"
NAME_COVER = "封面.jpg"
NAME_MANIFEST = "_导出清单.json"


def safe_name(s: str, limit: int = 60) -> str:
    """Windows 目录名：去掉非法字符且不能以点/空格结尾。"""
    s = re.sub(r'[\\/:*?"<>|]', "_", (s or "").strip())[:limit]
    return s.strip().strip(".").strip() or "无标题"


def folder_name(sess: dict) -> str:
    """场次目录名：`YYYY-MM-DD HH-MM-SS 标题`（与 backup/ 里的命名一致）。"""
    start = int(sess.get("start_ts") or 0)
    dt = time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(start / 1000)) if start else "未开始"
    return f"{dt} {safe_name(sess.get('title') or '未命名')}"


# ---------------------------------------------------------------- 元信息

def build_meta(sess: dict, recs: list[dict], source: str = "export") -> dict:
    """场次信息.json 的内容（与 archive_recorder/import_recorder 写的结构一致）。"""
    by = {}
    for r in recs:
        t = int(r.get("type") or 0)
        by[t] = by.get(t, 0) + 1
    paid = round(sum(float(r.get("price") or 0)
                     for r in recs if int(r.get("type") or 0) in (1, 2, 3)), 2)
    start = int(sess.get("start_ts") or 0)
    stop = int(sess.get("stop_ts") or 0)
    return {
        "live": {
            "liveId": sess.get("live_id") or "",
            "title": sess.get("title") or "",
            "startDate": start, "stopDate": stop,
            "watchCount": int(sess.get("watch_count") or 0),
            "maxOnlineCount": int(sess.get("max_online") or 0),
            "totalIncome": round(float(sess.get("total_income") or paid), 2),
            "danmakusCount": by.get(0, 0),
        },
        "channel": {
            "uId": int(sess.get("channel_uid") or 0),
            "uName": sess.get("channel_name") or "",
            "roomId": int(sess.get("room_id") or sess.get("channel_uid") or 0),
        },
        "stats": {"records": len(recs), "danmaku": by.get(0, 0),
                  "enter": by.get(4, 0), "gift": by.get(1, 0),
                  "guard": by.get(2, 0), "sc": by.get(3, 0), "paidTotal": paid},
        "source": source,
        "exportedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()),
    }


# ---------------------------------------------------------------- 各格式

def _jsonl_bytes(recs: list[dict]) -> bytes:
    out = io.BytesIO()
    for r in recs:
        t = int(r.get("type") or 0)
        out.write((json.dumps({
            "ts": int(r.get("ts") or 0), "type": t,
            "typeName": TYPE_NAMES.get(t, ""),
            "uid": int(r.get("uid") or 0), "uname": r.get("uname") or "",
            "message": r.get("message") or "", "price": float(r.get("price") or 0),
            "count": int(r.get("count") or 0), "emoji": r.get("emoji") or "",
        }, ensure_ascii=False) + "\n").encode("utf-8"))
    return out.getvalue()


def _jsonlgz_bytes(recs: list[dict]) -> bytes:
    import gzip
    return gzip.compress(_jsonl_bytes(recs), compresslevel=6, mtime=0)


def _msgpack_bytes(sess: dict, recs: list[dict]) -> bytes:
    """官方 /full 结构。表情必须走 payloadKind=2 + emojis 表（encode_full 负责还原）。"""
    import gzip
    chan = {"uId": int(sess.get("channel_uid") or 0),
            "uName": sess.get("channel_name") or "",
            "roomId": int(sess.get("room_id") or sess.get("channel_uid") or 0)}
    live = {"liveId": sess.get("live_id") or "", "title": sess.get("title") or "",
            "coverUrl": sess.get("cover_url") or "",
            "startDate": int(sess.get("start_ts") or 0),
            "stopDate": int(sess.get("stop_ts") or 0),
            "isFinish": True, "isFull": True,
            "danmakusCount": sum(1 for r in recs if int(r.get("type") or 0) == 0),
            "watchCount": int(sess.get("watch_count") or 0),
            "totalIncome": float(sess.get("total_income") or 0),
            "maxOnlineCount": int(sess.get("max_online") or 0)}
    return gzip.compress(encode_full(chan, live, recs), compresslevel=6, mtime=0)


def _csv_bytes(recs: list[dict]) -> bytes:
    import csv as _csv
    sbuf = io.StringIO()
    w = _csv.writer(sbuf, lineterminator="\r\n")
    w.writerow(["时间", "类型", "用户ID", "用户名", "内容", "价格(元)", "数量", "表情"])
    for r in recs:
        t = int(r.get("type") or 0)
        ts = int(r.get("ts") or 0)
        w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts / 1000)) if ts else "",
                    TYPE_NAMES.get(t, t), int(r.get("uid") or 0), r.get("uname") or "",
                    r.get("message") or "",
                    f"{float(r.get('price') or 0):.2f}" if t in (1, 2, 3) else "",
                    int(r.get("count") or 0) or "", r.get("emoji") or ""])
    # BOM：Excel 双击打开中文不乱码（与单文件导出一致）
    return b"\xef\xbb\xbf" + sbuf.getvalue().encode("utf-8")


def _txt_bytes(recs: list[dict]) -> bytes:
    out = io.BytesIO()
    for r in recs:
        t = int(r.get("type") or 0)
        ts = int(r.get("ts") or 0)
        hh = time.strftime("%H:%M:%S", time.localtime(ts / 1000)) if ts else "--:--:--"
        who = r.get("uname") or str(r.get("uid") or "匿名")
        msg = (r.get("message") or "").replace("\r", " ").replace("\n", " ")
        if t == 0:
            line = f"[{hh}] {who}: {msg}"
        elif t == 4:
            line = f"[{hh}] {who} 进入直播间"
        elif t in (1, 2, 3):
            line = f"[{hh}] {who} {TYPE_NAMES.get(t, '')} {msg} x{int(r.get('count') or 1)}"
        else:
            line = f"[{hh}] {who} {TYPE_NAMES.get(t, t)} {msg}"
        out.write((line + "\n").encode("utf-8"))
    return out.getvalue()


def _xml_bytes(sess: dict, recs: list[dict]) -> bytes:
    def esc(x) -> str:
        return (str(x or "").replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;").replace('"', "&quot;"))
    start = int(sess.get("start_ts") or 0)
    lines = ['<?xml version="1.0" encoding="utf-8"?>', "<i>", "<metadata>",
             "  <platform>Bilibili</platform>",
             f"  <video_start_time>{start}</video_start_time>",
             f"  <live_start_time>{start}</live_start_time>",
             f"  <room_title>{esc(sess.get('title'))}</room_title>",
             f"  <user_name>{esc(sess.get('channel_name'))}</user_name>",
             f"  <room_id>{int(sess.get('room_id') or sess.get('channel_uid') or 0)}</room_id>",
             "</metadata>"]
    for r in recs:
        t = int(r.get("type") or 0)
        ts = int(r.get("ts") or 0)
        rel = f"{max(0.0, (ts - start) / 1000.0):.3f}"
        who, uid = esc(r.get("uname")), int(r.get("uid") or 0)
        msg = esc(r.get("message"))
        price = float(r.get("price") or 0)
        if t == 0:
            lines.append(f'<d p="{rel},1,25,16777215,{ts},0,{uid},{uid},0" '
                         f'user="{who}" uid="{uid}" timestamp="{ts}">{msg}</d>')
        elif t == 1:
            lines.append(f'<gift ts="{rel}" user="{who}" uid="{uid}" '
                         f'giftname="{msg}" giftcount="{int(r.get("count") or 1)}" '
                         f'price="{price * 1000:.0f}" timestamp="{ts}"/>')
        elif t == 2:
            lines.append(f'<guard ts="{rel}" user="{who}" uid="{uid}" '
                         f'level="3" count="{int(r.get("count") or 1)}" '
                         f'price="{price * 1000:.0f}" timestamp="{ts}"/>')
        elif t == 3:
            lines.append(f'<sc ts="{rel}" price="{price * 1000:.0f}" user="{who}" '
                         f'uid="{uid}" timestamp="{ts}">{msg}</sc>')
        elif t == 4:
            lines.append(f'<d p="{rel},1,25,16777215,{ts},0,{uid},{uid},0" '
                         f'user="{who}" uid="{uid}" timestamp="{ts}">进入直播间</d>')
    lines.append("</i>")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _parquet_bytes(sess: dict, recs: list[dict]) -> bytes:
    """events.parquet：11 列元信息 + 事件列，和归档写出来的完全同构。"""
    import tempfile
    import duckdb

    def sq(v) -> str:
        return "'" + str(v if v is not None else "").replace("'", "''") + "'"

    lk = int(sess.get("live_key") or 0)
    meta = ", ".join([
        f"cast({lk} as BIGINT) as live_key", sq(sess.get("live_id")) + " as live_id",
        f"cast({int(sess.get('channel_uid') or 0)} as BIGINT) as channel_uid",
        sq(sess.get("channel_name")) + " as channel_name", sq(sess.get("title")) + " as title",
        f"cast({int(sess.get('start_ts') or 0)} as BIGINT) as start_ts",
        f"cast({int(sess.get('stop_ts') or 0)} as BIGINT) as stop_ts",
        f"cast({float(sess.get('total_income') or 0)} as DOUBLE) as total_income",
        f"cast({int(sess.get('watch_count') or 0)} as BIGINT) as watch_count",
        f"cast({int(sess.get('max_online') or 0)} as BIGINT) as max_online",
        sq(sess.get("cover_url")) + " as cover_url",
    ])
    cols = {"ts": "BIGINT", "type": "SMALLINT", "uid": "BIGINT", "uname": "VARCHAR",
            "message": "VARCHAR", "price": "DOUBLE", "count": "INTEGER",
            "emoji": "VARCHAR", "payloadKind": "SMALLINT"}
    sel = (f"select ts, type, uid, uname, message, coalesce(price,0) price, "
           f"coalesce(\"count\",1) cnt, coalesce(emoji,'') emoji, "
           f"coalesce(payloadKind,0) payload_kind, {meta} "
           f"from read_json(?, format='newline_delimited', columns={cols})")
    tmpd = tempfile.mkdtemp(prefix="pk_pq_")
    jl = os.path.join(tmpd, "rows.jsonl")
    out = os.path.join(tmpd, "out.parquet")
    try:
        with open(jl, "w", encoding="utf-8") as f:
            for r in recs:
                t = int(r.get("type") or 0)
                f.write(json.dumps({
                    "ts": int(r.get("ts") or 0), "type": t,
                    "uid": int(r.get("uid") or 0), "uname": r.get("uname") or "",
                    "message": r.get("message") or "",
                    "price": float(r.get("price") or 0),
                    "count": int(r.get("count") or 1),
                    "emoji": r.get("emoji") or "",
                    "payloadKind": int(r.get("payloadKind") or (2 if r.get("emoji") else 0)),
                }, ensure_ascii=False) + "\n")
        con = duckdb.connect()
        con.execute("set threads=2")
        con.execute(f"copy ({sel}) to {sq(out)} (format parquet, compression zstd)", [jl])
        con.close()
        with open(out, "rb") as f:
            return f.read()
    finally:
        for p in (out, jl):
            try:
                os.remove(p)
            except OSError:
                pass
        try:
            os.rmdir(tmpd)
        except OSError:
            pass


def data_bytes(fmt: str, sess: dict, recs: list[dict]) -> bytes:
    if fmt == "msgpack":
        return _msgpack_bytes(sess, recs)
    if fmt == "jsonlgz":
        return _jsonlgz_bytes(recs)
    if fmt == "jsonl":
        return _jsonl_bytes(recs)
    if fmt == "parquet":
        return _parquet_bytes(sess, recs)
    if fmt == "csv":
        return _csv_bytes(recs)
    if fmt == "txt":
        return _txt_bytes(recs)
    if fmt == "xml":
        return _xml_bytes(sess, recs)
    raise ValueError(f"不支持的格式 {fmt}")


DATA_FILENAME = {
    "msgpack": "原始数据.msgpack.gz",
    "jsonlgz": "records.extra.jsonl.gz",
    "jsonl": "records.extra.jsonl",
    "parquet": "events.parquet",
    "csv": "互动数据.csv",
    "txt": "互动数据.txt",
    "xml": "互动数据.xml",
}


# ---------------------------------------------------------------- 组装

def build_entries(sess: dict, recs: list[dict], *, parts: set[str],
                  fmts: list[str], folder: str, cover_bytes: bytes | None,
                  source: str = "export") -> list[tuple[str, bytes]]:
    """一场 → [(相对路径, 内容)]，相对路径的第一段是场次目录名。"""
    entries: list[tuple[str, bytes]] = []
    if "meta" in parts:
        entries.append((f"{folder}/{NAME_META}",
                        json.dumps(build_meta(sess, recs, source),
                                   ensure_ascii=False, indent=2).encode("utf-8")))
    if "cover" in parts and cover_bytes:
        entries.append((f"{folder}/{NAME_COVER}", cover_bytes))
    for fmt in fmts:
        if fmt not in DATA_FILENAME:
            continue
        entries.append((f"{folder}/{DATA_FILENAME[fmt]}", data_bytes(fmt, sess, recs)))
    return entries


def zip_entries(entries: list[tuple[str, bytes]], top: str = "") -> bytes:
    """打成 zip；top 为空表示直接放根下。deflate 压缩，mtime 固定（可复现）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        dirs = set()
        for name, data in entries:
            arc = f"{top}/{name}" if top else name
            # 显式补目录项：部分解压工具靠它建空目录
            parent = arc.rsplit("/", 1)[0] if "/" in arc else ""
            while parent and parent not in dirs:
                dirs.add(parent)
                z.writestr(zipfile.ZipInfo(parent + "/"), b"")
                parent = parent.rsplit("/", 1)[0] if "/" in parent else ""
            zi = zipfile.ZipInfo(arc, date_time=time.localtime()[:6])
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            z.writestr(zi, data)
    return buf.getvalue()


def write_entries(target: str, entries: list[tuple[str, bytes]]) -> int:
    """条目直接落到磁盘。返回写入文件数。已存在同名文件则覆盖（重导同一场是幂等的）。"""
    n = 0
    for name, data in entries:
        p = os.path.join(target, *name.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
        n += 1
    return n
