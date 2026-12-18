# -*- coding: utf-8 -*-
"""批量导入：自动认格式，把「单文件 / 整场目录 / 压缩包」吃回 backup 体系。

支持的来源（优先级从高到低，同一场里按这个顺序挑一个来读）：

    events.parquet          本项目归档格式，自带 11 列元信息 —— 信息最全
    records.extra.jsonl.gz  归档同款（gzip）
    records.extra.jsonl     录制端/导入器写出的明文
    原始数据.msgpack(.gz)   官方 /full 结构（表情在 emojis 表里）
    互动数据.json           {records:[...]} 或直接数组
    互动数据.csv            本页面导出的 CSV（中文表头）
    互动数据.xml            录播姬 v3 结构 / 本页面导出的 XML
    互动数据.txt            只有文本，无法还原 uid 与类型 —— 明确拒收（不猜）

一个「单元（unit）」= 一个场次目录，或单独一个数据文件。
目录里有 场次信息.json 就以它为准（liveId/主播/标题/起止时间），否则依次从
parquet 的元信息列、msgpack 头、目录名（`2026-12-06 23-38-21 标题`）、
父目录名（纯数字当主播 uid）里推断。

导入 = 合并，不是覆盖：已有同 liveId 的场次时按 (ts,type,uid,message) 取并集，
条数只增不减；写完重写 records.extra.jsonl.gz + events.parquet 并登记 state.db，
最后把这批 liveId 塞进增量索引队列（由调用方起 build_index --incremental）。
"""
from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import sqlite3
import time
import uuid as _uuid
import zipfile

from lib.event import TYPE_NAMES, decode_full, read_raw
from lib import rec_src, emoji_map

# 单元里出现这些名字就算「这是一场的数据」
DATA_NAMES = ("events.parquet", "records.extra.jsonl.gz", "records.extra.jsonl",
              "互动数据.json", "互动数据.csv", "互动数据.txt", "互动数据.xml",
              "records.jsonl", "records.jsonl.gz")
RAW_NAMES = ("原始数据.msgpack", "原始数据.msgpack.gz", "原始数据.msgpack.xz")
META_NAME = "场次信息.json"
COVER_NAME = "封面.jpg"
MANIFEST_NAME = "_导出清单.json"

# 优先级：越靠前越权威（"raw" = 原始数据.msgpack）
SRC_ORDER = ("parquet", "jsonlgz", "jsonl", "raw", "json", "csv", "xml")
SRC_LABEL = {"parquet": "events.parquet", "jsonlgz": "records.extra.jsonl.gz",
             "jsonl": "records.extra.jsonl", "raw": "原始数据.msgpack",
             "json": "互动数据.json", "csv": "互动数据.csv", "xml": "互动数据.xml",
             "recxml": "录播姬 XML", "txt": "互动数据.txt"}

IMG_EXT = (".jpg", ".jpeg", ".png", ".webp")


def _num(v, default=0):
    try:
        if isinstance(v, bool):
            return default
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _ms(v) -> int:
    """时间字段归一成毫秒。秒/毫秒都认（<1e11 当秒）。"""
    n = _num(v, 0)
    if not n:
        return 0
    return n * 1000 if n < 100_000_000_000 else n


def _safe_name(s: str, limit: int = 60) -> str:
    s = re.sub(r'[\\/:*?"<>|]', "_", (s or "").strip())[:limit]
    return s.strip().strip(".").strip() or "无标题"


# ---------------------------------------------------------------- 扫描

def _is_data_file(name: str) -> bool:
    low = name.lower()
    if name in DATA_NAMES or name in RAW_NAMES:
        return True
    return (low.endswith(".parquet") or low.endswith(".jsonl") or
            low.endswith(".jsonl.gz") or ".msgpack" in low)


def scan(root: str, max_depth: int = 5, max_sessions: int = 400) -> list[dict]:
    """把一个目录/文件拆成若干单元。

    返回 [{dir, files:{kind:path}, name}]，files 的 key 见 SRC_ORDER 与 "raw"/"meta"/"cover"。
    目录名以 `_` 开头（_archive/_index/…）不看，压缩包里的 __MACOSX 也跳过。

    **录播姬目录单独走一条路**：`<根>/<roomId>-<主播名>/录制-…xml` 这种平铺结构里
    一场直播是「同前缀的 xml + cover + flv」，而且常被切段，必须按时间合并 ——
    交给 `lib/rec_src.py` 拆成一场一个 unit（kind="recorder"）。
    """
    root = os.path.abspath(root)
    if os.path.isfile(root):
        if root.lower().endswith(".zip"):
            return []           # zip 要先解压，由调用方处理
        if rec_src.parse_name(os.path.basename(root)):
            return rec_src.scan_root(root, max_sessions)
        return [{"dir": os.path.dirname(root), "name": os.path.basename(root),
                 "files": _pick_files([os.path.basename(root)],
                                      os.path.dirname(root), single=True)}]

    # 整个根就是录播姬目录：单房间，或「一堆 <roomId>-<名> 子目录」的录制根
    if rec_src.is_recorder_dir(root) or rec_src.is_recorder_root(root):
        return rec_src.scan_root(root, max_sessions)

    units: list[dict] = []
    rec_budget = [max_sessions]

    for cur, dirs, files in os.walk(root):
        depth = cur[len(root):].count(os.sep)
        dirs[:] = [d for d in dirs
                   if not d.startswith(("_", ".")) and d != "__MACOSX"]
        if depth >= max_depth:
            dirs[:] = []
        picked = _pick_files(files, cur)
        if picked and picked.get("recxml"):
            # 录播姬房间目录：拆成一场一个 unit，并把它从遍历里剪掉
            us = rec_src.scan_dir(cur, rec_budget[0])
            units += us
            rec_budget[0] = max(0, rec_budget[0] - len(us))
            dirs[:] = []
            continue
        if picked:
            units.append({"dir": cur, "name": os.path.basename(cur) or os.path.basename(root),
                          "files": picked})
        elif cur == root:
            # 根下只有一个数据文件（名字不规范）：当成「单文件一场」
            cand = _pick_files(files, root, single=True)
            if any(k != "cover" for k in cand):
                units.append({"dir": root, "name": os.path.basename(root), "files": cand})
    return units


def _pick_files(files: list[str], folder: str, single: bool = False) -> dict:
    """在一个目录里挑出「这场」的文件，返回 {kind: 绝对路径}。"""
    got: dict[str, str] = {}
    for f in files:
        p = os.path.join(folder, f)
        if f == META_NAME and os.path.isfile(p):
            got["meta"] = p
        elif f == COVER_NAME and os.path.isfile(p):
            got["cover"] = p
        elif f in RAW_NAMES:
            got.setdefault("raw", p)
        elif f in ("records.extra.jsonl.gz", "records.jsonl.gz"):
            got.setdefault("jsonlgz", p)
        elif f in ("records.extra.jsonl", "records.jsonl"):
            got.setdefault("jsonl", p)
        elif f == "events.parquet":
            got.setdefault("parquet", p)
        elif f in ("互动数据.json",):
            got.setdefault("json", p)
        elif f in ("互动数据.csv",):
            got.setdefault("csv", p)
        elif f in ("互动数据.txt",):
            got.setdefault("txt", p)
        elif f in ("互动数据.xml",):
            got.setdefault("xml", p)
        elif rec_src.parse_name(f):
            # 录播姬的 录制-…xml：单独一类，配对同前缀的 cover
            info = rec_src.parse_name(f)
            if info["kind"] == "xml":
                got.setdefault("recxml", []).append(p)
        elif single and _is_data_file(f):
            low = f.lower()
            if low.endswith(".parquet"):
                got.setdefault("parquet", p)
            elif low.endswith(".gz"):
                got.setdefault("jsonlgz", p)
            elif ".msgpack" in low:
                got.setdefault("raw", p)
            elif low.endswith(".jsonl"):
                got.setdefault("jsonl", p)
            elif low.endswith(".json"):
                got.setdefault("json", p)
            elif low.endswith(".csv"):
                got.setdefault("csv", p)
            elif low.endswith(".xml"):
                got.setdefault("xml", p)
        elif single and f.lower().endswith(IMG_EXT):
            got.setdefault("cover", p)
    return got


