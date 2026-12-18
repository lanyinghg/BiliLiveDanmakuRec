# -*- coding: utf-8 -*-
"""录播姬（BililiveRecorder）目录识别：把一个录制目录拆成「一场一场」。

录播姬的落盘规则（见 E:/bili，实测 6.8 万个文件）：

    <根>/<roomId>-<主播名>/                       每个房间一个目录，平铺，不再分子目录
        录制-<roomId>-<yyyyMMdd>-<HHmmss>-<ms>-<标题>.xml          弹幕（v2 带 RecordInfo / v3 带 metadata）
        录制-<roomId>-<yyyyMMdd>-<HHmmss>-<ms>-<标题>.cover.jpg    封面（也可能是 .cover.png）
        录制-<roomId>-<yyyyMMdd>-<HHmmss>-<ms>-<标题>.flv / .mp4   视频
        录制-<roomId>-<yyyyMMdd>-<HHmmss>-<ms>-<标题>.txt          录播姬自己的问题日志（不是弹幕！）

同一个前缀（含毫秒）的三个文件属于同一段；一段直播被断流/换标题切开时会有多段，
**相邻段合并成一场**的规则与 `import_recorder.group_by_session` 一致：
同房间 + 上一段结束到下一段开始 ≤ 5 分钟。

这里只做「识别 + 配对 + 快速元信息」，事件解析完全交给
`import_recorder.RecFile`（它认得 v2/v3、礼物价格、舰长、SC），避免两份实现漂移。

为什么用「尾部读 4KB」判断段落结束：整场可能是 3 小时，为了分组去全文解析每个 XML
太慢（一个房间几百个文件）；XML 最后一条弹幕的 timestamp 就是这一段的结束时间，
读文件尾部即可，误差只有收尾那几秒。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
GAP_SEC = 5 * 60            # 断流合并窗口（与 import_recorder.SAME_SESSION_GAP_SEC 保持一致）
                            # 20 分钟太长 —— 够主播下播吃个饭再回来开一场了，会两场并一场

REC_XML_RE = re.compile(r"^录制-(\d+)-(\d{8})-(\d{6})-(\d{1,3})-(.*)\.xml$", re.I)
REC_COVER_RE = re.compile(r"^录制-(\d+)-(\d{8})-(\d{6})-(\d{1,3})-(.*)\.cover\.(?:jpg|jpeg|png|webp)$", re.I)
REC_VIDEO_RE = re.compile(r"^录制-(\d+)-(\d{8})-(\d{6})-(\d{1,3})-(.*)\.(?:flv|mp4|ts)$", re.I)
REC_TXT_RE = re.compile(r"^录制-(\d+)-(\d{8})-(\d{6})-(\d{1,3})-(.*)\.txt$", re.I)
ROOM_DIR_RE = re.compile(r"^(\d{2,})-(.*)$")
TS_RE = re.compile(rb'timestamp="(\d{12,13})"')
# 老版录播姬把时间写在 raw 的 JSON 里（属性里是 HTML 转义的 &quot;）
TS_RAW_RE = re.compile(rb'&quot;ts&quot;:(\d{10})')
# 再兜一层：<d p="相对秒,模式,字号,颜色,毫秒时间戳,...">
TS_P_RE = re.compile(rb'<d p="[^"]*?,(\d{13}),')

HEAD_BYTES = 8192
TAIL_BYTES = 4096


# ---------------------------------------------------------------- 文件名

def parse_name(fname: str) -> dict | None:
    """拆 `录制-13367636-20260916-153318-567-标题.xml`。认不出返回 None。"""
    m = REC_XML_RE.match(fname)
    kind = "xml"
    if not m:
        m = REC_COVER_RE.match(fname)
        kind = "cover"
    if not m:
        m = REC_VIDEO_RE.match(fname)
        kind = "video"
    if not m:
        m = REC_TXT_RE.match(fname)
        kind = "txt"
    if not m:
        return None
    room, date, tm, ms, title = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
    try:
        dt = datetime(int(date[:4]), int(date[4:6]), int(date[6:8]),
                      int(tm[:2]), int(tm[2:4]), int(tm[4:6]),
                      int(ms.ljust(3, "0")[:3]) * 1000, tzinfo=TZ)
        start = int(dt.timestamp() * 1000)
    except ValueError:
        return None
    return {"room_id": int(room), "title": title, "start": start,
            "kind": kind, "key": (int(room), start)}


def is_recorder_dir(path: str) -> bool:
    """目录里只要有一个 `录制-*.xml` 就认定是录播姬的录制目录。"""
    try:
        for f in os.listdir(path):
            if REC_XML_RE.match(f):
                return True
    except OSError:
        pass
    return False


def is_recorder_root(path: str) -> bool:
    """根目录：子目录名是 `<roomId>-<主播名>`，且里面有 录制-*.xml。"""
    try:
        subs = [d for d in os.listdir(path) if os.path.isdir(os.path.join(path, d))]
    except OSError:
        return False
    if not subs:
        return False
    for d in subs:
        if ROOM_DIR_RE.match(d) and is_recorder_dir(os.path.join(path, d)):
            return True
    return False


# ---------------------------------------------------------------- 段落

MAX_SEG_MS = 24 * 3600 * 1000        # 单段录制不可能超过 24 小时


def _tail_ts(path: str) -> int | None:
    """这一段最后一个事件的时间戳；读不到返回 None（**绝不**拿文件时间糊弄）。

    不能读「末尾 4KB」了事：录播姬的 XML **末尾是一大段 XSL 样式表**，
    最后 4KB 里一条弹幕都没有；老版本（v2 早期）也不写 `timestamp` 属性，
    时间藏在 `raw` 的 `"ts":1690000000`（秒）里。
    """
    try:
        size = os.path.getsize(path)
        window = min(size, 512 * 1024)          # 往前扫最多 512KB，跨过尾部样式表
        with open(path, "rb") as f:
            if size > window:
                f.seek(size - window)
            buf = f.read()
        hits = TS_RE.findall(buf)               # v3 / 新版：timestamp="1690000000000"
        if hits:
            return int(hits[-1])
        hits = TS_RAW_RE.findall(buf)           # v2 老版：raw 里 &quot;ts&quot;:1690000000（秒）
        if hits:
            return int(hits[-1]) * 1000
        hits = TS_P_RE.findall(buf)             # 兜底：p 的第 5 段（毫秒）
        if hits:
            return int(hits[-1])
    except OSError:
        pass
    return None


def _head_version(path: str) -> str:
    """顺手认一下录播姬版本/格式，给「识别结果」用（读不到就算了）。"""
    try:
        with open(path, "rb") as f:
            head = f.read(HEAD_BYTES).decode("utf-8", "replace")
    except OSError:
        return ""
    m = re.search(r'<BililiveRecorder\s+version="([^"]+)"', head) or \
        re.search(r"mikufans录播姬\s+([\w.\-+]+)", head)
    return f"录播姬 {m.group(1)}" if m else ""


def _mtime_end(path: str, start: int) -> int:
    """最后一段没有事件时间时，用文件写入时间（录播姬写完就不再动）。

    只有落在 [start, start+24h] 才信 —— 否则说明文件是后拷过来的，mtime 没有意义。
    """
    try:
        mt = int(os.path.getmtime(path) * 1000)
        if start <= mt <= start + MAX_SEG_MS:
            return mt
    except OSError:
        pass
    return start


def _group(segs: list[dict]) -> list[dict]:
    """同房间、相邻段间隔 ≤ GAP_SEC 的合并成一场。"""
    segs.sort(key=lambda s: s["start"])
    out: list[dict] = []
    for s in segs:
        if out:
            g = out[-1]
            if g["room_id"] == s["room_id"] and (s["start"] - g["end"]) <= GAP_SEC * 1000:
                g["xml"] += s["xml"]
                g["video"] += s["video"]
                g["txt"] += s["txt"]
                g["segs"] += 1
                g["end"] = max(g["end"], s["end"])
                if s.get("cover") and not g.get("cover"):
                    g["cover"] = s["cover"]
                if len(s["title"]) > len(g["title"]):
                    g["title"] = s["title"]
                continue
        out.append({"room_id": s["room_id"], "title": s["title"],
                    "start": s["start"], "end": s["end"],
                    "xml": list(s["xml"]), "video": list(s["video"]),
                    "txt": list(s["txt"]), "cover": s.get("cover") or "",
                    "segs": 1})
    return out


def scan_dir(path: str, max_sessions: int = 0) -> list[dict]:
    """扫一个录播姬房间目录，返回每场一个 unit（字段与 import_pack 的 unit 兼容）。"""
    segs: dict[tuple, dict] = {}
    try:
        names = os.listdir(path)
    except OSError:
        return []
    for f in names:
        info = parse_name(f)
        if not info:
            continue
        full = os.path.join(path, f)
        k = info["key"]
        seg = segs.get(k)
        if seg is None:
            seg = {"room_id": info["room_id"], "title": info["title"],
                   "start": info["start"], "end": info["start"],
                   "xml": [], "video": [], "txt": [], "cover": ""}
            segs[k] = seg
        if info["kind"] == "xml":
            seg["xml"].append(full)
        elif info["kind"] == "cover":
            seg["cover"] = seg["cover"] or full
        elif info["kind"] == "video":
            seg["video"].append(full)
        else:
            seg["txt"].append(full)

    seg_list = [s for s in segs.values() if s["xml"]]
    # 房间可能有几百段：先按开播时间截一段再读尾部，别为用不到的段做 IO
    if max_sessions and len(seg_list) > max_sessions * 3:
        seg_list.sort(key=lambda s: s["start"], reverse=True)
        seg_list = seg_list[:max_sessions * 3]
    seg_list.sort(key=lambda s: s["start"])

    for i, seg in enumerate(seg_list):
        nxt = seg_list[i + 1]["start"] if i + 1 < len(seg_list) else None
        ts = _tail_ts(sorted(seg["xml"])[0])
        if ts is None:
            # 读不到事件时间（空段 / 老格式没写）。**不要**直接取下一段的开始：
            # 下一段可能是几周之后，那样间隔会被算成 0，把后面几个月的段全吞进来
            # （2026-12-08 事故）。空段最多按「一个合并窗口」算：与下段相距 ≤GAP 就
            # 视为连续，否则各自独立。
            cap = seg["start"] + GAP_SEC * 1000
            seg["end"] = min(nxt, cap) if nxt else _mtime_end(sorted(seg["xml"])[0], seg["start"])
            continue
        e = max(int(ts), seg["start"])
        if nxt and e > nxt:
            # 解析出来的结束比下一段开始还晚：数据不可信，按「到下一段开始」算
            e = nxt
        if e - seg["start"] > MAX_SEG_MS:
            e = nxt if nxt else seg["start"] + MAX_SEG_MS
        seg["end"] = max(seg["start"], e)

    groups = _group(seg_list)
    groups.sort(key=lambda g: g["start"], reverse=True)     # 新的在前
    if max_sessions and len(groups) > max_sessions:
        groups = groups[:max_sessions]

    room_dir = os.path.basename(os.path.abspath(path))
    m = ROOM_DIR_RE.match(room_dir)
    units = []
    for g in groups:
        dt = datetime.fromtimestamp(g["start"] / 1000, TZ)
        units.append({
            "dir": path, "name": f"{dt:%Y-%m-%d %H-%M-%S} {g['title']}".strip(),
            "kind": "recorder",
            "files": {"recxml": sorted(g["xml"]),
                      **({"cover": g["cover"]} if g.get("cover") else {})},
            "rec": {"room_id": g["room_id"], "title": g["title"],
                    "start": g["start"], "end": g["end"], "segs": g["segs"],
                    "videos": len(g["video"]), "roomDir": room_dir,
                    "roomName": m.group(2) if m else ""},
        })
    return units


def scan_root(root: str, max_sessions: int = 200) -> list[dict]:
    """根目录（多房间）/ 房间目录 / 单个 xml 都能吃，统一返回 units。"""
    root = os.path.abspath(root)
    if os.path.isfile(root):
        info = parse_name(os.path.basename(root))
        if not info or info["kind"] != "xml":
            return []
        d = os.path.dirname(root)
        for u in scan_dir(d):
            if root in u["files"]["recxml"]:
                return [u]
        return []
    if is_recorder_dir(root):
        return scan_dir(root, max_sessions)
    if not is_recorder_root(root):
        return []
    # 多房间根目录：先按最新文件排序，再逐个房间拆场，凑够上限就停
    rooms = []
    for d in os.listdir(root):
        p = os.path.join(root, d)
        if not os.path.isdir(p) or not ROOM_DIR_RE.match(d):
            continue
        try:
            # 目录自身 mtime 就够了：录播姬每写一个文件都会刷新它。
            # 按文件逐个 getmtime 在 Windows 上 181 个房间要 200 秒（实测）。
            newest = os.path.getmtime(p)
        except OSError:
            newest = 0
        rooms.append((newest, p))
    rooms.sort(reverse=True)
    out: list[dict] = []
    if not max_sessions:
        for _t, p in rooms:
            out += scan_dir(p, 0)
        out.sort(key=lambda u: u["rec"]["start"], reverse=True)
        return out
    # 有限额时按主播摊开：只让最忙的那个房间占满名额，预览会看着像「只有一个主播」
    per = max(1, max_sessions // min(len(rooms), 12))
    for _t, p in rooms:
        out += scan_dir(p, per)
        if len(out) >= max_sessions * 2:      # 够一轮了就停，别把 181 个房间全扫
            break
    out.sort(key=lambda u: u["rec"]["start"], reverse=True)
    return out[:max_sessions]


# ---------------------------------------------------------------- 元信息

def _from_db(con, room_id: int, room_name: str) -> tuple[int, str, str]:
    """备份库 state.db：room_id 优先，退一步按主播名精确匹配。

    主播名要认两份：`channels.name`（就是当前名，网页改名直接改它）和曾用名
    （`name_former`）。录播姬目录名用的是 B站 当时的名字，主播改过名之后就只剩
    曾用名能对上，漏了就会「明明有这人，导入却识别不出来」。
    """
    if con is None:
        return 0, "", ""
    try:
        row = con.execute("SELECT uid, name FROM channels WHERE room_id=? LIMIT 1",
                          (room_id,)).fetchone()
        if row:
            return int(row[0]), row[1] or room_name, "state.db(room_id)"
        if room_name:
            row = con.execute("SELECT uid, name FROM channels WHERE name=? LIMIT 1",
                              (room_name,)).fetchone()
            if row:
                return int(row[0]), row[1] or room_name, "state.db(主播名)"
            try:
                from . import channel_names as _cn
                hit = _cn.match(con, room_name)
                if len({u for u, _ in hit}) == 1:
                    uid, nm = hit[0]
                    return int(uid), nm or room_name, "state.db(网页改名)"
            except Exception:
                pass
    except Exception:
        pass
    return 0, "", ""


def _from_cache(room_id: int) -> int:
    """room_uid_cache.json 是 {uid: room_id}，要反过来查。"""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = os.path.join(here, "room_uid_cache.json")
    try:
        with open(p, encoding="utf-8") as f:
            cache = json.load(f) or {}
        for uid, rid in cache.items():
            if str(rid) == str(room_id):
                return int(uid)
    except Exception:
        pass
    return 0


def _from_recorder_db(room_id: int) -> int:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = os.path.join(here, "recorder", "data", "danmakus_local.sqlite3")
    if not os.path.exists(p):
        return 0
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        try:
            row = con.execute("SELECT uid FROM sessions WHERE room_id=? AND coalesce(uid,0)>0 "
                              "ORDER BY started_at DESC LIMIT 1", (room_id,)).fetchone()
        finally:
            con.close()
        return int(row[0]) if row else 0
    except Exception:
        return 0





def resolve_uid(room_id: int, room_name: str, con=None) -> tuple[int, str, str]:
    """room_id → (uid, 主播名, 来源)。

    先查本地三处（快、离线），都没有再用 room2uid 的 B站接口兜底 —— 这是
    「导入文件夹里没有主播信息」时认出新主播的关键。失败返回 (0, 名字, "")。
    """
    uid, nm, how = _from_db(con, room_id, room_name)
    if uid:
        return uid, nm, how
    uid = _from_cache(room_id)
    if uid:
        return uid, room_name, "room_uid_cache"
    uid = _from_recorder_db(room_id)
    if uid:
        return uid, room_name, "录制库"
    try:
        import room2uid
        uid, nm, how = room2uid.resolve_info(room_id, room_name)
        if uid:
            return uid, nm or room_name, "room2uid:" + how
    except Exception:
        pass
    return 0, room_name, ""


def live_id_of(room_id: int, start_ms: int) -> str:
    """与 import_recorder.create_session 完全同一套算法 —— 老导入过的场次能对上。"""
    import uuid as _uuid
    return str(_uuid.uuid5(_uuid.NAMESPACE_URL, f"recorder:{room_id}:{int(start_ms)}"))


def read_unit(unit: dict, db=None) -> dict:
    """解析一个录播姬场次：事件交给 RecFile，元信息来自 XML 头 + 文件名。"""
    import import_recorder as IR
    IR.load_gift_prices()          # 礼物单价表（没有它收入全是 0）

    files = unit["files"]
    xmls = list(files.get("recxml") or [])
    warn: list[str] = []
    recs: list[dict] = []
    rec_files = []
    for p in xmls:
        try:
            rec_files.append(IR.RecFile(p))
        except Exception as e:
            warn.append(f"{os.path.basename(p)} 解析失败：{type(e).__name__}: {e}")
    if rec_files:
        rec_files.sort(key=lambda f: f.start_ms or 0)
        for f in rec_files:
            recs.extend(f.events)
    if not recs:
        if not xmls:
            warn.append("这一场没找到 xml 文件")
        elif not warn:
            warn.append("xml 里没有任何事件（空场次：开播就断，或整场无弹幕/礼物）")
        return {"sess": {}, "recs": [], "src": "recxml", "warn": warn,
                "name": unit.get("name") or "", "cover": files.get("cover") or ""}

    recs.sort(key=lambda e: e["ts"])
    recs = IR.dedup_events(recs)        # 录播姬常有 "(1).xml" 重复副本

    rec = unit.get("rec") or {}
    room_id = rec.get("room_id") or (rec_files[0].room_id if rec_files else 0)
    start = rec.get("start") or (rec_files[0].start_ms if rec_files else recs[0]["ts"])
    end = rec.get("end") or recs[-1]["ts"]
    title = ""
    for f in rec_files:
        if len(f.title or "") > len(title):
            title = f.title
    title = title or rec.get("title") or ""
    name = ""
    for f in rec_files:
        if f.name:
            name = f.name
            break
    name = name or rec.get("roomName") or ""

    uid, ch_name, uid_from = 0, "", ""
    if room_id:
        uid, ch_name, uid_from = resolve_uid(room_id, name or rec.get("roomName") or "", db)
    if not uid:
        warn.append(f"房间 {room_id} 解析不到主播 UID（已查本机库与B站接口）；"
                    f"隐私/已封房间可能取不到，可在「主播管理」手动补")

    return {
        "sess": {"live_id": live_id_of(room_id, start) if room_id else "",
                 "channel_uid": uid, "channel_name": ch_name or name,
                 "room_id": room_id, "title": title or unit.get("name") or "",
                 "start_ts": int(start), "stop_ts": int(end),
                 "danmakus": sum(1 for e in recs if e["type"] == 0),
                 "total_income": 0.0, "watch_count": 0, "max_online": 0,
                 "cover_url": ""},
        "recs": recs, "src": "recxml", "warn": warn,
        "name": unit.get("name") or f"{room_id}",
        "cover": files.get("cover") or "",
        "detect": {"kind": "bililive-recorder", "roomId": room_id,
                   "roomDir": rec.get("roomDir") or "", "segments": rec.get("segs") or 1,
                   "xmlFiles": len(xmls), "videos": rec.get("videos") or 0,
                   "version": _head_version(xmls[0]) if xmls else "",
                   "uidFrom": uid_from},
    }
