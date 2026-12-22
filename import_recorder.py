#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把「录播姬」（BililiveRecorder）的 XML 弹幕文件导入本地备份。

为什么需要它：录播姬一开始就在录，弹幕往往比站点 API 那份更全；
两边时间基准不同（一个用录制开始时间做相对偏移，一个是服务器时间戳），
所以不能直接拼，必须按主播 + 时间窗口对齐，再按 (uid, ts, 内容) 去重。

用法：
    python import_recorder.py "E:/bili/1741186414-迟早Chihaya"            # 只看报告
    python import_recorder.py "E:/bili/1741186414-迟早Chihaya" --apply    # 真的写入
    python import_recorder.py "E:/bili" --all --apply                     # 递归所有主播

产物：backup/<主播uid>/<场次>/records.extra.jsonl
      重建索引时会一起读（build_index.py 已支持 records*.jsonl）。
"""
from __future__ import annotations

import glob
import html
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone, timedelta

TZ = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
from lib.paths import DATA as BACKUP        # 主数据目录（data/，见 lib/paths.py）
STATE_DB = os.path.join(BACKUP, "state.db")
ANOMALY_FILE = os.path.join(HERE, "异常场次.txt")

# 同一场直播被断流切成多个文件时，相邻文件间隔通常只有几十秒到几分钟。
# 超过这个间隔就认为是两场（换标题/重新开播）。
SAME_SESSION_GAP_SEC = 5 * 60       # 断流合并窗口；与 lib/rec_src.py 的 GAP_SEC 一致

RE_INFO = re.compile(r"<BililiveRecorderRecordInfo\b([^>]*)/>")
# v3 格式：<metadata><room_id>…</room_id><live_start_time>…</live_start_time>…
RE_META = re.compile(r"<metadata>(.*?)</metadata>", re.S)
RE_ATTR = re.compile(r'(\w+)="([^"]*)"')
# v3 的属性顺序不固定（user/uid/timestamp/raw 都可能出现），整段属性一次抓
RE_D = re.compile(r'<d p="([^"]*)"([^>]*)>(.*?)</d>', re.S)
RE_GIFT = re.compile(r"<gift\b([^>]*?)/?>")
RE_GUARD = re.compile(r"<guard\b([^>]*?)/?>")
# SC 内容在标签内文本（<sc ...>今天的养老金</sc>），不在属性里
RE_SC = re.compile(r"<sc\b([^>]*?)/?>(.*?)</sc>", re.S)

# 礼物名 → 单价（从备份数据统计出的众数）。录播姬的 gift.raw 是 protobuf，
# 解不出价格，只能按礼物名回填，否则收入统计全是 0。
GIFT_PRICES: dict[str, float] = {}


def load_gift_prices() -> None:
    global GIFT_PRICES
    p = os.path.join(HERE, "gift_prices.json")
    if not os.path.exists(p):
        return
    try:
        with open(p, encoding="utf-8") as f:
            GIFT_PRICES = json.load(f) or {}
    except Exception:
        GIFT_PRICES = {}


def _attrs(s: str) -> dict:
    return {k: html.unescape(v) for k, v in RE_ATTR.findall(s)}


def dedup_events(events: list[dict]) -> list[dict]:
    """按写入端同一指纹去重：(uid, ts, message[:60])。

    录播姬目录里常有「xxx (1).xml」「xxx (2).xml」这类重复副本，
    若不在解析后立刻去重，新建场次会把同一条弹幕写多遍，
    异常检测也会把重复副本误判成刷屏。
    """
    seen: set[tuple] = set()
    out: list[dict] = []
    for e in events:
        key = (e.get("uid") or 0, e.get("ts") or 0, (e.get("message") or "")[:60])
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out


def _ts_of(s: str) -> int:
    """ISO 时间 → 毫秒时间戳。"""
    s = s.strip()
    if not s:
        return 0
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            dt = datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%f%z")
        except ValueError:
            return 0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return int(dt.timestamp() * 1000)


RE_FILE_TS = re.compile(r"(\d{4})-(\d{2})-(\d{2})[ _](\d{2})-(\d{2})-(\d{2})(?:-(\d{1,3}))?")


def _file_ms(name: str) -> int:
    m = RE_FILE_TS.match(name)
    if not m:
        return 0
    y, mo, d, hh, mi, ss, ms = m.groups()
    dt = datetime(int(y), int(mo), int(d), int(hh), int(mi), int(ss),
                  int(ms or 0) * 1000, tzinfo=TZ)
    return int(dt.timestamp() * 1000)


class RecFile:
    """一个录播姬 XML 文件。"""

    def __init__(self, path: str):
        self.path = path
        self.room_id = 0
        self.name = ""
        self.title = ""
        self.start_ms = 0
        # 文件名里的「录制分段起点」（YYYY-MM-DD HH-MM-SS-mmm）。
        # <live_start_time> 是整场直播的开播时间，同一场被切成多段时全是同一个值，
        # 不能用来算分段间隔。
        self.file_ms = _file_ms(os.path.basename(path))
        self.events: list[dict] = []
        self._parse()

    def _parse(self) -> None:
        raw = open(self.path, encoding="utf-8-sig", errors="replace").read()

        m = RE_INFO.search(raw)
        if m:                                   # v2：<BililiveRecorderRecordInfo roomid=… />
            a = _attrs(m.group(1))
            self.room_id = int(a.get("roomid") or 0)
            self.name = a.get("name") or ""
            self.title = a.get("title") or ""
            self.start_ms = _ts_of(a.get("start_time") or "")
        else:                                   # v3：<metadata><room_id>…</room_id>…
            mm = RE_META.search(raw)
            if mm:
                body = mm.group(1)

                def _tag(t: str) -> str:
                    m2 = re.search(f"<{t}>(.*?)</{t}>", body, re.S)
                    return html.unescape(m2.group(1)).strip() if m2 else ""

                self.room_id = int(_tag("room_id") or 0)
                self.name = _tag("user_name")
                self.title = _tag("room_title")
                self.start_ms = int(_tag("live_start_time") or 0)

        base_ms = self.start_ms

        # 弹幕：p 的第 5 个字段就是 B 站服务器时间戳（毫秒），优先用它，
        # 这样和多份文件、和站点数据之间都不需要做时间对齐。
        for pm, rest, text in RE_D.findall(raw):
            a2 = _attrs(rest or "")
            parts = pm.split(",")
            # 时间：v3 的 timestamp 属性最准；其次 p 的第 5 段；最后用相对偏移
            ts = int(float(a2.get("timestamp") or 0))
            if not ts and len(parts) > 4 and parts[4]:
                ts = int(float(parts[4]))
            if not ts and base_ms:
                ts = base_ms + int(float(parts[0] or 0) * 1000)
            # 身份：v3 直接给 uid 属性；v2 藏在 raw JSON 的 info[2] 里
            uid = int(a2.get("uid") or 0)
            uname = html.unescape(a2.get("user") or "")
            raw_json = a2.get("raw") or ""
            if raw_json:
                try:
                    info = json.loads(html.unescape(raw_json))
                    if isinstance(info, list) and len(info) > 2 and isinstance(info[2], list):
                        uid = uid or int(info[2][0] or 0)
                        uname = uname or (info[2][1] or "")
                except Exception:
                    pass
            self.events.append({
                "ts": ts, "type": 0, "uid": uid, "uname": uname,
                "message": html.unescape(text or "").strip(),
                "price": 0.0, "count": 1,
            })

        # 礼物：ts 是相对偏移，没有服务器时间戳，只能 录制开始 + 偏移
        for a_raw in RE_GIFT.findall(raw):
            a = _attrs(a_raw)
            off = float(a.get("ts") or 0)
            rawj = a.get("raw") or ""
            gname = a.get("giftname") or ""
            count = int(float(a.get("giftcount") or 1))
            # 统一口径：price 一律存**总价**（与 msgpack / outbox 一致，
            # 已用 live.totalIncome 校验过 Σprice 精确吻合）。
            # 此前无 raw 时存单价、有 raw 时存总价 —— 同一份数据单位不一致。
            unit = float(GIFT_PRICES.get(gname, 0.0))      # 单价
            try:
                obj = json.loads(rawj) if rawj.strip().startswith("{") else {}
                if obj.get("num"):
                    count = int(obj["num"])
                if obj.get("coin_type") == "gold" and obj.get("price"):
                    unit = float(obj["price"]) / 1000       # raw 里是金瓜子单价
            except Exception:
                pass
            price = unit * count                            # 总价
            self.events.append({
                "ts": base_ms + int(off * 1000), "type": 1,
                "uid": int(a.get("uid") or 0), "uname": a.get("user") or "",
                "message": gname, "price": round(price, 2), "count": count,
            })

        # 上船：raw 是明文 JSON，含 price（金瓜子）
        for a_raw in RE_GUARD.findall(raw):
            a = _attrs(a_raw)
            off = float(a.get("ts") or 0)
            price, name = 0.0, "舰长"
            try:
                obj = json.loads(a.get("raw") or "{}")
                price = float(obj.get("price") or 0) / 1000
                name = obj.get("gift_name") or name
            except Exception:
                pass
            abs_ts = int(float(a.get("timestamp") or 0))
            self.events.append({
                "ts": abs_ts or (base_ms + int(off * 1000)), "type": 2,
                "uid": int(a.get("uid") or 0), "uname": a.get("user") or "",
                "message": name, "price": price,
                "count": int(float(a.get("count") or 1)),
            })

        # SuperChat：内容 = 标签内文本；兜底从 raw JSON 的 message 字段取
        for a_raw, sc_text in RE_SC.findall(raw):
            a = _attrs(a_raw)
            off = float(a.get("ts") or 0)
            msg = (sc_text or "").strip()
            if not msg:
                try:
                    msg = (json.loads(a.get("raw") or "{}").get("message") or "").strip()
                except Exception:
                    msg = ""
            # v3 带 timestamp（绝对毫秒），优先用；v2 只有相对秒
            abs_ts = int(float(a.get("timestamp") or 0))
            self.events.append({
                "ts": abs_ts or (base_ms + int(off * 1000)), "type": 3,
                "uid": int(a.get("uid") or 0), "uname": a.get("user") or "",
                "message": html.unescape(msg),
                # 录播姬写的是金瓜子（1 元 = 1000），与礼物/舰长同一口径
                "price": round(float(a.get("price") or 0) / 1000, 2),
                "count": 1,
            })

        self.events.sort(key=lambda e: e["ts"])

    @property
    def end_ms(self) -> int:
        return self.events[-1]["ts"] if self.events else self.start_ms


def group_by_session(files: list[RecFile]) -> list[dict]:
    """把同一场直播被切开的多个文件合并。

    判定：同房间 + 前一个文件的结束时间与后一个的开始时间间隔 < SAME_SESSION_GAP_SEC。
    """
    files = sorted([f for f in files if f.start_ms], key=lambda f: f.start_ms)
    groups: list[dict] = []
    for f in files:
        if groups:
            g = groups[-1]
            if g["room_id"] == f.room_id and (f.start_ms - g["end_ms"]) <= SAME_SESSION_GAP_SEC * 1000:
                g["files"].append(f)
                g["end_ms"] = max(g["end_ms"], f.end_ms)
                g["events"].extend(f.events)
                if len(f.title) > len(g["title"]):
                    g["title"] = f.title
                continue
        groups.append({
            "room_id": f.room_id, "name": f.name, "title": f.title,
            "start_ms": f.start_ms, "end_ms": f.end_ms,
            "files": [f], "events": list(f.events),
        })
    for g in groups:
        g["events"].sort(key=lambda e: e["ts"])
    return groups


def resolve_room_uid(room_id: int, recdb: dict, cache: dict) -> int:
    """room_id → 主播 uid。

    备份的 sessions.folder 里只有「日期 标题」，没有 room_id，
    所以必须先把 XML 的 roomid 换成 uid 才能按主播找到场次。
    统一走 room2uid.py（它知道该用哪个接口，避开被 412 的 get_info）。
    """
    rid = int(room_id)
    if rid <= 0:
        return 0
    if rid in cache:
        return cache[rid]
    for item in recdb.get(rid, []):
        if item.get("uid"):
            cache[rid] = int(item["uid"])
            return cache[rid]
    try:
        from room2uid import resolve as _resolve
        uid = _resolve(rid)
        if uid:
            cache[rid] = uid
            return uid
    except Exception:
        pass
    return 0


def detect_anomaly(events: list[dict], min_repeat: int = 3, min_len: int = 6):
    """同场同用户重复发同一条弹幕 ≥3 次 → 疑似刷屏/异常场次。

    排除 5 字及以内的短句（「?」「妈妈」「晚安」「哈哈哈」）——那种重复是正常的。
    返回 [(uid, 内容, 次数), ...]，按次数降序。
    """
    from collections import Counter
    cnt = Counter()
    for e in events:
        # uid=0 是「录播姬没写 uid」的匿名占位，无法证明是同一人在刷屏，
        # 把不同匿名用户的同一表情聚在一起会误报。
        if e.get("type") != 0 or not (e.get("uid") or 0):
            continue
        msg = (e.get("message") or "").strip()
        if len(msg) < min_len:
            continue
        cnt[(e.get("uid") or 0, msg)] += 1
    hits = [(u, m, n) for (u, m), n in cnt.items() if n >= min_repeat]
    hits.sort(key=lambda x: -x[2])
    return hits


def log_anomaly(name: str, uid: int, group: dict, hits: list) -> None:
    """所有异常场次汇总到同一个文件，方便事后核对。"""
    if not hits:
        return
    dt = datetime.fromtimestamp(group["start_ms"] / 1000, TZ)
    try:
        with open(ANOMALY_FILE, "a", encoding="utf-8") as f:
            f.write(f"{dt:%Y-%m-%d %H:%M}  {name}(uid={uid})  room={group['room_id']}  "
                    f"文件夹={dt:%Y-%m-%d %H-%M-%S} 重复{len(hits)}组\n")
            for u, m, c in hits[:8]:
                f.write(f"    uid={u} 重复{c}次  {m[:60]}\n")
    except Exception:
        pass


def ensure_anomaly_column() -> None:
    if not os.path.exists(STATE_DB):
        return
    con = sqlite3.connect(STATE_DB, timeout=20)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
        if "anomaly" not in cols:
            con.execute("ALTER TABLE sessions ADD COLUMN anomaly TEXT")
            con.commit()
    finally:
        con.close()


def mark_anomaly(folder: str, live_key, hits: list) -> None:
    """把异常标记写进 state.db，并在场次目录留一份 json 方便人工核对。"""
    if not hits:
        return
    desc = "；".join(f"uid={u} 重复{n}次「{m[:20]}」" for u, m, n in hits[:5])
    if live_key:
        con = sqlite3.connect(STATE_DB, timeout=20)
        try:
            con.execute("UPDATE sessions SET anomaly=? WHERE live_key=?", (desc, live_key))
            con.commit()
        finally:
            con.close()
    if folder and os.path.isdir(folder):
        try:
            with open(os.path.join(folder, "异常标记.json"), "w", encoding="utf-8") as f:
                json.dump({"reason": "同用户重复弹幕", "detail": [
                    {"uid": u, "message": m, "times": n} for u, m, n in hits[:50]]},
                    f, ensure_ascii=False, indent=2)
        except Exception:
            pass


def _live_key(live_id: str) -> int:
    """与 backup_many.live_key 一致：UUID 前 12 位 hex 转整数。"""
    h = live_id.replace("-", "")[:12]
    try:
        return int(h, 16)
    except ValueError:
        return abs(hash(live_id)) % (1 << 48)


def create_session(group: dict, uid: int, existing: dict | None = None,
                   events: list[dict] | None = None) -> dict | None:
    """建场次目录 + 写入记录。

    existing 不为空时表示「这条场次记录已存在，只是没下载」——
    源站已关闭，它永远下不来了，所以复用它的 live_key / live_id，
    只补目录和数据，避免同一场出现两条。
    """
    import uuid as _uuid

    if not uid:
        return None
    start_ms, end_ms = group["start_ms"], group["end_ms"]
    if existing and existing.get("start"):
        start_ms = int(existing["start"])
        end_ms = max(int(existing.get("stop") or end_ms), end_ms)
    if not start_ms:
        return None
    dt = datetime.fromtimestamp(start_ms / 1000, TZ)
    title = (group["title"] or "").strip() or "（录播姬导入）"
    safe = re.sub(r'[\\/:*?"<>|]', "_", title)[:60]
    # 去掉首尾空格和点：Windows 目录名不能以点或空格结尾，"." 本身也非法
    safe = safe.strip().strip(".").strip() or "无标题"
    base_name = f"{dt:%Y-%m-%d %H-%M-%S} {safe}"
    folder = os.path.join(BACKUP, str(uid), base_name)
    n = 2
    while os.path.exists(folder):
        folder = os.path.join(BACKUP, str(uid), f"{base_name} ({n})")
        n += 1
    os.makedirs(folder, exist_ok=True)

    if existing and existing.get("live_id"):
        live_id = existing["live_id"]
        key = int(existing["live_key"])
    else:
        live_id = str(_uuid.uuid5(_uuid.NAMESPACE_URL,
                                  f"recorder:{group['room_id']}:{start_ms}"))
        key = _live_key(live_id)

    ev = group["events"]
    n_dm = sum(1 for e in ev if e["type"] == 0)
    paid = round(sum((e.get("price") or 0) * int(e.get("count") or 1)
                     for e in ev if e["type"] in (1, 2, 3)), 2)

    meta = {
        "live": {
            "liveId": live_id, "title": title,
            "startDate": start_ms, "stopDate": end_ms,
            "watchCount": 0, "maxOnlineCount": 0,
            "totalIncome": paid, "danmakusCount": n_dm,
        },
        "channel": {"uId": uid, "uName": group["name"] or "", "roomId": group["room_id"]},
        "stats": {"records": len(ev), "danmaku": n_dm, "enter": 0, "paidTotal": paid},
        "source": "recorder",          # 标记来源，便于日后区分
        "importedAt": datetime.now(TZ).isoformat(timespec="seconds"),
    }
    with open(os.path.join(folder, "场次信息.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    # 弹幕当场落盘：以前是攒到最后统一写，中途被停就只剩一个空目录
    seq = -1
    if events:
        with open(os.path.join(folder, "records.extra.jsonl"), "w", encoding="utf-8") as f:
            for e in events:
                seq += 1
                f.write(json.dumps({
                    "seq": seq, "ts": e["ts"], "type": e["type"],
                    "typeName": TYPE_NAME.get(e["type"], ""),
                    "uid": e["uid"], "uname": e["uname"], "payloadKind": 0,
                    "message": e["message"], "count": e["count"], "price": e["price"],
                }, ensure_ascii=False) + "\n")

    con = sqlite3.connect(STATE_DB, timeout=20)
    try:
        # 主播不在 channels 表里就补一条：网页的频道列表和搜索都以这张表为准，
        # 上一轮漏了这步，导致新导入的主播只能从场次页点进去、频道列表里看不见。
        if con.execute("SELECT 1 FROM channels WHERE uid=?", (uid,)).fetchone() is None:
            con.execute(
                "INSERT INTO channels(uid, name, room_id, total_lives, status, "
                "last_error, updated_at, wanted, paused, priority) "
                "VALUES(?,?,?,0,'done',NULL,?,0,0,0)",
                (uid, group.get("name") or "", group.get("room_id") or 0,
                 datetime.now(TZ).isoformat(timespec="seconds")))
        con.execute(
            "UPDATE channels SET total_lives=(SELECT count(*) FROM sessions "
            "WHERE channel_uid=? AND status='done'), updated_at=? WHERE uid=?",
            (uid, datetime.now(TZ).isoformat(timespec="seconds"), uid))
        con.execute(
            "INSERT OR REPLACE INTO sessions(live_key, live_id, channel_uid, title, "
            "start_ts, stop_ts, danmakus, total_income, watch_count, max_online, "
            "status, folder, records, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?, 'done', ?,?,?)",
            (key, live_id, uid, title, start_ms, end_ms, n_dm, paid, 0, 0,
             os.path.basename(folder), len(ev),
             datetime.now(TZ).isoformat(timespec="seconds")))
        con.commit()
    finally:
        con.close()

    return {"live_key": key, "live_id": live_id, "folder": folder,
            "uid": uid, "start": start_ms, "stop": end_ms,
            "title": title, "folderName": os.path.basename(folder)}


def load_backup_sessions() -> dict:
    """{uid: [(live_key, start_ms, stop_ms, folder, title), ...]}"""
    out: dict[int, list] = {}
    if not os.path.exists(STATE_DB):
        return out
    con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True, timeout=20)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT live_key, live_id, channel_uid, start_ts, stop_ts, folder, title, status "
            "FROM sessions").fetchall()
        for r in rows:
            uid = int(r["channel_uid"] or 0)
            name = r["folder"] or ""
            # state.db 里只存目录名，要拼上 backup/<uid>/ 才是真实路径
            full = os.path.join(BACKUP, str(uid), name) if name else ""
            out.setdefault(uid, []).append({
                "live_key": r["live_key"], "uid": uid,
                "start": r["start_ts"] or 0, "stop": r["stop_ts"] or 0,
                "folder": full, "title": r["title"] or "", "folderName": name,
                "status": r["status"] or "", "live_id": r["live_id"] or "",
            })
    finally:
        con.close()
    return out


def _unused_load_backup_sessions() -> dict:
    """{room_id: [(live_key, uid, start_ms, stop_ms, folder), ...]}"""
    out: dict[int, list] = {}
    if not os.path.exists(STATE_DB):
        return out
    con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True, timeout=20)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT live_key, live_id, channel_uid, start_ts, stop_ts, folder, title, status "
            "FROM sessions").fetchall()
        for r in rows:
            folder = r["folder"] or ""
            m = re.search(r"(\d{6,})", folder)
            if not m:
                continue
            room = int(m.group(1))
            out.setdefault(room, []).append({
                "live_key": r["live_key"], "uid": r["channel_uid"],
                "start": r["start_ts"] or 0, "stop": r["stop_ts"] or 0,
                "folder": folder, "title": r["title"] or "",
            })
    finally:
        con.close()
    return out


def load_recorder_sessions() -> dict:
    """录制端（recorder）的场次，按 room_id 归档。"""
    db = os.path.join(HERE, "recorder", "data", "danmakus_local.sqlite3")
    out: dict[int, list] = {}
    if not os.path.exists(db):
        return out
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=20)
    try:
        for key, room, uid, sstart, ended in con.execute(
                "SELECT live_key, room_id, uid, server_start, ended_at FROM sessions"):
            out.setdefault(int(room), []).append({
                "live_key": key, "uid": uid, "start": int(sstart or 0) * 1000,
                "stop": ended or 0, "folder": "", "title": "",
            })
    finally:
        con.close()
    return out


def pick_session(group: dict, candidates: list[dict]) -> dict | None:
    """时间重叠最多的那个场次。"""
    best, best_ov = None, 0
    for c in candidates:
        lo = max(group["start_ms"], c["start"])
        hi = min(group["end_ms"], c["stop"] or group["end_ms"])
        ov = max(0, hi - lo)
        if ov > best_ov:
            best, best_ov = c, ov
    return best if best_ov > 60_000 else None      # 至少重叠 1 分钟


TYPE_NAME = {0: "弹幕", 1: "礼物", 2: "舰长", 3: "醒目留言", 4: "进场", 14: "红包"}


def existing_records(folder: str) -> tuple[set, int, int]:
    """读这个场次已有的记录，返回 (指纹集合, 最大 seq, 条数)。

    备份的原始数据存在「原始数据.msgpack.gz」里（不是 jsonl），
    必须解码才能准确去重，否则会把已有的几千条全当新增重复写入。
    """
    if not folder or not os.path.isdir(folder):
        return set(), -1, 0
    from lib.event import decode_full, read_raw
    try:
        recs = decode_full(read_raw(folder), include_enter=True).get("danmakus") or []
    except Exception:
        recs = []
    keys = {(r.get("uid") or 0, r.get("ts") or 0, (r.get("message") or "")[:60]) for r in recs}
    seq = max((int(r.get("seq") or 0) for r in recs), default=-1)

    # 上次导入写过的补充数据也要算进去，否则重跑会把同一批再写一遍
    extra = os.path.join(folder, "records.extra.jsonl")
    if os.path.exists(extra):
        try:
            with open(extra, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        e = json.loads(line)
                    except Exception:
                        continue
                    keys.add((e.get("uid") or 0, e.get("ts") or 0, (e.get("message") or "")[:60]))
                    seq = max(seq, int(e.get("seq") or 0))
                    recs.append(e)
        except Exception:
            pass
    return keys, seq, len(recs)


class _ParsedFile:
    """子进程解析结果的轻量载体（RecFile.end_ms 是 property，不能直接赋值）。"""
    __slots__ = ("path", "room_id", "name", "title", "start_ms", "end_ms", "events")

    def __init__(self, path, room_id, name, title, start_ms, end_ms, events):
        self.path = path
        self.room_id = room_id
        self.name = name
        self.title = title
        self.start_ms = start_ms
        self.end_ms = end_ms
        self.events = events


def _parse_worker(path: str):
    """子进程入口：解析单个 XML，返回 (路径, 状态, 数据)。

    状态：ok / empty(0KB) / none(没内容) / error(解析异常)。
    """
    try:
        if os.path.getsize(path) == 0:
            return (path, "empty", None)
        f = RecFile(path)
        if not f.events:
            return (path, "none", None)
        return (path, "ok", (f.room_id, f.name, f.title, f.start_ms, f.end_ms, f.events))
    except Exception as e:
        return (path, "error", str(e)[:80])


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="导入录播姬 XML 弹幕到本地备份")
    ap.add_argument("path", nargs="+", help="一个或多个目录/文件（跨盘同主播可一起传入统一归并）")
    ap.add_argument("--all", action="store_true", help="递归子目录")
    ap.add_argument("--apply", action="store_true", help="真的写入（默认只报告）")
    ap.add_argument("--gap-min", type=int, default=5, help="同场合并的最大间隔（分钟）")
    a = ap.parse_args(argv)

    global SAME_SESSION_GAP_SEC
    SAME_SESSION_GAP_SEC = a.gap_min * 60

    load_gift_prices()
    ensure_anomaly_column()
    paths = []
    for p in a.path:
        if os.path.isdir(p):
            pattern = os.path.join(p, "**", "*.xml") if a.all else os.path.join(p, "*.xml")
            paths += glob.glob(pattern, recursive=a.all)
        else:
            paths.append(p)
    if not paths:
        print("没找到 XML 文件")
        return 1

    print(f"发现 {len(paths)} 个 XML，解析中…")
    files, bad, empty = [], 0, 0
    # 单线程读 2.7 万个 2-4MB 的文件要两小时，按 CPU 数并行
    from concurrent.futures import ProcessPoolExecutor
    workers = min(12, max(2, (os.cpu_count() or 4)))
    done_parse = 0
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(_parse_worker, paths, chunksize=24):
            done_parse += 1
            if done_parse % 2000 == 0:
                print(f"  已解析 {done_parse}/{len(paths)}", flush=True)
            path, kind, payload = res
            base = os.path.basename(path)
            if kind != "ok":
                bad += 1
                print(f"  ✗ {kind}: {base}（{payload or ''}）", flush=True)
                continue
            room, name, title, start_ms, end_ms, events = payload
            print(f"  解析 {base[:52]} → {len(events)} 条", flush=True)
            f = _ParsedFile(path, room, name, title, start_ms, end_ms, events)
            files.append(f)
    print(f"有效 {len(files)} 个（0KB {empty} 个，无内容/失败 {bad} 个）")
    if not files:
        return 1

    groups = group_by_session(files)
    print(f"归并成 {len(groups)} 场（{len(files)} 个文件）\n")

    backup = load_backup_sessions()
    recdb = load_recorder_sessions()
    uid_cache = {}

    total_new = 0
    plan = []
    _printed: set = set()
    _filled: set = set()       # 防止同一场次被两个 XML 分组各填一遍

    # 先按主播分组，一个主播处理完就报一次，方便边跑边看
    by_uid: dict = {}
    unknown: list = []
    for g in groups:
        uid = resolve_room_uid(g["room_id"], recdb, uid_cache)
        g["uid"] = uid
        if uid:
            by_uid.setdefault(uid, []).append(g)
        else:
            unknown.append(g)

    UID_FAIL_FILE = os.path.join(HERE, "uid解析失败.txt")
    if unknown:
        print(f"\n✗ 有 {len(unknown)} 场无法解析 uid，已写入 {os.path.basename(UID_FAIL_FILE)}")
        with open(UID_FAIL_FILE, "a", encoding="utf-8") as f:
            for g in unknown:
                f.write(f"room={g['room_id']}  {g['name']}  「{g['title'][:20]}」  "
                        f"{datetime.fromtimestamp(g['start_ms']/1000, TZ):%Y-%m-%d %H:%M}  "
                        f"{len(g['events'])} 条\n")

    print(f"\n共 {len(by_uid)} 个主播，开始处理\n" + "-" * 66)

    for uid, gs in by_uid.items():
        gname = next((g["name"] for g in gs if g["name"]), str(uid))
        _before_plan, _before_rows = len(plan), total_new
        print(f"[{gname}] uid={uid}｜{len(gs)} 场", flush=True)
        for g in gs:
            cands = list(backup.get(uid, [])) + list(recdb.get(g['room_id'], []))
            s = pick_session(g, cands)
            # 先去重再统计/匹配/写入：重复 XML 副本不应影响场次判定、
            # 事件计数、异常检测，也不应被写进新建场次。
            ev = dedup_events(g["events"])
            kinds = {}
            for e in ev:
                kinds[e["type"]] = kinds.get(e["type"], 0) + 1
            head = (f"{g['name']}（room {g['room_id']}）{datetime.fromtimestamp(g['start_ms']/1000, TZ):%m-%d %H:%M:%S}"
                    f" ~ {datetime.fromtimestamp(g['end_ms']/1000, TZ):%H:%M:%S}"
                    f" | {len(ev)} 条（弹幕{kinds.get(0,0)} 礼物{kinds.get(1,0)} 舰长{kinds.get(2,0)} SC{kinds.get(3,0)}）")

            hits = detect_anomaly(ev)
            if hits:
                log_anomaly(g["name"] or str(uid), uid, g, hits)

                if s and s["live_key"] in _filled:
                    print(f"↺ 跳过（本场已填充过）：{head}")
                    continue

                if s and s.get("status") != "done":
                    _filled.add(s["live_key"])
                    # 有记录但没下载。源站已经关了，它永远不会再来，
                    # 所以直接用录播数据把这条记录填满（复用 live_key，避免出现两条）。
                    tail = f"，另检出 {len(hits)} 组重复弹幕" if hits else ""
                    if not a.apply:
                        print(f"＋ 将填充未下载场次 {s['live_key']}（{s.get('status')}）：{head}{tail}")
                        plan.append({"session": None, "events": ev, "folder": "",
                                     "anomaly": hits, "group": g, "uid": uid, "fill": s})
                        total_new += len(ev)
                        continue
                    filled = create_session(g, uid, existing=s, events=ev)
                    if not filled:
                        print(f"✗ 填充失败：{head}")
                        continue
                    print(f"＋ 填充 {s['live_key']}：{head}{tail}")
                    plan.append({"session": filled, "events": ev,
                                 "folder": filled["folder"], "anomaly": hits})
                    total_new += len(ev)
                    continue

                if not s:
                    # 确实没有任何场次记录 → 用录播文件的时间区间新建一个
                    tail = f"，另检出 {len(hits)} 组重复弹幕" if hits else ""
                    if not a.apply:
                        who = f"uid {uid}" if uid else "uid 解析失败，将跳过"
                        print(f"＋ 将新建场次（{who}）：{head}{tail}")
                        plan.append({"session": None, "events": ev, "folder": "",
                                     "anomaly": hits, "group": g, "uid": uid})
                        total_new += len(ev)
                        continue
                    if not uid:
                        print(f"✗ 未匹配且无法解析 uid，跳过：{head}")
                        continue
                    created = create_session(g, uid, events=ev)
                    if not created:
                        print(f"✗ 新建失败：{head}")
                        continue
                    print(f"＋ 新建场次 {created['live_key']}：{head}{tail}")
                    plan.append({"session": created, "events": ev,
                                 "folder": created["folder"], "anomaly": hits})
                    total_new += len(ev)
                    continue

                folder = s["folder"] or ""
                if folder:
                    old, _seq, n_old = existing_records(folder)
                    fresh = [e for e in ev if (e["uid"], e["ts"], (e["message"] or "")[:60]) not in old]
                else:
                    n_old = 0
                    fresh = ev          # 录制端场次没有原始包，全部算新增
                pct = (len(fresh) / len(ev) * 100) if ev else 0
                print(f"✓ {head}")
                if hits:
                    top = hits[0]
                    print(f"    ⚠ 疑似异常：{len(hits)} 组重复，最多 {top[2]} 次"
                          f"（uid {top[0]}「{top[1][:18]}」）")
                print(f"    匹配 → {s['live_key']}（{s['title'][:20]}）"
                      f"｜已有 {n_old} 条，可补 {len(fresh)} 条（新增 {pct:.0f}%）")
                total_new += len(fresh)
                plan.append({"session": s, "events": fresh, "folder": folder, "anomaly": hits})


        print(f"  → 本主播完成：合并 {len(plan) - _before_plan} 场，新增 {total_new - _before_rows:,} 条\n" + "-" * 66, flush=True)
    print(f"\n合计可补充 {total_new:,} 条")
    if not a.apply:
        print("（这是预演，加 --apply 才会写入）")
        return 0

    written = 0
    for item in plan:
        folder = item["folder"]
        if not folder or not item["events"]:
            continue
        # 清理脚本可能删过空目录，写入前确保目录在
        if not os.path.isdir(folder):
            os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "records.extra.jsonl")
        keys, seq, _n = existing_records(folder)
        rows = []
        for e in item["events"]:
            k = (e["uid"], e["ts"], (e["message"] or "")[:60])
            if k in keys:
                continue
            keys.add(k)
            seq += 1
            rows.append(json.dumps({
                "seq": seq, "ts": e["ts"], "type": e["type"],
                "typeName": TYPE_NAME.get(e["type"], ""),
                "uid": e["uid"], "uname": e["uname"], "payloadKind": 0,
                "message": e["message"], "count": e["count"], "price": e["price"],
            }, ensure_ascii=False))
        if not rows:
            continue
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(rows) + "\n")
        written += len(rows)
        mark_anomaly(folder, (item.get("session") or {}).get("live_key"), item.get("anomaly") or [])
    print(f"已写入 {written:,} 条到 records.extra.jsonl")
    print("下一步：双击「维护菜单.bat」选 2（重建索引），新弹幕才会进入搜索/查人")
    return 0


if __name__ == "__main__":
    sys.exit(main())