def extract_zip(zip_path: str, dest: str) -> str:
    """解压到 dest（防路径穿越）。返回解压出来的顶层目录。"""
    os.makedirs(dest, exist_ok=True)
    base = os.path.abspath(dest)
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/"):
                continue
            target = os.path.abspath(os.path.join(base, *name.split("/")))
            if not target.startswith(base + os.sep) and target != base:
                continue
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
    return dest


def ensure_root(path: str, workdir: str) -> tuple[str, bool]:
    """把「一个 zip / 一个只放了 zip 的目录」摊开成能扫描的目录树。

    返回 (root, 是否建了临时解压目录)。临时目录由调用方决定何时删。
    用户直接给的文件夹原样返回 —— 绝不动别人的目录。
    """
    p = os.path.abspath(path)
    if os.path.isfile(p):
        if not p.lower().endswith(".zip"):
            return p, False
        dest = os.path.join(workdir, "unzip")
        shutil.rmtree(dest, ignore_errors=True)
        extract_zip(p, dest)
        return dest, True
    # 目录里只有压缩包（拖进来的就是一个 zip 被解到暂存区）
    if not scan(p):
        zips = [f for f in os.listdir(p) if f.lower().endswith(".zip")]
        if len(zips) == 1:
            dest = os.path.join(workdir, "unzip")
            shutil.rmtree(dest, ignore_errors=True)
            extract_zip(os.path.join(p, zips[0]), dest)
            return dest, True
    return p, False


# ---------------------------------------------------------------- 解析

def _rows_parquet(path: str) -> tuple[list[dict], dict]:
    import duckdb
    con = duckdb.connect()
    try:
        cols = {r[0] for r in con.execute(
            "describe select * from read_parquet(?)", [path]).fetchall()}
        cnt = "cnt" if "cnt" in cols else ("count" if "count" in cols else None)
        pk = "payload_kind" if "payload_kind" in cols else None
        sel = ["ts", "type", "uid", "uname", "message"]
        sel.append(f"coalesce({cnt},1)" if cnt else "1")
        sel.append("emoji" if "emoji" in cols else "''")
        sel.append(f"coalesce({pk},0)" if pk else "0")
        sel.append("coalesce(price,0)" if "price" in cols else "0")
        rows = con.execute(
            f"select {', '.join(sel)} from read_parquet(?) order by ts",
            [path]).fetchall()
        meta = {}
        if {"channel_uid", "live_id", "start_ts"} <= cols:
            m = con.execute(
                "select live_key, live_id, channel_uid, channel_name, title, "
                "start_ts, stop_ts, total_income, watch_count, max_online, cover_url "
                "from read_parquet(?) limit 1", [path]).fetchone()
            meta = {"live_key": m[0], "live_id": m[1], "channel_uid": m[2],
                    "channel_name": m[3], "title": m[4], "start_ts": m[5],
                    "stop_ts": m[6], "total_income": m[7], "watch_count": m[8],
                    "max_online": m[9], "cover_url": m[10]}
    finally:
        con.close()
    out = []
    for ts, typ, uid, uname, msg, cnt_v, emoji, pk_v, price in rows:
        out.append({"ts": int(ts or 0), "type": int(typ or 0),
                    "uid": int(uid or 0), "uname": uname or "",
                    "message": msg or "", "count": int(cnt_v or 1),
                    "emoji": emoji or "", "payloadKind": int(pk_v or 0),
                    "price": float(price or 0)})
    return out, meta


def _row_from_dict(o: dict) -> dict | None:
    ts = _ms(o.get("ts") or o.get("sendDate") or o.get("time") or o.get("timestamp"))
    if not ts:
        return None
    typ = o.get("type")
    if typ is None or (isinstance(typ, str) and not typ.strip().isdigit()):
        # 只有中文类型名（typeName）时反查；认不出就当弹幕
        rev = {v: k for k, v in TYPE_NAMES.items()}
        typ = rev.get(str(o.get("typeName") or "").strip(), 0)
    return {
        "ts": ts,
        "type": _num(typ, 0),
        "uid": _num(o.get("uid") or o.get("uId") or 0),
        "uname": str(o.get("uname") or o.get("uName") or ""),
        "message": str(o.get("message") or o.get("text") or o.get("msg") or ""),
        "price": float(o.get("price") or 0),
        "count": _num(o.get("count") or o.get("num") or 1, 1) or 1,
        "emoji": str(o.get("emoji") or ""),
        "payloadKind": _num(o.get("payloadKind") or 0),
    }


def _rows_jsonl(path: str) -> list[dict]:
    opener = gzip.open if path.lower().endswith(".gz") else open
    out = []
    with opener(path, "rt", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            if isinstance(o, dict):
                r = _row_from_dict(o)
                if r:
                    out.append(r)
    return out


def _rows_msgpack(path: str) -> tuple[list[dict], dict]:
    folder = os.path.dirname(path)
    name = os.path.basename(path)
    if name != "原始数据.msgpack":
        # read_raw 只认标准名；这里把当前文件临时当作它读
        data = open(path, "rb").read()
        if path.lower().endswith(".gz"):
            data = gzip.decompress(data)
        elif path.lower().endswith(".xz"):
            import lzma
            data = lzma.decompress(data)
        decoded = decode_full(data)
    else:
        decoded = decode_full(read_raw(folder))
    recs = []
    for it in decoded["danmakus"]:
        recs.append({"ts": int(it.get("ts") or 0), "type": int(it.get("type") or 0),
                     "uid": int(it.get("uid") or 0), "uname": it.get("uname") or "",
                     "message": it.get("message") or "", "price": float(it.get("price") or 0),
                     "count": int(it.get("count") or 1), "emoji": it.get("emoji") or "",
                     "payloadKind": int(it.get("payloadKind") or 0)})
    ch, lv = decoded["channel"], decoded["live"]
    meta = {"live_id": lv.get("liveId") or "", "title": lv.get("title") or "",
            "start_ts": int(lv.get("startDate") or 0), "stop_ts": int(lv.get("stopDate") or 0),
            "total_income": float(lv.get("totalIncome") or 0),
            "watch_count": int(lv.get("watchCount") or 0),
            "max_online": int(lv.get("maxOnlineCount") or 0),
            "cover_url": lv.get("coverUrl") or "",
            "channel_uid": int(ch.get("uId") or 0), "channel_name": ch.get("uName") or "",
            "room_id": int(ch.get("roomId") or 0)}
    return recs, meta


def _rows_json(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    items = data.get("records") if isinstance(data, dict) else data
    out = []
    for o in (items or []):
        if isinstance(o, dict):
            r = _row_from_dict(o)
            if r:
                out.append(r)
    return out


def _rows_csv(path: str) -> list[dict]:
    import csv as _csv
    out = []
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
        for o in _csv.DictReader(f):
            ts = o.get("时间") or o.get("ts") or ""
            ms = 0
            if ts:
                for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
                    try:
                        ms = int(time.mktime(time.strptime(ts, fmt)) * 1000)
                        break
                    except ValueError:
                        continue
            if not ms:
                continue
            tname = (o.get("类型") or "").strip()
            rev = {v: k for k, v in TYPE_NAMES.items()}
            typ = rev.get(tname)
            if typ is None:
                typ = _num(tname, 0)
            out.append({"ts": ms, "type": int(typ or 0),
                        "uid": _num(o.get("用户ID") or o.get("uid") or 0),
                        "uname": o.get("用户名") or "", "message": o.get("内容") or "",
                        "price": float(o.get("价格(元)") or 0) or 0.0,
                        "count": _num(o.get("数量") or 1, 1) or 1,
                        "emoji": o.get("表情") or "", "payloadKind": 0})
    return out


def _rows_xml(path: str) -> tuple[list[dict], dict]:
    """录播姬 XML：<d p="相对秒,..."> / <gift> / <guard> / <sc>。

    v3 元信息在 <metadata>，v2 在 <BililiveRecorderRecordInfo roomid= name= …>；
    两种都要认，否则「文件夹里没有主播信息」时连房间号和名字都读不到。
    """
    import xml.etree.ElementTree as ET
    root = ET.parse(path).getroot()
    md = root.find("metadata") or {}
    def mt(tag, d=0):
        e = root.find(f"metadata/{tag}")
        return _num(e.text, d) if e is not None else d
    start = mt("live_start_time") or mt("video_start_time")
    meta = {"title": (root.findtext("metadata/room_title") or "").strip(),
            "channel_name": (root.findtext("metadata/user_name") or "").strip(),
            "room_id": mt("room_id"), "start_ts": start}
    # v2：属性里带 roomid / name / title / start_time（老录播姬）
    info = root.find("BililiveRecorderRecordInfo")
    if info is not None:
        meta["room_id"] = meta["room_id"] or _num(info.get("roomid") or info.get("roomId"))
        meta["channel_name"] = meta["channel_name"] or (info.get("name") or "").strip()
        meta["title"] = meta["title"] or (info.get("title") or "").strip()
        if not start:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
                try:
                    start = int(time.mktime(time.strptime(info.get("start_time") or "", fmt)) * 1000)
                    break
                except ValueError:
                    continue
            meta["start_ts"] = start
    out = []
    for e in root:
        tag = e.tag
        if tag == "d":
            p = (e.get("p") or "").split(",")
            rel = float(p[0]) if p and p[0] else 0.0
            ts = int(e.get("timestamp") or 0) or int(start + rel * 1000)
            out.append({"ts": ts, "type": 0, "uid": _num(e.get("uid")),
                        "uname": e.get("user") or "", "message": (e.text or ""),
                        "price": 0.0, "count": 1, "emoji": "", "payloadKind": 0})
        elif tag in ("gift", "guard", "sc"):
            ts = int(e.get("timestamp") or 0) or int(start + float(e.get("ts") or 0) * 1000)
            typ = {"gift": 1, "guard": 2, "sc": 3}[tag]
            msg = (e.get("giftname") if tag == "gift" else "") or (e.text or "")
            out.append({"ts": ts, "type": typ, "uid": _num(e.get("uid")),
                        "uname": e.get("user") or "", "message": msg or "",
                        "price": float(_num(e.get("price"))) / 1000.0,
                        "count": _num(e.get("giftcount") or e.get("count") or 1, 1) or 1,
                        "emoji": "", "payloadKind": {1: 3, 2: 4, 3: 5}[typ]})
    return out, meta


# ---------------------------------------------------------------- 单元 → 场次

def read_unit(unit: dict, db=None) -> dict:
    """把一个单元读成 {sess, recs, src, warn}。src 是实际用的来源。

    录播姬目录（kind="recorder"）走 `lib/rec_src.py`：它认得
    `录制-<roomId>-<日期>-<时间>-<毫秒>-<标题>.xml` 这一套命名，
    并把同一场被切开的多个段落合起来、配好同前缀的封面。
    """
    if unit.get("kind") == "recorder":
        return rec_src.read_unit(unit, db)
    files = unit["files"]
    warn: list[str] = []
    recs: list[dict] = []
    src = ""
    hint: dict = {}

    for key in SRC_ORDER:
        p = files.get(key)
        if not p or not os.path.exists(p):
            continue
        try:
            if key == "parquet":
                recs, meta = _rows_parquet(p)
                hint.update({k: v for k, v in meta.items() if v not in (None, "")})
            elif key in ("jsonlgz", "jsonl"):
                recs = _rows_jsonl(p)
            elif key == "raw":
                recs, meta = _rows_msgpack(p)
                hint.update({k: v for k, v in meta.items() if v not in (None, "")})
            elif key == "json":
                recs = _rows_json(p)
            elif key == "csv":
                recs = _rows_csv(p)
            elif key == "xml":
                recs, meta = _rows_xml(p)
                hint.update({k: v for k, v in meta.items() if v not in (None, "")})
        except Exception as e:
            warn.append(f"{SRC_LABEL.get(key, key)} 解析失败：{type(e).__name__}: {e}")
            continue
        if recs:
            src = key
            break

    if not recs:
        if "txt" in files and not warn:
            warn.append("只有纯文本（互动数据.txt）：还原不出 uid 与类型，已跳过")
        return {"sess": {}, "recs": [], "src": "", "warn": warn, "name": unit["name"]}

    # ---- 元信息：场次信息.json > 数据自带 > 目录名推断
    meta_json = {}
    if files.get("meta"):
        try:
            meta_json = json.load(open(files["meta"], encoding="utf-8"))
        except Exception as e:
            warn.append(f"场次信息.json 读不了：{type(e).__name__}")
    live = (meta_json.get("live") or {}) if isinstance(meta_json, dict) else {}
    chan = (meta_json.get("channel") or {}) if isinstance(meta_json, dict) else {}

    uid = _num(chan.get("uId") or hint.get("channel_uid") or 0)
    uname = chan.get("uName") or hint.get("channel_name") or ""
    room_id = _num(chan.get("roomId") or hint.get("room_id") or 0)
    uid_from = ""
    if not uid:
        # 父目录名是纯数字 → 当主播 uid（backup/<uid>/<场次>/ 的结构）
        dpath = os.path.abspath(unit["dir"])
        parent = os.path.basename(os.path.dirname(dpath))
        self_name = os.path.basename(dpath)
        if parent.isdigit():
            uid, uid_from = int(parent), "父目录名"
        else:
            # 目录名形如「12345-主播名」：从单元目录自身 / 父目录 / 单元名拿房间号和名字
            for cand in (self_name, parent, unit.get("name") or ""):
                mdir = re.match(r"^(\d{2,})-(.*)$", cand)
                if mdir:
                    room_id = room_id or int(mdir.group(1))
                    uname = uname or mdir.group(2).strip()
                    break
    if not uid and room_id:
        # 「文件夹里没有主播信息」的核心兜底：房间号 → UID（本地库 + B站接口），
        # 同时用接口返回的主播名补 XML 里没有 name 的情况。
        try:
            import room2uid
            uid, uname2, uid_from = room2uid.resolve_info(room_id, uname)
            uname = uname or uname2
            if uid:
                uid_from = "room2uid:" + uid_from
        except Exception:
            pass
    title = (live.get("title") or hint.get("title") or "").strip()
    start = _ms(live.get("startDate") or hint.get("start_ts")) or min(r["ts"] for r in recs)
    stop = _ms(live.get("stopDate") or hint.get("stop_ts")) or max(r["ts"] for r in recs)
    if not title or title == "无标题":
        # 目录名 `2026-12-06 23-38-21 标题` → 取标题
        m = re.match(r"^\d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2} (.+)$", unit["name"] or "")
        title = m.group(1) if m else (title or "导入场次")
    live_id = str(live.get("liveId") or hint.get("live_id") or "").strip()
    if not live_id:
        live_id = str(_uuid.uuid5(_uuid.NAMESPACE_URL, f"import:{uid}:{start}"))
    # 不在这里去重：源文件里的重复行（同毫秒同用户同内容）是历史数据的一部分，
    # 保留 1:1 才不会让「导进来再导回去」条数变化。去重交给合并时的 seen 集合
    # （重复导入同一份包 → 新增 0 条，幂等）和页面上的「去重」按钮。
    dedup = sorted(recs, key=lambda r: r["ts"])

    return {
        "sess": {"live_id": live_id, "channel_uid": uid, "channel_name": uname,
                 "room_id": room_id or uid,
                 "title": title, "start_ts": start, "stop_ts": stop,
                 "danmakus": sum(1 for r in dedup if r["type"] == 0),
                 "total_income": float(live.get("totalIncome") or hint.get("total_income") or 0),
                 "watch_count": _num(live.get("watchCount") or hint.get("watch_count") or 0),
                 "max_online": _num(live.get("maxOnlineCount") or hint.get("max_online") or 0),
                 "cover_url": live.get("coverUrl") or hint.get("cover_url") or ""},
        "recs": dedup, "src": src, "warn": warn, "name": unit["name"],
        "cover": files.get("cover") or "", "raw_meta": meta_json,
        "start_hint": start, "live_key_hint": hint.get("live_key"),
        "uid_from": uid_from, "room_id": room_id,
    }


# 认「同一场」用两个窗口：
#   · 严格 2 分钟：XML 和库里都有真时间时，正常就差几秒；
#   · 宽松 1 小时：回放标题只写到「19点场」，开播却可能是 19:59:59，
#     按整点估出来的 start 会差近 1 小时（2026-12-11 用户指出的情况）。
MATCH_STRICT_MS = 120_000
MATCH_LOOSE_MS = 3_600_000
# 宽松窗口里若有两场差得不多（谁都不明显更近），就不硬认 —— 认错会把数据
# 并进另一场，比多一条重复更难收拾。这个差值算「明显更近」。
MATCH_CLEAR_GAP_MS = 900_000

# find_existing 顺带说明「这次是怎么认上的」，probe 拿去在页面上标一行
_LAST_MATCH: dict = {}


def _looks_like_hour(start: int) -> bool:
    """start 是不是「整点估出来的」。

    回放标题只给到小时，页面就按 HH:00:00 填；epoch 毫秒对整点是对齐的
    （UTC+8 是整小时偏移），所以取模就能看出来。留 1 分钟余量容忍秒级取整。
    """
    try:
        return int(start) % 3_600_000 <= 60_000
    except (TypeError, ValueError):
        return False


def _span_overlaps(a_start, a_stop, b_start, b_stop, slack: int = 300_000) -> bool:
    """两份数据的时段有没有交集（各放宽 5 分钟）。

    用途：宽松窗口里别把「上一场刚结束、这一场新开的」认成同一场。
    真的同一场（回放估的时间偏早）两边的结束时间仍然落在同一段里。
    任何一边没时长，就不拿它拦（返回 True）。
    """
    try:
        a_start, a_stop = int(a_start or 0), int(a_stop or 0)
        b_start, b_stop = int(b_start or 0), int(b_stop or 0)
    except (TypeError, ValueError):
        return True
    if not (a_start and a_stop and b_start and b_stop):
        return True
    return a_start - slack <= b_stop and b_start - slack <= a_stop


def find_existing(db, sess: dict) -> dict | None:
    """在 state.db 里找「同一场」。

    依次试：
      1. liveId 精确；
      2. 开播时间 ±2 分钟；
      3. 开播时间 1 小时以内（回放整点估算的情况），但要「明显最近」才算数；
      4. 新的一段落在某场时段内（录播姬按断流切段）。

    命中时 `_LAST_MATCH` 里留一句人话，probe 会显示在那一行上。
    """
    global _LAST_MATCH
    _LAST_MATCH = {}
    if db is None:
        return None
    lid, uid, start = sess.get("live_id"), sess.get("channel_uid"), sess.get("start_ts")
    try:
        if lid:
            row = db.execute("SELECT live_key, live_id, folder, records, title, start_ts, stop_ts "
                             "FROM sessions WHERE live_id=? LIMIT 1", (lid,)).fetchone()
            if row:
                return {"live_key": row[0], "live_id": row[1], "folder": row[2],
                        "records": row[3] or 0, "title": row[4], "start_ts": row[5],
                        "stop_ts": row[6] or 0, "how": "liveId"}
        if uid and start:
            start = int(start)
            row = db.execute(
                "SELECT live_key, live_id, folder, records, title, start_ts, stop_ts "
                "FROM sessions WHERE channel_uid=? AND abs(coalesce(start_ts,0)-?)<=? "
                "ORDER BY abs(coalesce(start_ts,0)-?) LIMIT 1",
                (int(uid), start, MATCH_STRICT_MS, start)).fetchone()
            if row:
                return {"live_key": row[0], "live_id": row[1], "folder": row[2],
                        "records": row[3] or 0, "title": row[4], "start_ts": row[5],
                        "stop_ts": row[6] or 0, "how": "开播时间相近"}

            # --- 1 小时窗口：回放只给「19点场」这种情况 ---
            # 整点估出来的 start 只会偏早（真实开播在这小时内），所以往后放满 1 小时，
            # 往前只留 5 分钟余量，免得把上一场（比如 18:40 开播的）抢过来。
            if _looks_like_hour(start):
                lo, hi = start - 300_000, start + MATCH_LOOSE_MS + 60_000
            else:
                lo, hi = start - MATCH_LOOSE_MS, start + MATCH_LOOSE_MS
            rows = db.execute(
                "SELECT live_key, live_id, folder, records, title, start_ts, stop_ts "
                "FROM sessions WHERE channel_uid=? AND coalesce(start_ts,0) BETWEEN ? AND ? "
                "ORDER BY abs(coalesce(start_ts,0)-?) LIMIT 6",
                (int(uid), lo, hi, start)).fetchall()
            # 两道过滤：
            #   ① 时长 >24h 的那场 stop_ts 是坏的（库里 26 场这样，最长 60 小时），
            #      拿它比时段等于「什么都能套上」；
            #   ② 两边时段要有交集 —— XML 真是「上一场刚结束、这场新开」的话，
            #      差的这 45 分钟里没有重叠，就不该认成同一场。
            xml_stop = sess.get("stop_ts") or 0
            rows = [r for r in rows
                    if not (int(r[6] or 0) > int(r[5] or 0)
                            and int(r[6] or 0) - int(r[5] or 0) > 86400000)
                    and _span_overlaps(start, xml_stop, r[5], r[6])]
            if rows:
                best = rows[0]
                best_d = abs(int(best[5] or 0) - start)
                second_d = abs(int(rows[1][5] or 0) - start) if len(rows) > 1 else None
                if second_d is not None and second_d - best_d < MATCH_CLEAR_GAP_MS:
                    _LAST_MATCH["note"] = (
                        "1 小时内有 %d 场都靠得比较近（差 %.0f / %.0f 分钟），这次按新建处理；"
                        "想并进去就把开播时间填准"
                        % (len(rows), best_d / 60000.0, second_d / 60000.0))
                else:
                    _hit_txt = time.strftime("%m-%d %H:%M", time.localtime(int(best[5] or 0) / 1000))
                    _mins = int(best_d / 60000)
                    _LAST_MATCH["note"] = (
                        ("开播时间对上了库里 %s（差 %d 分钟）" % (_hit_txt, _mins))
                        if best_d <= 600_000 else
                        ("按 1 小时窗口认成库里 %s 那场（差 %d 分钟）" % (_hit_txt, _mins)))
                    return {"live_key": best[0], "live_id": best[1], "folder": best[2],
                            "records": best[3] or 0, "title": best[4], "start_ts": best[5],
                            "stop_ts": best[6] or 0, "how": "开播时间 1 小时内"}

            # 录播姬常把一场直播按断流切成好几段（间隔 >5 分钟就不再合并），
            # 后几段如果落在已有一场的时间范围里，就是同一场的碎片 —— 并进去，
            # 别再新建一条跟它时间重叠的场次（否则列表里一场变两三条、条数还被拆开）。
            # 两个保险：① 那场本身不能是「坏 stop_ts」（库里 26 场时长 >24h，最长 60 小时），
            #          ② 新的一段离那场的开播不超过 12 小时 —— 再晚就是另一场直播了。
            row = db.execute(
                "SELECT live_key, live_id, folder, records, title, start_ts, stop_ts "
                "FROM sessions WHERE channel_uid=? AND coalesce(start_ts,0) <= ? "
                "AND coalesce(stop_ts,0) >= ? "
                "AND (coalesce(stop_ts,0) - coalesce(start_ts,0)) <= 86400000 "
                "ORDER BY start_ts DESC LIMIT 1",
                (int(uid), start + 120000, start - 120000)).fetchone()
            if row and int(start) - int(row[5] or 0) > 12 * 3600 * 1000:
                row = None
            if row:
                # 走到这儿说明 1 小时里没认准，但这一段确实落在某场时段内 —— 按分段并进去
                _LAST_MATCH["note"] = "落在库里 %s 那场的时间段里，按分段并进去" % (
                    time.strftime("%m-%d %H:%M", time.localtime(int(row[5] or 0) / 1000)))
                return {"live_key": row[0], "live_id": row[1], "folder": row[2],
                        "records": row[3] or 0, "title": row[4], "start_ts": row[5],
                        "stop_ts": row[6] or 0, "how": "落在已有场次时段内（分段）"}
    except Exception:
        pass
    return None


def probe(root: str, db: "sqlite3.Connection | None" = None,
          max_sessions: int = 400) -> dict:
    """只读探测：返回每个单元「会被怎么处理」，不写任何文件。"""
    units = scan(root, max_sessions=max_sessions)
    out = []
    rec_kind = ""
    for u in units:
        got = read_unit(u, db)
        if got.get("detect", {}).get("kind"):
            rec_kind = got["detect"]["kind"]
        if not got["recs"]:
            out.append({"name": got.get("name") or u["name"], "ok": False,
                        "reason": "；".join(got["warn"]) or "没找到可读的数据文件",
                        "src": "", "records": 0,
                        "kind": u.get("kind") or "", "detect": got.get("detect") or {}})
            continue
        s = got["sess"]
        existing = find_existing(db, s)
        # 1 小时窗口认上的（或「1 小时内有几场分不清」）要让人看见
        warn = list(got.get("warn") or [])
        if _LAST_MATCH.get("note"):
            warn.append(_LAST_MATCH["note"])
        files = u["files"]
        names = []
        for v in files.values():
            if isinstance(v, list):
                names += [os.path.basename(x) for x in v]
            else:
                names.append(os.path.basename(v))
        out.append({
            "name": u["name"], "ok": True, "kind": u.get("kind") or "",
            "liveId": s["live_id"], "uid": s["channel_uid"], "uName": s["channel_name"],
            "roomId": got.get("room_id") or s.get("room_id") or 0,
            "uidFrom": got.get("uid_from") or "",
            "title": s["title"], "start": s["start_ts"], "stop": s["stop_ts"],
            "records": len(got["recs"]),
            "danmaku": s["danmakus"], "src": got["src"],
            "srcLabel": SRC_LABEL.get(got["src"], got["src"]),
            "files": sorted(set(names)),
            "cover": bool(got["cover"]), "warn": warn,
            "detect": got.get("detect") or {},
            "existing": existing,
            "action": "合并" if existing else "新建",
        })
    rooms = {o["detect"].get("roomDir") for o in out if o.get("detect", {}).get("roomDir")}
    return {"root": root, "units": out, "kind": rec_kind, "rooms": len(rooms),
            "ok": sum(1 for o in out if o["ok"]), "fail": sum(1 for o in out if not o["ok"])}


# ---------------------------------------------------------------- 落盘


GIFT_TYPES = (1, 2, 3)

# 上一次 merge_rows 里「礼物连击数量不一致、取了较大值」的条数（给 apply 写进 warn）
_LAST_RECONCILED = 0


MASK_NAME_RE = re.compile(r"^(\S)\*{2,}$")     # 笙*** / A*** / 流***


def collapse_masked_dupes(rows: list[dict], window_ms: int = 3000) -> tuple[list[dict], int]:
    """去掉「同一条互动被匿名记一遍、实名记一遍」里的匿名副本。

    典型样子（同一句话，一份匿名、一份实名）：

        00:47:25 弹幕  笙***       《售卖一只六六》     uid=0
        00:47:25 弹幕  笙雾浅莜     《售卖一只六六》

    注意：这不一定是 XML 写了两行 —— 更常见的是「匿名数据集 + 实名数据」先后导入留下的两份
    （2026-12-09 用户纠正）。函数本身只管「同一批数据里出现这种成对的行」，跨来源的替换
    由 merge_rows 处理。

    规则：类型相同、内容相同（去首尾空白）、时间差在窗口内、掩码名去掉星号后的首字
    与实名首字相同，就认为是同一个事件，丢掉 uid=0 的掩码那条。礼物连击时两边都是
    一条一条的行（Aster小某 流星雨 ×N / A*** 流星雨 ×N），按「一对一」配对，
    不会把连击的第二条吃掉 —— 数量和 merge_rows 里的礼物配对口径一致。

    窗口为什么是 3 秒（2026-12-09 实测 14,000 行真实数据）：
    匿名行与实名孪生的时间差 3,200 对在 1 秒内、208 对在 1~2 秒、41 对在 2~3 秒，
    3 秒以上只有 38 对（且基本是不同事件，例如同一人 171 秒后又说了一句同样的短句）。
    窗口 1 秒 → 丢 3,200；3 秒 → 丢 3,440；5 秒 → 只多丢 8 条。
    所以 3 秒既吃掉全部「同一事件被写成两行」的，又不会误伤。
    

    返回 (保留的行, 丢掉几条)。只在导入时用，不改历史数据。
    """
    if not rows:
        return rows, 0
    keep = [True] * len(rows)
    real_bucket: dict[tuple, list[tuple[int, int, int]]] = {}
    for i, r in enumerate(rows):
        uid = int(r.get("uid") or 0)
        name = (r.get("uname") or "").strip()
        if uid > 0 and name and not MASK_NAME_RE.match(name):
            key = (int(r.get("type") or 0), (r.get("message") or "").strip())
            real_bucket.setdefault(key, []).append(
                (int(r.get("ts") or 0), int(r.get("count") or 1), i))
    used: set[int] = set()
    dropped = 0
    for i, r in enumerate(rows):
        uid = int(r.get("uid") or 0)
        name = (r.get("uname") or "").strip()
        m = MASK_NAME_RE.match(name)
        if uid != 0 or not m:
            continue
        head = m.group(1)
        ts = int(r.get("ts") or 0)
        cnt = int(r.get("count") or 1)
        best, best_d, best_same = None, None, False
        for rts, rcnt, ri in real_bucket.get(
                (int(r.get("type") or 0), (r.get("message") or "").strip()), ()):
            if ri in used:
                continue
            rname = (rows[ri].get("uname") or "").strip()
            if not rname or rname[0] != head:
                continue
            d = abs(rts - ts)
            if d > window_ms:
                continue
            # 礼物连击：优先配「累计值相同」的那条；配不到就按最近的配，
            # 之后把累计值取大（4 和 6 是同一串连击的两种记法，不是 4+6=10）
            same = (rcnt == cnt)
            if (best is None or (same and not best_same)
                    or (same == best_same and d < best_d)):
                best, best_d, best_same = ri, d, same
        if best is not None:
            used.add(best)
            keep[i] = False
            dropped += 1
            if not best_same and int(rows[best].get("type") or 0) == 1:
                if cnt > int(rows[best].get("count") or 1):
                    rows[best]["count"] = cnt
                    rows[best]["price"] = float(r.get("price") or 0)
    if not dropped:
        return rows, 0
    return [r for r, k in zip(rows, keep) if k], dropped


def detect_ts_offset(old: list[dict], new: list[dict], max_shift_ms: int = 600_000,
                     min_pairs: int = 8, min_ratio: float = 0.75,
                     sample_pairs: int = 20000) -> int:
    """估算「新数据的时间轴相对库里整体偏了多少毫秒」，用于导入前对齐。

    为什么需要它：弹幕的去重键是 `(ts, type, uid, message)` **精确相等**（见 merge_rows）。
    录播姬 XML 的弹幕如果带 `timestamp` 属性 / `p` 的第 5 段（B 站服务器时间），ts 和库里
    一致；但第三方导出的 XML 常常两者都没有，只能退化成「live_start_time + 相对秒」，
    于是整条时间轴被平移一个常量（实测 1~3 秒）—— 一条都对不上，导入一次就翻倍。

    做法：拿「同类型 + 同 uid + 同内容」的行做参照，统计 `old_ts - new_ts` 的众数；
    众数足够集中（≥ min_ratio）就认为存在整体偏移，返回该值（需要加到 new 的 ts 上）。
    对齐之后 merge_rows 的精确匹配就能正常工作，不用改它的语义。

    返回 0 表示「不需要对齐」（本来就对得上，或没有足够参照）。
    """
    if not old or not new:
        return 0
    # 参照行：优先弹幕（量大、重复率低），不够再看礼物/舰长/SC
    def pool(rows):
        d: dict[tuple, list[int]] = {}
        for r in rows:
            ts = int(r.get("ts") or 0)
            uid = int(r.get("uid") or 0)
            msg = (r.get("message") or "").strip()
            if ts <= 0 or uid <= 0 or not msg:
                continue
            d.setdefault((int(r.get("type") or 0), uid, msg), []).append(ts)
        return d

    old_p, new_p = pool(old), pool(new)
    pairs = 0
    votes: dict[int, int] = {}
    for key, ntss in new_p.items():
        otss = old_p.get(key)
        if not otss:
            continue
        for nts in ntss[:4]:
            for ots in otss[:4]:
                d = ots - nts
                if abs(d) > max_shift_ms:
                    continue
                votes[round(d / 100.0)] = votes.get(round(d / 100.0), 0) + 1
                pairs += 1
        if pairs >= sample_pairs:
            break
    if pairs < min_pairs or not votes:
        return 0
    bucket, cnt = max(votes.items(), key=lambda kv: kv[1])
    if cnt < pairs * min_ratio:
        return 0            # 偏移不集中：不是整体平移，别乱动别人的时间戳
    shift = int(round(bucket * 100))
    return 0 if abs(shift) < 100 else shift


def mask_head(name: str) -> str:
    """打码名 `星***` 取首字「星」；实名直接取第一个字。配对匿名/实名时用。"""
    n = (name or "").strip()
    m = MASK_NAME_RE.match(n)
    return m.group(1) if m else (n[:1] if n else "")


def is_masked_row(r: dict) -> bool:
    """uid=0 且昵称是打码名 —— 只可能来自匿名数据源。"""
    return int(r.get("uid") or 0) == 0 and bool(MASK_NAME_RE.match((r.get("uname") or "").strip()))


def merge_rows(old: list[dict], new: list[dict], channel_uid: int = 0) -> tuple[list[dict], int]:
    """把新事件并进已有事件，返回 (合并后的事件, 新增条数)。

    · 弹幕按时间戳精确匹配（录播姬 XML 的 timestamp 与站点一致）。
    · 弹幕内容先做**表情归一**：库里可能是 `[图床URL]`、XML 是 `[表情名]`，
      同一个表情两种写法直接比字符串会当成两条。给了 channel_uid 就按表情目录
      把两边折成同一个键（见 lib/emoji_map.py），否则退回原文比较。
    · 礼物/舰长/SC 的时间是「开播时间 + 相对秒」算出来的，与站点原本的服务器时间戳
      会差 0.3~3 秒 —— 必须按「同类型 + 同发送者 + 同内容 + 同数量、时间在 ±5 秒内」
      **一对一**配对，否则同一条礼物会被当成新记录再插一遍
      （2026-12-07 的事故：700 多条礼物被翻倍）。
    · 一对一很关键：礼物连击本来就是 1 秒一条，如果只判断「附近有没有」，
      第二条连击会被误判成重复而漏记。
    · 比对不看价格：XML 的单价靠 gift_prices.json 回填，可能和真价不同。
    """
    WINDOW_MS = 5000          # 数量相同时的配对窗口（相对时间本身有 1~3 秒漂移）
    STRICT_MS = 1500          # 数量不同时的窗口：只有「同一时刻、同一串」才敢合并

    # 表情归一：同一条表情两边写法不同（[URL] vs [名字]）
    _ck = int(channel_uid or 0)
    old_keys = emoji_map.canon_rows(old, _ck) if _ck else None
    new_keys = emoji_map.canon_rows(new, _ck) if _ck else None
    _nid = {id(r): i for i, r in enumerate(new)} if new_keys is not None else {}

    def okey(i: int, r: dict) -> str:
        if old_keys is not None and int(r.get("type") or 0) == 0:
            return old_keys[i]
        return r.get("message") or ""

    def nkey(r: dict) -> str:
        if new_keys is not None and int(r.get("type") or 0) == 0:
            return new_keys[_nid[id(r)]]
        return r.get("message") or ""

    def gift_key(r):
        """配对用的键：类型 + 发送者 + 内容。

        · **数量不参与键**：两个来源对同一串连击的累计值可能不同（一边记到 4、
          一边记到 6），带数量就永远配不上，结果是 4 + 6 = 10 条 —— 既不是 4 也不是 6。
          配对时优先挑数量相同的，挑不到再按最近的，然后把数量取**较大者**
          （连击累计值，6 覆盖 4），绝不累加、也不截断成小的那个。
        · 舰长/SC 的 `count` 在站点那边存的是金瓜子价（实测有 2000），更不能进键。
        · 内容去掉首尾空白：XML 解析时 strip 过，站点原文可能带空格。
        """
        return (int(r.get("type") or 0), int(r.get("uid") or 0),
                (r.get("message") or "").strip())

    exact = set()
    out = list(old)
    pool: dict[tuple, list[list]] = {}     # key -> [[ts, 已配对?, count, price, out 下标], ...]
    for i, r in enumerate(old):
        t = int(r.get("type") or 0)
        exact.add((int(r.get("ts") or 0), t, int(r.get("uid") or 0),
                   okey(i, r), round(float(r.get("price") or 0), 3),
                   int(r.get("count") or 1)))
        if t in GIFT_TYPES:
            pool.setdefault(gift_key(r), []).append(
                [int(r.get("ts") or 0), False, int(r.get("count") or 1),
                 float(r.get("price") or 0), i])

    # 旧数据里的匿名副本（uid=0 + 打码名）。它们和 XML 的实名行是「同一条事件的两个来源」：
    # 导入实名数据时要把旧的匿名行替换掉，否则同一句话会同时留着匿名 + 实名两份
    # （2026-12-09 那场 887 行里两套并存就是这么来的）。旧数据没有录制库备份，
    # 这些匿名行是当年导入匿名数据集留下的，不是 XML 写了两行。
    masked_pool: dict[tuple, list[list]] = {}
    for i, r in enumerate(old):
        if is_masked_row(r):
            masked_pool.setdefault((int(r.get("type") or 0), mask_head(r.get("uname")),
                                    okey(i, r)), []).append(
                [int(r.get("ts") or 0), i, int(r.get("count") or 1), False])

    MASK_WINDOW_MS = 5000      # 匿名/实名之间的时间差（两个来源各记一遍，实测 1~3 秒）

    added = 0
    reconciled = 0
    replaced = 0               # 被实名行替换掉的旧匿名副本
    drop: set[int] = set()
    for r in sorted(new, key=lambda x: int(x.get("ts") or 0)):
        t = int(r.get("type") or 0)
        ts = int(r.get("ts") or 0)

        if t in GIFT_TYPES or t == 0:
            head = mask_head(r.get("uname"))
            key = (t, head, nkey(r) if t == 0 else (r.get("message") or ""))
            if not is_masked_row(r):
                # 进来的是实名行 → 找旧数据里同一条的匿名副本，替换掉它
                cand = masked_pool.get(key)
                best = None
                if cand:
                    for item in cand:
                        if item[3]:
                            continue
                        d = abs(item[0] - ts)
                        if d <= MASK_WINDOW_MS and (best is None or d < best[0]):
                            best = (d, item)
                if best:
                    d, item = best
                    item[3] = True
                    drop.add(item[1])
                    replaced += 1
            else:
                # 进来的是匿名行 → 旧数据已经有同一条的实名，就别再插一份
                dup = False
                for i, a in enumerate(old):
                    if i in drop or is_masked_row(a) or int(a.get("type") or 0) != t:
                        continue
                    ak = okey(i, a) if t == 0 else (a.get("message") or "")
                    if mask_head(a.get("uname")) != head or ak != (nkey(r) if t == 0 else (r.get("message") or "")):
                        continue
                    if abs(int(a.get("ts") or 0) - ts) <= MASK_WINDOW_MS:
                        dup = True
                        break
                if dup:
                    continue

        if t in GIFT_TYPES:
            cand = pool.setdefault(gift_key(r), [])
            ncnt = int(r.get("count") or 1)
            nprice = float(r.get("price") or 0)
            best, bestd, best_same = None, None, False
            for i, item in enumerate(cand):
                if item[1]:
                    continue
                d = abs(item[0] - ts)
                same = (item[2] == ncnt)        # 数量相同 → 更可能是同一条
                if d > (WINDOW_MS if same else STRICT_MS):
                    continue
                if (best is None or (same and not best_same)
                        or (same == best_same and d < bestd)):
                    best, bestd, best_same = i, d, same
            if best is not None:
                cand[best][1] = True            # 这一条已经有主了
                if not best_same:
                    # 同一串连击被两个来源记了不同的累计值（4 vs 6）：取大，不累加
                    row = out[cand[best][4]]
                    if ncnt > int(row.get("count") or 1):
                        row["count"] = ncnt
                        row["price"] = nprice
                    reconciled += 1
                continue
            cand.append([ts, True, ncnt, nprice, len(out)])
        else:
            k = (ts, t, int(r.get("uid") or 0), nkey(r),
                 round(float(r.get("price") or 0), 3), int(r.get("count") or 1))
            if k in exact:
                continue
            exact.add(k)
        out.append(r)
        added += 1
    globals()["_LAST_RECONCILED"] = reconciled
    globals()["_LAST_REPLACED"] = replaced
    if drop:
        out = [r for i, r in enumerate(out) if i not in drop]
    return sorted(out, key=lambda r: int(r.get("ts") or 0)), added


def _open_state(root: str) -> sqlite3.Connection | None:
    p = os.path.join(root, "state.db")
    if not os.path.exists(p):
        return None
    con = sqlite3.connect(p, timeout=20)
    return con


def _register(con: sqlite3.Connection, sess: dict, folder_name: str, n_records: int) -> int:
    """写 sessions + channels，返回 live_key。已有则更新（不新建）。"""
    uid = int(sess["channel_uid"])
    start = int(sess["start_ts"])
    stop = int(sess["stop_ts"])
    lk = int(sess.get("live_key") or 0)
    if not lk:
        h = sess["live_id"].replace("-", "")[:12]
        try:
            lk = int(h, 16)
        except ValueError:
            lk = abs(hash(sess["live_id"])) % (1 << 48)
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    row = con.execute("SELECT live_key, folder FROM sessions WHERE live_id=?",
                      (sess["live_id"],)).fetchone()
    if row:
        lk = int(row[0])
        folder_name = row[1] or folder_name
        con.execute(
            "UPDATE sessions SET title=?, start_ts=?, stop_ts=?, danmakus=?, "
            "total_income=?, records=?, status='done', folder=?, updated_at=? "
            "WHERE live_key=?",
            (sess["title"], start, stop, sess.get("danmakus") or 0,
             float(sess.get("total_income") or 0), n_records, folder_name, now, lk))
    else:
        if con.execute("SELECT 1 FROM channels WHERE uid=?", (uid,)).fetchone() is None:
            con.execute(
                "INSERT INTO channels(uid, name, room_id, total_lives, status, "
                "last_error, updated_at, wanted, paused, priority) "
                "VALUES(?,?,?,0,'done',NULL,?,0,0,0)",
                (uid, sess.get("channel_name") or "", int(sess.get("room_id") or uid), now))
        con.execute(
            "INSERT OR REPLACE INTO sessions(live_key, live_id, channel_uid, title, "
            "start_ts, stop_ts, danmakus, total_income, watch_count, max_online, "
            "cover_url, status, folder, records, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,'done',?,?,?)",
            (lk, sess["live_id"], uid, sess["title"], start, stop,
             sess.get("danmakus") or 0, float(sess.get("total_income") or 0),
             int(sess.get("watch_count") or 0), int(sess.get("max_online") or 0),
             sess.get("cover_url") or "", folder_name, n_records, now))
    con.execute("UPDATE channels SET total_lives=(SELECT count(*) FROM sessions "
                "WHERE channel_uid=? AND status='done') WHERE uid=?", (uid, uid))
    con.commit()
    sess["live_key"] = lk
    return lk


def _existing_folder(root: str, uid: int, folder: str) -> str:
    return os.path.join(root, str(uid), folder or "")


def _read_existing(folder: str) -> list[dict]:
    """读已有事件（parquet 优先）。合并时用。"""
    p = os.path.join(folder, "events.parquet")
    if os.path.exists(p):
        try:
            return _rows_parquet(p)[0]
        except Exception:
            pass
    for name in ("records.extra.jsonl.gz", "records.extra.jsonl"):
        q = os.path.join(folder, name)
        if os.path.exists(q):
            try:
                return _rows_jsonl(q)
            except Exception:
                pass
    for name in RAW_NAMES:
        q = os.path.join(folder, name)
        if os.path.exists(q):
            try:
                return decode_recs(q)
            except Exception:
                pass
    return []


def decode_recs(path: str) -> list[dict]:
    return _rows_msgpack(path)[0]


def apply(root: str, units: list[dict], *, merge: bool = True,
          progress=None) -> dict:
    """把探测过的单元真正写进 root。返回逐条结果。"""
    import archive_recorder as AR

    con = _open_state(root)
    results = []
    touched: list[str] = []
    for i, u in enumerate(units, 1):
        if progress:
            progress(i, len(units), u.get("name") or "")
        got = read_unit(u, con)
        if got.get("recs"):
            # 录播姬 XML 会把同一条互动写成「匿名 + 实名」两行，先把匿名副本摘掉
            kept, dropped = collapse_masked_dupes(got["recs"])
            if dropped:
                got["recs"] = kept
                got["sess"]["danmakus"] = sum(1 for r in kept if r.get("type") == 0)
                got.setdefault("warn", []).append(f"合并匿名/实名重复 {dropped} 条")
        if not got.get("recs"):
            results.append({"ok": False, "name": got.get("name") or u.get("name"),
                            "reason": "；".join(got.get("warn") or []) or "没有可读数据"})
            continue
        s = got["sess"]
        if not s.get("channel_uid"):
            # 探测阶段可能因为接口超时没解析出 uid：写盘前再试一次（缓存/本地库）
            rid = _num(got.get("room_id") or s.get("room_id") or 0)
            if rid:
                try:
                    import room2uid
                    uid2, name2, _how = room2uid.resolve_info(rid, s.get("channel_name") or "")
                    if uid2:
                        s["channel_uid"] = uid2
                        s["channel_name"] = s.get("channel_name") or name2
                except Exception:
                    pass
        if not s.get("channel_uid"):
            results.append({"ok": False, "name": got["name"],
                            "reason": "认不出主播 uid（房间号 %s 解析不到，目录里也没有主播信息）"
                                      % (got.get("room_id") or s.get("room_id") or "?")})
            continue

        # 已有场次：复用它的目录（合并），否则新建 `YYYY-MM-DD HH-MM-SS 标题`
        folder_name = ""
        row_existed = False
        hit = find_existing(con, s)
        if _LAST_MATCH.get("note"):
            got.setdefault("warn", []).append(_LAST_MATCH["note"])
        if hit:
            row_existed = True
            folder_name = hit["folder"] or ""
            s["live_key"] = hit["live_key"]
            # 同一场用不同的 id 认出来的（录播姬合成的 vs 站点 UUID）：
            # 一律沿用库里那个，否则会多出一条场次
            if hit["live_id"]:
                s["live_id"] = hit["live_id"]
            # 起止时间以库里那条为准：分段导入时 XML 的 start 是这一段的时间，
            # 直接拿它当整场的 start 会把场次时间往后挪（实测挪过 23 分钟）。
            if hit.get("start_ts"):
                _db_start = int(hit["start_ts"])
                # 但「差得多」的不能取 min：回放按整点估出来的 start 可能早近 1 小时，
                # 取 min 会把这场真正的开播时间往前挪一小时（2026-12-11）。
                if abs(int(s["start_ts"]) - _db_start) <= 600_000:
                    s["start_ts"] = min(int(s["start_ts"]), _db_start)
                else:
                    s["start_ts"] = _db_start
            if hit.get("stop_ts"):
                s["stop_ts"] = max(int(s["stop_ts"]), int(hit["stop_ts"]))
            # 命中已有场次时保留库里原标题：
            # 回放补档的 XML room_title 是【直播回放】xxx，直接覆盖会把主播当时写的标题改掉
            #（2026-12-17 事故：aukiu 的场次被批量改成【直播回放】xxx）。
            # 只有库里没有标题（空/无标题）时才用导入件的标题补上。
            old_title = (hit.get("title") or "").strip()
            if old_title and old_title != "无标题":
                s["title"] = old_title
        base = time.strftime("%Y-%m-%d %H-%M-%S",
                            time.localtime(int(s["start_ts"]) / 1000))
        if not folder_name:
            cand = f"{base} {_safe_name(s.get('title'))}"
            folder_name, n = cand, 2
            while os.path.exists(os.path.join(root, str(s["channel_uid"]), folder_name)):
                folder_name = f"{cand} ({n})"
                n += 1
        folder = os.path.join(root, str(s["channel_uid"]), folder_name)
        os.makedirs(folder, exist_ok=True)

        old = _read_existing(folder) if merge else []
        was_existing = bool(old)
        recs = got["recs"]
        added = 0
        if old:
            # 先对齐时间轴：第三方导出的 XML 常常整场平移 1~3 秒，而弹幕去重是
            # 精确比 ts 的，不先纠正就会把同一批弹幕再插一遍（条数直接翻倍）。
            # 窗口放到 1 小时：回放按整点估出来的 start 可能差近 1 小时，
            # 时间轴整条偏了这么多时也要能对齐，否则又会整场重复（且时间错位）。
            shift = detect_ts_offset(old, recs, max_shift_ms=3_600_000)
            if shift:
                for r in recs:
                    r["ts"] = int(r["ts"]) + shift
                got.setdefault("warn", []).append(
                    "XML 时间轴偏移 %+.1f 秒，已对齐后再合并" % (shift / 1000.0))
            recs, added = merge_rows(old, recs, int(s.get("channel_uid") or 0))
            if _LAST_RECONCILED:
                got.setdefault("warn", []).append(
                    "%d 条礼物连击两来源数量不一致，已取较大值（不累加）" % _LAST_RECONCILED)
            if globals().get("_LAST_REPLACED"):
                got.setdefault("warn", []).append(
                    "实名行替换了 %d 条旧的匿名副本" % globals()["_LAST_REPLACED"])
        else:
            added = len(recs)

        s["danmakus"] = sum(1 for r in recs if r["type"] == 0)
        s["total_income"] = round(sum(float(r.get("price") or 0)
                                      for r in recs if r["type"] in (1, 2, 3)), 2)
        # 元信息：起止时间取并集（导入件可能只有片段）。
        # 注意：不能无条件 min(s["start_ts"], recs[0].ts)。命中已有场次时 start 已按库里为准，
        # 若旧场次里混进了更早的异常弹幕（例如历史弹幕时间戳事故留下的 13:28 那批），
        # 这里会把开播时间拉回那个更早的时间点（2026-12-17 事故：aukiu 多场开播时间早了几个小时）。
        if recs:
            if not row_existed:
                # 新建场次：最早弹幕通常略晚于开播（正常），但若明显早于导入件给的开播时间
                # （>10 分钟，典型是旧数据里混入的异常早弹幕），不跟着它改 start，保留导入件时间。
                _first = int(recs[0]["ts"])
                if abs(_first - int(s["start_ts"])) <= 600_000:
                    s["start_ts"] = min(int(s["start_ts"]), _first)
        if recs:
            last = int(recs[-1]["ts"])
            s["stop_ts"] = max(int(s["stop_ts"]), last)
            # 兜底：结束时间不可能比「最后一条事件」晚一天以上。录制分段最长也就十几小时，
            # 一旦算错（比如拿文件 mtime 兜底拿到拷贝时间），这里拦住，别写进库。
            s["stop_ts"] = min(int(s["stop_ts"]),
                               max(last, int(s["start_ts"]) + 24 * 3600 * 1000))

        ok, msg = AR.write_new_format(
            folder, recs, live_key=s.get("live_key") or 0, live_id=s["live_id"],
            channel_uid=s["channel_uid"], channel_name=s.get("channel_name") or "",
            title=s.get("title") or "", start_ts=s["start_ts"], stop_ts=s["stop_ts"],
            total_income=s["total_income"], cover_url=s.get("cover_url") or "",
            watch_count=s.get("watch_count") or 0, max_online=s.get("max_online") or 0)
        if not ok:
            results.append({"ok": False, "name": got["name"], "reason": f"写盘失败：{msg}"})
            continue

        # 场次信息.json + 封面（封面优先用包裹里带的，其次站点 URL 抓一张）
        meta = got.get("raw_meta") or {}
        meta = dict(meta) if isinstance(meta, dict) else {}
        meta.update({
            "live": {"liveId": s["live_id"], "title": s.get("title") or "",
                     "startDate": s["start_ts"], "stopDate": s["stop_ts"],
                     "watchCount": s.get("watch_count") or 0,
                     "maxOnlineCount": s.get("max_online") or 0,
                     "totalIncome": s["total_income"], "danmakusCount": s["danmakus"],
                     "coverUrl": s.get("cover_url") or ""},
            "channel": {"uId": s["channel_uid"], "uName": s.get("channel_name") or "",
                        "roomId": s.get("room_id") or s["channel_uid"]},
            "stats": {"records": len(recs), "danmaku": s["danmakus"],
                      "enter": sum(1 for r in recs if r["type"] == 4),
                      "paidTotal": s["total_income"]},
            "source": f"import:{got.get('src') or 'unknown'}",
            "importedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        })
        try:
            with open(os.path.join(folder, META_NAME), "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        if got.get("cover") and os.path.exists(got["cover"]):
            try:
                shutil.copyfile(got["cover"], os.path.join(folder, COVER_NAME))
            except Exception:
                pass

        lk = _register(con, s, folder_name, len(recs)) if con is not None else 0
        touched.append(s["live_id"])
        results.append({"ok": True, "name": got["name"], "liveId": s["live_id"],
                        "uid": s["channel_uid"], "uName": s.get("channel_name") or "",
                        "title": s.get("title") or "", "folder": folder,
                        "records": len(recs), "added": added,
                        "action": "合并" if (was_existing or row_existed) else "新建",
                        "src": got.get("src"), "warn": got.get("warn") or [],
                        "liveKey": lk})

    if con is not None:
        con.close()

    # 增量索引：写 root 下的队列（与 archive_recorder 同一份），调用方起 build_index --incremental
    if touched:
        _queue_reindex(root, touched)
    return {"results": results,
            "ok": sum(1 for r in results if r["ok"]),
            "fail": sum(1 for r in results if not r["ok"]),
            "records": sum(int(r.get("records") or 0) for r in results),
            "added": sum(int(r.get("added") or 0) for r in results),
            "touched": touched}


def _queue_reindex(root: str, live_ids: list[str]) -> None:
    p = os.path.join(root, "_index", ".reindex_queue")
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        seen = set()
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                seen = {x.strip() for x in f if x.strip()}
        add = [x for x in live_ids if x and x not in seen]
        if add:
            with open(p, "a", encoding="utf-8") as f:
                f.write("\n".join(add) + "\n")
    except Exception:
        pass
