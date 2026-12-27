#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BiliLiveDanmakuRec 本地站点（仿原站网页版）
=================================

用标准库起一个本地 HTTP 服务，把备份目录当成一个只读的 danmakus 站点：

    /                        首页：统计 + 热门频道
    /#/search?q=             搜索：频道 / 场次 / 弹幕
    /#/channel/<uid>         频道页：主播信息 + 全部场次
    /#/live/<liveId>         场次页：弹幕、礼物、SC、观众榜
    /#/user/<uid>            用户页：这个人在所有直播间的发言

只读，不改任何备份文件。默认 http://127.0.0.1:8787

用法：
    python webapp.py                  # 打开默认 backup 目录
    python webapp.py --root D:/data --port 9000
"""

from __future__ import annotations

import glob
from lib.paths import DATA  # 主数据目录（原 backup/，见 lib/paths.py）
import gzip
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 扫码登录（原版 danmakus-client 的 BilibiliAuthApi.ts 同款接口）
try:
    import bili_login as BILI_LOGIN
except Exception:
    BILI_LOGIN = None
_QR_SESSION = {"token": "", "data": {}, "at": 0.0}   # 当前二维码会话（只保留一个）

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lib.event import CHANNEL_INFO, decode_full, read_raw  # noqa: E402
from lib import import_pack, pack_export, emoji_map        # noqa: E402

# 主播信息.json 的读-改-写串行化；别让网页和备份进程同时补名字时互相覆盖
_ALIAS_LOCK = threading.Lock()

WEB_DIR = os.path.join(HERE, "web")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
_SRC_ORDER = ("extra", "msgpack", "json", "parquet")

TYPE_NAMES = {0: "弹幕", 1: "礼物", 2: "舰长", 3: "醒目留言", 4: "进入直播间", 5: "表情",
              6: "分享", 7: "暂停", 8: "继续", 9: "标题变更", 10: "分区变更",
              11: "录制开始", 12: "录制中断", 13: "结束", 14: "红包"}

# 原站的事件配色（从站点样式表里取的实际值）
TYPE_COLORS = {0: "#00a5ef", 1: "#f99c00", 2: "#8d54ff", 3: "#ff2357", 4: "#7c8794",
               5: "#63e2b7", 6: "#00bb7f", 7: "#6b7280", 8: "#6b7280",
               9: "#fb7299", 10: "#fb7299", 11: "#00bb7f", 12: "#ff2357", 13: "#6b7280",
               14: "#ff5c8a"}


def now_ms() -> float:
    return time.time() * 1000


def log(msg: str) -> None:
    sys.stderr.write(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}\n")
    sys.stderr.flush()


def _sq(path: str) -> str:
    """SQL 字符串字面量：Windows 路径可能含单引号（如 otomad's），必须转义。"""
    return "'" + str(path).replace("'", "''") + "'"


def _sql_val(v) -> str:
    """SQL 值字面量（数字直写、字符串转义）。"""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return str(v)
    return "'" + str(v if v is not None else "").replace("'", "''") + "'"


def _run_text(cmd, timeout: int = 15):
    """跑一个控制台命令，拿文本输出。

    Windows 的 tasklist / taskkill / wmic 输出是 **ANSI 代码页**（中文系统 GBK，
    常见 0xd0 开头），而这台机器是 UTF-8 模式：`text=True` 会按 UTF-8 解码，
    `subprocess` 的 `_readerthread` 直接抛 UnicodeDecodeError，整个调用失败
    （2026-12-10 22:01 网页就因为读 tasklist 崩过一次）。
    这里显式指定 mbcs（Windows 的 ANSI 代码页），出错也只替换不抛。
    """
    enc = "mbcs" if os.name == "nt" else "utf-8"
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding=enc, errors="replace", timeout=timeout)


def _patch_parquet_meta(path: str, upd: dict) -> str:
    """把改过的元信息列写回 events.parquet（原地替换），返回一句话结果。

    parquet 的 20 列里冗余存了 title / channel_name / start_ts / stop_ts / cover_url
    （`场次信息.json` 丢了时靠它们兜底，`build_index._row_from_parquet` 也读它们）。
    改标题却不改这里：重建索引、导出给别人、别人再导入，标题都会变回旧的
    —— 那就成了「只改显示」。所以改标题必须连这里一起改。
    """
    if not upd or not os.path.exists(path):
        return ""
    import duckdb
    con = duckdb.connect()
    try:
        cols = [r[0] for r in con.execute(
            "describe select * from read_parquet(?)", [path]).fetchall()]
        hit = [c for c in cols if c in upd]
        if not hit:
            return ""
        sel = ", ".join(f'{_sql_val(upd[c])} AS "{c}"' if c in upd else f'"{c}"'
                        for c in cols)
        tmp = path + ".edit.tmp"
        con.execute(f"COPY (SELECT {sel} FROM read_parquet(?)) "
                    f"TO {_sq(tmp)} (FORMAT PARQUET, COMPRESSION ZSTD)", [path])
        con.close()
        con = None
        os.replace(tmp, path)
        return "parquet 已同步（" + "、".join(hit) + "）"
    except Exception as e:
        return f"parquet 未同步（{type(e).__name__}: {e}）"
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


# ---------------------------------------------------------------- 场次合并 / 切分
# 前端「合并场次」「分割场次」的后端。两个动作都是**真落盘**：改写目录里的
# events.parquet / records.extra.jsonl.gz / 场次信息.json，更新 state.db，再重建索引。
# 规则沿用 docs/05：合并去重按类型分开、时间窗按互动首末、改写前整目录备份。

def _sess_dir(sess: dict) -> str:
    return os.path.join(DB.channel_dir(sess["channel_uid"]), sess.get("folder") or "")


def _rows_stats(rows: list[dict]) -> dict:
    dan = sum(1 for r in rows if int(r.get("type") or 0) == 0)
    enter = sum(1 for r in rows if int(r.get("type") or 0) == 4)
    income = round(sum(float(r.get("price") or 0) for r in rows
                       if int(r.get("type") or 0) in (1, 2, 3)), 2)
    return {"records": len(rows), "danmaku": dan, "enter": enter, "paid": income,
            "first": int(rows[0]["ts"]) if rows else 0,
            "last": int(rows[-1]["ts"]) if rows else 0}


def _write_session_meta(folder: str, base: dict, live_upd: dict, stats: dict,
                        extra: dict | None = None) -> None:
    """回写 场次信息.json（原子替换）。索引的场次行只认这一份。"""
    meta = {}
    try:
        with open(os.path.join(folder, import_pack.META_NAME), encoding="utf-8") as f:
            meta = json.load(f)
    except Exception:
        meta = dict(base or {})
    live = dict(meta.get("live") or {})
    live.update(live_upd)
    meta["live"] = live
    meta["stats"] = {"records": stats["records"], "danmaku": stats["danmaku"],
                     "enter": stats["enter"], "paidTotal": stats["paid"]}
    meta["editedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    for k, v in (extra or {}).items():
        meta[k] = v
    mp = os.path.join(folder, import_pack.META_NAME)
    tmp = mp + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    os.replace(tmp, mp)


def _index_forget(keys, uid: int, years) -> str:
    """把已经删掉的场次从索引里剔掉（场次表 + 事件分区）。

    `build_index --incremental` 的场次表是 UNION：旧表里「本轮没解析到」的行会被
    原样保留 —— 所以光删 state.db 删不掉索引里的行（2026-12-10 清空壳场次时踩过）。
    事件分区同理：`consolidate_partition` 只剔「这次真的重写过」的 live_key。
    """
    ks = sorted({int(k) for k in keys if k})
    if not ks:
        return ""
    import duckdb
    idx = os.path.join(DB.root, "_index")
    notes = []
    in_list = ",".join(str(k) for k in ks)

    sp = os.path.join(idx, "sessions.parquet")
    if os.path.exists(sp):
        con = duckdb.connect()
        try:
            cols = [r[0] for r in con.execute(
                "describe select * from read_parquet(?)", [sp]).fetchall()]
            sel = ", ".join(f'"{c}"' for c in cols)
            tmp = sp + ".forget.tmp"
            con.execute(f"COPY (SELECT {sel} FROM read_parquet({_sq(sp)}) "
                        f"WHERE live_key NOT IN ({in_list})) "
                        f"TO {_sq(tmp)} (FORMAT PARQUET, COMPRESSION ZSTD)")
            con.close(); con = None
            for _ in range(20):
                try:
                    os.replace(tmp, sp)
                    break
                except OSError:
                    time.sleep(0.3)
            notes.append("场次表剔除 %d 场" % len(ks))
        except Exception as e:
            notes.append("场次表未剔除（%s）" % type(e).__name__)
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass

    ev = os.path.join(idx, "events", f"channel={int(uid)}")
    for yr in sorted(years or []):
        d = os.path.join(ev, f"year={yr}")
        files = sorted(glob.glob(os.path.join(d, "*.parquet")))
        if not files:
            continue
        lst = "[" + ",".join(_sq(f) for f in files) + "]"
        con = duckdb.connect()
        try:
            n = con.execute(f"SELECT count(*) FROM read_parquet({lst}, union_by_name=true) "
                            f"WHERE live_key IN ({in_list})").fetchone()[0]
            if not n:
                continue
            tmp = os.path.join(d, "part-forget.tmp.parquet")
            con.execute(f"COPY (SELECT * FROM read_parquet({lst}, union_by_name=true) "
                        f"WHERE live_key NOT IN ({in_list}) ORDER BY live_key, ts) "
                        f"TO {_sq(tmp)} (FORMAT PARQUET, COMPRESSION ZSTD)")
            con.close(); con = None
            target = os.path.join(d, "part-000.parquet")
            for f in files:
                if os.path.abspath(f) != os.path.abspath(target):
                    try:
                        os.remove(f)
                    except OSError:
                        pass
            for _ in range(20):
                try:
                    os.replace(tmp, target)
                    break
                except OSError:
                    time.sleep(0.3)
            notes.append("channel=%s %s 剔掉 %d 条事件" % (uid, yr, n))
        except Exception as e:
            notes.append("channel=%s %s 分区未清理（%s）" % (uid, yr, type(e).__name__))
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
    return "；".join(notes)


def _kick_incremental_index() -> bool:
    """后台跑一次增量索引（不阻塞请求）。"""
    try:
        kwargs = {"cwd": HERE}
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000
        subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "build_index.py"),
                          "--incremental", "--root", DB.root], **kwargs)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- 主播名
# 名字就是主播列表上的一列，没有「自定义 / 覆盖」这一层：
#   name         当前昵称。网页「改昵称」直接改它——列表、场次详情、搜索、私信
#                机器人全是这条 JOIN 出来的，改完立刻全站生效。
#                归档/导入只在本列为空、或是 uid 占位时才回填（见 archive_recorder.py），
#                所以人改过的名字不会被后面的归档冲掉。
#   name_former  曾用名 JSON 数组（改名时把旧名追加进来）。
# 同一份名字还会写进 <uid>/主播信息.json（currentName + names），让归档包里那份
# 「主播信息」和库里一致，换机器/导出都不丢。
# 场次信息.json 一个字都不动：每场「当时叫什么」按当时的记录走。
_NAME_COLS = ("name_former",)


STATE_DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    uid         INTEGER PRIMARY KEY,
    name        TEXT,
    room_id     INTEGER,
    total_lives INTEGER,
    status      TEXT DEFAULT 'new',   -- new / catalogued / error
    last_error  TEXT,
    updated_at  TEXT,
    wanted      INTEGER DEFAULT 0,
    paused      INTEGER DEFAULT 0,
    priority    INTEGER DEFAULT 0,
    name_former TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    live_key     INTEGER PRIMARY KEY,
    live_id      TEXT UNIQUE,
    channel_uid  INTEGER,
    title        TEXT,
    start_ts     INTEGER,
    stop_ts      INTEGER,
    danmakus     INTEGER,
    total_income REAL,
    watch_count  INTEGER,
    max_online   INTEGER,
    cover_url    TEXT,
    versions     INTEGER,
    merged_id    TEXT,
    status       TEXT DEFAULT 'pending', -- pending / meta / done / skip / error
    attempts     INTEGER DEFAULT 0,
    error        TEXT,
    folder       TEXT,
    records      INTEGER,
    bytes        INTEGER,
    updated_at   TEXT,
    retry_round  INTEGER DEFAULT 0,
    anomaly      TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT,
    pid        INTEGER,
    phase      TEXT,
    args       TEXT,
    only_uid   TEXT,
    workers    INTEGER,
    mode       TEXT
);
CREATE INDEX IF NOT EXISTS ix_sess_status ON sessions(status, start_ts DESC, live_key DESC);
CREATE INDEX IF NOT EXISTS ix_sess_chan   ON sessions(channel_uid, start_ts DESC);
"""


def ensure_state_db(db_path: str) -> bool:
    """data/state.db 不存在时建一个空库（表结构对齐现有库）。

    分发版不带 data/（按设计不进包），新用户第一次 `启动网页.bat` 手里没有
    state.db；旧逻辑直接报 "state.db not found" 退出，网页根本起不来。
    这里只建空表，不塞数据：录制端归档第一批场次后 archive_recorder 照常往里写。
    返回 True 表示新建了库。
    """
    if os.path.exists(db_path):
        return False
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    con = sqlite3.connect(db_path, timeout=20)
    try:
        con.executescript(STATE_DB_SCHEMA)
        con.commit()
    finally:
        con.close()
    return True


def ensure_name_cols(db_path: str) -> set:
    """补齐 channels 的名字列；老库的 name_custom 是历史设计，有值就搬进 name 再删掉。"""
    try:
        con = sqlite3.connect(db_path, timeout=20, isolation_level=None)
    except Exception:
        return set()
    try:
        con.execute("PRAGMA busy_timeout=20000")
        cols = {r[1] for r in con.execute("PRAGMA table_info(channels)")}
        if "name_custom" in cols:
            # 旧版把改名藏在 name_custom 里；现在名字只有一个字段：空名/uid 占位的搬过去
            con.execute(
                "UPDATE channels SET name=name_custom WHERE COALESCE(name_custom,'')<>'' "
                "AND (COALESCE(name,'')='' OR name=CAST(uid AS TEXT))")
            try:
                con.execute("ALTER TABLE channels DROP COLUMN name_custom")
            except Exception:
                pass                 # 老 SQLite 不支持删列，留着不用也不影响
        if "name_former" not in cols:
            con.execute("ALTER TABLE channels ADD COLUMN name_former TEXT")
        return {r[1] for r in con.execute("PRAGMA table_info(channels)")}
    except Exception:
        return set()
    finally:
        con.close()


# ---------------------------------------------------------------- 单条弹幕删除（墓碑）
# 2026-12-09（0.7.29）把墓碑摘掉过一次：那时它只有「按内容指纹删一条 = 连同指纹的
# 重复项一起删」这一个语义，用户嫌删不干净。2026-12-23 用户又要「删除」按钮回来，
# 这里按最小可用恢复：墓碑按 (live_id, ts, type, uid, message) 存，只用于 /api/live
# 的读取过滤（不动源文件），删掉一条只影响用户点的那一行在列表里的显示。
# 新增/删除都写 _deleted_danmaku.json（只增不减），需要时手工清空即可。
DELETED_PATH = os.path.join(DATA, "_deleted_danmaku.json")
_DEL_LOCK = threading.Lock()


def _del_key(live_id: str, r: dict) -> str:
    return "|".join([
        str(live_id),
        str(int(r.get("ts") or 0)),
        str(int(r.get("type") or 0)),
        str(int(r.get("uid") or 0)),
        (r.get("message") or ""),
    ])


def deleted_map() -> dict:
    """读墓碑清单（{key: 1}）。文件不存在/损坏都当空，不阻断查询。"""
    try:
        with open(DELETED_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def deleted_add(keys: list[str]) -> int:
    keys = [str(k) for k in keys if k]
    if not keys:
        return 0
    with _DEL_LOCK:
        d = deleted_map()
        n = 0
        for k in keys:
            if k not in d:
                d[k] = 1
                n += 1
        try:
            tmp = DELETED_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(tmp, DELETED_PATH)
        except OSError:
            pass
        return n


def _former_list(raw) -> list[str]:
    """name_former 列（JSON 数组）→ 干净的曾用名列表。"""
    if not raw:
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return []
    out, seen = [], set()
    for item in data or []:
        nm = str(item or "").strip()
        if not nm or nm.isdigit() or nm in seen:
            continue
        seen.add(nm)
        out.append(nm)
    return out



# ---------------------------------------------------------------- 主播头像
# 磁盘缓存放在数据目录下（可删，删了下次重新拉）；内存缓存给同一进程内的连续访问。
FACE_CACHE_PATH = os.path.join(DATA, "_faces.json")
_FACE_TTL = 12 * 3600          # 内存/磁盘缓存有效期：头像几乎不变，够久
_FACE_FAIL_TTL = 300           # 拉失败后短时间别再打接口（风控期尤其重要）
_FACE_MEM: dict[int, dict] = {}
_FACE_DISK: dict = {"mtime": -1.0, "data": {}}
_FACE_LOCK = threading.Lock()


def _face_disk_load() -> dict:
    try:
        mtime = os.stat(FACE_CACHE_PATH).st_mtime
    except OSError:
        _FACE_DISK.update({"mtime": -1.0, "data": {}})
        return {}
    if mtime != _FACE_DISK["mtime"]:
        try:
            with open(FACE_CACHE_PATH, encoding="utf-8") as f:
                raw = json.load(f) or {}
            _FACE_DISK["data"] = {int(k): v for k, v in raw.items()
                                  if str(k).isdigit() and isinstance(v, dict)}
        except Exception:
            _FACE_DISK["data"] = {}
        _FACE_DISK["mtime"] = mtime
    return _FACE_DISK["data"]


def _face_disk_save(data: dict) -> None:
    try:
        os.makedirs(os.path.dirname(FACE_CACHE_PATH), exist_ok=True)
        tmp = FACE_CACHE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({str(k): v for k, v in data.items()}, f, ensure_ascii=False)
        os.replace(tmp, FACE_CACHE_PATH)
        _FACE_DISK.update({"mtime": os.stat(FACE_CACHE_PATH).st_mtime, "data": dict(data)})
    except Exception:
        pass


def _face_http(url: str, referer: str, timeout: int = 8) -> dict:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Referer": referer,
        "Accept": "application/json, text/plain, */*"})
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 国内服务直连
    with op.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _face_fetch(uid: int, room: int = 0) -> dict:
    """按「最稳 → 最不稳」的顺序问 B站：直播间主播信息 → 用户名片 → 房间信息。"""
    tries = [
        ("live_user", f"https://api.live.bilibili.com/live_user/v1/Master/info?uid={uid}",
         f"https://live.bilibili.com/{room or uid}"),
        ("card", f"https://api.bilibili.com/x/web-interface/card?mid={uid}",
         f"https://space.bilibili.com/{uid}"),
    ]
    if room:
        tries.append(
            ("room", f"https://api.live.bilibili.com/xlive/web-room/v1/index/getInfoByRoom"
                     f"?room_id={room}", f"https://live.bilibili.com/{room}"))
    for via, url, referer in tries:
        try:
            d = _face_http(url, referer)
        except Exception:
            continue
        if int(d.get("code") or 0) != 0:
            continue
        data = d.get("data") or {}
        if via == "live_user":
            info = data.get("info") or {}
            face, uname = info.get("face"), info.get("uname")
        elif via == "card":
            card = data.get("card") or {}
            face, uname = card.get("face"), card.get("name")
        else:
            base = ((data.get("anchor_info") or {}).get("base_info") or {})
            room_info = data.get("room_info") or {}
            face, uname = base.get("face"), base.get("uname") or room_info.get("uname")
        face = str(face or "").strip()
        if face.startswith("//"):
            face = "https:" + face
        elif face.startswith("http://"):
            face = "https://" + face[7:]
        if face.startswith("https://"):
            return {"face": face, "uname": str(uname or ""), "via": via}
    return {}


def face_lookup(uid: int, room: str | int = 0) -> dict:
    """uid → {uid, face, uname, via, cached}。拿不到就返回空 face，前端保持首字兜底。"""
    uid = int(uid)
    try:
        room = int(room or 0)
    except (TypeError, ValueError):
        room = 0
    now = time.time()
    hit = _FACE_MEM.get(uid)
    if hit and now - hit.get("at", 0) < _FACE_TTL:
        return {**hit, "uid": uid, "cached": True}
    disk = _face_disk_load()
    hit = disk.get(uid)
    if hit and now - float(hit.get("at") or 0) < _FACE_TTL:
        _FACE_MEM[uid] = {**hit, "at": float(hit.get("at") or now)}
        return {**hit, "uid": uid, "cached": True}
    with _FACE_LOCK:          # 同一 uid 并发打开时只打一次接口
        hit = _FACE_MEM.get(uid)
        if hit and time.time() - hit.get("at", 0) < _FACE_TTL:
            return {**hit, "uid": uid, "cached": True}
        got = _face_fetch(uid, room)
        if not got:
            # 失败也记一下（短 TTL），避免每次开页面都等 8 秒超时
            _FACE_MEM[uid] = {"face": "", "uname": "", "via": "",
                              "at": time.time() - _FACE_TTL + _FACE_FAIL_TTL}
            return {"uid": uid, "face": "", "uname": "", "via": "", "cached": False}
        rec = {"face": got["face"], "uname": got.get("uname") or "",
               "via": got.get("via") or "", "at": time.time()}
        _FACE_MEM[uid] = rec
        data = dict(_face_disk_load())
        data[uid] = {"face": rec["face"], "uname": rec["uname"],
                     "via": rec["via"], "at": rec["at"]}
        _face_disk_save(data)
        return {"uid": uid, **rec, "cached": False}


# ---------------------------------------------------------------- DuckDB 只读句柄
# 搜索用的连接是进程级单例：DuckDB 的连接不能并发 execute，用锁串行，
# 并且在锁内把结果一次性取完（DuckDB 的 cursor 是懒加载的，出了锁再 fetch 会炸）。
_DUCK_LOCK = threading.RLock()
_DUCK_INIT = threading.Lock()
_DUCK_HANDLE = None
_DUCK_MT = -1


class _DuckCursor:
    """已经取完结果的假 cursor：description / fetchall / fetchone 够用。"""
    __slots__ = ("description", "_rows")

    def __init__(self, description, rows):
        self.description = description
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchmany(self, n=None):
        return list(self._rows[:n]) if n else list(self._rows)


class _DuckHandle:
    """把「加锁 + 立刻取完结果」包进 execute，调用方照旧用 cursor 接口。"""
    __slots__ = ("_con", "_lock")

    def __init__(self, con, lock):
        self._con = con
        self._lock = lock

    def execute(self, sql, params=None):
        with self._lock:
            cur = self._con.execute(sql, params) if params else self._con.execute(sql)
            desc = cur.description
            rows = cur.fetchall()
        return _DuckCursor(desc, rows)

    def close(self):
        with self._lock:
            try:
                self._con.close()
            except Exception:
                pass


class Db:
    """只读数据访问 + 一场直播的记录缓存。"""

    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        self.db_path = os.path.join(self.root, "state.db")
        self.index_path = os.path.join(self.root, "_index", "danmakus.duckdb")
        self._local = threading.local()
        self._cache: dict[str, tuple[list, float]] = {}
        self._cl = threading.Lock()
        self._search_cache: dict[str, tuple[float, object]] = {}
        self._sc_lock = threading.Lock()
        self._page_cache: dict[tuple, tuple[float, list]] = {}
        self._pc_lock = threading.Lock()
        self._count_cache: dict[tuple, tuple[float, tuple[int, bool]]] = {}
        self._name_cols: set | None = None
        try:
            self.backfill_names()
        except Exception:
            pass                 # 启动时补名失败不影响页面，下次访问频道页还会再补

    # ---- 主播名列（channels.name = 当前昵称，name_former = 曾用名）

    def name_cols(self) -> set:
        """channels 表实际有哪些名字列；首次访问时补列并缓存。"""
        if self._name_cols is None:
            self._name_cols = ensure_name_cols(self.db_path)
        return self._name_cols

    def backfill_names(self) -> int:
        """给名字为空 / 是 uid 占位的主播补上名字（只补缺，不碰已有名字）。

        名字来源：这个主播最新一场 场次信息.json 的 channel.uName，或者录制库最新
        一场的 uname。补进去就是 channels.name 的真值——不是覆盖层，补完列表、
        场次页、搜索结果都直接叫这个名字。
        """
        if not self.has_db:
            return 0
        try:
            rows = self.con.execute(
                "SELECT uid, COALESCE(name,''), COALESCE(room_id,0) FROM channels").fetchall()
        except Exception:
            return 0
        dirty = [(int(r[0]), str(r[1] or ""), int(r[2] or 0)) for r in rows
                 if not str(r[1] or "").strip() or str(r[1] or "").strip().isdigit()]
        if not dirty:
            return 0
        n = 0
        con = sqlite3.connect(self.db_path, timeout=20, isolation_level=None)
        try:
            con.execute("PRAGMA busy_timeout=20000")
            for uid, old, room in dirty:
                nm = self.latest_name(uid)
                if not nm or nm.isdigit():
                    continue
                con.execute(
                    "UPDATE channels SET name=?, room_id=coalesce(NULLIF(room_id,0),?), "
                    "updated_at=? WHERE uid=?",
                    (nm, room, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), uid))
                n += 1
        finally:
            con.close()
        return n

    # ---- sqlite

    @property
    def con(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True,
                                  check_same_thread=False, timeout=10)
            con.row_factory = sqlite3.Row
            self._local.con = con
        return con

    @property
    def has_db(self) -> bool:
        return os.path.exists(self.db_path)

    @property
    def has_index(self) -> bool:
        return os.path.exists(self.index_path)

    def channel_dir(self, uid) -> str:
        p = os.path.join(self.root, str(uid))
        if os.path.isdir(p):
            return p
        if os.path.isdir(self.root):
            for d in os.listdir(self.root):
                if d.split("-")[0] == str(uid) and os.path.isdir(os.path.join(self.root, d)):
                    return os.path.join(self.root, d)
        return p

    # ---- 首页统计

    def overview(self) -> dict:
        hit = getattr(self, "_ov", None)
        if hit and now_ms() - hit[1] < 30000:
            return hit[0]
        data = self._overview()
        self._ov = (data, now_ms())
        return data

    def _overview(self) -> dict:
        if not self.has_db:
            return {"ok": False, "hint": "没有找到 state.db：先启动录制（启动后台.vbs），或把 data/ 拷进来"}
        q = self.con.execute
        ch = q("SELECT count(*) FROM channels").fetchone()[0]
        se = q("SELECT count(*), sum(danmakus), sum(total_income) FROM sessions").fetchone()
        done = q("SELECT count(*), sum(danmakus) FROM sessions WHERE status='done'").fetchone()
        # 真正有事件的场次（空壳/只登记过标题的不算）—— 页面上「无数据」红标的反面
        withdata = q("SELECT count(*) FROM sessions WHERE COALESCE(records,0) > 0").fetchone()[0] or 0
        span = q("SELECT min(start_ts), max(start_ts) FROM sessions").fetchone()
        # 用 sessions.bytes 累加，别去 walk 上万个目录（首页会卡）
        disk = q("SELECT sum(bytes) FROM sessions").fetchone()[0] or 0
        return {"ok": True, "channels": ch, "sessions": se[0] or 0,
                "danmaku": se[1] or 0, "income": round(se[2] or 0, 2),
                "done": done[0] or 0, "doneDanmaku": done[1] or 0,
                "withData": withdata,
                "first": span[0], "last": span[1], "bytes": disk,
                "index": self.has_index}

    # ---- 主播维度进度

    def channel_progress(self, only_active: bool = False) -> dict:
        """按主播聚合：已完成 / 待下载 / 是否暂停 / 是否插队 / 最近速率。"""
        if not self.has_db:
            return {"total": 0, "items": []}
        tz = timezone(timedelta(hours=8))
        since = (datetime.now(tz) - timedelta(minutes=10)).isoformat(timespec="seconds")
        rows = self.con.execute("""
            SELECT c.uid, COALESCE(c.name,'') AS name,
                   COALESCE(c.paused,0) AS paused, COALESCE(c.priority,0) AS priority,
                   COALESCE(c.wanted,0) AS wanted,
                   COUNT(s.live_key) AS total,
                   SUM(CASE WHEN s.status='done' THEN 1 ELSE 0 END) AS done,
                   SUM(CASE WHEN s.status IN ('pending','meta') THEN 1 ELSE 0 END) AS pending,
                   SUM(CASE WHEN s.status='done' THEN s.bytes ELSE 0 END) AS bytes,
                   SUM(CASE WHEN s.status='done' AND s.updated_at >= ? THEN 1 ELSE 0 END) AS recent,
                   MAX(CASE WHEN s.status='done' THEN s.updated_at END) AS last_done
            FROM channels c LEFT JOIN sessions s ON s.channel_uid = c.uid
            GROUP BY c.uid
            ORDER BY COALESCE(c.priority,0) DESC, pending DESC, done DESC
        """, (since,)).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            d["rate"] = round((d.pop("recent") or 0) / 10.0, 1)
            d["bytes"] = d["bytes"] or 0
            d["done"] = d["done"] or 0
            d["pending"] = d["pending"] or 0
            d["total"] = d["total"] or 0
            if only_active and not d["pending"] and not d["paused"] and not d["priority"]:
                continue
            items.append(d)
        active = sum(1 for x in items if x["pending"])
        return {"total": len(items), "active": active, "items": items}

    def set_channel_flag(self, uid: int, action: str) -> dict | None:
        """暂停 / 继续 / 插队 / 取消插队。改库即生效：备份进程每批都重查。"""
        col = {"pause": ("paused", 1), "resume": ("paused", 0),
               "boost": ("priority", 1), "normal": ("priority", 0)}.get(action)
        if not col:
            return None
        con = sqlite3.connect(self.db_path, timeout=20, isolation_level=None)
        try:
            con.execute("PRAGMA busy_timeout=20000")
            con.execute(f"UPDATE channels SET {col[0]}=? WHERE uid=?", (col[1], uid))
            row = con.execute("SELECT uid, COALESCE(name,''), COALESCE(paused,0), "
                              "COALESCE(priority,0) FROM channels WHERE uid=?", (uid,)).fetchone()
        finally:
            con.close()
        if not row:
            return None
        return {"uid": row[0], "name": row[1], "paused": row[2], "priority": row[3]}

    def upsert_manual_channel(self, uid: int, name: str = "", room_id: int = 0,
                              wanted: bool = True) -> dict:
        """手动把主播写进 channels 名单；不拉场次，所以没有场次信息也能加。

        已存在的主播只补空字段，不覆盖已有的名字/房间号/状态。
        wanted 是早期备份脚本留下的字段，现在只影响列表上的标签，不决定录不录。
        """
        if not self.has_db:
            raise RuntimeError("state.db 不存在")
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        name = (name or "").strip()[:80]
        conn = sqlite3.connect(self.db_path, timeout=20, isolation_level=None)
        try:
            conn.execute("PRAGMA busy_timeout=20000")
            row = conn.execute(
                "SELECT name, room_id, status, wanted FROM channels WHERE uid=?",
                (uid,)).fetchone()
            if row:
                sets, vals = [], []
                if name and not (row[0] or "").strip():
                    sets.append("name=?")
                    vals.append(name)
                if room_id and not int(row[1] or 0):
                    sets.append("room_id=?")
                    vals.append(room_id)
                if wanted:
                    sets.append("wanted=1")
                # status='new' 是早期占位；手动补过信息后标成 manual，方便页面上区分
                if (row[2] or "") == "new" and (name or room_id):
                    sets.append("status='manual'")
                sets.append("updated_at=?")
                vals.append(now)
                vals.append(uid)
                conn.execute("UPDATE channels SET " + ",".join(sets) + " WHERE uid=?", vals)
                created = False
            else:
                conn.execute(
                    "INSERT INTO channels(uid,name,room_id,total_lives,status,wanted,updated_at) "
                    "VALUES(?,?,?,0,'manual',?,?)",
                    (uid, name or None, room_id or None, 1 if wanted else 0, now))
                created = True
            out = conn.execute(
                "SELECT uid, COALESCE(name,''), COALESCE(room_id,0), "
                "COALESCE(status,''), COALESCE(wanted,0) FROM channels WHERE uid=?",
                (uid,)).fetchone()
        finally:
            conn.close()
        return {"uid": out[0], "name": out[1], "roomId": out[2],
                "status": out[3], "wanted": out[4], "created": created}

    def remove_channel_from_list(self, uid: int) -> dict:
        """只把条目移出主播名单；有场次的主播必须走频道页完整删除。"""
        if not self.has_db:
            raise RuntimeError("state.db 不存在")
        conn = sqlite3.connect(self.db_path, timeout=20, isolation_level=None)
        try:
            conn.execute("PRAGMA busy_timeout=20000")
            n = conn.execute(
                "SELECT count(*) FROM sessions WHERE channel_uid=?", (uid,)).fetchone()[0]
            if n:
                return {"ok": False, "error": f"这个主播有 {n} 场数据，请到频道页删除（会一并清数据）"}
            cur = conn.execute("DELETE FROM channels WHERE uid=?", (uid,))
            return {"ok": cur.rowcount > 0,
                    "error": "" if cur.rowcount else "名单里没有这个主播"}
        finally:
            conn.close()

    def _ensure_channel_row(self, con: sqlite3.Connection, uid: int,
                            name: str = "", room_id: int = 0) -> None:
        """录制端新主播可能还没有 channels 行：改名/补曾用名时补一条（不触发备份）。"""
        if con.execute("SELECT 1 FROM channels WHERE uid=?", (int(uid),)).fetchone():
            return
        if not room_id:
            # 录制端主播的直播间号只在录制库里，顺手带过来，别让页面丢了「直播间」入口
            try:
                room_id = RECDB.room_of(int(uid))
            except Exception:
                room_id = 0
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        con.execute(
            "INSERT INTO channels(uid,name,room_id,total_lives,status,last_error,updated_at,"
            "wanted,paused,priority) VALUES(?,?,?,0,'manual',NULL,?,0,0,0)",
            (int(uid), name or None, int(room_id or 0), now))

    @staticmethod
    def _clean_name(name: str, limit: int = 40) -> str:
        s = re.sub(r"[\x00-\x1f\x7f]+", " ", str(name or ""))
        return re.sub(r"\s+", " ", s).strip()[:limit]

    @staticmethod
    def _norm_names(items) -> list[dict]:
        """曾用名条目归一化：字符串 / {name,firstSeen,lastSeen} 都收，去空、去重复、去纯数字。"""
        out: list[dict] = []
        seen: set[str] = set()
        for it in items or []:
            if isinstance(it, dict):
                nm = str(it.get("name") or "").strip()
                rec = dict(it)
            elif isinstance(it, str):
                nm = it.strip()
                rec = {}
            else:
                continue
            if not nm or nm.isdigit() or nm in seen:
                continue
            seen.add(nm)
            rec["name"] = nm
            rec.setdefault("firstSeen", "")
            rec.setdefault("lastSeen", "")
            out.append(rec)
        return out

    def channel_info_path(self, uid: int) -> str:
        return os.path.join(self.channel_dir(int(uid)), CHANNEL_INFO)

    def read_channel_info(self, uid: int) -> dict:
        """读 `<uid>/主播信息.json`；不存在/坏了都返回 {}，调用方不必判空。"""
        try:
            with open(self.channel_info_path(uid), encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def write_channel_info(self, uid: int, patch: dict) -> dict:
        """读-改-写 `<uid>/主播信息.json`（tmp + 原子替换）。值为 None 表示删键。

        改名写 currentName、加曾用名写 names——和 channels.name / name_former
        是同一份数据，网页两个地方一起写，归档包里看到的和网页上一样。
        """
        uid = int(uid)
        with _ALIAS_LOCK:
            info = self.read_channel_info(uid)
            for k, v in patch.items():
                if v is None:
                    info.pop(k, None)
                else:
                    info[k] = v
            info["uid"] = uid
            info["updatedAt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            folder = self.channel_dir(uid)
            os.makedirs(folder, exist_ok=True)
            p = os.path.join(folder, CHANNEL_INFO)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(info, f, ensure_ascii=False, indent=2)
            os.replace(tmp, p)
            return info

    def set_channel_name(self, uid: int, name: str, room_id: int = 0,
                         base: str = "") -> dict:
        """改主播昵称：直接改 channels.name 这一列（旧名记进曾用名）。

        这不是「网页覆盖表」：列表、场次详情、搜索结果、机器人认人全是这条
        JOIN 出来的，改完这一列，全站立刻叫新名字。同一份名字顺带写进
        `<uid>/主播信息.json`（currentName + names），让归档包里的「主播信息」
        和库保持一致。场次信息.json 不动——历史场次保留「当时叫什么」。
        """
        uid = int(uid)
        nm = self._clean_name(name)
        if not nm:
            raise ValueError("昵称不能为空")
        if nm.isdigit():
            raise ValueError("昵称不能是纯数字（会和 UID 混淆）")
        if "name_former" not in self.name_cols():
            raise RuntimeError("state.db 的 channels 表补列失败（可能被占用）")
        cur = self.channel(uid) or {}
        old = self._clean_name(base or cur.get("name") or "")
        if old == nm:
            return {"ok": True, "uid": uid, "name": nm, "prev": old, "changed": False}

        # 1) 库：名字就是这一列；旧名（不是 uid 占位）进曾用名
        info = self.read_channel_info(uid)
        names = self._norm_names(info.get("names"))
        if old and old != nm and not old.isdigit() and all(n["name"] != old for n in names):
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            names.insert(0, {"name": old, "firstSeen": now, "lastSeen": now})
        former = [n["name"] for n in names if n["name"] != nm]
        with _ALIAS_LOCK:
            con = sqlite3.connect(self.db_path, timeout=20, isolation_level=None)
            try:
                con.execute("PRAGMA busy_timeout=20000")
                self._ensure_channel_row(con, uid, old, room_id)
                row = con.execute(
                    "SELECT COALESCE(name_former,'') FROM channels WHERE uid=?",
                    (uid,)).fetchone()
                for nm_old in _former_list(row[0] if row else ""):
                    if nm_old not in former:
                        former.append(nm_old)
                con.execute(
                    "UPDATE channels SET name=?, name_former=?, "
                    "room_id=coalesce(NULLIF(room_id,0),?), updated_at=? WHERE uid=?",
                    (nm, json.dumps(former, ensure_ascii=False), int(room_id or 0),
                     datetime.now().strftime("%Y-%m-%d %H:%M:%S"), uid))
            finally:
                con.close()

        # 2) 文件：同一份名字写进主播信息.json（归档包里那份不再是旧名）
        self.write_channel_info(uid, {"currentName": nm, "names": names})
        return {"ok": True, "uid": uid, "name": nm, "prev": old, "changed": True}

    def reset_channel_name(self, uid: int) -> dict:
        """恢复成最新一场用的名字（改错了用这个），曾用名保留。"""
        uid = int(uid)
        cur = self.channel(uid) or {}
        base = self._clean_name(cur.get("baseName") or "")
        if not base or base.isdigit():
            raise ValueError("找不到可恢复的名字：这个主播没有带名字的场次")
        with _ALIAS_LOCK:
            con = sqlite3.connect(self.db_path, timeout=20, isolation_level=None)
            try:
                con.execute("PRAGMA busy_timeout=20000")
                con.execute("UPDATE channels SET name=?, updated_at=? WHERE uid=?",
                            (base, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), uid))
            finally:
                con.close()
        self.write_channel_info(uid, {"currentName": base})
        return {"ok": True, "uid": uid, "name": base, "removed": True}

    def add_former_name(self, uid: int, name: str) -> dict:
        """补一个曾用名：写 channels.name_former（顺带写 主播信息.json 的 names）。"""
        name = (name or "").strip()[:60]
        if not name or name.isdigit():
            raise ValueError("曾用名不能为空，也不能是纯数字 UID")
        if "name_former" not in self.name_cols():
            raise RuntimeError("state.db 的 channels 表补列失败（可能被占用）")
        uid = int(uid)
        cur = self.channel(uid) or {}
        current = (cur.get("name") or "").strip()
        if name == current:
            return {"ok": True, "added": False, "already": True, "name": name,
                    "note": "这就是当前名，不用加曾用名"}

        # 1) 库：曾用名是 channels 上的一列
        with _ALIAS_LOCK:
            con = sqlite3.connect(self.db_path, timeout=20, isolation_level=None)
            try:
                con.execute("PRAGMA busy_timeout=20000")
                # 录制端新主播还没有 channels 行：补行时顺手带上最新一场的名字，
                # 别在主播列表里留一条「无名」。
                self._ensure_channel_row(con, uid, current or self.latest_name(uid))
                row = con.execute("SELECT COALESCE(name_former,'') FROM channels WHERE uid=?",
                                  (uid,)).fetchone()
                former = _former_list(row[0] if row else "")
                hit = name in former
                if not hit:
                    former.append(name)
                    con.execute("UPDATE channels SET name_former=?, updated_at=? WHERE uid=?",
                                (json.dumps(former, ensure_ascii=False),
                                 datetime.now().strftime("%Y-%m-%d %H:%M:%S"), uid))
            finally:
                con.close()

        # 2) 文件：names 里也留一份
        info = self.read_channel_info(uid)
        names = self._norm_names(info.get("names"))
        if not any(n["name"] == name for n in names):
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            names.append({"name": name, "firstSeen": now, "lastSeen": now})
        patch: dict = {"names": names}
        if info.get("currentName"):
            patch["currentName"] = info["currentName"]
        self.write_channel_info(uid, patch)
        return {"ok": True, "added": not hit, "already": hit, "name": name,
                "names": [n["name"] for n in names if n["name"] != current]}

    def del_former_name(self, uid: int, name: str) -> dict:
        """删掉一个曾用名：库里的 name_former 和 `主播信息.json` 的 names 一起删。

        为什么需要它：早期从站点备份生成的 `主播信息.json` 里，只要某一场接口返回的
        `uName` 跟这个 uid 对不上（上游串了房间号），就会把别人的名字记成曾用名。
        以前只能手改文件，现在页面上点 ✕ 就能清掉。
        当前名不允许删 —— 那是昵称本身，要走「改昵称」。
        """
        uid = int(uid)
        name = (name or "").strip()[:60]
        if not name:
            raise ValueError("要删除的曾用名不能为空")
        cur = self.channel(uid) or {}
        current = (cur.get("name") or "").strip()
        if name == current:
            raise ValueError("这是当前昵称，不能当曾用名删；要改请用「改昵称」")
        if "name_former" not in self.name_cols():
            raise RuntimeError("state.db 的 channels 表补列失败（可能被占用）")

        removed = False
        # 1) 库：从 name_former 数组里摘掉
        with _ALIAS_LOCK:
            con = sqlite3.connect(self.db_path, timeout=20, isolation_level=None)
            try:
                con.execute("PRAGMA busy_timeout=20000")
                row = con.execute("SELECT COALESCE(name_former,'') FROM channels WHERE uid=?",
                                  (uid,)).fetchone()
                former = _former_list(row[0] if row else "")
                left = [x for x in former if x != name]
                if len(left) != len(former):
                    removed = True
                    con.execute("UPDATE channels SET name_former=?, updated_at=? WHERE uid=?",
                                (json.dumps(left, ensure_ascii=False) if left else None,
                                 datetime.now().strftime("%Y-%m-%d %H:%M:%S"), uid))
            finally:
                con.close()

        # 2) 文件：names 里也摘掉（其它字段原样保留）
        info = self.read_channel_info(uid)
        names = self._norm_names(info.get("names"))
        left_names = [n for n in names if n["name"] != name]
        if len(left_names) != len(names):
            removed = True
            patch: dict = {"names": left_names}
            if info.get("currentName"):
                patch["currentName"] = info["currentName"]
            self.write_channel_info(uid, patch)

        return {"ok": True, "removed": removed, "name": name,
                "names": [n["name"] for n in left_names if n["name"] != current]}

    # ---- 备份进度

    def progress(self) -> dict:
        """把 state.db 里的任务状态算成"还能跑多久"。

        备份进程是另一个 python，网页只能靠库里的 status / updated_at 判断：
        status='meta' = 已被某个 worker 领走、正在下载。
        """
        if not self.has_db:
            return {"ok": False, "hint": "没有找到 state.db：先启动录制（启动后台.vbs），或把 data/ 拷进来"}
        q = self.con.execute
        try:
            by = {r[0]: r[1] for r in q("SELECT status, count(*) FROM sessions GROUP BY status")}
            tot = q("SELECT count(*) FROM sessions").fetchone()[0] or 0
            bs = q("SELECT sum(bytes) FROM sessions WHERE status='done'").fetchone()[0] or 0

            tz = timezone(timedelta(hours=8))          # 和 backup_many 写库时一致
            now = datetime.now(tz)
            def since(minutes: int) -> str:
                return (now - timedelta(minutes=minutes)).isoformat(timespec="seconds")

            def window(minutes: int):
                r = q("SELECT count(*), sum(bytes) FROM sessions "
                      "WHERE status='done' AND updated_at >= ?", (since(minutes),)).fetchone()
                return (r[0] or 0), (r[1] or 0)

            n10, b10 = window(10)
            n30, b30 = window(30)
            n60, _ = window(60)

            # 最近一次写库时间：用来判断进程是不是还活着
            last = q("SELECT max(updated_at) FROM sessions WHERE updated_at IS NOT NULL").fetchone()[0]
            last_ms, idle = 0, None
            if last:
                try:
                    dt = datetime.fromisoformat(last)
                    last_ms = int(dt.timestamp() * 1000)
                    idle = int((now - dt).total_seconds())
                except Exception:
                    pass

            done = by.get("done", 0)
            meta = by.get("meta", 0)
            pending = by.get("pending", 0) + meta
            # 封面阶段会把整批行标成 meta，所以"正在下载"必须再按时间收窄
            active = q("SELECT count(*) FROM sessions WHERE status='meta' AND updated_at >= ?",
                       (since(5),)).fetchone()[0] or 0
            queued = max(0, pending - active)
            error = by.get("error", 0)
            skipped = by.get("skipped", 0)
            running = bool(active) or (idle is not None and idle < 120)

            # 速率优先取近 10 分钟，没有就退到 30 分钟，再没有就看 1 小时
            if n10:
                rate = n10 / 10.0
            elif n30:
                rate = n30 / 30.0
            elif n60:
                rate = n60 / 60.0
            else:
                rate = 0.0
            eta = int(pending / rate) if rate > 0 and pending else None

            hourly = []
            rows = q("SELECT substr(updated_at,1,13) AS h, count(*) FROM sessions "
                     "WHERE status='done' AND updated_at >= ? GROUP BY h ORDER BY h DESC",
                     (since(60 * 12),)).fetchall()
            for h, n in rows:
                hourly.append({"h": h, "n": n})

            cur = [dict(r) for r in q(
                "SELECT s.live_id, s.channel_uid AS uid, COALESCE(c.name,'') AS name, "
                "       s.title, s.updated_at, s.danmakus, s.start_ts "
                "FROM sessions s LEFT JOIN channels c ON c.uid = s.channel_uid "
                "WHERE s.status='meta' AND s.updated_at >= ? "
                "ORDER BY s.updated_at DESC LIMIT 12", (since(5),)).fetchall()]

            recent = [dict(r) for r in q(
                "SELECT s.live_id, s.channel_uid AS uid, COALESCE(c.name,'') AS name, "
                "       s.title, s.bytes, s.danmakus, s.updated_at, s.start_ts "
                "FROM sessions s LEFT JOIN channels c ON c.uid = s.channel_uid "
                "WHERE s.status='done' ORDER BY s.updated_at DESC LIMIT 15").fetchall()]

            ch_tot, ch_cat = q("SELECT count(*), sum(CASE WHEN status='catalogued' THEN 1 ELSE 0 END) "
                               "FROM channels").fetchone()
            ch_err = q("SELECT count(*) FROM channels WHERE status='error'").fetchone()[0]

            # 本次运行的范围：按 runs.mode 判断
            #   only / wanted → 算"这一批"；all → 不限范围，主刻度直接用全库
            scope = None
            try:
                has_mode = any(r[1] == "mode"
                               for r in q("PRAGMA table_info(runs)").fetchall())
                sel = ("SELECT started_at, only_uid, workers, mode FROM runs" if has_mode
                       else "SELECT started_at, only_uid, workers, NULL AS mode FROM runs")
                run = q(sel + " ORDER BY id DESC LIMIT 1").fetchone()
                mode = ((run["mode"] if has_mode else None) or "") if run else ""
                if not mode and run and run["only_uid"]:
                    mode = "only"

                frag, sparams, nch = None, [], 0
                if mode == "only" and run and run["only_uid"]:
                    uids = [int(x) for x in str(run["only_uid"]).split(",") if x.strip().isdigit()]
                    if uids:
                        frag = "channel_uid IN (%s)" % ",".join("?" * len(uids))
                        sparams, nch = uids, len(uids)
                elif mode == "wanted":
                    nch = q("SELECT count(*) FROM channels WHERE wanted=1").fetchone()[0] or 0
                    if nch:
                        frag = "channel_uid IN (SELECT uid FROM channels WHERE wanted=1)"
                # mode == "all"：不给 scope，主刻度走全库

                if frag:
                    sp = q(f"SELECT count(*) FROM sessions WHERE {frag} "
                           f"AND status IN ('pending','meta')", sparams).fetchone()[0] or 0
                    sd = q(f"SELECT count(*) FROM sessions WHERE {frag} "
                           f"AND status='done'", sparams).fetchone()[0] or 0
                    scope = {"mode": mode, "channels": nch, "pending": sp, "done": sd,
                             "workers": run["workers"] if run else None,
                             "startedAt": run["started_at"] if run else None}
                    if rate > 0 and sp:
                        scope["etaMinutes"] = int(sp / rate)
            except Exception:
                scope = None

            try:
                du = shutil.disk_usage(self.root)
                disk = {"free": du.free, "total": du.total}
            except Exception:
                disk = {"free": None, "total": None}

            avg = (bs / done) if done else 0
            return {"ok": True, "running": running, "idle": idle, "lastActive": last_ms,
                    "total": tot, "done": done, "meta": meta, "active": active,
                    "queued": queued, "pending": pending,
                    "error": error, "skipped": skipped, "bytes": bs,
                    "avgBytes": round(avg),
                    "etaMinutes": eta, "ratePerMin": round(rate, 2),
                    "recent10": n10, "recent30": n30, "recent1h": n60,
                    "bytes10": b10, "bytes30": b30,
                    "hourly": hourly, "current": cur, "recent": recent,
                    "channels": {"total": ch_tot or 0, "catalogued": ch_cat or 0, "error": ch_err},
                    "scope": scope,
                    "disk": disk, "index": self.has_index, "now": int(now.timestamp() * 1000)}
        except Exception as e:
            return {"ok": False, "hint": f"{type(e).__name__}: {e}"}

    def stats(self) -> dict:
        """主页统计：收录直播间 / 直播中 / 已归档场次。"""
        ch = lives = 0
        if self.has_db:
            try:
                ch = self.con.execute("SELECT count(*) FROM channels").fetchone()[0]
                lives = self.con.execute(
                    "SELECT count(*) FROM sessions WHERE status='done'").fetchone()[0]
            except Exception:
                pass
        rec_now = 0
        if RECDB.available():
            try:
                con = RECDB._con()
                rec_now = con.execute(
                    "SELECT count(*) FROM sessions WHERE status='recording'").fetchone()[0]
                con.close()
            except Exception:
                pass
        return {"channels": ch, "lives": lives, "recording": rec_now}

    # ---- 自检

    def health(self) -> dict:
        """分环节体检，回答「是我这边的问题还是源站没恢复」。

        依次探：备份进程 → 本地代理端口 → 源站（直连 / 走代理各一次）→ 失败原因分布，
        最后给一句能直接照做的结论。
        """
        import socket as _socket

        out = {"process": "unknown", "idle": None, "proxies": {}, "site": {},
               "errors": [], "verdict": "", "advice": ""}

        # 1) 备份进程
        try:
            prog = self.progress()
            out["idle"] = prog.get("idle")
            out["process"] = "running" if prog.get("running") else "stopped"
            out["done"] = prog.get("done")
            out["pending"] = prog.get("pending")
        except Exception as e:
            out["process"] = f"error: {e}"

        # 2) 本地代理端口
        for port in (7897, 7893):
            sk = _socket.socket()
            sk.settimeout(0.6)
            try:
                out["proxies"][str(port)] = (sk.connect_ex(("127.0.0.1", port)) == 0)
            except Exception:
                out["proxies"][str(port)] = False
            finally:
                sk.close()

        # 3) 源站探测：拿一个已知 live_id 试，直连和 7897 各一次
        live_id = None
        if self.has_db:
            try:
                row = self.con.execute(
                    "SELECT live_id FROM sessions WHERE live_id IS NOT NULL "
                    "AND length(live_id) > 8 LIMIT 1").fetchone()
                live_id = row["live_id"] if row else None
            except Exception:
                live_id = None
        if not live_id:
            live_id = "beedcbc9-5e2e-4240-90ed-0a04f270efbe"
        url = f"https://api.ukamnads.icu/api/v3/lives/{live_id}/full?include=extra&includeEnter=false"

        def probe(proxy: str | None):
            handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy \
                else [urllib.request.ProxyHandler({})]
            op = urllib.request.build_opener(*handlers)
            t0 = time.time()
            try:
                r = op.open(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}),
                            timeout=8)
                return {"code": r.status, "ms": int((time.time() - t0) * 1000)}
            except urllib.error.HTTPError as e:
                return {"code": e.code, "ms": int((time.time() - t0) * 1000)}
            except Exception as e:
                return {"code": None, "error": str(e)[:70],
                        "ms": int((time.time() - t0) * 1000)}

        out["site"]["direct"] = probe(None)
        out["site"]["proxy7897"] = probe("http://127.0.0.1:7897") \
            if out["proxies"].get("7897") else {"code": None, "error": "端口没开"}

        # 4) 失败原因 Top5
        if self.has_db:
            try:
                out["errors"] = [
                    {"n": n, "msg": (e or "")[:90]}
                    for e, n in self.con.execute(
                        "SELECT error, count(*) FROM sessions WHERE error != '' "
                        "GROUP BY 1 ORDER BY 2 DESC LIMIT 5")]
            except Exception:
                pass

        # 5) 结论
        d_code = (out["site"]["direct"] or {}).get("code")
        p_code = (out["site"]["proxy7897"] or {}).get("code")
        proc = out["process"]

        if d_code == 200 or p_code == 200:
            if proc == "running":
                out["verdict"] = "源站正常，备份在跑"
                out["advice"] = "等等看 done 有没有增长；如果一直不动，看下面失败原因"
            else:
                out["verdict"] = "源站正常，但备份进程没在跑"
                out["advice"] = "双击「启动下载.bat」即可继续（已下载的会跳过）"
        elif d_code == 521 or p_code == 521:
            out["verdict"] = "源站故障（Cloudflare 521：源服务器不可用）"
            if d_code == 521 and p_code == 521:
                out["advice"] = "直连和代理都是 521，是站点自己的问题，只能等它恢复；本地不用改任何东西"
            else:
                out["advice"] = "只有一条路径 521，试试换另一条（直连 / 代理）"
        elif not out["proxies"].get("7897") and not out["proxies"].get("7893"):
            out["verdict"] = "本地代理没启动，且直连也不通"
            out["advice"] = "先打开 Clash Verge（7897），再双击「启动下载.bat」"
        elif d_code is None and p_code is None:
            out["verdict"] = "源站和代理都连不上"
            out["advice"] = "检查网络 / 代理；直连错误见 site.direct.error"
        else:
            out["verdict"] = f"源站返回 {d_code if d_code is not None else p_code}"
            out["advice"] = "看下面失败原因里的具体错误"

        return out

    # ---- 频道

    def channels(self, kw: str = "", sort: str = "sessions", page: int = 1,
                 size: int = 48, uid: int | None = None) -> dict:
        if not self.has_db:
            return {"total": 0, "items": []}
        cols = self.name_cols()
        where, params = "", []
        if uid:
            # 搜索页指定了主播：主播卡片就只留这一个人（关键词是对弹幕说的，
            # 不该拿它再筛主播名，否则「哈哈」搜不到名字里没有哈哈的主播）
            where, params = "WHERE c.uid = ?", [int(uid)]
        elif kw:
            # name 就是当前名（改名直接改这一列），所以新名旧名都能搜到
            cond = ["(c.name LIKE ? OR CAST(c.uid AS TEXT) LIKE ?)"]
            params = [f"%{kw}%", f"%{kw}%"]
            if "name_former" in cols:
                cond.append("COALESCE(c.name_former,'') LIKE ?")
                params.append(f"%{kw}%")
            where = "WHERE (" + " OR ".join(cond) + ")"
        order = {"sessions": "n DESC", "recent": "newest DESC", "danmaku": "dm DESC"}.get(
            sort, "n DESC")
        sql = f"""
            SELECT c.uid, COALESCE(c.name,'') AS name,
                   COALESCE(c.room_id,0) AS room_id,
                   COUNT(s.live_key) AS n,
                   COALESCE(c.status,'') AS status,
                   COALESCE(c.wanted,0) AS wanted,
                   COALESCE(c.paused,0) AS paused,
                   SUM(CASE WHEN s.status='done' THEN 1 ELSE 0 END) AS done,
                   MAX(s.start_ts) AS newest, SUM(s.danmakus) AS dm,
                   SUM(s.total_income) AS income,
                   (SELECT s2.folder FROM sessions s2 WHERE s2.channel_uid = c.uid
                     ORDER BY s2.start_ts DESC LIMIT 1) AS latest_folder,
                   (SELECT s2.live_id FROM sessions s2 WHERE s2.channel_uid = c.uid
                     ORDER BY s2.start_ts DESC LIMIT 1) AS latest_live,
                   (SELECT s2.title FROM sessions s2 WHERE s2.channel_uid = c.uid
                     ORDER BY s2.start_ts DESC LIMIT 1) AS latest_title,
                   (SELECT s2.danmakus FROM sessions s2 WHERE s2.channel_uid = c.uid
                     ORDER BY s2.start_ts DESC LIMIT 1) AS latest_dm,
                   (SELECT s2.live_id FROM sessions s2 WHERE s2.channel_uid = c.uid
                     ORDER BY s2.start_ts DESC LIMIT 1) AS latest_cover
            FROM channels c LEFT JOIN sessions s ON s.channel_uid = c.uid
            {where} GROUP BY c.uid ORDER BY {order}, c.uid ASC
            LIMIT ? OFFSET ?"""
        rows = [dict(r) for r in self.con.execute(sql, params + [size, (page - 1) * size])]
        for r in rows:
            live = r.pop("latest_cover", None)
            r["cover"] = ("/cover?live=%s" % live) if live else ""
        total = self.con.execute(f"SELECT count(*) FROM channels c {where}", params).fetchone()[0]
        return {"total": total, "items": rows}

    def latest_name(self, uid: int) -> str:
        """最新一场的主播名：只读一个 场次信息.json（或录制库里一行），不扫全库。"""
        folder = ""
        try:
            row = self.con.execute(
                "SELECT folder FROM sessions WHERE channel_uid=? AND status='done' "
                "ORDER BY start_ts DESC LIMIT 1", (int(uid),)).fetchone()
            folder = (row["folder"] if row else "") or ""
        except Exception:
            folder = ""
        if folder:
            p = os.path.join(self.channel_dir(uid), folder, "场次信息.json")
            try:
                with open(p, encoding="utf-8") as f:
                    nm = str((((json.load(f) or {}).get("channel") or {})
                              .get("uName")) or "").strip()
                if nm and not nm.isdigit():
                    return nm
            except Exception:
                pass
        # 还没归档的新主播：录制库里最新一场的 uname
        try:
            return RECDB.latest_uname(int(uid))
        except Exception:
            return ""

    def _backfill_channel_name(self, uid: int, name: str) -> None:
        """名字为空的场次：把最新一场的真名字写进 channels.name（只补空，不覆盖）。"""
        if not name:
            return
        try:
            con = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
            try:
                con.execute("PRAGMA busy_timeout=10000")
                con.execute("UPDATE channels SET name=?, updated_at=? WHERE uid=? AND "
                            "(COALESCE(name,'')='' OR name=CAST(uid AS TEXT))",
                            (name, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), int(uid)))
            finally:
                con.close()
        except Exception:
            pass

    def channel(self, uid: int) -> dict | None:
        if not self.has_db:
            return None
        cols = self.name_cols()
        sel = ", COALESCE(name_former,'') AS name_former" \
            if "name_former" in cols else ", '' AS name_former"
        row = self.con.execute(
            "SELECT uid, name, room_id, total_lives, status" + sel + " FROM channels WHERE uid=?",
            (uid,)).fetchone()
        if not row:
            return None
        name = (row["name"] or "").strip()
        room_id = int(row["room_id"] or 0)
        if not room_id:
            try:
                room_id = RECDB.room_of(int(uid))
            except Exception:
                room_id = 0
        # 曾用名：channels.name_former 一列就是全部（文件和它同步，页面不再逐次读文件）
        former = _former_list(row["name_former"]) if "name_former" in cols else []

        latest = self.latest_name(uid)
        if not name or name.isdigit():
            # 老数据里没名字的场次：用最新一场的真名字补上，并写回库里（一次性）
            if latest:
                name = latest
                self._backfill_channel_name(uid, latest)
        info = {"uid": row["uid"], "name": name, "roomId": room_id,
                "totalLives": row["total_lives"], "names": []}
        # 「恢复原名」用：最新一场实际用的名字（和当前名不同才给按钮）
        if latest and latest != name:
            info["baseName"] = latest
        # 当前名不要出现在「曾用名」里
        info["names"] = [n for n in former if n and n != name]
        return info

    # 一场直播到底有没有“东西”：空壳场次（只建了目录、没写事件）在页面要标红
    SESSION_FILES = ("events.parquet", "records.extra.jsonl.gz", "records.extra.jsonl",
                     "原始数据.msgpack.gz", "原始数据.msgpack")

    def session_has_data(self, uid, folder: str, records) -> bool:
        """records 有数就是有；records 为 0 时再看目录里有没有事件文件。

        2026-12-09 起页面不再用 status='done' 判断（那是老备份流程的标记），
        改成“有没有具体事件文件”，空场次显示「无数据」。
        """
        try:
            if int(records or 0) > 0:
                return True
        except (TypeError, ValueError):
            pass
        if not folder:
            return False
        d = os.path.join(self.root, str(uid), folder)
        for n in self.SESSION_FILES:
            try:
                if os.path.getsize(os.path.join(d, n)) > 0:   # 0 字节 = 建了文件没写内容
                    return True
            except OSError:
                continue
        return False

    def sessions_of(self, uid: int) -> list[dict]:
        if not self.has_db:
            return []
        rows = self.con.execute("""
            SELECT live_key, live_id, title, start_ts, stop_ts, danmakus, total_income,
                   watch_count, max_online, folder, status, records, bytes, merged_id, cover_url
            FROM sessions WHERE channel_uid=? ORDER BY start_ts DESC""", (uid,)).fetchall()
        out = []
        for r in rows:
            out.append({
                "liveId": r["live_id"], "liveKey": r["live_key"], "title": r["title"] or "",
                "start": r["start_ts"], "stop": r["stop_ts"], "danmakus": r["danmakus"] or 0,
                "income": r["total_income"] or 0, "watch": r["watch_count"] or 0,
                "maxOnline": r["max_online"] or 0, "folder": r["folder"] or "",
                "status": r["status"] or "",
                "hasData": self.session_has_data(uid, r["folder"], r["records"]),
                "cover": "/cover?live=%s" % r["live_id"],
            })
        # 按年份分组（前端用）
        for s in out:
            s["year"] = time.strftime("%Y", time.localtime((s["start"] or 0) / 1000)) if s["start"] else ""
        return out

    def find_session(self, live_id: str) -> dict | None:
        if not self.has_db:
            return None
        row = self.con.execute("""
            SELECT s.live_key, s.live_id, s.channel_uid, s.title, s.start_ts, s.stop_ts,
                   s.danmakus, s.total_income, s.watch_count, s.max_online, s.folder,
                   s.status, s.merged_id, s.cover_url, c.name AS channel_name,
                   c.room_id AS room_id
            FROM sessions s LEFT JOIN channels c ON c.uid = s.channel_uid
            WHERE s.live_id = ? OR lower(hex(s.live_key)) = ? LIMIT 1""",
            (live_id, live_id.lower().replace("-", "")[:12])).fetchone()
        if not row:
            return None
        return {k: row[k] for k in row.keys()}

    # ---- 一场直播的记录

    SRC_LABELS = {"parquet": "parquet（归档·已合并）", "json": "互动数据.json",
                  "msgpack": "原始数据.msgpack", "extra": "records.extra.jsonl"}

    @staticmethod
    def available_sources(folder: str) -> list[tuple[str, str]]:
        """这一场有哪些可读的数据来源，按优先级排（parquet 最快）。"""
        out: list[tuple[str, str]] = []
        p = os.path.join(folder, "events.parquet")
        if os.path.exists(p):
            out.append(("parquet", p))
        p = os.path.join(folder, "互动数据.json")
        if os.path.exists(p):
            out.append(("json", p))
        for n in ("原始数据.msgpack", "原始数据.msgpack.gz", "原始数据.msgpack.xz"):
            q = os.path.join(folder, n)
            if os.path.exists(q):
                out.append(("msgpack", q))
                break
        for n in ("records.extra.jsonl", "records.extra.jsonl.gz"):
            q = os.path.join(folder, n)
            if os.path.exists(q) and os.path.getsize(q) > 0:
                out.append(("extra", q))
                break
        return out

    @staticmethod
    def _read_extra(folder: str) -> list[dict]:
        """读录播姬导入的补充数据（没有原始数据.msgpack 的场次全靠它）。

        新归档是 records.extra.jsonl.gz，老的是 .jsonl，两种都认。
        """
        # .gz 是合并后的归档真值（可能已并入 msgpack），优先读；
        # .jsonl 是录制端原始导出，早期场次可能是残缺的，只作兜底。
        p = os.path.join(folder, "records.extra.jsonl.gz")
        opener = gzip.open
        if not os.path.exists(p):
            p = os.path.join(folder, "records.extra.jsonl")
            opener = open
            if not os.path.exists(p):
                return []
        out: list[dict] = []
        try:
            with opener(p, "rt", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        out.append(json.loads(line))
                    except Exception:
                        continue
        except Exception:
            return []
        out.sort(key=lambda x: x.get("ts") or 0)
        return out

    @staticmethod
    def _read_events_parquet(path: str) -> list[dict]:
        """读新归档格式 events.parquet（已带元信息列，单场读取最快）。"""
        import duckdb
        con = duckdb.connect()
        try:
            rows = con.execute(
                "SELECT ts, type, uid, uname, message, price, cnt, emoji, payload_kind "
                f"FROM read_parquet({_sq(path)}) ORDER BY ts, type, uid").fetchall()
        finally:
            con.close()
        out = []
        for ts, typ, uid, uname, msg, price, cnt, emoji, pk in rows:
            t = int(typ or 0)
            out.append({"ts": int(ts or 0), "type": t, "typeName": TYPE_NAMES.get(t, ""),
                        "uid": int(uid or 0), "uname": uname or "",
                        "message": msg or "", "price": float(price or 0),
                        "count": int(cnt or 1), "emoji": emoji or "",
                        "payloadKind": int(pk or 0)})
        return out

    @staticmethod
    def _folder_stamp(folder: str) -> float:
        """一场的数据「版本号」= 目录与几个数据文件里最新的 mtime。"""
        names = ("events.parquet", "互动数据.json", "原始数据.msgpack.gz", "原始数据.msgpack",
                 "records.extra.jsonl.gz", "records.extra.jsonl")
        mt = []
        try:
            mt.append(os.path.getmtime(folder))
        except OSError:
            return 0.0
        for n in names:
            p = os.path.join(folder, n)
            try:
                mt.append(os.path.getmtime(p))
            except OSError:
                pass
        return round(max(mt), 3)

    def load_records(self, sess: dict, prefer: str = "auto",
                     use_cache: bool = True) -> tuple[list[dict], str, float]:
        """读一场的事件，返回 (records, 实际来源, 耗时ms)。

        prefer=auto 按 parquet → 互动数据.json → msgpack → extra 依次尝试；
        指定 prefer 时只读该来源，读不到就返回空列表（调用方据此报 409）。
        """
        folder = os.path.join(self.channel_dir(sess["channel_uid"]), sess["folder"] or "")
        # 缓存键带上「数据文件的修改时间」：除了本站接口自己改（会调 drop_live_cache），
        # crc_sweep / emoji_sweep / 命令行脚本 / 录制端都可能从外部改这一场的文件，
        # 只按 live_id 缓存的话页面会一直读到旧的一份（2026-12-11 时间偏移那次）。
        ckey = (sess["live_id"], prefer, self._folder_stamp(folder))
        if use_cache:
            with self._cl:
                hit = self._cache.get(ckey)
                if hit:
                    return hit[0], hit[1], 0.0
        avail = dict(self.available_sources(folder))
        order = [prefer] if prefer != "auto" else ["parquet", "json", "msgpack", "extra"]
        recs: list[dict] = []
        used = ""
        t0 = time.perf_counter()
        for src in order:
            if src not in avail:
                continue
            try:
                if src == "parquet":
                    r = self._read_events_parquet(avail[src])
                elif src == "json":
                    with open(avail[src], encoding="utf-8") as f:
                        data = json.load(f)
                    r = data.get("records") or [] if isinstance(data, dict) else data
                elif src == "msgpack":
                    r = decode_full(read_raw(folder), include_enter=True)["danmakus"]
                else:
                    r = self._read_extra(folder)
            except Exception as e:
                log(f"! {src} 读取失败 {os.path.basename(folder)}: {type(e).__name__}: {e}")
                r = []
            if r:
                recs, used = r, src
                break
        ms = (time.perf_counter() - t0) * 1000
        if recs and use_cache:
            with self._cl:
                if len(self._cache) >= 6:      # 每个来源一份，留最近 6 份
                    self._cache.pop(next(iter(self._cache)))
                self._cache[ckey] = (recs, used, now_ms())
        return recs, used, ms

    def records(self, sess: dict) -> list[dict]:
        """兼容旧调用方：只关心记录，不关心来源。"""
        return self.load_records(sess)[0]

    def drop_live_cache(self, live_id: str = "") -> int:
        """丢掉某一场（传空则全部）的读缓存。

        `load_records` 按 `(live_id, 来源)` 把整场记录缓存住，只有超过 6 份才会淘汰。
        改完数据（时间偏移 / 去重 / 合并 / 删除）不清它，页面上读到的还是旧那份：
        2026-12-11 就因此出现「时间偏移只看到开播/结束变了、弹幕一条没动」——
        文件其实已经改了，接口一直在返回缓存。
        """
        n = 0
        with self._cl:
            for k in list(self._cache):
                if not isinstance(k, tuple) or not k:
                    continue
                if not live_id or k[0] == live_id:
                    self._cache.pop(k, None)
                    n += 1
        return n

    def cover_url(self, uid, folder) -> str:
        if not self.has_db:
            return ""
        try:
            row = self.con.execute(
                "SELECT cover_url FROM sessions WHERE channel_uid=? AND folder=? "
                "AND cover_url IS NOT NULL AND cover_url<>'' LIMIT 1",
                (int(uid), folder)).fetchone()
            return row[0] if row else ""
        except Exception:
            return ""

    def cover_row(self, live_id: str):
        """live_id → (uid, folder, cover_url)"""
        if not self.has_db:
            return None
        try:
            r = self.con.execute(
                "SELECT channel_uid, folder, cover_url FROM sessions WHERE live_id=? LIMIT 1",
                (live_id,)).fetchone()
            if not r:
                return None
            return r[0], r[1] or "", r[2] or ""
        except Exception:
            return None

    @staticmethod
    def fetch(url: str, timeout: int = 15) -> bytes:
        import urllib.request
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "image/*"})
        with urllib.request.urlopen(req, timeout=timeout) as r:   # 封面不能带 Referer
            return r.read()

    # ---- 跨场次（DuckDB 索引）

    def _duck(self):
        """进程内复用的只读 DuckDB 连接（所有查询串行）。

        踩过的坑：
        1. 原来每次查询都 `duckdb.connect()` 却从不关闭——连接一路泄漏，搜几次之后
           全部搜索静默失败（报「另一个程序正在使用此文件」，被 indexError 吞掉，
           页面看到的只是 0 条结果，很像「指定主播没生效」）。
        2. 改成「每线程一个连接」后又慢得离谱：新线程要重新打开 5,000 万行的库，
           实测比复用慢一倍以上。
        所以这里是**单连接 + 锁**：DuckDB 的连接不能并发 execute，锁内连结果一起
        取完（`_DuckHandle`），调用方照旧 `con.execute(...).fetchall()` 不用改。
        索引重建后文件 mtime 变了，自动换成新连接。
        """
        global _DUCK_HANDLE, _DUCK_MT
        try:
            mt = os.path.getmtime(self.index_path)
        except OSError:
            mt = 0
        with _DUCK_INIT:
            if _DUCK_HANDLE is not None and _DUCK_MT != mt:
                try:
                    _DUCK_HANDLE.close()
                except Exception:
                    pass
                _DUCK_HANDLE = None
            if _DUCK_HANDLE is None:
                import duckdb
                _DUCK_HANDLE = _DuckHandle(
                    duckdb.connect(self.index_path, read_only=True), _DUCK_LOCK)
                _DUCK_MT = mt
            return _DUCK_HANDLE

    def current_names(self, rows: list[dict], uid_key: str = "channel_uid",
                      name_key: str = "channel_name") -> list[dict]:
        """把行里的「归档名」换成库里的当前名——**只在归档名是空 / uid 占位时才换**。

        索引（parquet）里的 `channel_name` 是「当时那场」的档案名，真人改过名照样保留；
        但早期导入的一批场次在源头就没名字，存的就是 uid 数字，页面上显示成一串数字。
        这里用 `channels.name`（改昵称改的就是它）兜底，一次查完所有涉及的 uid。
        """
        if not rows:
            return rows
        uids = set()
        for r in rows:
            try:
                uids.add(int(r.get(uid_key) or 0))
            except (TypeError, ValueError):
                pass
        uids.discard(0)
        if not uids:
            return rows
        try:
            ids = sorted(uids)
            qm = ",".join("?" * len(ids))
            names = {int(u): (n or "") for u, n in self.con.execute(
                f"SELECT uid, name FROM channels WHERE uid IN ({qm})", ids)}
        except Exception:
            return rows
        for r in rows:
            try:
                uid = int(r.get(uid_key) or 0)
            except (TypeError, ValueError):
                continue
            cur = str(r.get(name_key) or "").strip()
            if cur and not cur.isdigit():
                continue                      # 档案里有真名字：保持“当时叫什么”
            nm = names.get(uid) or ""
            if nm and not nm.isdigit():
                r[name_key] = nm
        return rows

    def search_user(self, uid: int, channel: int | None, limit: int) -> list[dict]:
        where = [f"e.uid = {int(uid)}"]
        if channel:
            where.append(f"e.channel = {int(channel)}")
        sql = f"""SELECT e.ts, e.message, e.price, e.type, s.channel_name, s.title,
                         s.channel_uid, e.live_key, s.live_id
                  FROM v_events e LEFT JOIN sessions s USING (live_key)
                  WHERE {' AND '.join(where)} ORDER BY e.ts DESC
                  LIMIT {int(limit)} OFFSET {int(max(0, offset))}"""
        con = self._duck()
        cur = con.execute(sql)
        cols = [c[0] for c in cur.description]
        return self.current_names([dict(zip(cols, r)) for r in cur.fetchall()])

    def user_activity(self, uid: int, channel: int | None = None,
                      types: list[int] | None = None,
                      offset: int = 0, limit: int = 300,
                      order: str = "desc") -> dict:
        """某个人在所有直播间里的互动记录（弹幕/礼物/舰长/SC/进场）。

        search_user 只给一个扁平列表，看不出「他去了几个直播间、一共花了多少」，
        这里额外汇总一遍，前端顶部的统计块直接用。
        """
        where = [f"e.uid = {int(uid)}"]
        if channel:
            where.append(f"e.channel = {int(channel)}")
        if types:
            where.append("e.type IN (%s)" % ",".join(str(int(t)) for t in types))
        cond = " AND ".join(where)

        con = self._duck()
        # 数据源：全站查询改用文件清单（Read parquet 列表，省掉每次都现场 glob 13,800 个文件）。
        src, sparams = self._src_sql(channel)
        # count/(stats 汇总) 合成一个聚合查询（原来 3 条各自全扫）
        agg = con.execute(f"""
            SELECT count(*), count(DISTINCT e.channel), count(DISTINCT e.live_key),
                   min(e.ts), max(e.ts),
                   sum(CASE WHEN e.type = 0 THEN 1 ELSE 0 END),
                   sum(CASE WHEN e.type IN (1, 2, 3) THEN coalesce(e.price, 0) ELSE 0 END)
            FROM {src} e WHERE {cond}""", sparams).fetchone()
        total = agg[0]
        row = agg[1:]
        _dir = "ASC" if str(order or "").lower() == "asc" else "DESC"
        cur = con.execute(f"""
            SELECT e.ts, e.message, e.price, e.type, e.uname, e.uid,
                   s.channel_name, s.title, s.channel_uid, e.live_key, s.live_id
            FROM {src} e LEFT JOIN sessions s USING (live_key)
            WHERE {cond} ORDER BY e.ts {_dir} LIMIT {int(limit)} OFFSET {int(offset)}""", sparams)
        cols = [c[0] for c in cur.description]
        items = self.current_names([dict(zip(cols, r)) for r in cur.fetchall()])

        # 互动次数前十的主播（同一筛选条件：types）
        # 名字不能用 max()：历史场次里 channel_name 可能是 uid 占位（'4902572'），
        # 字典序数字 > 中文会挑中占位名。用最新场次的名字，再用 channels 表覆盖。
        cur2 = con.execute(f"""
            SELECT e.channel, arg_max(s.channel_name, s.start_ts) AS channel_name, count(*) AS cnt,
                   round(sum(CASE WHEN e.type IN (1, 2, 3) THEN coalesce(e.price, 0) ELSE 0 END), 2) AS paid
            FROM {src} e LEFT JOIN sessions s USING (live_key)
            WHERE {cond} GROUP BY e.channel ORDER BY cnt DESC LIMIT 10""", sparams)
        top = [dict(zip([c[0] for c in cur2.description], r)) for r in cur2.fetchall()]
        # channels 表的名字是权威值（曾用名去重过的当前名），有就覆盖
        if top:
            try:
                ch_ids = [str(c["channel"]) for c in top]
                con2 = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=10)
                qm = ",".join("?" * len(ch_ids))
                names = {str(r[0]): r[1] for r in
                         con2.execute(f"SELECT uid, name FROM channels WHERE uid IN ({qm})",
                                      ch_ids).fetchall()}
                con2.close()
                for c in top:
                    n = names.get(str(c["channel"])) or ""
                    if n:
                        c["channel_name"] = n
                    elif not c.get("channel_name"):
                        c["channel_name"] = ""
            except Exception:
                pass
        return {
            "total": total, "offset": offset, "items": items,
            "top_channels": top,
            "stats": {
                "channels": row[0] or 0, "sessions": row[1] or 0,
                "first": row[2], "last": row[3],
                "messages": row[4] or 0, "spent": round(row[5] or 0, 2),
            },
        }

    @staticmethod
    def _type_where(types) -> str:
        """搜索的类型范围。

        默认只搜弹幕（type=0）：以前是 `type <> 4`，结果搜「灯牌」会被 37 万条
        礼物「粉丝团灯牌」淹没，真正含这两个字的弹幕根本翻不到。
        """
        if not types:
            return "e.type = 0"
        vals = [str(x).strip().lower() for x in types if str(x).strip()]
        if "all" in vals:
            return "e.type <> 4"          # 进场没内容，排除
        nums = [int(v) for v in vals if v.isdigit()]
        if not nums:
            return "e.type = 0"
        return "e.type IN (%s)" % ",".join(str(n) for n in nums)

    @staticmethod
    def _split_query(text: str):
        """把「奶绿 珍珠 -无糖」拆成 (包含词列表, 排除词列表)。

        空格分隔；`-` 开头的词是排除词——placeholder 一直这么宣传，后端现在才真正实现。
        """
        inc, exc = [], []
        for w in (text or "").split():
            if w.startswith("-") and len(w) > 1:
                exc.append(w[1:])
            elif w:
                inc.append(w)
        return inc, exc

    def _ev_files(self, channel: int | None = None) -> list[str]:
        """cache：events 目录下的 parquet 文件清单（内存缓存）。

        为什么：DuckDB 的 `read_parquet('.../**/*.parquet')` 每次查询都要现场 glob
        13,800+ 个文件（实测 8.5s），而列表参数 `read_parquet($1)` 传进来就能省掉这段。
        清单缓存 5 分钟，索引文件 mtime 变了（重建完成）立刻失效重扫。
        指定 channel 时不需要全量清单（单目录通配只要 0.02s），调用方自己拼。
        """
        mt = 0
        try:
            mt = os.path.getmtime(self.index_path)
        except OSError:
            pass
        cache = getattr(self, "_ev_files_cache", None)
        now = time.time()
        if cache and cache[0] == mt and now - cache[1] < 300:
            return cache[2]
        files: list[str] = []
        ev_root = os.path.join(self.root, "_index", "events")
        for root, _dirs, names in os.walk(ev_root):
            for nm in names:
                if nm.endswith(".parquet"):
                    files.append(os.path.join(root, nm).replace("\\", "/"))
        files.sort()
        self._ev_files_cache = (mt, now, files)
        return files

    def _events_src(self, channel: int | None) -> str:
        """查询的数据源（走视图 v_events；仅兼容老调用）。"""
        if channel:
            d = os.path.join(self.root, "_index", "events", f"channel={int(channel)}")
            if os.path.isdir(d):
                pat = os.path.join(d, "*", "*.parquet").replace("\\", "/")
                return f"read_parquet('{pat}', hive_partitioning=true)"
        return "v_events"

    def _src_sql(self, channel: int | None) -> tuple[str, list | None]:
        """返回 (FROM 片段, 参数或 None)。

        全站查询改用 `read_parquet($1, hive_partitioning=true)` + 文件清单，
        省掉每次查询现场 glob 13,800 个文件的 ~8s；指定主播仍走它自己的分区目录。
        """
        if channel:
            d = os.path.join(self.root, "_index", "events", f"channel={int(channel)}")
            if os.path.isdir(d):
                pat = os.path.join(d, "*", "*.parquet").replace("\\", "/")
                return f"read_parquet('{pat}', hive_partitioning=true)", None
            # 指定了主播但这个主播在索引里没有分区：返回空结果，别退回全站扫
            return "(SELECT NULL::BIGINT AS ts, ''::VARCHAR AS message, 0.0::DOUBLE AS price, NULL::TINYINT AS type, NULL::VARCHAR AS uname, NULL::BIGINT AS uid, NULL::BIGINT AS live_key, NULL::BIGINT AS channel WHERE false)", None
        files = self._ev_files()
        if files:
            return "read_parquet($1, hive_partitioning=true)", [files]
        return "v_events", None

    def _search_where(self, text: str, channel: int | None, types=None,
                      uname: str | None = None, exact: bool = False,
                      uid: int | None = None) -> list[str]:
        """搜索条件的 WHERE 片段（search_text / 只数条数 共用一套，免得两边跑偏）。

        uid = 发言人 uid（精确 e.uid=?）；uname = 发言人名称（模糊 e.uname ILIKE）。
        指定 uid 时不用再按名字猜。
        """
        inc, exc = self._split_query(text)
        where: list[str] = []
        if exact:
            where.append(_emoji_sql(" ".join(inc), exact=True))
        else:
            for w in inc:
                where.append(_emoji_sql(w))
        for w in exc:
            where.append(f"e.message NOT ILIKE '%{w.replace(chr(39), chr(39) * 2)}%'")
        if not where and not (channel or uname or uid):
            where = ["0=1"]           # 什么条件都没有：别扫全库，直接空
        where.append(self._type_where(types))
        if channel:
            where.append(f"e.channel = {int(channel)}")
        if uname:
            u = uname.replace("'", "''")
            where.append(f"e.uname ILIKE '%{u}%'")
        if uid:
            where.append(f"e.uid = {int(uid)}")
        return where

    def count_hits_capped(self, text: str, channel: int | None, types=None,
                          uname: str | None = None, exact: bool = False,
                          cap: int = 1000, uid: int | None = None) -> tuple[int, bool]:
        """只数到 cap 条就停：常用词不用把全库数完，页面显示「1000+」。

        结果缓存 120 秒（键同 search_text）和翻页整批缓存共用同一份扫描思路：
        首屏并行发的 /api/search 与 /api/search_count 不再各扫一遍全库（实测各 10~20s）。
        """
        try:
            epoch = int(os.path.getmtime(self.index_path))
        except OSError:
            epoch = 0
        ckey = (text, channel or 0, tuple(types or ()), uname or "", bool(exact),
                int(cap), int(uid or 0), epoch)
        now = time.time()
        with self._sc_lock:
            hit = self._count_cache.get(ckey)
            if hit and now - hit[0] < 120:
                return hit[1]
        where = " AND ".join(self._search_where(text, channel, types, uname, exact, uid))
        src, sparams = self._src_sql(channel)
        con = self._duck()
        sql = (f"SELECT count(*) FROM (SELECT 1 FROM {src} e WHERE {where} "
               f"LIMIT {int(cap) + 1})")
        n = int(con.execute(sql, sparams).fetchone()[0])
        out = (cap, True) if n > cap else (n, False)
        with self._sc_lock:
            if len(self._count_cache) >= 32:
                self._count_cache.pop(next(iter(self._count_cache)))
            self._count_cache[ckey] = (time.time(), out)
        return out

    def search_text(self, text: str, channel: int | None, limit: int,
                    types=None, offset: int = 0, uname: str | None = None,
                    exact: bool = False, with_total: bool = False,
                    count_cap: int = 0, uid: int | None = None,
                    order: str = "desc"):
        """搜归档弹幕。

        `with_total=True` 时返回 `(rows, total, capped)`，总数另跑一条 count（复用
        同一个连接）。试过用 `count(*) OVER ()` 一次拿下，命中 43 万条时窗口要物化+
        排序全部行，实测反而从 7 s 涨到 36 s——退回两次扫描。

        `count_cap>0` 时只数到 cap 条就停（`count(*) from (... limit cap+1)`），
        命中很多的常用词不用把 5,000 万行数完；返回的 capped=True 表示「至少这么多」。
        """
        where = self._search_where(text, channel, types, uname, exact, uid)
        src, sparams = self._src_sql(channel)
        # 同一个词反复搜（来回切类型、翻页回去）没必要每次重扫。索引重建后 mtime 变，
        # 键里带上它，重建完自然失效。
        try:
            epoch = int(os.path.getmtime(self.index_path))
        except OSError:
            epoch = 0
        ckey = (text, channel or 0, int(limit), int(max(0, offset)),
                tuple(types or ()), uname or "", bool(exact), int(count_cap or 0),
                int(uid or 0), (str(order or "desc").lower()), epoch)
        now = time.time()
        with self._sc_lock:
            hit = self._search_cache.get(ckey)
            if hit and now - hit[0] < 180:
                return hit[1]
        con = self._duck()
        total, capped = None, False
        if with_total:
            # 这些条件都只落在 events 上（不依赖 sessions），count 不用 JOIN
            if count_cap and count_cap > 0:
                sql_c = (f"SELECT count(*) FROM (SELECT 1 FROM {src} e "
                         f"WHERE {' AND '.join(where)} LIMIT {int(count_cap) + 1})")
                n = int(con.execute(sql_c, sparams).fetchone()[0])
                capped = n > count_cap
                total = count_cap if capped else n
            else:
                csql = f"SELECT count(*) FROM {src} e WHERE {' AND '.join(where)}"
                total = int(con.execute(csql, sparams).fetchone()[0])
        _dir = "ASC" if str(order or "desc").lower() == "asc" else "DESC"
        sql = f"""SELECT e.ts, e.message, e.price, e.type, s.channel_name, s.title,
                         s.channel_uid, e.live_key, s.live_id, e.uname, e.uid
                  FROM {src} e LEFT JOIN sessions s USING (live_key)
                  WHERE {' AND '.join(where)} ORDER BY e.ts {_dir}
                  LIMIT {int(limit)} OFFSET {int(max(0, offset))}"""
        cur = con.execute(sql, sparams)
        cols = [c[0] for c in cur.description]
        rows = self.current_names([dict(zip(cols, r)) for r in cur.fetchall()])
        out = (rows, total, capped) if with_total else rows
        with self._sc_lock:
            if len(self._search_cache) >= 32:
                self._search_cache.pop(next(iter(self._search_cache)))
            self._search_cache[ckey] = (time.time(), out)
        return out

    # ---- 翻页整批缓存：加载更多不再每次全扫
    _PAGE_BATCH = 1000

    def search_text_cached_page(self, text: str, channel: int | None, types,
                                offset: int, limit: int, uname: str | None = None,
                                exact: bool = False, uid: int | None = None,
                                order: str = "desc"):
        """按页取结果，但「第一次翻页」时一次扫出最多 1000 条缓存起来，后续页从内存切。

        全库扫描（ILIKE + 13,800 个 parquet）一次 5~10s；用户点一次「加载更多」就
        全扫一遍太慢（实测 offset=50 要 20s）。这里把 (q,types,channel,uname,exact)
        的整批结果缓存 120 秒，翻页直接切片；索引 mtime 变化（重建）自动失效。
        """
        try:
            epoch = int(os.path.getmtime(self.index_path))
        except OSError:
            epoch = 0
        _t = tuple(types or ())
        _is_all = any(str(x).strip().lower() in ("all", "<all>") for x in _t)
        _ord = "asc" if str(order or "desc").lower() == "asc" else "desc"
        key = (text, channel or 0, ("<ALL>",) if _is_all else _t, uname or "", bool(exact),
               int(uid or 0), _ord, epoch)
        k_all = (text, channel or 0, ("<ALL>",), uname or "", bool(exact), int(uid or 0), _ord, epoch)
        now = time.time()
        with self._pc_lock:
            hit = self._page_cache.get(key)
            hit_all = self._page_cache.get(k_all)
        if hit and now - hit[0] < 120:
            batch = hit[1]
        elif hit_all and now - hit_all[0] < 120:
            # 同 q 已经缓存了「所有类型」的批次：本地按类型过滤，切类型秒出
            nums = {int(x) for x in (types or []) if str(x).strip().isdigit()}
            batch = hit_all[1]
            if nums:
                batch = [r for r in batch if int(r.get("type") or 0) in nums]
        else:
            batch = self.search_text(text, channel, self._PAGE_BATCH, types, 0,
                                     uname, exact, uid=uid, order=_ord)
            with self._pc_lock:
                if len(self._page_cache) >= 8:
                    self._page_cache.pop(next(iter(self._page_cache)))
                self._page_cache[key] = (now, batch)
        off = int(max(0, offset))
        return batch[off:off + int(limit)]

    def search_text_switch_types(self, text: str, channel: int | None, types,
                                 limit: int, offset: int = 0, uname: str | None = None,
                                 exact: bool = False, uid: int | None = None):
        """切换类型（弹幕/礼物/舰长/SC）时：先查「所有类型」的整批缓存再本地过滤，
        这样同一 q 下切类型是秒出的（不用再全扫一遍）。"""
        key_all = (text, channel or 0, ("<ALL>",), uname or "", bool(exact), int(uid or 0))
        now = time.time()
        try:
            epoch = int(os.path.getmtime(self.index_path))
        except OSError:
            epoch = 0
        k = key_all + (epoch,)
        with self._pc_lock:
            hit = self._page_cache.get(k)
        if hit and now - hit[0] < 120:
            batch = hit[1]
        else:
            batch = self.search_text(text, channel, self._PAGE_BATCH * 2, ["all"], 0,
                                     uname, exact, uid=uid)
            with self._pc_lock:
                if len(self._page_cache) >= 8:
                    self._page_cache.pop(next(iter(self._page_cache)))
                self._page_cache[k] = (now, batch)
        nums = {int(x) for x in (types or []) if str(x).strip().isdigit()}
        if nums:
            batch = [r for r in batch if int(r.get("type") or 0) in nums]
        off = int(max(0, offset))
        return batch[off:off + int(limit)]

    def count_hits(self, text: str, channel: int | None, types=None,
                   uname: str | None = None, exact: bool = False) -> int:
        inc, exc = self._split_query(text)
        where: list[str] = []
        if exact:
            where.append(_emoji_sql(" ".join(inc), exact=True))
        else:
            for w in inc:
                where.append(_emoji_sql(w))
        for w in exc:
            where.append(f"e.message NOT ILIKE '%{w.replace(chr(39), chr(39) * 2)}%'")
        if not where and not (channel or uname):
            where = ["0=1"]
        where.append(self._type_where(types))
        if channel:
            where.append(f"e.channel = {int(channel)}")
        if uname:
            u = uname.replace("'", "''")
            where.append(f"e.uname ILIKE '%{u}%'")
        con = self._duck()
        src, sparams = self._src_sql(channel)
        sql = f"SELECT count(*) FROM {src} e WHERE {' AND '.join(where)}"
        return con.execute(sql, sparams).fetchone()[0]

    # ---- 搜索（sqlite 部分）

    def search_sessions(self, kw: str, limit: int = 60, uid: int | None = None) -> list[dict]:
        if not self.has_db:
            return []
        where, params = "s.title LIKE ?", [f"%{kw}%"]
        if uid:
            # 指定主播时，场次也只列 TA 的（不然页面下半截全是别人家的直播）
            where += " AND s.channel_uid = ?"
            params.append(int(uid))
        rows = self.con.execute(f"""
            SELECT s.live_id, s.title, s.start_ts, s.danmakus, s.total_income,
                   s.channel_uid, c.name AS channel_name, s.folder, s.cover_url
            FROM sessions s LEFT JOIN channels c ON c.uid = s.channel_uid
            WHERE {where} ORDER BY s.start_ts DESC LIMIT ?""",
            params + [limit]).fetchall()
        # 场次名用「当时那场的名字」：改昵称不影响历史场次
        return [{k: r[k] for k in r.keys()} for r in rows]


DB: Db


# ---------------------------------------------------------------- HTTP

MIME = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8", ".svg": "image/svg+xml",
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp", ".gif": "image/gif",
        ".ico": "image/x-icon", ".json": "application/json"}


# ---------------------------------------------------------------- 搜索的「指定主播」
def resolve_channel_uid(val: str) -> "int | None":
    """把搜索框里的「指定主播」解析成主播 uid。

    输入框写的是 uid，但更多人直接从直播间链接里抄一串数字——那是**房间号**。
    两种都认：先按 uid 查，查不到再按 room_id 反查一次；
    两边都没有（比如还没入档的主播）就原样当 uid 用。
    """
    s = (val or "").strip()
    if not s.isdigit():
        return None
    n = int(s)
    if n <= 0:
        return None
    db = globals().get("DB")
    if not db:
        return n
    try:
        if db.con.execute("SELECT 1 FROM channels WHERE uid=?", (n,)).fetchone():
            return n
        row = db.con.execute("SELECT uid FROM channels WHERE room_id=? LIMIT 1",
                             (n,)).fetchone()
        if row:
            return int(row[0])
    except Exception:
        pass
    return n


# ---------------------------------------------------------------- 录制库（只读回退）
REC_DB_PATH = os.path.join(HERE, "recorder", "data", "danmakus_local.sqlite3")


class RecDb:
    """只读访问 recorder 的录制库。

    录制的主播不在 backup 的 channels 表里（那是早期抓的名单），
    所以网页按 uid 查会 404。这里把它当「第二数据源」：
    backup 查不到时回退到这里，前端拿到的结构保持一致。
    """

    def __init__(self, path: str = REC_DB_PATH):
        self.path = path

    def available(self) -> bool:
        return os.path.exists(self.path)

    def _con(self):
        return sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=8)

    def has_channel(self, uid: int) -> bool:
        if not self.available():
            return False
        try:
            con = self._con()
            try:
                return con.execute(
                    "SELECT 1 FROM sessions WHERE uid=? LIMIT 1", (int(uid),)).fetchone() is not None
            finally:
                con.close()
        except Exception:
            return False

    def channel_info(self, uid: int) -> dict | None:
        """把录制场次整理成 backup 的 session 结构，前端可复用同一套渲染。"""
        if not self.available():
            return None
        con = self._con()
        try:
            rows = con.execute(
                "SELECT live_key, room_id, uname, title, server_start, ended_at, "
                "status, event_count FROM sessions WHERE uid=? "
                "AND COALESCE(archived,0)=0 "   # 已归档的场次 backup 里有了，别再返回造成重复
                "ORDER BY server_start DESC", (int(uid),)).fetchall()
        except Exception:
            return None
        finally:
            con.close()
        if not rows:
            return None

        # 当前名以 channels.name 为准（网页改名改的就是它）；录制端新主播还没有
        # channels 行，就用录制库里自己的 uname。曾用名也只从库里那一列取。
        base = next((str(r[2]).strip() for r in rows
                     if r[2] and not str(r[2]).strip().isdigit()), "") or f"UID {uid}"
        name, former = base, []
        _db = globals().get("DB")
        if _db:
            try:
                row = _db.con.execute(
                    "SELECT COALESCE(name,''), COALESCE(name_former,'') FROM channels WHERE uid=?",
                    (int(uid),)).fetchone()
                if row and (row[0] or "").strip() and not row[0].strip().isdigit():
                    name = row[0].strip()
                former = _former_list(row[1] if row else "")
            except Exception:
                pass
        sessions = []
        for r in rows:
            key, room_id, uname, title, sstart, ended, status, cnt = r
            sessions.append({
                "liveId": None,                 # 录制库没有站点场次 id
                "liveKey": key,
                "title": title or "",
                "start": (int(sstart) * 1000) if sstart else 0,
                "stop": ended or 0,
                "danmakus": cnt or 0,
                "income": 0,
                "watch": 0, "maxOnline": 0,
                "folder": "", "cover": "",
                "status": "recording" if status == "recording" else "done",
                "hasData": (cnt or 0) > 0,
                "year": time.strftime("%Y", time.localtime(sstart)) if sstart else "",
            })
        total_ev = sum(x["danmakus"] for x in sessions)
        out = {
            "uid": int(uid), "name": name, "roomId": rows[0][1] if rows else None,
            "totalLives": len(sessions), "names": [n for n in former if n != name],
            "source": "recorder",
            "sessions": sessions,
            "stats": {
                "sessions": len(sessions), "danmaku": total_ev, "income": 0,
                "first": min((x["start"] for x in sessions if x["start"]), default=0),
                "last": max((x["start"] for x in sessions if x["start"]), default=0),
            },
        }
        if name != base and base and not base.startswith("UID "):
            out["baseName"] = base          # 「恢复原名」用
        return out

    def latest_uname(self, uid: int) -> str:
        """录制库里这个 uid 最新一场的主播名（只查一行）。"""
        if not self.available():
            return ""
        try:
            con = self._con()
            try:
                row = con.execute(
                    "SELECT uname, room_id FROM sessions WHERE uid=? AND COALESCE(archived,0)=0 "
                    "ORDER BY server_start DESC LIMIT 1", (int(uid),)).fetchone()
            finally:
                con.close()
        except Exception:
            return ""
        nm = str((row[0] if row else "") or "").strip()
        return nm if nm and not nm.isdigit() else ""

    def room_of(self, uid: int) -> int:
        """录制库里这个 uid 的直播间号（最新一场，查不到返回 0）。"""
        if not self.available():
            return 0
        try:
            con = self._con()
            try:
                row = con.execute(
                    "SELECT room_id FROM sessions WHERE uid=? ORDER BY server_start DESC "
                    "LIMIT 1", (int(uid),)).fetchone()
            finally:
                con.close()
        except Exception:
            return 0
        try:
            return int((row[0] if row else 0) or 0)
        except (TypeError, ValueError):
            return 0

    def user_events(self, uid: int, limit: int = 300, offset: int = 0,
                    types=None, channel: int | None = None, order: str = "desc") -> dict:
        """某人在录制场次里的互动，字段对齐 DuckDB 的 v_events。

        types/channel 必须和归档侧同口径过滤：否则选「礼物」时会把录制库里的
        弹幕/进场也拼进来（表现为一些「礼物」没有金额）。
        """
        if not self.available():
            return {"total": 0, "items": []}
        con = self._con()
        cond = ["e.uid=?", "coalesce(s.archived,0)=0"]
        args: list = [int(uid)]
        if types:
            cond.append("e.type IN (%s)" % ",".join(str(int(t)) for t in types))
        if channel:
            cond.append("s.uid=?")
            args.append(int(channel))
        where = " AND ".join(cond)
        try:
            # 只取「尚未归档」的场次：已归档的场次内容在备份索引里，若这里再返回
            # 就会和归档数据重复（用户反馈过同一条弹幕出现两次）。
            total = con.execute(
                f"SELECT count(*) FROM events e JOIN sessions s ON s.live_key=e.live_key "
                f"WHERE {where}", tuple(args)).fetchone()[0]
            _dir = "ASC" if str(order or "").lower() == "asc" else "DESC"
            _has_extra = "extra" in {x[1] for x in con.execute("PRAGMA table_info(events)")}
            cur = con.execute(
                "SELECT e.ts, e.type, e.uid, e.uname, e.message, e.price, e.cnt, e.emoji, "
                "s.uid, s.uname, s.title, e.live_key" + (", e.extra" if _has_extra else "") + " "
                "FROM events e JOIN sessions s ON s.live_key = e.live_key "
                f"WHERE {where} "
                f"ORDER BY e.ts {_dir} LIMIT ? OFFSET ?",
                tuple(args) + (int(limit), int(offset)))
            items = []
            for r in cur.fetchall():
                it = {
                    "ts": r[0], "type": r[1], "uid": r[2], "uname": r[3],
                    "message": r[4], "price": r[5], "count": r[6], "emoji": r[7] or "",
                    "channel": r[8], "channel_uid": r[8], "channel_name": r[9], "title": r[10],
                    "live_key": r[11], "from_recorder": True,
                }
                if _has_extra and len(r) > 12 and r[12]:
                    try:
                        it["extra"] = json.loads(r[12])
                    except Exception:
                        pass
                items.append(it)
        except Exception:
            return {"total": 0, "items": []}
        finally:
            con.close()
        return {"total": total, "items": items}

    def search(self, text: str, types=None, limit: int = 100, offset: int = 0,
               channel: int | None = None, exact: bool = False) -> list[dict]:
        """在录制内容里搜索，字段同样对齐 v_events。

        两处容易踩的坑：
        1. 签名要和调用方一致（曾漏了 offset 参数，调用方多传一个导致 TypeError
           被上层 except 吞掉 —— 表现为「录制中的场次永远搜不到」）。
        2. **不能直接 `e.message LIKE '%词%'`**：录制库 events 有 850 万行，
           没有可用索引，一次全表扫 2.5 s，把搜索页整体拖到 10 s。
           这里先取出「还没归档的场次」（几百个 live_key，走 sessions 索引），
           用 `e.live_key IN (...)` 限定范围（走 idx_ev_live），只扫没归档的那部分。
        """
        if not self.available():
            return []
        inc, exc = Db._split_query(text)
        if not inc:
            return []
        cond_type = Db._type_where(types)
        con = self._con()
        try:
            live_keys = [int(r[0]) for r in con.execute(
                "SELECT live_key FROM sessions WHERE coalesce(archived,0)=0").fetchall()]
            if not live_keys:
                return []
            qm = ",".join("?" * len(live_keys))
            cond = [f"e.live_key IN ({qm})"]
            args: list = list(live_keys)
            for w in inc:
                cond.append("e.message = ?" if exact else "e.message LIKE ?")
                args.append(w if exact else f"%{w}%")
            for w in exc:
                cond.append("e.message NOT LIKE ?")
                args.append(f"%{w}%")
            cond.append(cond_type)
            if channel:
                cond.append("s.uid=?")
                args.append(int(channel))
            cur = con.execute(
                "SELECT e.ts, e.type, e.uid, e.uname, e.message, e.price, e.emoji, "
                "s.uid, s.uname, s.title, e.live_key "
                "FROM events e JOIN sessions s ON s.live_key = e.live_key "
                f"WHERE {' AND '.join(cond)} "
                "ORDER BY e.ts DESC LIMIT ? OFFSET ?",
                tuple(args) + (int(limit), int(max(0, offset))))
            out = [{
                "ts": r[0], "type": r[1], "uid": r[2], "uname": r[3],
                "message": r[4], "price": r[5], "emoji": r[6] or "",
                "channel": r[7], "channel_uid": r[7], "channel_name": r[8], "title": r[9],
                "live_key": r[10], "from_recorder": True,
            } for r in cur.fetchall()]
            return enrich_emoji(out)
        except Exception:
            return []
        finally:
            con.close()


RECDB = RecDb()


def recorder_live_id(live_key) -> str | None:
    """录制库的 live_key（"594461_1796772275"）→ 归档用的 live_id。

    算法必须和 archive_recorder._uuid5 完全一致：归档时 live_id 就是这么算出来的，
    这样「主播页合并录制端场次」时才能拿它和归档侧对上、把已经归档的那场排除掉。
    以前两边用不同格式的 liveKey（归档是 int，录制端是带下划线的字符串）做去重，
    永远匹配不上，全靠 RecDb 那边 `archived=0` 硬过滤才没重复。
    """
    try:
        lk = str(live_key or "")
        if "_" not in lk:
            return None
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"recorder-archive:{lk}"))
    except Exception:
        return None


# ---------------------------------------------------------------- 录制端（recorder）
REC_BASE = os.path.join(HERE, "recorder")
REC_DB = os.path.join(REC_BASE, "data", "danmakus_local.sqlite3")

# ---------------------------------------------------------------- 直播回放补档
# 复用 replay_import_web.py 的实现（拉空间系列、crc32 反查、写 v3 XML），
# 但只在打开回放页时才 import，避免站点启动就背上 wbi / 录制模块的依赖。
REPLAY_OUT = os.path.join(DATA, "_replay_import")
_RI = None

# ---------------------------------------------------------------- 表情归一化
# 背景：同一条表情在不同来源有三种写法——
#   实时录制/原版客户端：message="[名称]" + emoji=图床URL
#   录播姬归档：        message="[名称]"，没有 URL
#   原站 msgpack 归档：  message="[图床URL]"
# 而且 B 站表情分四类：通用、直播间专属（同名不同图）、UP主大表情
# （[UPOWER_<uid>_名称]）、装扮/收藏集（[包名_表情名]）。
#
# 所以「名称→URL」不能只用一张全局字典（同名不同图会配错），
# 必须按 (名称, 主播uid) 查。目录由 emoji_catalog.py 离线构建，
# 查不到才退回录制端实时积累的 emoticons 表。
EMOJI_CATALOG = os.path.join(DATA, "_emoji_catalog.json")
_EMOJI_TOKEN = re.compile(r"\[([^\[\]]{1,80})\]")
_EMOJI_CAT: dict = {"mtime": -1, "global": {}, "rooms": {}, "aliases": {},
                    "amb": set(), "names": (), "ready": False}
_STOCK: dict[str, str] = {}

def _emoji_catalog() -> dict:
    """读备份库里的表情目录（按 mtime 热加载，重建目录后不用重启网页）。"""
    try:
        mt = os.path.getmtime(EMOJI_CATALOG)
    except OSError:
        return _EMOJI_CAT
    if mt == _EMOJI_CAT["mtime"]:
        return _EMOJI_CAT
    try:
        with open(EMOJI_CATALOG, encoding="utf-8") as f:
            d = json.load(f)
        _EMOJI_CAT.update({
            "mtime": mt,
            "global": d.get("global") or {},
            "rooms": d.get("rooms") or {},
            "aliases": d.get("aliases") or {},
            "amb": set(d.get("ambiguous") or []),
            "names": tuple(set(d.get("global") or {}) | set(d.get("aliases") or {})),
            "ready": True,
        })
    except Exception:
        pass
    return _EMOJI_CAT


# 让 lib/emoji_map 复用这份热加载缓存（两源对照、导入合并都要按名字折成图），
# 否则同一个 19MB 目录会在进程里存两份。
emoji_map.set_catalog_provider(_emoji_catalog)


def _stock_lookup(names: list[str]) -> dict[str, str]:
    """目录缺失时的兜底：录制端实时攒的 emoticons 表（只有全局，没有房间维度）。"""
    todo = [n for n in set(names) if n not in _STOCK]
    if todo:
        try:
            con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=5)
            q = ",".join("?" * len(todo))
            for n, u in con.execute(f"SELECT name, url FROM emoticons WHERE name IN ({q})", todo):
                _STOCK[n] = (u or "").replace("http://", "https://")
            con.close()
        except Exception:
            pass
        for n in todo:
            _STOCK.setdefault(n, "")
    return {n: _STOCK.get(n, "") for n in names}


def _emoji_lookup(names: list[str], uid: int | None = None) -> dict[str, str]:
    """名称 → 图床地址。按「本直播间 → 全局唯一 → 录制端字典」逐级降级。

    本直播间优先：`[哭]`、`[打call]` 这类同名表情在不同直播间是两张图，
    目录里按 (名称, 主播uid) 存了各自的答案；标了 ambiguous 的名称
    一律不走全局兜底，宁可显示文字也不配错图。
    """
    cat = _emoji_catalog()
    room = (cat["rooms"].get(str(uid)) or {}) if uid else {}
    out: dict[str, str] = {}
    missing = []
    for n in names:
        u = room.get(n)
        if not u and n not in cat["amb"]:
            u = cat["global"].get(n)
        if u:
            out[n] = u
        else:
            missing.append(n)
    if missing and not cat["ready"]:
        out.update({k: v for k, v in _stock_lookup(missing).items() if v})
    return out


def emoji_urls_for_text(word: str, limit: int = 300) -> list[str]:
    """按名称反查图床地址（搜索用）。

    索引里 URL 形态的表情 message 是 "[https://...]"，不带名称，
    只按名称搜会漏掉它们；这里把「名字含关键词」的表情 URL 全找出来，
    让搜索同时命中文字形态和 URL 形态。
    """
    if not word or len(word) < 2:
        return []
    cat = _emoji_catalog()
    w = word.lower()
    urls: list[str] = []
    seen = set()
    names = cat.get("names") or ()
    for name in names:
        if word in name or w in name.lower():
            us = (cat.get("aliases") or {}).get(name) or [cat["global"].get(name, "")]
            for u in us:
                if u and u not in seen:
                    seen.add(u)
                    urls.append(u)
                    if len(urls) >= limit:
                        return urls
    return urls


def _emoji_sql(word: str, col: str = "e.message", exact: bool = False) -> str:
    """搜索条件：原文匹配 OR 命中该名称对应的 URL 形态。"""
    esc = word.replace("'", "''")
    cond = f"{col} = '{esc}'" if exact else f"{col} ILIKE '%{esc}%'"
    urls = emoji_urls_for_text(word)
    if not urls:
        return cond
    parts = ", ".join("'[" + u.replace("'", "''") + "]'" for u in urls)
    return f"({cond} OR {col} IN ({parts}))"


def _item_channel(it: dict):
    """事件归属的主播 uid（不同接口字段名不一样：channel / channel_uid）。"""
    return it.get("channel") or it.get("channel_uid")


# 房间专属/UP主大表情在弹幕里是「裸名字」（没有方括号），比如 "打call" / "嘿嘿"。
# 不能见词就渲染：普通弹幕「花」「比心」跟通用表情同名，一律当表情会把正常弹幕变成图。
# 只有「本房间这张图 ≠ 该名称的通用图」时才认定它是房间专属表情。
BARE_MAX_LEN = 12


def _room_scoped(name: str, uid) -> bool:
    cat = _emoji_catalog()
    ru = (cat["rooms"].get(str(uid)) or {}).get(name) if uid else ""
    if not ru:
        return False
    default = cat["global"].get(name) or ((cat["aliases"].get(name) or [None])[0])
    return ru != default


def enrich_emoji(items: list[dict]) -> list[dict]:
    """给缺 URL 的表情事件补图床地址（录播姬/纯文本来源）。

    三种形态：
    - 整条是 "[表情名]"      → 填 `emoji`，前端渲染成一张图；
    - 文案里夹表情           → 填 `emoji_map`，前端行内切段渲染；
    - 整条是裸名字（房间专属）→ 只有确认是本房间专属表情时才填 `emoji`。
    """
    if not items:
        return items
    want: dict[int | None, list[str]] = {}
    for it in items:
        if it.get("type") != 0:
            continue
        m = (it.get("message") or "").strip()
        if not m:
            continue
        if "[" in m:
            names = [n for n in _EMOJI_TOKEN.findall(m) if not n.startswith("http")]
        elif len(m) <= BARE_MAX_LEN:
            names = [m]          # 裸名字：先查，查不到就算了
        else:
            names = []
        if names:
            want.setdefault(_item_channel(it), []).extend(names)
    if not want:
        return items
    maps = {uid: _emoji_lookup(list(set(ns)), uid) for uid, ns in want.items()}
    # 主播换过表情包时，同名的图会变；按每条弹幕的时间取「当时的图」，
    # 否则老弹幕会被画成新图（对照、搜索回看都会错）。
    rooms_h, glob_h, _meta_h = emoji_map._history()
    for it in items:
        if it.get("type") != 0:
            continue
        m = (it.get("message") or "").strip()
        if not m:
            continue
        ch = _item_channel(it)
        mp = maps.get(ch) or {}
        _ts = int(it.get("ts") or 0)
        if _ts and (glob_h or (rooms_h.get(str(ch)) if ch else None)):
            cands = [n for n in _EMOJI_TOKEN.findall(m) if not n.startswith("http")]
            if not cands and len(m) <= BARE_MAX_LEN:
                cands = [m]
            if cands:
                mp = dict(mp)
                mp.update(emoji_map.lookup_at(cands, ch, _ts))
        if len(m) > 2 and m.startswith("[") and m.endswith("]"):
            u = mp.get(m[1:-1])
            if u and not it.get("emoji"):
                it["emoji"] = u
            continue
        if it.get("emoji"):
            continue          # 已经有整条表情图
        if "[" in m:
            hit = {n: mp[n] for n in _EMOJI_TOKEN.findall(m) if n in mp}
            if hit:
                it["emoji_map"] = hit
            continue
        # 裸名字：仅房间专属表情才渲染，避免把普通词当表情
        if len(m) <= BARE_MAX_LEN and m in mp and _room_scoped(m, ch):
            it["emoji"] = mp[m]
    return items
REC_CFG_PATH = os.path.join(REC_BASE, "config.json")
# 手动停止录制（只针对某个直播间，不是全局黑名单）：房间还活着也不再开录，
# 直到网页上点「恢复录制」。worker 启动时读这份，所以重启也有效。
REC_NOREC_PATH = os.path.join(REC_BASE, "data", "no_record.json")
REC_HEARTBEAT = os.path.join(REC_BASE, "data", "monitor.heartbeat")
REC_LOG = os.path.join(REC_BASE, "data", "monitor.log")
# 用户主动「停止录制」的标记：存在时网页看门狗不自动拉起，避免"停了又自己起来"
REC_STOP_MARK = os.path.join(REC_BASE, "data", ".recorder_stopped")

# ---------------------------------------------------------------- 24 小时常驻监控名单
# 与「关注在播」「主动寻播」完全独立的一份本地名单：
#   {"targets": [{"uid": 123, "room_id": 0, "uname": "", "added_at": 0}, ...]}
# controller.py 按 mtime 热载它，网页增删后下一轮规则轮询（≤poll_interval）自动生效。
LISTS_DIR = os.path.join(REC_BASE, "lists")
WATCH_FILE = os.path.join(REC_BASE, "data", "watch_list.json")   # 旧路径（迁移兼容）
# ---------------------------------------------------------------- 名单（文件名即名单名）
# 一个名单 = recorder/lists/<名单名>.txt，一行一个 uid（纯数字；空行/# 开头忽略）。
# 「名单名」就是文件名（去 .txt），也是 config.priority_order / controller.source 里的 token：
# 全系统只有这一个名字 —— 没有 id/name/targets 那套二元结构，改名 = 重命名文件。
# watch = 固定最高的 24h 常驻监控（名字固定、不可改名/删除）；discover / follow:<账号id> 是虚拟来源。
WATCH_LABEL = "24 小时常驻监控"
_RESERVED_LIST_NAMES = {"watch", "discover", "follow"}
_BAD_LIST_NAME_CHARS = set('/\\:*?"<>|\r\n\t')


def _valid_list_name(name) -> bool:
    """合法名单名 = 合法文件名 stem，且不撞保留字/虚拟来源。"""
    s = str(name or "").strip()
    if not s or len(s) > 40 or s in (".", ".."):
        return False
    if s.lower() in _RESERVED_LIST_NAMES or s.startswith("follow:"):
        return False
    if any(ch in s for ch in _BAD_LIST_NAME_CHARS) or s.endswith(".txt"):
        return False
    return True


def _is_list_kind(kind) -> bool:
    """是否是可管理名单（名字合法即可；不要求文件已存在，便于新建时校验名字）。"""
    return _valid_list_name(kind)


def _default_list_label(kind) -> str:
    """名单名即显示名；watch 单列固定名。"""
    if str(kind or "") == "watch":
        return WATCH_LABEL
    return str(kind or "")


def _plist_path(kind: str) -> str:
    k = str(kind or "").strip()
    if k == "watch":
        return os.path.join(LISTS_DIR, "watch.txt")
    if _valid_list_name(k):
        return os.path.join(LISTS_DIR, k + ".txt")
    return os.path.join(LISTS_DIR, "__invalid__.txt")   # 非法名字绝不拼路径


def _discover_list_kinds() -> list[str]:
    """扫描 lists/*.txt 得到所有已建名单名（watch 单列，不在其中）。"""
    out: list[str] = []
    try:
        for fn in os.listdir(LISTS_DIR):
            if not fn.lower().endswith(".txt"):
                continue
            stem = fn[:-4]
            if stem == "watch" or not _valid_list_name(stem):
                continue
            out.append(stem)
    except Exception:
        pass
    return sorted(out)


def _all_list_kinds() -> list[str]:
    return _discover_list_kinds()


# 旧 JSON 文件（lists/ 与 data/ 两处），仅用于一次性迁移
_LEGACY_JSON_FILES = {"watch": "watch.json", "priority": "priority.json", "fill": "fill.json",
                      "list1": "list1.json", "list2": "list2.json", "list3": "list3.json"}
_LEGACY_DATA_FILES = {"watch": "watch_list.json", "priority": "priority_list.json",
                      "fill": "fill_list.json", "list1": "list1.json",
                      "list2": "list2.json", "list3": "list3.json"}
_LEGACY_DEFAULT_NAMES = {"watch": WATCH_LABEL, "priority": "优先录制", "fill": "补位",
                         "list1": "名单1", "list2": "名单2", "list3": "名单3"}
_LISTS_MIGRATED = False


def _legacy_uids(d) -> list[int]:
    out: list[int] = []
    for t in ((d.get("targets") if isinstance(d, dict) else None) or []):
        try:
            uid = int(t.get("uid")) if isinstance(t, dict) else int(t)
        except (TypeError, ValueError):
            continue
        if uid > 0:
            out.append(uid)
    return out


def _write_uid_txt(path: str, uids: list[int]) -> None:
    """原子写名单：一行一个 uid。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for u in uids:
            f.write(str(int(u)) + "\n")
    os.replace(tmp, path)


def _migrate_lists_once() -> None:
    """一次性把旧 *.json 名单迁成 <名单名>.txt，并同步 config.priority_order 的 token。

    lists/priority.json{name:"优先录制"} → lists/优先录制.txt
    lists/list1.json{name:"gs"}          → lists/gs.txt
    旧 json 改名 .migrated 留底（不删，防回溯）；优先级/关注 token 一起换名。
    """
    global _LISTS_MIGRATED
    if _LISTS_MIGRATED:
        return
    _LISTS_MIGRATED = True
    try:
        os.makedirs(LISTS_DIR, exist_ok=True)
    except Exception:
        return
    cfg_names = {}
    try:
        with open(REC_CFG_PATH, encoding="utf-8") as f:
            cfg_names = (json.load(f) or {}).get("list_names") or {}
    except Exception:
        cfg_names = {}
    if not isinstance(cfg_names, dict):
        cfg_names = {}
    rename_map: dict[str, str] = {}

    def _migrate_one(old_kind: str, old_path: str) -> None:
        if not os.path.exists(old_path):
            return
        try:
            with open(old_path, encoding="utf-8") as f:
                d = json.load(f) or {}
        except Exception:
            return
        uids = _legacy_uids(d)
        if old_kind == "watch":
            new_name = "watch"
        else:
            new_name = str(d.get("name") or "").strip() \
                or str(cfg_names.get(old_kind) or "").strip() \
                or _LEGACY_DEFAULT_NAMES.get(old_kind, old_kind)
        if not _valid_list_name(new_name):
            new_name = _LEGACY_DEFAULT_NAMES.get(old_kind, "名单_" + old_kind)
        rename_map[old_kind] = new_name
        newp = _plist_path(new_name)
        if not os.path.exists(newp):
            try:
                _write_uid_txt(newp, uids)
            except Exception:
                pass
        try:
            os.replace(old_path, old_path + ".migrated")
        except Exception:
            pass

    for kind, fn in _LEGACY_JSON_FILES.items():
        _migrate_one(kind, os.path.join(LISTS_DIR, fn))
    for kind, fn in _LEGACY_DATA_FILES.items():
        _migrate_one(kind, os.path.join(REC_BASE, "data", fn))
    if not rename_map:
        return
    try:
        with open(REC_CFG_PATH, encoding="utf-8") as f:
            cfg = json.load(f) or {}
        po = cfg.get("priority_order")
        if isinstance(po, list):
            cfg["priority_order"] = [rename_map.get(str(t), str(t)) for t in po]
        cfg.pop("list_names", None)
        cfg.pop("list_created", None)
        with open(REC_CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _list_names() -> dict:
    """名单名表 —— 新模型里名字就是文件 stem，直接返回 k:k（watch 固定名）。"""
    _migrate_lists_once()
    out = {"watch": WATCH_LABEL}
    for k in _all_list_kinds():
        out[k] = k
    return out


def _list_label(kind: str) -> str:
    return _default_list_label(kind)


def _list_created() -> list[str]:
    return [k for k in _all_list_kinds() if os.path.exists(_plist_path(k))]


def _list_has_targets(kind: str) -> bool:
    return len((_plist_read(kind).get("targets") or [])) > 0


def _list_exists(kind: str) -> bool:
    """名单存在 = 对应 txt 文件存在（空名单也算已建）。"""
    if kind == "watch":
        return os.path.exists(_plist_path("watch"))
    return _valid_list_name(kind) and os.path.exists(_plist_path(kind))


def _list_active_kinds() -> list[str]:
    """已创建的名单（含空名单；按名字排序）。"""
    return _list_created()
_WATCH_LOCK = threading.Lock()
_WATCH_STATUS: dict = {"at": 0.0, "data": {}}
# room_init 单房兜底的结果缓存：前端 10 秒一刷，不缓存会把兜底接口也打成风控
_WATCH_ROOM_STATUS: dict = {"at": 0.0, "data": {}}


def _local_name_map(uids: list[int]) -> dict[int, str]:
    """uid → channels 表里的当前显示名（含网页改名），纯本地不联网。

    名单 txt 只存 uid；没开播时状态接口常不带昵称，页面就会显示「UID 123…」。
    这里一次性把缺名的 uid 从主库补回来，别让本地已有的名字白白丢掉。
    """
    out: dict[int, str] = {}
    ids = [int(u) for u in (uids or []) if int(u or 0) > 0]
    if not ids:
        return out
    db = os.path.join(DATA, "state.db")
    if not os.path.exists(db):
        return out
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=8)
        try:
            qs = ",".join("?" for _ in ids)
            for uid, name in con.execute(
                    f"SELECT uid, name FROM channels WHERE uid IN ({qs})", ids):
                nm = str(name or "")
                if nm:
                    try:
                        from lib import channel_names as _cn
                        nm = _cn.display(con, int(uid), nm)
                    except Exception:
                        pass
                out[int(uid)] = nm
        finally:
            con.close()
    except Exception:
        pass
    return out


def _plist_read(kind: str = "watch") -> dict:
    """读名单（lists/<名单名>.txt，一行一个 uid）；行序即加入顺序。损坏/缺失当空名单。

    仍返回 {id,name,targets} 给上层消费，但 uid 是唯一持久字段；room_id/uname
    由状态接口实时补，added_at 用行号（保序即可）。
    """
    _migrate_lists_once()
    path = _plist_path(kind)
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for i, raw in enumerate(f):
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                try:
                    uid = int(line.split()[0])
                except (TypeError, ValueError):
                    continue
                if uid <= 0:
                    continue
                out.append({"uid": uid, "room_id": 0, "uname": "", "added_at": i + 1})
    except Exception:
        pass
    # 去重（保首次行序）
    seen = set()
    uniq = []
    for t in out:
        if t["uid"] in seen:
            continue
        seen.add(t["uid"])
        uniq.append(t)
    return {"id": kind, "name": _list_label(kind), "targets": uniq}


def _plist_write(kind: str, d: dict) -> None:
    """原子写名单：只写 uid，一行一个（名字 = 文件名，不再有 name 字段）。"""
    _migrate_lists_once()
    uids = []
    seen = set()
    for t in (d.get("targets") or []):
        try:
            uid = int(t.get("uid") if isinstance(t, dict) else t)
        except (TypeError, ValueError):
            continue
        if uid > 0 and uid not in seen:
            seen.add(uid)
            uids.append(uid)
    _write_uid_txt(_plist_path(kind), uids)


def _watch_read() -> dict:
    return _plist_read("watch")


def _watch_write(d: dict) -> None:
    _plist_write("watch", d)


# ---------------------------------------------------------------- 多账号（web 层）
# 与 recorder/monitor.py、recorder/controller.py 保持同一语义：
#   accounts: [{"uid","name","cookie","enabled","max_rooms","follow_enabled"}, ...]
#   账号唯一标识是 B 站 UID（数字），name 只是备注；无 accounts 时退化成单账号
#   （uid 取全局 cookie 的 DedeUserID，取不到用 "0"）。
_COOKIE_UID_RE = re.compile(r"(?:^|;\s*)DedeUserID\s*=\s*(\d+)")
_ACCOUNTS_MIGRATED = False


def _uid_from_cookie(cookie: str) -> str:
    """从 B 站 Cookie 里取 DedeUserID（数字 uid），取不到返回空串。"""
    m = _COOKIE_UID_RE.search(str(cookie or ""))
    return m.group(1) if m else ""


def _assign_cookie_to_accounts(cfg: dict, cookie: str) -> bool:
    """扫码/续期得到的新 cookie 写进 config 时，按 cookie 的 DedeUserID 更新对应账号。

    旧式单账号配置（没有 accounts）不用管；有 accounts 时只改 uid 对应的那一项，
    其它账号的 cookie 不动；没有匹配到就新增一个账号（默认不参与关注录制）。
    """
    raw = cfg.get("accounts")
    if not isinstance(raw, list) or not raw:
        return False
    uid = _uid_from_cookie(cookie)
    if not uid:
        return False
    accts = _norm_accounts_web(cfg)
    hit = False
    for a in accts:
        if str(a.get("uid") or "") == uid:
            a["cookie"] = cookie
            hit = True
            break
    if not hit:
        accts.append({"uid": uid, "name": uid, "cookie": cookie, "enabled": True,
                      "max_rooms": 100, "follow_enabled": False})
    cfg["accounts"] = [{
        "uid": a["uid"], "name": a["name"], "cookie": a["cookie"],
        "enabled": bool(a["enabled"]), "max_rooms": int(a["max_rooms"]),
        "follow_enabled": bool(a.get("follow_enabled", False)),
    } for a in accts]
    return hit


def _norm_accounts_web(cfg: dict) -> list[dict]:
    """把 config 的 accounts 归一化（纯函数，网页读写与状态展示共用）。

    账号以 B 站 UID（数字）为唯一标识，name 只是备注。兼容旧字段 id：
    uid 缺失时依次从 cookie 的 DedeUserID / id / name 里推断。
    """
    raw = cfg.get("accounts")
    out: list[dict] = []
    seen: set[str] = set()
    if isinstance(raw, list):
        for a in raw:
            if not isinstance(a, dict):
                continue
            ck = str(a.get("cookie") or "").strip()
            uid = str(a.get("uid") or "").strip()
            legacy_id = str(a.get("id") or "").strip()
            if not uid:
                uid = _uid_from_cookie(ck) or legacy_id or str(a.get("name") or "").strip()
            if not uid or uid in seen:
                continue
            seen.add(uid)
            try:
                lim = int(a.get("max_rooms", 100) or 100)
            except (TypeError, ValueError):
                lim = 100
            out.append({"uid": uid, "name": str(a.get("name") or "").strip() or uid,
                        "cookie": ck, "enabled": bool(a.get("enabled", True)),
                        "max_rooms": max(0, lim),
                        "follow_enabled": bool(a.get("follow_enabled", True)),
                        "legacy_id": legacy_id})
    if not out:
        try:
            lim = int(cfg.get("max_rooms", 100) or 100)
        except (TypeError, ValueError):
            lim = 100
        ck = str(cfg.get("cookie") or "").strip()
        out.append({"uid": _uid_from_cookie(ck) or "0", "name": "主账号",
                    "cookie": ck, "enabled": True, "max_rooms": max(0, lim),
                    "follow_enabled": True, "legacy_id": ""})
    return out


def _migrate_accounts_once() -> None:
    """一次性迁移旧账号配置：id → uid（B站 UID）、补 follow_enabled、改 priority_order。

    旧 accounts 里是 {"id":"default",...}；用户要求去掉 default，直接用 B 站 UID。
    账号的 follow_enabled 按旧 priority_order 里是否包含它的关注来源来定（保留现行为）；
    priority_order 里的 follow:<旧id> 同步改成 follow:<uid>。
    """
    global _ACCOUNTS_MIGRATED
    if _ACCOUNTS_MIGRATED:
        return
    _ACCOUNTS_MIGRATED = True
    try:
        with open(REC_CFG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        return
    raw = cfg.get("accounts")
    if not isinstance(raw, list) or not raw:
        return
    old_po = list(cfg.get("priority_order") or [])
    id_map: dict[str, str] = {}
    norm_accts: list[dict] = []
    for a in raw:
        if not isinstance(a, dict):
            continue
        ck = str(a.get("cookie") or "").strip()
        old_id = str(a.get("id") or "").strip()
        uid = str(a.get("uid") or "").strip()
        if not uid:
            uid = _uid_from_cookie(ck) or old_id or str(a.get("name") or "").strip()
        if not uid:
            continue
        if old_id and old_id != uid:
            id_map[old_id] = uid
        was_follow = (("follow:" + (old_id or uid)) in old_po
                      or ("follow:" + uid) in old_po)
        if isinstance(a.get("follow_enabled"), bool):
            fe = a["follow_enabled"]
        else:
            fe = was_follow
        try:
            lim = int(a.get("max_rooms", 100) or 100)
        except (TypeError, ValueError):
            lim = 100
        norm_accts.append({
            "uid": uid,
            "name": str(a.get("name") or "").strip() or uid,
            "cookie": ck,
            "enabled": bool(a.get("enabled", True)),
            "max_rooms": max(0, lim),
            "follow_enabled": bool(fe),
        })
    new_po: list[str] = []
    for t in old_po:
        t = str(t or "").strip()
        if t.startswith("follow:"):
            suf = t.split(":", 1)[1]
            if suf in id_map:
                t = "follow:" + id_map[suf]
        if t and t not in new_po:
            new_po.append(t)
    if not norm_accts:
        return
    if norm_accts == raw and new_po == old_po:
        return
    cfg["accounts"] = norm_accts
    if new_po != old_po:
        cfg["priority_order"] = new_po
    try:
        tmp = REC_CFG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        os.replace(tmp, REC_CFG_PATH)
        log(f"账号配置已迁移：id→uid（{len(norm_accts)} 个账号），priority_order={new_po}")
    except Exception as e:
        log(f"账号配置迁移写入失败：{e}")


def _accounts_total(cfg: dict) -> int:
    """总并发上限（各启用账号 max_rooms 之和；有账号不限=0）。"""
    total = 0
    for a in _norm_accounts_web(cfg):
        if not a.get("enabled", True):
            continue
        lim = int(a.get("max_rooms") or 0)
        if lim <= 0:
            return 0
        total += lim
    return total


def _mask_cookie(cookie: str) -> str:
    """Cookie 只给前缀提示，绝不回显完整值（前端提交时不会误把掩码当新值）。"""
    c = str(cookie or "")
    return (c[:6] + "…" if len(c) > 6 else "••••") if c else ""


def _cfg_int(key: str, default: int = 0) -> int:
    """读 config.json 的整型字段（网页只读展示用，读失败给默认值）。"""
    try:
        with open(REC_CFG_PATH, encoding="utf-8") as f:
            v = (json.load(f) or {}).get(key)
        return int(v) if v not in (None, "") else int(default)
    except Exception:
        return int(default)


def _watch_bili():
    """复用录制端的 B 站接口层（游客也能查开播状态）。"""
    if REC_BASE not in sys.path:
        sys.path.insert(0, REC_BASE)
    from bili_api import BiliApi
    try:
        with open(REC_CFG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    # 多账号：网页的只读查询用「第一个启用且有 cookie」的账号，避免用已失效的旧主号
    ck = ""
    try:
        for _a in _norm_accounts_web(cfg):
            if _a.get("enabled", True) and (_a.get("cookie") or "").strip():
                ck = _a["cookie"]
                break
    except Exception:
        ck = ""
    if not ck:
        ck = cfg.get("cookie", "")
    return BiliApi(cookie=ck, proxy=cfg.get("proxy", ""),
                   timeout=int(cfg.get("timeout", 15) or 15), scope="webui")


def _watch_status(uids: list[int]) -> dict:
    """带短缓存的批量状态查询：前端 5 秒刷新也不会把接口打急。

    缓存按 uid 记：一次只返回部分 uid、或接口 -412 返回空时，不能拿
    「上次恰好查过的另一批 uid」当结果，也不能把成功拿到的旧结论冲掉，
    否则页面会一会儿「在播」一会儿「未开播」地跳。
    """
    global _WATCH_STATUS
    now = time.time()
    cached = dict(_WATCH_STATUS.get("data") or {})
    at = float(_WATCH_STATUS.get("at") or 0)
    if uids and now - at < 8 and set(uids).issubset(set(cached)):
        return {u: cached[u] for u in uids if u in cached}
    data = {}
    if uids:
        try:
            data = _watch_bili().live_status(uids)
        except Exception:
            data = {}
    if not data:
        # 接口没给数据（-412 / 网络抖动）：沿用旧结论，别把页面上的「在播」
        # 清成「未开播」；记一个 10 秒退避，别 5 秒一次地打已风控的接口。
        _WATCH_STATUS = {"at": now - 2, "data": cached, "fail": True}
        return {u: cached[u] for u in uids if u in cached}
    for k, v in data.items():
        try:
            cached[int(k)] = v
        except (TypeError, ValueError):
            continue
    keep = {u: v for u, v in cached.items()
            if (v.get("_at") or now) > now - 1800}
    for v in keep.values():
        v["_at"] = now
    _WATCH_STATUS = {"at": now, "data": keep}
    return {u: keep[u] for u in uids if u in keep}


def _watch_desired() -> dict[int, dict]:
    """读控制端最近一次下发的期望状态，取 watch 条目（按 uid 索引）。

    控制端有「在播粘性」和 room_init 兜底，它的结论和实际录制一致；
    网页拿不到接口数据时以它为准，避免「在录却显示未开播」。
    """
    try:
        with open(os.path.join(REC_BASE, "data", "desired_state.json"),
                  encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return {}
    out: dict[int, dict] = {}
    for r in d.get("rooms") or []:
        if (r.get("source") or "") != "watch":
            continue
        uid = int(r.get("uid") or 0)
        if uid > 0:
            out[uid] = r
    return out


def _watch_live_truth(targets: list[dict]) -> dict[int, dict]:
    """监控目标真实开播状态，多级兜底，且不打爆接口。

    `live_status`（按 UID 批量）常被 B站 -412 风控，只信它会「在录却显示未开播」。
    优先级（越靠前越可信、越省接口）：
      1. 批量接口有该 uid 的数据 → 直接用
      2. 控制端在跑且有该目标的期望状态 → 采信它的结论（它就是在录的那个）
      3. room_init 单房兜底（结果缓存 20 秒，单次最多查 15 个）
    """
    uids = [int(t["uid"]) for t in targets]
    global _WATCH_ROOM_STATUS
    base = _watch_status(uids) if uids else {}
    desired = _watch_desired()
    ctrl_on = False
    try:
        ctrl_on = RECORDER.controller_running()
    except Exception:
        pass
    now = time.time()
    cache = _WATCH_ROOM_STATUS.get("data") or {}
    cache_fresh = now - float(_WATCH_ROOM_STATUS.get("at") or 0) < 20
    fresh: dict[int, dict] = {}
    out: dict[int, dict] = {}
    bili = None
    api_hits = 0
    for t in targets:
        uid = int(t["uid"])
        v = dict(base.get(uid) or {})
        rid = int(v.get("room_id") or t.get("room_id") or 0)
        dv = desired.get(uid) or {}
        # 2) 控制端结论：和实际录制一致，优先于额外打接口
        if not v and dv and ctrl_on:
            live = int(dv.get("watch_live") or 0) == 1
            v = {"live_status": 1 if live else 0,
                 "room_id": int(dv.get("room_id") or rid or 0),
                 "uname": dv.get("uname") or "",
                 "title": (dv.get("title") or "") if live else "",
                 "live_time": int(dv.get("server_start") or 0) if live else 0,
                 "via": "controller"}
        # 3) 单房兜底（带缓存 + 限次）
        if not v:
            if cache_fresh and uid in cache:
                v = dict(cache[uid])
            elif rid > 0 and api_hits < 15:
                if bili is None:
                    try:
                        bili = _watch_bili()
                    except Exception:
                        bili = False
                if bili:
                    api_hits += 1
                    try:
                        v = bili.room_live_status(rid) or {}
                    except Exception:
                        v = {}
                    if v:
                        fresh[uid] = dict(v)
        if not v and dv:
            # 接口彻底没数据：至少把控制端知道的房间/名字给前端
            v = {"live_status": 1 if int(dv.get("watch_live") or 0) == 1 else 0,
                 "room_id": int(dv.get("room_id") or rid or 0),
                 "uname": dv.get("uname") or "",
                 "title": (dv.get("title") or "")
                          if int(dv.get("watch_live") or 0) == 1 else "",
                 "live_time": int(dv.get("server_start") or 0),
                 "via": "controller"}
        if not v:
            v = {"live_status": 0, "room_id": rid, "uname": "", "title": "",
                 "live_time": 0}
        # 标题兜底：room_init 不给标题，用控制端记住的，别显示空白
        if not v.get("title"):
            v["title"] = (dv.get("title") or "") \
                if int(dv.get("watch_live") or 0) == 1 else ""
        if not v.get("uname"):
            v["uname"] = dv.get("uname") or t.get("uname") or ""
        out[uid] = v
    if fresh:
        merged = dict(cache) if cache_fresh else {}
        merged.update(fresh)
        _WATCH_ROOM_STATUS = {"at": now, "data": merged}
    return out

def _desired_rooms(source: str) -> dict[int, dict]:
    """controller 最近一次期望状态里某个来源的房间（按 uid 索引）。"""
    try:
        with open(os.path.join(REC_BASE, "data", "desired_state.json"),
                  encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return {}
    out: dict[int, dict] = {}
    for r in d.get("rooms") or []:
        if (r.get("source") or "") != source:
            continue
        uid = int(r.get("uid") or 0)
        if uid > 0:
            out[uid] = r
    return out


def _desired_all() -> dict[int, dict]:
    """controller 最近一次期望状态里的**全部**房间（按 uid 索引，不分来源）。

    优先/补位名单里的主播很可能同时也在关注列表里（甚至被寻播扫到），
    desired 里的 `source` 写的是排第一的来源（follow / watch / discover），
    不是名单名。判定「是否在录」要按 uid 认，不能按 source == kind 过滤，
    否则在录的优先名单也会显示「未开播」。
    """
    try:
        with open(os.path.join(REC_BASE, "data", "desired_state.json"),
                  encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return {}
    out: dict[int, dict] = {}
    for r in d.get("rooms") or []:
        uid = int(r.get("uid") or 0)
        if uid > 0:
            out[uid] = r
    return out


def _plist_live_truth(kind: str, targets: list[dict]) -> dict[int, dict]:
    """优先录制 / 补位名单里每个目标的开播/录制状态。

    名单里的房间「只在开播时录」，所以判定比常驻监控简单：
      1. 批量状态接口说在播 → 在播
      2. 接口没数据（-412 / 缓存超时）但 controller 的期望状态/录制端里正录着它
         → 在播（它就是在录的那个）
      3. 都没有 → 未开播

    注意第 2 步要按 uid 在**全量** desired 里找：名单里的主播通常也在关注列表，
    desired 的 source 会写成 follow，按 source==kind 过滤会把在录的判成未开播。
    """
    uids = [int(t["uid"]) for t in targets]
    base = _watch_status(uids) if uids else {}
    desired = _desired_all()
    rec = _recorder_rooms()
    rec_by_uid = {int(r.get("uid") or 0): r for r in rec
                  if int(r.get("uid") or 0) > 0}
    rec_by_rid = {int(r.get("room_id") or 0): r for r in rec
                  if int(r.get("room_id") or 0) > 0}
    ctrl_on = False
    try:
        ctrl_on = RECORDER.controller_running()
    except Exception:
        pass
    # 期望状态是「规则层准备让它录」，不代表此刻真的在录（刚开播 / 刚被砍 /
    # 刚下播都还在文件里一会儿）。真正在录以录制端心跳（recorder_state.json）为准。
    rec_state = _recorder_state()
    state_fresh = bool(rec_state) and (
        time.time() - float(rec_state.get("at") or 0) < 90)
    # 规则层在跑时，desired = 「规则层决定要录的」（开播 + 在名额内 + 没被
    # room_init 判下播）；接口和录制端都没数据时信它。规则层停了该结论作废。
    out: dict[int, dict] = {}
    for t in targets:
        uid = int(t["uid"])
        v = dict(base.get(uid) or {})
        dv = desired.get(uid) or {}
        rv = rec_by_uid.get(uid) or {}
        if not rv:
            rid0 = int(v.get("room_id") or t.get("room_id")
                       or dv.get("room_id") or 0)
            rv = rec_by_rid.get(rid0) or {}
        recording = bool(rv)
        # 接口没给这个 uid 时，先从录制端 / 期望状态补信息（本地文件，不额外打接口）
        if not v and (rv or dv):
            src = rv or dv
            v = {"live_status": 1, "room_id": int(src.get("room_id")
                                                  or t.get("room_id") or 0),
                 "uname": src.get("uname") or "", "title": src.get("title") or "",
                 "live_time": int(src.get("server_start") or 0),
                 "area_v2_parent_name": "", "area_v2_name": ""}
        # 接口说下播，但录制端正在录它 → 以实际录制为准（接口有延迟）
        if rv and int(v.get("live_status") or 0) != 1:
            v = dict(v, live_status=1,
                     room_id=int(rv.get("room_id") or v.get("room_id") or 0),
                     uname=v.get("uname") or rv.get("uname") or "",
                     title=v.get("title") or rv.get("title") or "",
                     live_time=v.get("live_time") or int(rv.get("server_start") or 0))
        # 接口和录制端都没数据，但期望状态里有它 → 规则层刚选中、还没连上，
        # 先按「在播·待开录」展示（`recording` 仍为 False）。
        if not v and dv:
            v = {"live_status": 1, "room_id": int(dv.get("room_id")
                                                  or t.get("room_id") or 0),
                 "uname": dv.get("uname") or "", "title": dv.get("title") or "",
                 "live_time": int(dv.get("server_start") or 0),
                 "area_v2_parent_name": "", "area_v2_name": ""}
        rid = int(v.get("room_id") or t.get("room_id") or dv.get("room_id") or 0)
        live = int(v.get("live_status") or 0) == 1
        out[uid] = {
            "uid": uid, "room_id": rid,
            "uname": v.get("uname") or t.get("uname") or dv.get("uname") or "",
            "title": v.get("title") or (dv.get("title") or "" if live else ""),
            "area": "/".join(x for x in (v.get("area_v2_parent_name"),
                                         v.get("area_v2_name")) if x)
                    or str(dv.get("area") or ""),
            "live": live,
            "recording": recording,
            "server_start": int(v.get("live_time") or 0),
        }
    return out


def _recorder_state() -> dict:
    """录制端最近一次心跳（recorder_state.json）。"""
    try:
        with open(os.path.join(REC_BASE, "data", "recorder_state.json"),
                  encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return {}
    return d if isinstance(d, dict) else {}


def _recorder_rooms() -> list[dict]:
    """录制端当前正在录的房间列表（worker 心跳里带的）。"""
    try:
        with open(os.path.join(REC_BASE, "data", "recorder_state.json"),
                  encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return []
    rooms = d.get("rooms")
    return rooms if isinstance(rooms, list) else []


# ------------------------------------------------ 寻播四类来源的配置键（单一真源）
# controller 侧同样按 disc_<src>_<key> 约定读取，这里生成两份（字符串/整数），
# /api/config 的 GET 回显和 POST 白名单都用它，避免两处手工同步漏键。
DISC_SRC_NAMES = ("search", "area_latest", "area_rec", "rec")
DISC_SRC_ITEM_KEYS = {"disc_src", "disc_search_kw",
                      "disc_area_latest_areas", "disc_area_rec_areas",
                      "disc_rec_pages"}
DISC_SRC_INT_KEYS: set[str] = {"disc_rec_pages"}
DISC_SRC_STR_KEYS: set[str] = set(DISC_SRC_ITEM_KEYS)
# 每来源的词表键：标题优先词 / 房间名黑名单 / 主播名黑名单；
# 分区黑名单只对「全站来源」(search/rec) 有意义——分区来源本来就在指定分区里捞。
# 另：「优先主播名」已整体删除（用户要求），不再有任何 uname_kw 优先词。
DISC_SRC_FILTER_KEYS = {
    "search": ("title_kw", "black_title_kw", "black_uname_kw", "black_areas"),
    "area_latest": ("title_kw", "black_title_kw", "black_uname_kw"),
    "area_rec": ("title_kw", "black_title_kw", "black_uname_kw"),
    "rec": ("title_kw", "black_title_kw", "black_uname_kw", "black_areas"),
}
for _src in DISC_SRC_NAMES:
    for _k in ("gap", "round") + DISC_SRC_FILTER_KEYS[_src]:
        _key = "disc_%s_%s" % (_src, _k)
        DISC_SRC_STR_KEYS.add(_key)
        if _k in ("gap", "round"):
            DISC_SRC_INT_KEYS.add(_key)
DISC_SRC_STR_KEYS -= DISC_SRC_INT_KEYS

# ---------------------------------------------------------------- 分区目录（树形）
# 设置页的「分区」选择要细化到子分区，这里把 B 站的分区目录（大分区 + 子分区）
# 缓存一份给前端用。目录一天刷一次；接口失败时退回内置的大分区名（只有父级，
# 子级选择不可用但页面不至于坏）。
_AREA_TREE: dict = {"at": 0.0, "data": []}
_AREA_TREE_LOCK = threading.Lock()
_AREA_FALLBACK_NAMES = ["虚拟主播", "电台", "绘画", "生活", "大事件", "单机游戏",
                        "购物", "互动玩法", "聊天室", "赛事", "手游", "网游",
                        "娱乐", "知识"]


def area_tree(force: bool = False) -> list:
    """[{id, name, subs: [{id, name, parent_id}]}]，失败时退回大分区名列表。"""
    now = time.time()
    with _AREA_TREE_LOCK:
        cached = _AREA_TREE.get("data") or []
        if not force and cached and now - float(_AREA_TREE.get("at") or 0) < 86400:
            return cached
        try:
            sys.path.insert(0, os.path.join(HERE, "recorder"))
            import bili_api  # 延迟导入：网页启动不依赖 recorder 的模块是否完好
            data = bili_api.BiliApi(cookie="", timeout=10).area_directory()
        except Exception:
            data = []
        if data:
            _AREA_TREE["data"] = data
            _AREA_TREE["at"] = now
            return data
        if cached:
            return cached
        return [{"id": 0, "name": n, "subs": []} for n in _AREA_FALLBACK_NAMES]


class RecorderManager:
    """把 recorder/monitor.py 当子进程管起来。

    网页是统一入口：打开网页时如果录制没在跑就自动拉起，页面上能停/启。
    「是否在跑」看心跳文件而不是只看 self.proc —— 这样用户手动双击 bat
    启动的实例也能被识别，不会重复拉起第二个。
    """

    def __init__(self, base_dir: str = REC_BASE):
        self.base = base_dir
        self.proc = None
        self._lock = threading.Lock()

    # ---- 存活
    def heartbeat_age(self):
        try:
            with open(REC_HEARTBEAT, encoding="utf-8") as f:
                ts = int((f.read() or "0").strip() or 0)
        except Exception:
            return None
        return time.time() - ts if ts > 0 else None

    def _read_pid(self) -> int:
        try:
            with open(os.path.join(self.base, "data", "monitor.pid"), encoding="utf-8") as f:
                return int((f.read() or "0").strip() or 0)
        except Exception:
            return 0

    def _controller_pid(self) -> int:
        try:
            with open(os.path.join(self.base, "data", "controller.pid"), encoding="utf-8") as f:
                return int((f.read() or "0").strip() or 0)
        except Exception:
            return 0

    def controller_running(self) -> bool:
        """拆分模式：规则进程（controller.py）是否活着。"""
        pid = self._controller_pid()
        return pid > 0 and self._alive(pid)

    def _stop_controller(self) -> int:
        """worker 被停后 controller 还会一直下发却无人执行，必须一起停。"""
        pid = self._controller_pid()
        if pid > 0 and self._alive(pid):
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                               capture_output=True, timeout=15)
                return pid
            except Exception:
                pass
        return 0

    def running(self) -> bool:
        """心跳新鲜 + 进程真的在。

        只看心跳会误判：进程被 taskkill /F 强杀时来不及清理心跳文件，
        残留的旧心跳会让人以为它还在跑，于是点「启动」被跳过。
        """
        age = self.heartbeat_age()
        if age is None or age > 300:
            return False
        pid = self._read_pid()
        if pid > 0:
            return self._alive(pid)
        return age < 120          # 老版本没有 pid 文件，退化为只看心跳

    # ---- 控制
    def start(self) -> dict:
        with self._lock:
            if self.running():
                return {"ok": True, "already": True}
            script = os.path.join(self.base, "monitor.py")
            if not os.path.exists(script):
                return {"ok": False, "error": "找不到 recorder/monitor.py"}
            os.makedirs(os.path.dirname(REC_LOG), exist_ok=True)
            logf = open(REC_LOG, "a", encoding="utf-8", errors="replace")
            flags = 0
            if os.name == "nt":
                # DETACHED_PROCESS | NEW_PROCESS_GROUP：独立控制台组。
                # CREATE_BREAKAWAY_FROM_JOB（0x01000000）才是关键：只加前两个，
                # 录制端仍在宿主进程的 Job 里，网页一被清理它就跟着死
                # （2026-12-10 22:01 就是这台机器清理后台任务，网页+录制+机器人一起没）。
                # CREATE_NO_WINDOW（0x08000000）必须显式加：DETACHED 只表示
                # “不随父进程退出”，不表示“不显示窗口”，缺了它每次拉起
                # worker/controller 都会闪一个黑色控制台。
                flags = 0x00000008 | 0x00000200 | 0x01000000 | 0x08000000
            # 拆分模式固定：网页只起连接层（worker），规则层由 worker 的守护线程
            # 负责拉起 controller —— 不再有 standalone 单进程入口，避免两套规则并存。
            args = [sys.executable, "-u", "monitor.py", "--worker"]
            try:
                logf.write("[webapp] 以 worker 模式启动（controller 由 worker 守护拉起）\n")
                logf.flush()
            except Exception:
                pass
            # 日志统一按 UTF-8 写：monitor.log 之前一半 GBK 一半 UTF-8，
            # 就是因为不同入口启动时 IO 编码不一样，grep 起来要猜编码。
            env = dict(os.environ)
            env.setdefault("PYTHONIOENCODING", "utf-8")
            broke = bool(flags & 0x01000000)
            try:
                self.proc = subprocess.Popen(
                    args, cwd=self.base, stdout=logf, stderr=subprocess.STDOUT,
                    creationflags=flags, close_fds=True, env=env)
            except OSError as e:
                # Job 不允许 breakaway 时 CreateProcess 直接 ACCESS_DENIED（winerror=5）。
                # 退回原来的标志：进程独立性差一点，但录制不能因此起不来。
                if not broke:
                    raise
                flags &= ~0x01000000
                self.proc = subprocess.Popen(
                    args, cwd=self.base, stdout=logf, stderr=subprocess.STDOUT,
                    creationflags=flags, close_fds=True, env=env)
                try:
                    logf.write("[webapp] 无法脱离宿主 Job（%s），退回普通模式\n" % e)
                    logf.flush()
                except Exception:
                    pass
                broke = False
            try:
                # 用户点过「停止录制」会留一个标记，这里真正启动了就清掉，
                # 否则网页看门狗会以为仍是「主动停止」而不再拉起。
                os.remove(REC_STOP_MARK)
            except OSError:
                pass
            return {"ok": True, "pid": self.proc.pid, "breakaway": broke}

    def stop(self) -> dict:
        try:
            with open(REC_STOP_MARK, "w", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%dT%H:%M:%S"))
        except Exception:
            pass
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                pid = self.proc.pid
                try:
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                                       capture_output=True, timeout=15)
                    else:
                        self.proc.terminate()
                except Exception as e:
                    return {"ok": False, "error": str(e)}
                self.proc = None
                cpid = self._stop_controller()
                return {"ok": True, "stopped": pid, "controller_stopped": cpid or None}
            killed = self._kill_by_cmdline()
            cpid = self._stop_controller()
            return {"ok": bool(killed), "stopped": killed or None,
                    "controller_stopped": cpid or None,
                    "error": None if killed else "没找到运行中的录制进程"}

    def _alive(self, pid: int) -> bool:
        """进程是否存活。

        原来用 `tasklist /FI "PID eq N"`：前端每 5 秒拉一次 /api/recorder，
        这里要判两次（worker + controller），而 tasklist 是控制台程序，
        **每跑一次都会分配一个控制台窗口**，于是屏幕上每隔几秒闪一个黑框。
        改成直接问内核（OpenProcess），零子进程、零窗口、也更快。
        """
        if pid <= 0:
            return False
        if os.name != "nt":
            try:
                os.kill(pid, 0)
                return True
            except OSError:
                return False
        try:
            import ctypes
            k = ctypes.windll.kernel32
            # PROCESS_QUERY_LIMITED_INFORMATION：能查到就算活着，不必有更多权限
            h = k.OpenProcess(0x1000, False, pid)
            if not h:
                return False
            try:
                # pid 可能被复用：再核对一下退出码仍为 STILL_ACTIVE(259)
                code = ctypes.c_ulong(0)
                if not k.GetExitCodeProcess(h, ctypes.byref(code)):
                    return True          # 查询失败但句柄有效，按存活处理
                return code.value == 259
            finally:
                k.CloseHandle(h)
        except Exception:
            return False

    def _kill_by_cmdline(self) -> int:
        """手动双击 bat 启动的实例不在 self.proc 里。

        优先读 monitor 写的 pid 文件（可靠）；wmic 在新的 Windows 上已不可用，只当兜底。
        """
        pid = self._read_pid()
        if self._alive(pid):
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                               capture_output=True, timeout=15)
                return pid
            except Exception:
                pass
        try:
            out = _run_text(
                ["wmic", "process", "where", "name='python.exe'", "get", "ProcessId,CommandLine"],
                15).stdout
        except Exception:
            return 0
        for line in out.splitlines():
            if "monitor.py" not in line or "webapp" in line:
                continue
            tail = line.split()
            if tail and tail[-1].isdigit():
                pid = tail[-1]
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", pid],
                                   capture_output=True, timeout=10)
                    return int(pid)
                except Exception:
                    pass
        return 0

    # ---- 单场详情
    def session_detail(self, live_key: str, offset: int = 0, limit: int = 300) -> dict | None:
        """某场录制的详情 + 弹幕（倒序）。录制中的场次也能查，边录边看。"""
        if not os.path.exists(REC_DB):
            return None
        try:
            con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=5)
        except Exception:
            return None
        try:
            row = con.execute(
                "SELECT live_key, room_id, uid, uname, title, server_start, "
                "started_at, ended_at, status, event_count FROM sessions WHERE live_key=?",
                (live_key,)).fetchone()
            if row is None:
                return None
            total = con.execute("SELECT count(*) FROM events WHERE live_key=?",
                                (live_key,)).fetchone()[0]
            # extra 列（红包的结构化信息）可能不存在于极老库：先看列
            _has_extra = "extra" in {x[1] for x in con.execute("PRAGMA table_info(events)")}
            _sel_extra = ", extra" if _has_extra else ", ''"
            cur = con.execute(
                "SELECT ts, type, uid, uname, message, price, cnt, emoji" + _sel_extra +
                " FROM events WHERE live_key=? ORDER BY ts DESC LIMIT ? OFFSET ?",
                (live_key, int(limit), int(offset)))
            items = []
            for r in cur.fetchall():
                it = {"ts": r[0], "type": r[1], "uid": r[2], "uname": r[3],
                      "message": r[4], "price": r[5], "count": r[6],
                      "emoji": r[7] or ""}
                if _has_extra and r[8]:
                    try:
                        it["extra"] = json.loads(r[8])
                    except Exception:
                        pass
                items.append(it)
            stats = con.execute(
                "SELECT sum(CASE WHEN type=0 THEN 1 ELSE 0 END), "
                "sum(CASE WHEN type IN (1,2,3) THEN coalesce(price,0) ELSE 0 END), "
                "count(DISTINCT uid) FROM events WHERE live_key=?", (live_key,)).fetchone()
            sess = {
                "live_key": row[0], "room_id": row[1], "uid": row[2],
                "uname": row[3], "title": row[4], "server_start": row[5],
                "started_at": row[6], "ended_at": row[7],
                "status": row[8], "event_count": row[9],
            }
            # 场次里的名字保持录制当时的值，不跟主播列表的改名联动
            return {
                "session": sess,
                "total": total, "offset": offset, "items": items,
                "stats": {"messages": stats[0] or 0,
                          "spent": round(stats[1] or 0, 2),
                          "users": stats[2] or 0},
            }
        finally:
            con.close()

    # ---- 状态
    def status(self) -> dict:
        st = {
            "running": self.running(),
            "heartbeat_age": self.heartbeat_age(),
            "base": self.base,
            "has_db": os.path.exists(REC_DB),
            # 拆分架构：worker=连接层，controller=规则层。只报 worker 活着会漏掉
            # 「连接都在、但不再寻播/不判下播」这种静默降级（见缺陷 B28）。
            "controller": {"running": self.controller_running(),
                           "pid": self._controller_pid()},
            "rooms": [], "recent": [],
            "today": {"sessions": 0, "events": 0},
            "total": {"sessions": 0, "events": 0},
            "slots": {"used": 0, "max": 0, "follow": 0, "discover": 0, "watch": 0,
                      "priority": 0, "fill": 0, "by_source": {},
                      "discover_on": False, "discover_below": 0},
            "list_labels": {k: _list_label(k) for k in ["watch"] + _all_list_kinds()},
            # 已创建的名单（名次图例只列这些，避免未创建的名单显示 0）
            "list_active_kinds": _list_active_kinds(),
        }
        # 录制名额配置（max_rooms / 寻播开关）
        _cfg_web = {}
        try:
            with open(REC_CFG_PATH, encoding="utf-8") as f:
                _cfg_web = json.load(f)
            st["slots"]["max"] = int(_cfg_web.get("max_rooms") or 0)
            st["slots"]["discover_on"] = bool(int(_cfg_web.get("discover") or 0))
            st["slots"]["discover_below"] = int(_cfg_web.get("discover_below") or 0)
        except Exception:
            _cfg_web = {}
        # 多账号：账号表（脱敏）+ 每账号实时负载（来自 worker 的 recorder_state.json）
        try:
            accts = _norm_accounts_web(_cfg_web)
            rs = _recorder_state()
            stats = rs.get("stats") if isinstance(rs, dict) else {}
            stats = stats if isinstance(stats, dict) else {}
            # recorder_state 里每个房间带 account，用来兜底统计每账号在录数
            room_by_acct: dict[str, int] = {}
            for _r in (rs.get("rooms") if isinstance(rs, dict) else None) or []:
                aid = str((_r or {}).get("account") or "")
                if aid:
                    room_by_acct[aid] = room_by_acct.get(aid, 0) + 1
            out_accts = []
            for a in accts:
                aid = a["uid"]
                s = stats.get(aid) if isinstance(stats.get(aid), dict) else {}
                active = int(s.get("active") if s.get("active") is not None
                             else room_by_acct.get(aid, 0))
                out_accts.append({
                    "uid": aid, "name": a["name"],
                    "enabled": bool(a["enabled"]),
                    "cookie_set": bool(a["cookie"]),
                    "follow_enabled": bool(a.get("follow_enabled", True)),
                    "max_rooms": int(a["max_rooms"]),
                    "active": active,
                    "risked": bool(s.get("risked", False)),
                    "risk_until": float(s.get("risk_until") or 0),
                })
            st["accounts"] = out_accts
            if _cfg_web.get("accounts"):
                st["slots"]["max"] = _accounts_total(_cfg_web)
        except Exception:
            st["accounts"] = []
        if not st["has_db"]:
            return st
        try:
            con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=5)
            rooms = []
            # 老库可能没有 source/area 列：按实际列拼查询，缺列给常量兜底
            _cols = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
            _sel = ("SELECT live_key, room_id, uid, uname, title, server_start, "
                    "event_count, %s, %s, %s FROM sessions WHERE status='recording' "
                    "ORDER BY server_start DESC"
                    % ("source" if "source" in _cols else "'follow'",
                       "area" if "area" in _cols else "''",
                       "COALESCE(cover_url,'')" if "cover_url" in _cols else "''"))
            cur = con.execute(_sel)
            rooms = [
                {"live_key": r[0], "room_id": r[1], "uid": r[2], "uname": r[3],
                 "title": r[4], "server_start": r[5], "events": r[6],
                 "source": r[7] or "follow", "area": r[8] or "",
                 "cover": r[9] or ""}
                for r in cur.fetchall()]
            # 录制库里的 uname 是 B站 原名；网页改过名的，列表按 channels.name 显示
            _name: dict[int, str] = {}
            try:
                for _c in DB.con.execute(
                        "SELECT uid, COALESCE(name,'') FROM channels "
                        "WHERE COALESCE(name,'')<>''"):
                    _name[int(_c[0])] = _c[1]
            except Exception:
                _name = {}
            for _r in rooms:
                if (_r.get("source") or "") == "watch" and "未开播" in (_r.get("title") or ""):
                    _r["watch_placeholder"] = True
                try:
                    _nm = _name.get(int(_r.get("uid") or 0))
                except (TypeError, ValueError):
                    _nm = ""
                if _nm:
                    _r["uname"] = _nm
                # 录制中的场次封面：录制库 cover_url 常常还没写入 → 回退到该主播
                # 最近一场有封面的归档场次（/cover?live=<live_id> 由站点负责拉图/落盘）
                if not _r.get("cover"):
                    try:
                        _uid_c = int(_r.get("uid") or 0)
                    except (TypeError, ValueError):
                        _uid_c = 0
                    if _uid_c > 0:
                        try:
                            _crow = DB.con.execute(
                                "SELECT live_id FROM sessions WHERE channel_uid=? "
                                "AND COALESCE(cover_url,'')<>'' "
                                "ORDER BY start_ts DESC LIMIT 1", (_uid_c,)).fetchone()
                            if _crow and _crow[0]:
                                _r["cover"] = "/cover?live=%s" % _crow[0]
                        except Exception:
                            pass
            # 实时/历史弹幕链路状态来自 worker 的 recorder_state.json，
            # 网页据此显式报错（连上没弹幕 / 反复连不上但历史接口仍可用）。
            try:
                _rs_feed = _recorder_state()
                _feed_by_room = {
                    int(_x.get("room_id") or 0): _x
                    for _x in ((_rs_feed.get("rooms") if isinstance(_rs_feed, dict) else None) or [])
                    if int(_x.get("room_id") or 0)
                }
                for _r in rooms:
                    _f = _feed_by_room.get(int(_r.get("room_id") or 0)) or {}
                    _r["feed_state"] = _f.get("feed_state") or "realtime"
                    _r["feed_note"] = _f.get("feed_note") or ""
                    _r["feed_at"] = _f.get("feed_at") or 0
                    # 当前录制账号（worker 写进 recorder_state.json 的 room.account）：
                    # 前端据此显示「号: xxx」和账号切换下拉，别漏透传（0.7.95）
                    _r["account"] = _f.get("account") or _r.get("account") or ""
            except Exception:
                pass
            # 24h 常驻监控房：正式直播结束后场次会被收尾成 closed（占位弹幕接在旧场次后面），
            # 没有 recording 行 → 只查 sessions 的 rooms 会把它漏掉（2026-12-27：两个监控
            # 目标只显示一个）。这里补上 worker recorder_state 里 source=watch 但不在
            # rooms 里的房间，前端按「监控中」卡片显示（feed_state=watch 的字段照传）。
            try:
                _have_rids = {int(_r.get("room_id") or 0) for _r in rooms}
                _rs_w = _recorder_state()
                for _x in ((_rs_w.get("rooms") if isinstance(_rs_w, dict) else None) or []):
                    try:
                        _xrid = int(_x.get("room_id") or 0)
                    except (TypeError, ValueError):
                        continue
                    if _xrid <= 0 or _xrid in _have_rids:
                        continue
                    if (_x.get("source") or "") != "watch":
                        continue
                    rooms.append({
                        "live_key": _x.get("live_key") or "",
                        "room_id": _xrid,
                        "uid": _x.get("uid") or 0,
                        "uname": _x.get("uname") or "",
                        "title": _x.get("title") or "未开播 · 24h 监控",
                        "events": 0,
                        "source": "watch",
                        "area": _x.get("area") or "",
                        "cover": "",
                        "feed_state": _x.get("feed_state") or "silent",
                        "feed_note": _x.get("feed_note") or "",
                        "feed_at": _x.get("feed_at") or 0,
                        "account": _x.get("account") or "",
                        "watch_placeholder": True,
                    })
                    _have_rids.add(_xrid)
            except Exception:
                pass
            st["rooms"] = rooms
            # 升级前就开着的场次 sessions.area 是空的：用 controller 的期望状态补
            # （controller 每轮从在播列表/寻播候选里带着 area 写 desired_state.json）
            try:
                _dp = os.path.join(REC_BASE, "data", "desired_state.json")
                with open(_dp, encoding="utf-8") as _f:
                    _snap = json.load(_f)
                _amap = {}
                _smap = {}
                for _r in _snap.get("rooms") or []:
                    try:
                        _rid = int(_r.get("room_id") or 0)
                    except (TypeError, ValueError):
                        continue
                    _amap[_rid] = _r.get("area") or ""
                    _ss = int(_r.get("server_start") or 0)
                    if _ss > 0:
                        _smap[_rid] = _ss
                for _r in rooms:
                    if not _r.get("area"):
                        _r["area"] = _amap.get(int(_r.get("room_id") or 0), "")
                    # 开播时间以 controller 期望状态为准：寻播房挑选时曾用搜索接口的
                    # live_time（可能是主播上一场、昨天），录进 sessions.server_start 后
                    # 一直不改；controller 复核到真实开播时间后会更新 desired.server_start，
                    # 这里优先显示它（仅当新值比库里更大、确实是同一场的新时间才采用）。
                    _rid2 = int(_r.get("room_id") or 0)
                    _ds = _smap.get(_rid2) or 0
                    if _ds > int(_r.get("server_start") or 0):
                        _r["server_start"] = _ds
            except Exception:
                pass
            st["slots"]["used"] = len(rooms)
            # 按来源统一计数（多名单：priority/fill/list1~3 + 各账号关注 follow:<acct>）
            # 注意：worker 的 recorder_state 里“关注”来源有两种写法：
            #   · 新多账号流程：follow:<账号id>（如 follow:default）
            #   · 旧/兼容写法：follow
            # 前端按 key 前缀归并到「关注」，这里只保留原始 key（不做错误拼接）。
            src_counts: dict[str, int] = {}
            for r in rooms:
                src = str(r.get("source") or "")
                if src:
                    src_counts[src] = src_counts.get(src, 0) + 1
            st["slots"]["by_source"] = dict(src_counts)
            # 兼容旧字段（只用于旧前端/旧解析）：follow 汇总所有关注来源
            st["slots"]["follow"] = sum(v for k, v in src_counts.items()
                                        if k == "follow" or k.startswith("follow:"))
            for k in ["discover", "watch"] + _discover_list_kinds():
                st["slots"][k] = int(src_counts.get(k) or 0)
            t0 = int(datetime.now().replace(hour=0, minute=0, second=0,
                                            microsecond=0).timestamp())
            row = con.execute(
                "SELECT count(*), coalesce(sum(event_count),0) FROM sessions "
                "WHERE server_start >= ?", (t0,)).fetchone()
            st["today"] = {"sessions": row[0] or 0, "events": row[1] or 0}
            row = con.execute(
                "SELECT count(*), coalesce(sum(event_count),0) FROM sessions").fetchone()
            st["total"] = {"sessions": row[0] or 0, "events": row[1] or 0}
            cur = con.execute(
                "SELECT e.ts, e.type, e.uid, e.uname, e.message, s.uname, e.emoji "
                "FROM events e LEFT JOIN sessions s ON s.live_key = e.live_key "
                "ORDER BY e.id DESC LIMIT 20")
            st["recent"] = [
                {"ts": r[0], "type": r[1], "uid": r[2], "uname": r[3],
                 "message": r[4], "channel": r[5], "emoji": r[6] or ""}
                for r in cur.fetchall()]
            con.close()
        except Exception as e:
            st["error"] = f"{type(e).__name__}: {e}"
        # 寻播进度：规则层（controller）每轮把四个来源的倒计时和上次结果写进
        # controller_state.json，这里原样带出去给网页「直播」页画四小块。
        try:
            cp = os.path.join(REC_BASE, "data", "controller_state.json")
            with open(cp, encoding="utf-8") as f:
                cs = json.load(f)
            sched = cs.get("disc_sched") or {}
            items = []
            for key, v in sched.items():
                if not isinstance(v, dict):
                    continue
                items.append({
                    "key": key,
                    "label": DISC_LABELS.get(key, key),
                    "next_in": round(float(v.get("next_in") or 0), 1),
                    "next_item": v.get("next_item") or "",
                    "items_n": int(v.get("items_n") or 0),
                    "round": int(v.get("round") or 0),
                    "last": v.get("last") or {},
                })
            st["discover"] = {
                "on": bool(st["slots"].get("discover_on")),
                "controller": bool((st.get("controller") or {}).get("running")),
                "at": cs.get("at") or 0,
                "slots": int(cs.get("discover_slots") or 0),
                "target": int(cs.get("discover_target") or 0),
                "alive": int(cs.get("discover_alive") or 0),
                "sources": items,
            }
        except Exception:
            st["discover"] = {"on": bool(st["slots"].get("discover_on")),
                              "controller": bool((st.get("controller") or {}).get("running")),
                              "sources": []}
        # 手动停止录制的房间（还在名单里就不会再开录，网页给「恢复录制」按钮）
        try:
            ex = _norec_load()
            st["excluded"] = sorted(
                ({"room_id": int(k), "uid": int(v.get("uid") or 0),
                  "uname": v.get("uname") or "", "title": v.get("title") or "",
                  "at": v.get("at") or ""}
                 for k, v in ex.items() if str(k).isdigit()),
                key=lambda x: x["at"], reverse=True)
        except Exception:
            st["excluded"] = []
        return st


# 寻播四类来源的中文名（与 recorder/controller.py 的 DISC_LABEL 保持一致）
DISC_LABELS = {
    "search": "搜索关键词",
    "area_latest": "分区最新开播",
    "area_rec": "分区推荐直播",
    "rec": "全站随机推荐",
}

RECORDER = RecorderManager()


def _norec_load() -> dict:
    """读「手动停止录制」名单：{room_id(str): {uid, uname, title, at}}。"""
    try:
        with open(REC_NOREC_PATH, encoding="utf-8") as f:
            d = json.load(f)
        rooms = d.get("rooms") or {}
        return rooms if isinstance(rooms, dict) else {}
    except Exception:
        return {}


def _norec_save(rooms: dict) -> None:
    os.makedirs(os.path.dirname(REC_NOREC_PATH), exist_ok=True)
    tmp = REC_NOREC_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"rooms": rooms, "updated": time.strftime("%Y-%m-%dT%H:%M:%S")},
                  f, ensure_ascii=False, indent=1)
    os.replace(tmp, REC_NOREC_PATH)


def _room_meta(room_id: int) -> dict:
    """从一个房间号尽力取 uid / uname / title：先看 worker 快照，再查录制库。"""
    meta = {"uid": 0, "uname": "", "title": ""}
    try:
        with open(os.path.join(REC_BASE, "data", "recorder_state.json"), encoding="utf-8") as f:
            d = json.load(f)
        for r in d.get("rooms") or []:
            if int(r.get("room_id") or 0) == int(room_id):
                meta.update({"uid": int(r.get("uid") or 0),
                             "uname": r.get("uname") or "",
                             "title": r.get("title") or ""})
                return meta
    except Exception:
        pass
    try:
        con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=5)
        row = con.execute("SELECT uid, uname, title FROM sessions WHERE room_id=? "
                          "ORDER BY coalesce(started_at,0) DESC LIMIT 1",
                          (int(room_id),)).fetchone()
        con.close()
        if row:
            meta.update({"uid": int(row[0] or 0), "uname": row[1] or "",
                         "title": row[2] or ""})
    except Exception:
        pass
    return meta


def _norec_write_cmd(cmd: dict) -> None:
    """把一条立即生效的指令追加给 worker（2 秒内消费）。"""
    qp = os.path.join(REC_BASE, "data", "stop_rooms.jsonl")
    with open(qp, "a", encoding="utf-8") as f:
        f.write(json.dumps(cmd, ensure_ascii=False) + "\n")


# ---- 寻播黑名单（config.json 的 discover_black_uids）----
# 网页上有三处会碰它：设置页文本框、录制页房间卡「拉黑」、主播页「拉黑主播」。
# 读写都走下面两个函数，别各自开文件——config.json 同时被 controller / monitor 轮询读，
# 写一半会被读到半截 JSON（原来直接 open(w) 就有这个风险）。

def _black_read() -> set[int]:
    """读寻播黑名单 uid 集合；文件缺失/损坏一律当空集。"""
    try:
        with open(REC_CFG_PATH, encoding="utf-8") as f:
            cfg = json.load(f) or {}
    except Exception:
        return set()
    out: set[int] = set()
    for x in str(cfg.get("discover_black_uids") or "").replace("，", ",").split(","):
        try:
            out.add(int(x.strip()))
        except ValueError:
            pass
    return out


def _black_write(bl: set[int]) -> None:
    """写回寻播黑名单（原子替换，保留 config.json 其它字段）。"""
    try:
        with open(REC_CFG_PATH, encoding="utf-8") as f:
            cfg = json.load(f) or {}
    except Exception:
        cfg = {}
    cfg["discover_black_uids"] = ",".join(str(x) for x in sorted(bl))
    tmp = REC_CFG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, REC_CFG_PATH)


def _lists_drop_uid(uid: int) -> list[str]:
    """把 uid 从 24h 监控 / 优先 / 补位 三张名单里摘掉，返回被摘掉的名单名。

    为什么拉黑要顺手摘名单：monitor 与 controller 都明确「常驻监控不受寻播黑名单
    影响」（用户后来专门把它加成长期目标的，旧黑名单不该挡），优先/补位则是列表
    来源，留着会每轮下发→被拉黑兜底剔掉，日志来回刷。所以拉黑 = 明确不要这个主播，
    名单一起清干净才真的不录。
    """
    dropped: list[str] = []
    for kind in ["watch"] + _all_list_kinds():
        try:
            with _WATCH_LOCK:
                d = _plist_read(kind)
                before = len(d["targets"])
                d["targets"] = [t for t in d["targets"] if int(t["uid"]) != int(uid)]
                if len(d["targets"]) != before:
                    _plist_write(kind, d)
                    dropped.append(kind)
        except Exception:
            continue
    return dropped


def _norec_drop_uid(uid: int) -> int:
    """把 uid 的房间从「手动停止录制」名单里摘掉（拉黑后黑名单接管，留着会挡恢复）。

    返回移除的房间数；文件不存在时什么也不做。
    """
    try:
        rooms = _norec_load()
    except Exception:
        return 0
    drop = [k for k, v in rooms.items() if int((v or {}).get("uid") or 0) == int(uid)]
    if not drop:
        return 0
    for k in drop:
        rooms.pop(k, None)
    try:
        _norec_save(rooms)
    except Exception:
        return 0
    return len(drop)


def _recorder_watchdog_tick() -> None:
    """看门狗的一轮：用户主动停的不动；活着的不动；其余拉起来。"""
    if os.path.exists(REC_STOP_MARK):
        return
    if RECORDER.running():
        return
    r = RECORDER.start()
    log(f"[守护] 录制端不在，已拉起：{r}")


def _spawn_watchdog() -> None:
    """独立看门狗进程 watchdog.py：已活着就不重复起。"""
    wd_pid_file = os.path.join(REC_BASE, "data", "watchdog.pid")
    try:
        old = int(open(wd_pid_file, encoding="utf-8").read().strip() or 0)
    except Exception:
        old = 0
    if old and old != os.getpid() and RECORDER._alive(old):
        return
    script = os.path.join(HERE, "watchdog.py")
    if not os.path.exists(script):
        return
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200 | 0x08000000
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    logf = open(os.path.join(HERE, "data", "_logs", "watchdog.out.log"), "a", encoding="utf-8", errors="replace")
    try:
        subprocess.Popen([sys.executable, "-u", script], cwd=HERE,
                         stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
                         creationflags=flags, close_fds=True, env=env)
    finally:
        try:
            logf.close()
        except Exception:
            pass


def _recorder_watchdog() -> None:
    """每 30 秒确认录制端还活着，不是用户主动停的就拉起来。

    录制端加了 CREATE_BREAKAWAY_FROM_JOB 后不再跟着网页进程一起死；但万一它自己
    崩了，没有守护就会一直停到下次重启网页。用户点「停止录制」会写
    `.recorder_stopped`，这里尊重那个标记，绝不擅自拉起。
    """
    while True:
        time.sleep(30)
        try:
            _recorder_watchdog_tick()
        except Exception as e:
            log(f"[守护] 拉起录制端失败：{type(e).__name__}: {e}")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 安静一点
        pass

    # ---- 工具

    def send_json(self, obj, code: int = 200):
        # 统一给事件列表补表情图地址（enrich_emoji 只处理 type==0 且形如 [名称] 的项）
        if isinstance(obj, dict) and isinstance(obj.get("items"), list):
            try:
                enrich_emoji(obj["items"])
            except Exception:
                pass
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def api_live_cover(self, live_id: str):
        """场次封面：优先本地文件（下载时已存 封面.jpg），没有再 302 到 B 站图床。
        走图床时前端 <img> 必须带 referrerpolicy=no-referrer，否则图床返 403。"""
        sess = DB.find_session(live_id)
        if not sess:
            return self.send_json({"error": "没有这场直播"}, 404)
        folder = os.path.join(DB.channel_dir(sess["channel_uid"]), sess["folder"] or "")
        for name in ("封面.jpg", "封面.png", "封面.webp", "封面.jpeg",
                     "cover.jpg", "cover.png", "cover.webp"):
            p = os.path.join(folder, name)
            if os.path.isfile(p):
                size = os.path.getsize(p)
                self.send_response(200)
                self.send_header("Content-Type", MIME.get(os.path.splitext(p)[1], "image/jpeg"))
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "public, max-age=604800")
                self.end_headers()
                with open(p, "rb") as f:
                    while chunk := f.read(262144):
                        self.wfile.write(chunk)
                return
        url = sess.get("cover_url") or ""
        if url.startswith("http"):
            self.send_response(302)
            self.send_header("Location", url)
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            return
        return self.send_json({"error": "无封面"}, 404)

    # ---- 单场导出（jsonl / csv / txt / xml / parquet）
    EXPORT_TYPES = {
        "all": None, "dm": {0}, "enter": {4}, "gift": {1, 2}, "sc": {3},
        "giftall": {1, 2, 3},
    }
    EXPORT_FMT = {
        "jsonl": ("jsonl", "application/x-ndjson; charset=utf-8"),
        "jsonlgz": ("jsonl.gz", "application/gzip"),
        "csv": ("csv", "text/csv; charset=utf-8"),
        "txt": ("txt", "text/plain; charset=utf-8"),
        "xml": ("xml", "application/xml; charset=utf-8"),
        "parquet": ("parquet", "application/octet-stream"),
    }
    # 原件直发：不重新生成、不过滤类型，字节级就是归档里那一份
    ORIG_FMT = ("orig_jsonlgz", "orig_msgpack", "orig_parquet")

    def api_export(self, live_id: str, g):
        """把一场的事件导出成文件下载。

        参数：fmt=jsonl|csv|txt|xml|parquet（默认 jsonl）
              type=all|dm|enter|gift|sc（逗号分隔可组合，默认 all）
              src=auto|parquet|json|msgpack|extra（与场次页一致）
        """
        import csv as _csv
        import io
        import tempfile
        import uuid as _uuid

        sess = DB.find_session(live_id)
        if not sess:
            return self.send_json({"error": "没有这场直播"}, 404)
        folder = os.path.join(DB.channel_dir(sess["channel_uid"]), sess["folder"] or "")
        if not os.path.isdir(folder):
            return self.send_json({"error": "这场还没下载", "meta": sess}, 409)

        fmt = (g("fmt", "jsonl") or "jsonl").strip().lower().replace("-", "_")
        if fmt in self.ORIG_FMT:
            return self._export_original(sess, folder, fmt)
        if fmt not in self.EXPORT_FMT:
            return self.send_json({"error": f"不支持的格式 {fmt}"}, 400)
        src = (g("src", "auto") or "auto").strip().lower()
        if src not in ("auto", "parquet", "json", "msgpack", "extra"):
            src = "auto"
        want = (g("type", "all") or "all").strip().lower()
        keep = set()
        for part in want.split(","):
            t = self.EXPORT_TYPES.get(part.strip())
            if t is None:
                keep = None
                break
            keep |= t
        if keep is not None and not keep:
            keep = None

        recs, used, _ms = DB.load_records(sess, src)
        if keep is not None:
            recs = [r for r in recs if int(r.get("type") or 0) in keep]

        start = int(sess.get("start_ts") or 0)
        title = (sess.get("title") or "未命名").strip()
        safe = re.sub(r'[\\/:*?"<>|]', "_", title)[:60].strip().rstrip(".")
        stamp = time.strftime("%Y-%m-%d %H-%M", time.localtime(start / 1000)) if start else ""
        ext, ctype = self.EXPORT_FMT[fmt]
        fname = f"{stamp} {safe}.{ext}".strip()
        if not recs:
            return self.send_json({"error": "这场没有可导出的事件"}, 404)

        def _fmt_ts(ts: int) -> str:
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(ts or 0) / 1000))

        def _rel(ts: int) -> float:
            return max(0.0, (int(ts or 0) - start) / 1000.0)

        if fmt == "parquet":
            tmpd = tempfile.mkdtemp(prefix="export_")
            jl = os.path.join(tmpd, "rows.jsonl")
            out = os.path.join(tmpd, fname)
            with open(jl, "w", encoding="utf-8") as f:
                for r in recs:
                    f.write(json.dumps({
                        "ts": int(r.get("ts") or 0),
                        "type": int(r.get("type") or 0),
                        "uid": int(r.get("uid") or 0),
                        "uname": r.get("uname") or "",
                        "message": r.get("message") or "",
                        "price": float(r.get("price") or 0),
                        "count": int(r.get("count") or 0),
                        "emoji": r.get("emoji") or "",
                    }, ensure_ascii=False) + "\n")
            try:
                import duckdb
                con = duckdb.connect()
                con.execute(
                    "COPY (SELECT * FROM read_json(?)) TO ? "
                    "(FORMAT PARQUET, COMPRESSION ZSTD)", [jl, out])
                con.close()
            except Exception as e:
                return self.send_json({"error": f"生成 parquet 失败：{e}"}, 500)
            self.send_response(200)
            size = os.path.getsize(out)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition",
                             "attachment; filename*=UTF-8''" + urllib.parse.quote(fname))
            self.end_headers()
            with open(out, "rb") as f:
                while chunk := f.read(262144):
                    self.wfile.write(chunk)
            for p_ in (out, jl):
                try:
                    os.remove(p_)
                except OSError:
                    pass
            try:
                os.rmdir(tmpd)
            except OSError:
                pass
            return

        buf = io.BytesIO()
        if fmt in ("jsonl", "jsonlgz"):
            for r in recs:
                buf.write((json.dumps({
                    "ts": int(r.get("ts") or 0),
                    "type": int(r.get("type") or 0),
                    "typeName": TYPE_NAMES.get(int(r.get("type") or 0), ""),
                    "uid": int(r.get("uid") or 0),
                    "uname": r.get("uname") or "",
                    "message": r.get("message") or "",
                    "price": float(r.get("price") or 0),
                    "count": int(r.get("count") or 0),
                    "emoji": r.get("emoji") or "",
                }, ensure_ascii=False) + "\n").encode("utf-8"))
        elif fmt == "csv":
            sbuf = io.StringIO()
            w = _csv.writer(sbuf, lineterminator="\r\n")
            w.writerow(["时间", "类型", "用户ID", "用户名", "内容", "价格(元)", "数量", "表情"])
            for r in recs:
                t = int(r.get("type") or 0)
                w.writerow([_fmt_ts(r.get("ts")), TYPE_NAMES.get(t, t),
                            int(r.get("uid") or 0), r.get("uname") or "",
                            r.get("message") or "",
                            f"{float(r.get('price') or 0):.2f}" if t in (1, 2, 3, 14) else "",
                            int(r.get("count") or 0) or "",
                            r.get("emoji") or ""])
            # BOM：Excel 直接双击打开时中文不乱码
            buf.write(b"\xef\xbb\xbf" + sbuf.getvalue().encode("utf-8"))
        elif fmt == "txt":
            for r in recs:
                t = int(r.get("type") or 0)
                ts = time.strftime("%H:%M:%S", time.localtime(int(r.get("ts") or 0) / 1000))
                who = r.get("uname") or str(r.get("uid") or "匿名")
                msg = (r.get("message") or "").replace("\r", " ").replace("\n", " ")
                if t == 0:
                    line = f"[{ts}] {who}: {msg}"
                elif t == 4:
                    line = f"[{ts}] {who} 进入直播间"
                elif t in (1, 2, 3):
                    line = f"[{ts}] {who} {TYPE_NAMES.get(t, '')} {msg} x{int(r.get('count') or 1)}"
                else:
                    line = f"[{ts}] {who} {TYPE_NAMES.get(t, t)} {msg}"
                buf.write((line + "\n").encode("utf-8"))
        else:  # xml（录播姬 v3，可被 RecorderXml / 其他工具读）
            def esc(x) -> str:
                return (str(x or "").replace("&", "&amp;").replace("<", "&lt;")
                        .replace(">", "&gt;").replace('"', "&quot;"))

            lines = ['<?xml version="1.0" encoding="utf-8"?>', "<i>", "<metadata>",
                     "  <platform>Bilibili</platform>",
                     f"  <video_start_time>{start}</video_start_time>",
                     f"  <live_start_time>{start}</live_start_time>",
                     f"  <room_title>{esc(title)}</room_title>",
                     f"  <user_name>{esc(sess.get('channel_name') or '')}</user_name>",
                     f"  <room_id>{int(sess.get('room_id') or sess.get('channel_uid') or 0)}</room_id>",
                     "</metadata>"]
            for r in recs:
                t = int(r.get("type") or 0)
                ts = int(r.get("ts") or 0)
                rel = f"{_rel(ts):.3f}"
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
            buf.write(("\n".join(lines) + "\n").encode("utf-8"))

        data = buf.getvalue()
        if fmt == "jsonlgz":
            import gzip as _gzip
            data = _gzip.compress(data, compresslevel=6, mtime=0)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition",
                         "attachment; filename*=UTF-8''" + urllib.parse.quote(fname))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _send_attachment(self, data: bytes, fname: str, ctype: str, source: str):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition",
                         "attachment; filename*=UTF-8''" + urllib.parse.quote(fname))
        # 头字段只能放 latin-1：中文必须百分号编码，否则 send_header 抛异常、响应只剩半截
        self.send_header("X-Export-Source", urllib.parse.quote(source))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def api_user_export(self, uid: int, g):
        """导出某个用户在全部直播间的互动记录（归档索引 + 录制库中的实时场次）。

        参数：fmt=jsonl|csv|txt（默认 csv）
              types=0,1,2,3,4（逗号分隔，默认全部）
              channel=主播 uid（可选）
        文件名：用户互动记录_<uid>_<日期>.<ext>
        """
        import csv as _csv
        import io

        if not DB.has_index:
            return self.send_json({"error": "还没有检索索引", "needIndex": True}, 409)
        fmt = (g("fmt", "csv") or "csv").strip().lower()
        if fmt not in ("jsonl", "csv", "txt"):
            return self.send_json({"error": f"不支持的格式 {fmt}"}, 400)
        types = [int(x) for x in g("types").split(",") if x.strip().lstrip("-").isdigit()]
        ch = g("channel").strip()
        ch_uid = int(ch) if ch.isdigit() else None
        # 最多导出 5 万条（避免一次导出把内存吃光）
        LIMIT = 50000
        rows = []
        try:
            con = DB._duck()
            where = [f"e.uid = {int(uid)}"]
            if ch_uid:
                where.append(f"e.channel = {int(ch_uid)}")
            if types:
                where.append("e.type IN (%s)" % ",".join(str(int(t)) for t in types))
            cond = " AND ".join(where)
            src, sparams = DB._src_sql(ch_uid)
            cur = con.execute(f"""
                SELECT e.ts, e.type, e.uid, e.uname, e.message, e.price, e.channel,
                       s.channel_name, s.title, e.live_key, s.live_id
                FROM {src} e LEFT JOIN sessions s USING (live_key)
                WHERE {cond} ORDER BY e.ts DESC LIMIT {int(LIMIT)}""", sparams)
            cols = [c[0] for c in cur.description]
            rows = DB.current_names([dict(zip(cols, r)) for r in cur.fetchall()])
        except Exception as e:
            return self.send_json({"error": f"索引查询失败：{str(e)[:120]}"}, 500)
        # 录制库里的实时场次（尚未归档的）
        try:
            con2 = RECDB._con()
            w2 = ["e.uid=?", "coalesce(s.archived,0)=0"]
            a2 = [int(uid)]
            if ch_uid:
                w2.append("s.uid=?"); a2.append(int(ch_uid))
            if types:
                w2.append("e.type IN (%s)" % ",".join(str(int(t)) for t in types))
            cur2 = con2.execute(
                "SELECT e.ts, e.type, e.uid, e.uname, e.message, e.price, s.uid, "
                "s.uname, s.title, e.live_key FROM events e JOIN sessions s "
                "ON s.live_key=e.live_key WHERE %s ORDER BY e.ts DESC LIMIT %d"
                % (" AND ".join(w2), LIMIT), tuple(a2))
            rec_rows = [{"ts": r[0], "type": r[1], "uid": r[2], "uname": r[3],
                         "message": r[4], "price": r[5], "channel": r[6],
                         "channel_name": r[7], "title": r[8], "live_key": r[9],
                         "live_id": None} for r in cur2.fetchall()]
            con2.close()
            if rec_rows:
                seen_ex = {(x.get("uid"), x.get("ts"), x.get("message"), x.get("type"))
                           for x in rows}
                for x in rec_rows:
                    k = (x["uid"], x["ts"], x["message"], x["type"])
                    if k in seen_ex:
                        continue
                    seen_ex.add(k)
                    rows.append(x)
            rows.sort(key=lambda x: int(x.get("ts") or 0), reverse=True)
        except Exception:
            pass

        def _fmt_ts(ts):
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(ts or 0) / 1000))

        def _who(r):
            return r.get("uname") or str(r.get("uid") or "匿名")

        buf = io.BytesIO()
        if fmt == "jsonl":
            for r in rows:
                buf.write((json.dumps({
                    "ts": int(r.get("ts") or 0), "time": _fmt_ts(r.get("ts")),
                    "type": int(r.get("type") or 0),
                    "typeName": TYPE_NAMES.get(int(r.get("type") or 0), ""),
                    "uid": int(r.get("uid") or 0), "uname": r.get("uname") or "",
                    "channel": r.get("channel"), "channel_name": r.get("channel_name") or "",
                    "title": r.get("title") or "", "live_key": r.get("live_key"),
                    "message": r.get("message") or "", "price": float(r.get("price") or 0),
                }, ensure_ascii=False) + "\n").encode("utf-8"))
            ctype = "application/x-ndjson; charset=utf-8"
        elif fmt == "csv":
            sbuf = io.StringIO()
            w = _csv.writer(sbuf, lineterminator="\r\n")
            w.writerow(["时间", "类型", "主播", "主播UID", "场次", "直播间标题", "内容", "价格(元)", "发言人", "发言人UID"])
            for r in rows:
                t = int(r.get("type") or 0)
                w.writerow([_fmt_ts(r.get("ts")), TYPE_NAMES.get(t, t),
                            r.get("channel_name") or "", r.get("channel") or "",
                            r.get("live_id") or r.get("live_key") or "", r.get("title") or "",
                            r.get("message") or "",
                            f"{float(r.get('price') or 0):.2f}" if t in (1, 2, 3, 14) else "",
                            _who(r), int(r.get("uid") or 0)])
            buf.write(b"\xef\xbb\xbf" + sbuf.getvalue().encode("utf-8"))
            ctype = "text/csv; charset=utf-8"
        else:  # txt
            for r in rows:
                t = int(r.get("type") or 0)
                ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(r.get("ts") or 0) / 1000))
                msg = (r.get("message") or "").replace("\r", " ").replace("\n", " ")
                chn = r.get("channel_name") or ""
                ttl = r.get("title") or ""
                if t == 0:
                    line = f"[{ts}] {_who(r)}: {msg}  @ {chn} {ttl}".rstrip()
                elif t == 4:
                    line = f"[{ts}] {_who(r)} 进入了直播间  @ {chn}".rstrip()
                elif t in (1, 2, 3):
                    line = f"[{ts}] {_who(r)} {TYPE_NAMES.get(t, '')} {msg} @ {chn} {ttl}".rstrip()
                else:
                    line = f"[{ts}] {_who(r)} {TYPE_NAMES.get(t, t)} {msg}".rstrip()
                buf.write((line + "\n").encode("utf-8"))
            ctype = "text/plain; charset=utf-8"
        stamp = time.strftime("%Y-%m-%d")
        fname = f"用户互动记录_{uid}_{stamp}.{fmt}"
        return self._send_attachment(buf.getvalue(), fname, ctype, "user")

    def _export_original(self, sess: dict, folder: str, fmt: str):
        """原始格式：硬盘上有原件就原样发；没有就用完整事件重新生成一份。

        「没有原件」很常见（当初只下了弹幕没下原始包、或原件已归档到 _archive），
        但只要这场还有完整事件，就能编回同格式 —— 不该让用户下载失败。
        """
        uid = str(sess.get("channel_uid"))
        base = os.path.basename(folder.rstrip("\\/"))
        cand = {"orig_jsonlgz": [], "orig_parquet": []}
        for root in (folder, os.path.join(DATA, "_archive", uid, base)):
            cand["orig_jsonlgz"] += [os.path.join(root, "records.extra.jsonl.gz")]
            cand["orig_parquet"] += [os.path.join(root, "events.parquet")]
        # msgpack 不走「发文件」：_archive 里的 原始数据.msgpack 是**源文件**，
        # 双源场次里它往往只是子集（实测 380 vs 合并后 412、976 vs 1133），
        # 发出去等于交付残缺数据。这个格式一律按合并后的事件重新生成。
        path = None
        if fmt in cand:
            path = next((p_ for p_ in cand[fmt]
                         if os.path.exists(p_) and os.path.getsize(p_) > 0), None)

        stamp = time.strftime("%Y-%m-%d %H-%M",
                              time.localtime(int(sess.get("start_ts") or 0) / 1000))
        title = re.sub(r'[\\/:*?"<>|]', "_", (sess.get("title") or "未命名"))[:60].strip().rstrip(".")
        if path:
            fname = f"{stamp} {title} {os.path.basename(path)}".strip()
            mime = ("application/gzip" if path.endswith(".gz")
                    else "application/x-xz" if path.endswith(".xz")
                    else "application/json" if path.endswith(".json")
                    else "application/octet-stream")
            with open(path, "rb") as f:
                data = f.read()
            return self._send_attachment(data, fname, mime, os.path.basename(path))

        # ---- 没有原件：按事件重新生成
        recs, used, _ms = DB.load_records(sess, "auto")
        if not recs:
            return self.send_json({"error": "这场没有任何事件，无法生成"}, 404)
        # 表情补图：录播姬/纯文本来源只有 "[表情名]" 或裸名字，不补 URL 就编不回表情
        # （encode_full 需要 emoji 字段才能写成 payloadKind=2）。拷贝一份再补，
        # 免得把 emoji/emoji_map 写进 load_records 的缓存对象里污染别的视图。
        try:
            ch_uid = int(sess.get("channel_uid") or 0)
            recs = [dict(r) for r in recs]
            for r in recs:
                r.setdefault("channel_uid", ch_uid)
            enrich_emoji(recs)
        except Exception as e:
            log(f"! 导出补表情失败 {live_id}: {type(e).__name__}: {e}")
        import gzip as _gzip

        def row_jsonl(r: dict) -> str:
            return json.dumps({
                "ts": int(r.get("ts") or 0), "type": int(r.get("type") or 0),
                "typeName": TYPE_NAMES.get(int(r.get("type") or 0), ""),
                "uid": int(r.get("uid") or 0), "uname": r.get("uname") or "",
                "message": r.get("message") or "", "price": float(r.get("price") or 0),
                "count": int(r.get("count") or 0), "emoji": r.get("emoji") or "",
            }, ensure_ascii=False)

        if fmt == "orig_jsonlgz":
            body = ("\n".join(row_jsonl(r) for r in recs) + "\n").encode("utf-8")
            data = _gzip.compress(body, compresslevel=6, mtime=0)
            return self._send_attachment(
                data, f"{stamp} {title} records.extra.jsonl.gz".strip(),
                "application/gzip", f"generated:{used}")
        if fmt == "orig_msgpack":
            from lib.event import encode_full
            start = int(sess.get("start_ts") or 0)
            chan = {"uId": int(sess.get("channel_uid") or 0),
                    "uName": sess.get("channel_name") or "",
                    "roomId": int(sess.get("room_id") or sess.get("channel_uid") or 0)}
            live = {"liveId": sess.get("live_id") or "", "title": sess.get("title") or "",
                    "coverUrl": sess.get("cover_url") or "", "startDate": start,
                    "stopDate": int(sess.get("stop_ts") or 0),
                    "isFinish": True, "isFull": True,
                    "danmakusCount": int(sess.get("danmakus") or len(recs)),
                    "watchCount": int(sess.get("watch_count") or 0),
                    "totalIncome": float(sess.get("total_income") or 0),
                    "maxOnlineCount": int(sess.get("max_online") or 0)}
            raw = encode_full(chan, live, recs)
            data = _gzip.compress(raw, compresslevel=6, mtime=0)
            return self._send_attachment(
                data, f"{stamp} {title} 原始数据.msgpack.gz".strip(),
                "application/gzip", f"generated:{used}")
        # orig_parquet
        import tempfile
        import duckdb
        tmpd = tempfile.mkdtemp(prefix="exporig_")
        jl = os.path.join(tmpd, "rows.jsonl")
        out = os.path.join(tmpd, "out.parquet")
        with open(jl, "w", encoding="utf-8") as f:
            for r in recs:
                f.write(row_jsonl(r) + "\n")
        con = duckdb.connect()
        con.execute("COPY (SELECT * FROM read_json(?)) TO ? "
                    "(FORMAT PARQUET, COMPRESSION ZSTD)", [jl, out])
        con.close()
        with open(out, "rb") as f:
            data = f.read()
        for p_ in (out, jl):
            try:
                os.remove(p_)
            except OSError:
                pass
        try:
            os.rmdir(tmpd)
        except OSError:
            pass
        return self._send_attachment(
            data, f"{stamp} {title} events.parquet".strip(),
            "application/octet-stream", f"generated:{used}")

    # ---- 整场打包导出 / 批量导入（web #/transfer）
    #
    # 单文件导出（上面 api_export）解决的是「要一份数据」；
    # 这里解决的是「把一场完整搬走 / 搬回来」：场次信息 + 封面 + 多份互动数据，
    # 落成目录或压缩包，目录结构与 backup/<uid>/<场次目录>/ 完全一致 ——
    # 收的人无论是直接搬回 backup 还是走「导入」都能整场吃回去。

    def _transfer_body(self, limit: int = 1 << 20) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("请求体过大")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    @property
    def export_dir(self) -> str:
        """文件夹形态的默认落点：与 backup 同级，不放进 backup（免得被索引扫到）。"""
        p = getattr(self, "_export_dir", "")
        if not p:
            p = os.path.join(os.path.dirname(os.path.abspath(DB.root)), "导出")
            self._export_dir = p
        return p

    def api_transfer_export(self):
        """把一场或多场打成包裹：{live_ids, parts, fmts, container, dir}"""
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        try:
            body = self._transfer_body()
        except Exception as e:
            return self.send_json({"error": f"请求体不是 JSON：{e}"}, 400)
        ids = [str(x) for x in (body.get("live_ids") or []) if str(x).strip()]
        if not ids:
            return self.send_json({"error": "没选场次"}, 400)
        parts = {str(x) for x in (body.get("parts") or ["meta", "cover"])
                 if str(x) in ("meta", "cover")}
        fmts = [str(x) for x in (body.get("fmts") or ["msgpack", "jsonlgz", "parquet"])]
        fmts = [f for f in fmts if f in pack_export.DATA_FILENAME]
        if not fmts and not parts:
            return self.send_json({"error": "什么都没选：至少要勾一项"}, 400)
        container = (body.get("container") or "zip").strip().lower()
        if container not in ("zip", "folder"):
            container = "zip"

        sess_list, entries, rows, missing = [], [], [], []
        for lid in ids[:500]:
            sess = DB.find_session(lid)
            if not sess:
                missing.append(lid)
                continue
            folder = os.path.join(DB.channel_dir(sess["channel_uid"]), sess["folder"] or "")
            if not os.path.isdir(folder):
                missing.append(lid)
                continue
            recs, used, _ms = DB.load_records(sess, "auto")
            if not recs:
                missing.append(lid)
                continue
            # 表情补图（浅拷贝：不能改 load_records 缓存里的对象）
            try:
                recs = [dict(r) for r in recs]
                for r in recs:
                    r.setdefault("channel_uid", sess.get("channel_uid"))
                enrich_emoji(recs)
            except Exception:
                pass
            fname = pack_export.folder_name(sess)
            cover = None
            if "cover" in parts:
                cp = os.path.join(folder, "封面.jpg")
                if os.path.exists(cp):
                    with open(cp, "rb") as f:
                        cover = f.read()
            entries += pack_export.build_entries(
                sess, recs, parts=parts, fmts=fmts, folder=fname,
                cover_bytes=cover, source=f"export:{used}")
            rows.append({"liveId": sess.get("live_id"), "title": sess.get("title") or "",
                         "start": sess.get("start_ts"), "records": len(recs),
                         "folder": fname, "src": used,
                         "formats": fmts, "parts": sorted(parts),
                         "cover": bool(cover)})
            sess_list.append(sess)
        if not entries:
            return self.send_json({"error": "没有可导出的场次（都没下载或没有数据）",
                                   "missing": missing}, 404)

        stamp = time.strftime("%Y-%m-%d %H-%M")
        multi = len(rows) > 1
        if not multi:
            # 单场：entries 自带场次目录名，外面不再套一层
            top, wrap = "", rows[0]["folder"]
        else:
            nm = (sess_list[0].get("channel_name") or "多场") if sess_list else "多场"
            top = wrap = f"{pack_export.safe_name(nm, 30)}_{stamp}_{len(rows)}场"
            # 批量清单：放在包裹顶层（zip 里就是 top/_导出清单.json）
            entries.append((pack_export.NAME_MANIFEST, json.dumps({
                "exportedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "count": len(rows), "formats": fmts, "parts": sorted(parts),
                "sessions": rows}, ensure_ascii=False, indent=2).encode("utf-8")))

        if container == "folder":
            base = (body.get("dir") or "").strip().strip('"') or self.export_dir
            target = os.path.join(base, top) if top else base
            try:
                n = pack_export.write_entries(target, entries)
            except Exception as e:
                return self.send_json({"error": f"写目录失败：{type(e).__name__}: {e}"}, 500)
            size = sum(len(d) for _n, d in entries)
            return self.send_json({
                "ok": True, "container": "folder",
                "path": os.path.join(target, wrap), "root": target,
                "files": n, "bytes": size,
                "sessions": rows, "missing": missing,
                "note": f"已写入 {n} 个文件，可直接搬回 backup 或走「导入」"})

        data = pack_export.zip_entries(entries, top=top)
        fname = f"{wrap}.zip"
        return self._send_attachment(
            data, fname, "application/zip", f"pack:{len(rows)}")

    # ---- 批量导入
    def _import_staging(self, token: str) -> str:
        d = os.path.join(DB.root, "_import", token)
        os.makedirs(d, exist_ok=True)
        return d

    def api_transfer_import_upload(self, qs):
        """裸字节上传一个文件到暂存区（前端逐文件 POST，避免 multipart 解析）。"""
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        g = lambda k, d="": (qs.get(k) or [d])[0]
        token = re.sub(r"[^0-9a-f]", "", g("token"))[:32]
        if not token:
            return self.send_json({"error": "缺少 token"}, 400)
        rel = g("rel") or g("name") or "upload.bin"
        rel = rel.replace("\\", "/").lstrip("/")
        if ".." in rel.split("/"):
            return self.send_json({"error": "非法路径"}, 400)
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            # 0 字节的文件（录播姬偶发写入失败、或空占位）不该让整批上传中断：
            # 直接当「跳过」返回 200，前端继续传下一个。
            return self.send_json({"ok": True, "saved": rel, "bytes": 0,
                                   "skip": True, "reason": "空文件（0 字节）"})
        # 视频/字幕不导入（录播姬目录里动辄几个 GB）：前端已经筛过，
        # 这里兜一层，免得旧页面把整包视频传上来占盘。
        low = rel.lower()
        if low.endswith((".flv", ".mp4", ".ts", ".mkv", ".m4a", ".aac", ".ass", ".srt")):
            if n <= 8 << 20:            # 小文件把请求体读完，保持 keep-alive 连接干净
                left = n
                while left > 0:
                    chunk = self.rfile.read(min(262144, left))
                    if not chunk:
                        break
                    left -= len(chunk)
            else:                        # 大文件直接断开，别为了丢弃读几个 GB
                self.close_connection = True
            return self.send_json({"error": "视频/字幕不用导入（只认弹幕、数据文件与封面）",
                                   "skip": True}, 415)
        dest = os.path.join(self._import_staging(token), *rel.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        left = n
        with open(dest, "wb") as f:
            while left > 0:
                chunk = self.rfile.read(min(262144, left))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        return self.send_json({"ok": True, "saved": rel, "bytes": n - left})

    def _import_root(self, body: dict, token: str) -> tuple[str, str, str]:
        """确定要扫描的根目录。返回 (root, 说明, 临时解压目录)。

        上传的 zip 会被摊进 `_import/<token>/unzip`；本机路径模式下用户给的
        目录/文件绝不搬动，只有 zip 会解到 `_import/_x_<hash>/unzip` 这个缓存里。
        """
        import hashlib
        path = (body.get("path") or "").strip().strip('"')
        if not path:
            # 回放补档页的「一键导入」：只认本站生成的回放包，路径由服务端拼，
            # 前端最多塞个文件名进来 —— 不能让它借这个口子读任意文件。
            rp = str(body.get("replay") or "").strip()
            if rp:
                if not re.match(r"^replay_\d+_\d{8}-\d{6}\.zip$", rp):
                    return "", "回放包名不合法", ""
                p2 = os.path.join(REPLAY_OUT, rp)
                if not os.path.exists(p2):
                    return "", f"回放包已经不在磁盘上了：{rp}", ""
                path = p2
        if path and os.name == "nt":
            # 前端传过来的路径可能被浏览器改成正斜杠或双重分隔符（D://x//y），先归一
            path = re.sub(r"[\\/]+", r"\\", path)
        if path:
            if not os.path.isabs(path):
                return "", "路径要写绝对路径（比如 D:\\下载\\某场.zip）", ""
            if not os.path.exists(path):
                return "", f"路径不存在：{path}", ""
            work = os.path.join(DB.root, "_import",
                                "_x_" + hashlib.sha1(path.encode("utf-8")).hexdigest()[:10])
        else:
            if not token:
                return "", "没有待导入的文件", ""
            path = self._import_staging(token)
            if not os.path.exists(path):
                return "", "暂存区为空", ""
            work = path
        os.makedirs(work, exist_ok=True)
        root, tmp = import_pack.ensure_root(path, work)
        note = "压缩包已解开" if tmp else ("单文件" if os.path.isfile(root) else "目录")
        return root, note, (os.path.join(work, "unzip") if tmp else "")

    @staticmethod
    def _transfer_limit(body: dict, default: int = 100) -> int:
        """一次最多处理多少场（0 = 不限）。录播姬根目录动辄上千场，得有个闸。"""
        try:
            n = int(body.get("limit", default))
        except (TypeError, ValueError):
            n = default
        return 0 if n <= 0 else min(n, 2000)

    def api_transfer_import_probe(self):
        """只读探测：这一步绝不写 backup。"""
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        try:
            body = self._transfer_body()
        except Exception as e:
            return self.send_json({"error": f"请求体不是 JSON：{e}"}, 400)
        token = re.sub(r"[^0-9a-f]", "", str(body.get("token") or ""))[:32]
        root, note, _tmp = self._import_root(body, token)
        if not root:
            return self.send_json({"error": note}, 400)
        limit = self._transfer_limit(body)
        try:
            res = import_pack.probe(root, DB.con if DB.has_db else None, max_sessions=limit)
        except Exception as e:
            return self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)
        res["limit"] = limit
        res["note"] = note
        res["token"] = token
        return self.send_json(res)

    # ---------------------------------------------------------------- 两源对照
    # 用途：导入前把「库里这一场」和「要导入的 XML」逐条摆在一起看，确认配对对不对。
    # 只读，不写任何东西。
    def api_compare_recent(self):
        """最近改过的 30 场，给对照页当选择器。"""
        p = os.path.join(DB.root, "state.db")
        if not os.path.exists(p):
            return self.send_json({"items": []})
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            rows = con.execute(
                "SELECT live_id, channel_uid, title, folder, start_ts, updated_at "
                "FROM sessions WHERE folder IS NOT NULL AND folder <> '' "
                "ORDER BY updated_at DESC LIMIT 30").fetchall()
        finally:
            con.close()
        return self.send_json({"items": [
            {"live_id": r["live_id"], "uid": r["channel_uid"], "title": r["title"] or "",
             "folder": r["folder"], "start": r["start_ts"], "at": r["updated_at"]}
            for r in rows]})

    @staticmethod
    def _cmp_rows(rows: list[dict], cap: int = 6000) -> list[list]:
        out = []
        for r in rows[:cap]:
            out.append([int(r.get("ts") or 0), int(r.get("type") or 0),
                        int(r.get("uid") or 0), (r.get("uname") or "")[:48],
                        (r.get("message") or "")[:160],
                        int(r.get("count") or 1), round(float(r.get("price") or 0), 2),
                        (r.get("emoji") or "")[:300]])
        return out

    @staticmethod
    def _cmp_keys(rows, uid):
        """每行的配对键 + 可显示的表情信息。

        同一条表情在两份数据里可能一边是 `[图床URL]`、一边是 `[表情名]`，
        直接比 message 永远配不上（显示成「仅库里 + 仅 XML」两条）。
        这里先按表情目录把两边都折成图床 URL，再比；折算不出来的才用原文。
        返回 (keys, meta)，meta[i] = [名字, 图] 供页面画图。
        """
        msgs = [r[4] for r in rows]
        ems = [r[7] for r in rows]
        # 带上每行时间：主播换过表情包的话，老弹幕要按当时的图折算
        keys = emoji_map.canon_batch(msgs, ems, uid, [r[0] for r in rows])
        meta = {}
        for i, r in enumerate(rows):
            if r[1] != 0 or not keys[i].startswith(emoji_map.KEY_PREFIX):
                continue
            url = keys[i][len(emoji_map.KEY_PREFIX):]
            name = emoji_map.name_of(r[4] or "")
            if not name:
                # 裸名字（房间专属表情没有方括号）：折算成功的话也把名字带上，
                # 页面上才能显示「图 + [贴]」而不是只孤零零一张图。
                mm = (r[4] or "").strip()
                if mm and len(mm) <= emoji_map.BARE_MAX_LEN and not mm.startswith("["):
                    name = mm
            meta[i] = [name, url]
        return keys, meta

    @staticmethod
    def _cmp_missing_names(rows, uid) -> list[str]:
        """这一场里「有名字但目录查不到图」的表情（只认带方括号的，裸名字和普通弹幕分不开）。"""
        names = set()
        for r in rows:
            if r[1] != 0 or r[7]:
                continue
            nm = emoji_map.name_of(r[4] or "")
            if nm:
                names.add(nm)
        if not names:
            return []
        got = emoji_map.lookup(names, uid)
        return sorted(n for n in names if n not in got)

    def _refresh_room_emoji(self, uid) -> int:
        """对比时现场补抓这个直播间的表情面板（6 小时内只抓一次）。

        目录是离线构建的，新直播间/新装扮要等到下次 --rooms 才补得上。
        这里在对照时顺手抓一次：房间专属的按 uid 落库，其余（通用/充电/装扮）
        按全局落库 —— 和用户确认的口径一致（有方括号的是全局）。
        失败一律静默：对照不能因为抓不到表情就报错。
        """
        try:
            uid = int(uid or 0)
        except (TypeError, ValueError):
            return 0
        if uid <= 0:
            return 0
        if time.time() - emoji_map.room_meta(uid) < 6 * 3600:
            return 0
        rid = 0
        try:
            con = sqlite3.connect(f"file:{os.path.join(DB.root, 'state.db')}?mode=ro",
                                  uri=True, timeout=5)
            row = con.execute("SELECT room_id FROM channels WHERE uid=?", (uid,)).fetchone()
            con.close()
            rid = int(row[0] or 0) if row else 0
        except Exception:
            rid = 0
        if not rid:
            return 0
        try:
            import emoji_catalog as EC
            cli = _watch_bili()
            d = cli.get("https://api.live.bilibili.com/xlive/web-ucenter/v2/emoticon/"
                        f"GetEmoticons?platform=pc&room_id={rid}",
                        referer="https://live.bilibili.com/")
            if d.get("code") != 0:
                return 0
            names = EC._room_panel_names(uid, d.get("data") or {})
        except Exception:
            return 0
        if not names:
            return 0
        # 只补「还没有答案」的：房间专属的即使和通用同名也要记（同房间优先）；
        # 全局那部分已经查得到的就别重复写。
        have_g = emoji_map.lookup(list(names), 0)
        cur_room = (_emoji_catalog()["rooms"].get(str(uid)) or {})
        items, seen = [], set()
        for name, info in names.items():
            url = (info or {}).get("u") if isinstance(info, dict) else info
            rank = int((info or {}).get("r") or 0) if isinstance(info, dict) else 0
            if not name or not url or name in seen:
                continue
            seen.add(name)
            nu = emoji_map.norm_url(url)
            if rank == EC.RANK_ROOM:
                if emoji_map.norm_url(cur_room.get(name) or "") == nu:
                    continue          # 没变才跳过；换了图要记进历史
                items.append({"name": name, "url": url, "bracketed": False, "uid": uid})
            else:
                if emoji_map.norm_url(have_g.get(name) or "") == nu:
                    continue
                items.append({"name": name, "url": url, "bracketed": True, "uid": uid})
        if not items:
            emoji_map.mark_room(uid)        # 只占个时间戳，避免反复抓
            return 0
        res = emoji_map.learn_items(items, src="room-api")
        emoji_map.mark_room(uid)
        n = len(res.get("learned") or [])
        if n:
            # 面板这一下只是「发现变了」，确切几点换的还得看记录里的时间戳
            self._kick_emoji_sweep()
        return n

    @staticmethod
    def _cmp_pair(a_rows, b_rows, ka=None, kb=None, window_ms=5000, strict_ms=1500):
        """把 B 配到 A 上，返回 (配对列表, 已用 A, 已用 B)。规则与 merge_rows 一致：

        · 弹幕：ts + uid + 内容相等（内容按表情归一，表情名和图床 URL 视为同一条）；
        · 礼物/舰长/SC：同类型 + 同 uid + 同内容，±5 秒一对一；数量不同时只认 ±1.5 秒，
          否则视为两串独立的连击（宁可各记一条，也不张冠李戴）。
        """
        ka = ka if ka is not None else [r[4] for r in a_rows]
        kb = kb if kb is not None else [r[4] for r in b_rows]
        used_a, used_b, pairs = set(), set(), []
        idx = {}
        for i, a in enumerate(a_rows):
            if a[1] == 0:
                idx.setdefault((a[0], a[2], ka[i]), []).append(i)
        for j, b in enumerate(b_rows):
            if b[1] != 0:
                continue
            lst = idx.get((b[0], b[2], kb[j]))
            if lst:
                i = lst.pop(0)
                used_a.add(i); used_b.add(j); pairs.append([i, j, "same"])
        pool = {}
        for i, a in enumerate(a_rows):
            if a[1] in (1, 2, 3) and i not in used_a:
                pool.setdefault((a[1], a[2], a[4]), []).append([a[0], i, a[5], False])
        for j, b in enumerate(b_rows):
            if b[1] not in (1, 2, 3):
                continue
            cand = pool.get((b[1], b[2], b[4]))
            if not cand:
                continue
            best = None
            for item in cand:
                if item[3]:
                    continue
                d = abs(item[0] - b[0])
                lim = window_ms if item[2] == b[5] else strict_ms
                if d <= lim and (best is None or d < best[0]):
                    best = (d, item)
            if best:
                d, item = best
                item[3] = True
                used_a.add(item[1]); used_b.add(j)
                pairs.append([item[1], j, "same" if item[2] == b[5] else "max"])

        # 3) 匿名 ↔ 实名：同一句话在一边被打码（uid=0、`星***`）、另一边是实名。
        #    典型来源：当年导入的匿名数据集 + 后来补的实名数据，同一条事件两边各有一份。
        #    （不是 XML 把一条写成两行 —— 那是我 2026-12-09 的误判。）
        #    这里让对照页能看见「哪条匿名弹幕对应哪条实名」。
        MASK = re.compile(r"^(\S)\*{2,}$")

        def _masked(row):
            return (not row[2]) and bool(MASK.match((row[3] or "").strip()))

        def _head(row):
            m = MASK.match((row[3] or "").strip())
            return m.group(1) if m else (row[3] or "")[:1]

        # 注意：这里允许「多对一」——来源 B 可能把同一条事件写成实名 + 匿名两行，
        # 实名那行已经在上面配掉了，匿名这行要能指向**同一个** A 行，否则它就只剩「仅 XML」，
        # 看不出它其实是哪条实名弹幕的副本。A 行不标记为已用，只标记 B 行。
        pool_a = {}
        for i, a in enumerate(a_rows):
            pool_a.setdefault((a[1], _head(a), ka[i]), []).append([a[0], i, _masked(a)])
        for j, b in enumerate(b_rows):
            if j in used_b:
                continue
            cand = pool_a.get((b[1], _head(b), kb[j]))
            if not cand:
                continue
            b_masked = _masked(b)
            best = None
            for item in cand:
                if item[2] == b_masked:                 # 两边同为实名/同为打码 → 不算匿名副本
                    continue
                d = abs(item[0] - b[0])
                if d <= window_ms and (best is None or d < best[0]):
                    best = (d, item)
            if best:
                d, item = best
                used_b.add(j)
                # A 行也记进 used_a：它已经在「匿名副本」这行里出现过了，
                # 不该再作为「仅库里」重复列一次（截图里那种同一个名字出现两行）。
                # pool_a 不检查 used_a，所以多条匿名行仍然可以指向同一条实名。
                used_a.add(item[1])
                pairs.append([item[1], j, "mask"])
        return pairs, used_a, used_b

    def api_compare_run(self):
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        try:
            body = self._transfer_body()
        except Exception as e:
            return self.send_json({"error": f"请求体不是 JSON：{e}"}, 400)
        token = re.sub(r"[^0-9a-f]", "", str(body.get("token") or ""))[:32]
        live_id = str(body.get("live_id") or "").strip()
        if not live_id:
            return self.send_json({"error": "缺少 live_id"}, 400)
        root, note, _tmp = self._import_root(body, token)
        if not root:
            return self.send_json({"error": note or "没有找到上传的数据"}, 400)
        sp = os.path.join(DB.root, "state.db")
        con = sqlite3.connect(f"file:{sp}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            row = con.execute(
                "SELECT channel_uid, folder, title, start_ts FROM sessions WHERE live_id=?",
                (live_id,)).fetchone()
        finally:
            con.close()
        if row is None:
            # 从导入页跳过来时，XML 的 live_id 可能还没进库（这场是「新建」）：
            # 用主播 + 开播时间兜一层，找库里已有的那一场。
            try:
                cu, st0 = int(body.get("uid") or 0), int(body.get("start") or 0)
            except (TypeError, ValueError):
                cu, st0 = 0, 0
            if cu and st0:
                con = sqlite3.connect(f"file:{sp}?mode=ro", uri=True)
                con.row_factory = sqlite3.Row
                try:
                    row = con.execute(
                        "SELECT channel_uid, folder, title, start_ts FROM sessions "
                        "WHERE channel_uid=? AND abs(coalesce(start_ts,0)-?)<=600000 "
                        "ORDER BY abs(coalesce(start_ts,0)-?) LIMIT 1", (cu, st0, st0)).fetchone()
                finally:
                    con.close()
        if row is None:
            return self.send_json({"error": "库里没有这场（可能还没导入）"}, 404)
        uid, folder = int(row["channel_uid"]), row["folder"] or ""
        a_path = os.path.join(DB.root, str(uid), folder)
        a_rows = import_pack._read_existing(a_path)
        try:
            units = import_pack.scan(root, max_sessions=max(1, int(body.get("limit") or 60)))
        except Exception as e:
            return self.send_json({"error": f"读不到上传目录：{e}"}, 500)
        best, best_d, errs = None, None, []
        for u in units:
            try:
                got = import_pack.read_unit(u, None)
            except Exception as e:
                errs.append(f"{type(e).__name__}: {e}")
                continue
            s = got.get("sess") or {}
            if not got.get("recs"):
                errs.extend(got.get("warn") or ["没有解析出事件"])
                continue
            d = abs(int(s.get("start_ts") or 0) - int(row["start_ts"] or 0))
            if best_d is None or d < best_d:
                best, best_d = got, d
        if best is None:
            return self.send_json({"error": "上传目录里没有能解析的场次"
                                   + ("：" + "；".join(errs[:2]) if errs else ""),
                                   "debug": {"root": root, "units": len(units),
                                             "note": note}}, 400)
        b_rows = best["recs"]
        shift = import_pack.detect_ts_offset(a_rows, b_rows)
        if shift:
            b_rows = [dict(r, ts=int(r["ts"]) + shift) for r in b_rows]
        A = self._cmp_rows(a_rows)
        B = self._cmp_rows(b_rows)
        # 表情：库里一侧往往只有 `[图床URL]`、XML 一侧只有 `[表情名]`。
        # 先看这场有没有目录里查不到的表情，有就现场抓一次该直播间的面板；
        # 再把两边都折成「图床 URL」这个共同键，才能配成同一条。
        miss = self._cmp_missing_names(A + B, uid)
        fetched = self._refresh_room_emoji(uid) if miss else 0
        ka, ma = self._cmp_keys(A, uid)
        kb, mb = self._cmp_keys(B, uid)
        pairs, used_a, used_b = self._cmp_pair(A, B, ka, kb)
        return self.send_json({
            "live_id": live_id, "folder": folder, "title": row["title"] or "",
            "channel": "",
            "offset_ms": shift,
            "a_count": len(a_rows), "b_count": len(b_rows),
            "a": A, "b": B,
            "pairs": pairs,
            "only_a": [i for i in range(len(A)) if i not in used_a],
            "only_b": [j for j in range(len(B)) if j not in used_b],
            "a_emoji": ma, "b_emoji": mb,
            "emoji_uid": uid, "emoji_fetched": fetched,
            "emoji_missing": miss[:20],
            "b_src": best.get("src"), "note": note,
        })

    # ---------------------------------------------------------------- 编辑场次信息
    def api_live_meta_update(self, live_id: str):
        """改一场的元信息（标题 / 起止时间 / 封面地址），**真落盘**。

        页面上看到的标题来自 `state.db.sessions`，索引里的场次表来自
        `场次信息.json`（`build_index.session_row` 只认它），parquet 里还冗余存了一份。
        所以这里三处一起写 + 重建索引；只改一处就会出现「刷新又变回去」
        （之前那种墓碑机制就是只改一层，用户明确不要）。
        """
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        try:
            body = self._transfer_body()
        except Exception as e:
            return self.send_json({"error": f"请求体不是 JSON：{e}"}, 400)
        sess = DB.find_session(live_id)
        if not sess:
            return self.send_json({"error": "没有这场直播"}, 404)
        if (sess.get("status") or "") == "recording":
            return self.send_json(
                {"error": "这一场还在录，等结束后再改（免得和录制端抢写）"}, 409)
        folder = os.path.join(DB.channel_dir(sess["channel_uid"]), sess.get("folder") or "")
        if not sess.get("folder") or not os.path.isdir(folder):
            return self.send_json({"error": "这一场的目录不在磁盘上"}, 404)

        # 只允许改这四项。弹幕数/收益是统计值，手改会和 events 对不上。
        upd: dict = {}
        if "title" in body:
            t = str(body.get("title") or "").strip()
            if len(t) > 200:
                return self.send_json({"error": "标题最多 200 字"}, 400)
            upd["title"] = t
        for k in ("start_ts", "stop_ts"):
            if k in body:
                try:
                    v = int(body.get(k) or 0)
                except (TypeError, ValueError):
                    return self.send_json({"error": f"{k} 不是整数毫秒"}, 400)
                if v and not (10 ** 12 < v < 3 * 10 ** 12):
                    return self.send_json({"error": "时间戳看起来不是毫秒"}, 400)
                if v < 0:
                    return self.send_json({"error": "时间不能为负"}, 400)
                upd[k] = v
        if "cover_url" in body:
            u = str(body.get("cover_url") or "").strip()
            if u and not re.match(r"^https?://", u):
                return self.send_json({"error": "封面地址要以 http(s):// 开头"}, 400)
            upd["cover_url"] = u
        if not upd:
            return self.send_json({"error": "没有要改的字段"}, 400)

        start = upd.get("start_ts", int(sess.get("start_ts") or 0))
        stop = upd.get("stop_ts", int(sess.get("stop_ts") or 0))
        if start and stop and stop < start:
            return self.send_json({"error": "结束时间不能早于开始时间"}, 400)

        # 目录名 = 「YYYY-MM-DD HH-MM-SS 标题」，时间部分就是开播时间（docs/05 §1：
        # 改了开播时间必须改目录名，否则 folder 列和磁盘对不上，导入/导出按目录名
        # 推时间也会错）。只改标题不动目录名 —— 路径已经写进 sessions.folder 和
        # 导出清单，改标题跟着改路径会让用户熟悉的目录突然变样。
        folder_moved, move_note = "", ""
        old_start = int(sess.get("start_ts") or 0)
        if "start_ts" in upd and start and start != old_start:
            base = time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(start / 1000))
            new_name = f"{base} {import_pack._safe_name(upd.get('title', sess.get('title') or ''))}"
            new_path = os.path.join(os.path.dirname(folder), new_name)
            if os.path.abspath(new_path) != os.path.abspath(folder):
                if os.path.exists(new_path):
                    move_note = "目标目录已存在，未改名"
                else:
                    try:
                        os.rename(folder, new_path)
                        folder, folder_moved = new_path, new_name
                    except OSError as e:
                        move_note = f"目录改名失败（{e}）"

        # 1) 场次信息.json —— 索引的场次行只认这一份
        mp = os.path.join(folder, "场次信息.json")
        try:
            with open(mp, encoding="utf-8") as f:
                meta = json.load(f)
        except Exception:
            meta = {}
        live = meta.setdefault("live", {})
        live.setdefault("liveId", sess["live_id"])
        if "title" in upd:
            live["title"] = upd["title"]
        if "start_ts" in upd:
            live["startDate"] = upd["start_ts"]
        if "stop_ts" in upd:
            live["stopDate"] = upd["stop_ts"]
        if "cover_url" in upd:
            live["coverUrl"] = upd["cover_url"]
        meta["editedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        try:
            tmp = mp + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
            os.replace(tmp, mp)
        except Exception as e:
            return self.send_json({"error": f"场次信息.json 写入失败：{e}"}, 500)

        # 2) events.parquet 的元信息列（冗余那一份）
        pq_note = _patch_parquet_meta(os.path.join(folder, "events.parquet"), upd)

        # 3) state.db —— 场次页/列表/排序都读它
        sp = os.path.join(DB.root, "state.db")
        try:
            con = sqlite3.connect(sp, timeout=20)
            try:
                con.execute(
                    "UPDATE sessions SET title=?, start_ts=?, stop_ts=?, cover_url=?, "
                    "folder=?, updated_at=? WHERE live_id=?",
                    (live.get("title") or "", int(live.get("startDate") or 0),
                     int(live.get("stopDate") or 0), live.get("coverUrl") or "",
                     os.path.basename(folder),
                     time.strftime("%Y-%m-%dT%H:%M:%S"), sess["live_id"]))
                con.commit()
            finally:
                con.close()
        except Exception as e:
            return self.send_json({"error": f"state.db 更新失败：{e}"}, 500)

        # 4) 重索引（场次表 + 该场 events 分区）；后台跑，不阻塞响应
        indexed = False
        try:
            import_pack._queue_reindex(DB.root, [sess["live_id"]])
            kwargs = {"cwd": HERE}
            if os.name == "nt":
                kwargs["creationflags"] = 0x08000000
            subprocess.Popen([sys.executable, "-u",
                              os.path.join(HERE, "build_index.py"),
                              "--incremental", "--root", DB.root], **kwargs)
            indexed = True
        except Exception as e:
            note = f"索引未触发：{e}"
        else:
            note = "已写入并开始重建索引"

        DB.drop_live_cache(sess["live_id"])
        if folder_moved:
            note = f"目录已改名「{folder_moved}」· " + note
        elif move_note:
            note = move_note + " · " + note

        return self.send_json({
            "ok": True, "live_id": sess["live_id"],
            "folder": os.path.basename(folder),
            "folder_moved": folder_moved, "folder_note": move_note,
            "title": live.get("title") or "", "start_ts": int(live.get("startDate") or 0),
            "stop_ts": int(live.get("stopDate") or 0),
            "cover_url": live.get("coverUrl") or "",
            "indexed": indexed, "parquet": pq_note, "note": note,
        })

    # ---- 场次合并 / 切分（网页按钮，真落盘）
    def api_sessions_merge(self):
        """把同一主播的几场合成一场。

        场景：同一场被断流切成几段、历史上留下的空壳/重复场次。
        基准场（`target`，默认最早开播的那场）保留 live_id 和目录；其余目录整场
        移到 `data/_backups/web_merge_<时间>/` 并删掉 sessions 行。

        `dry_run=true` 只算不写：给前端一份「合并后多少条、去重多少、时间范围」，
        确认了再执行（docs/05 §5：先探测后落盘）。
        """
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        try:
            body = self._transfer_body()
        except Exception as e:
            return self.send_json({"error": f"请求体不是 JSON：{e}"}, 400)
        ids = [str(x) for x in (body.get("live_ids") or []) if x]
        ids = list(dict.fromkeys(ids))
        dry = bool(body.get("dry_run"))
        if len(ids) < 2:
            return self.send_json({"error": "至少选两场"}, 400)

        sess = []
        for lid in ids:
            s = DB.find_session(lid)
            if not s:
                return self.send_json({"error": f"没有这场：{lid}"}, 404)
            sess.append(s)
        uid = int(sess[0]["channel_uid"])
        if any(int(x["channel_uid"]) != uid for x in sess):
            return self.send_json({"error": "只能合并同一个主播的场次"}, 400)
        if any((x.get("status") or "") == "recording" for x in sess):
            return self.send_json({"error": "有场次还在录，等结束后再合并"}, 409)

        sess.sort(key=lambda x: int(x.get("start_ts") or 0))
        tgt_id = str(body.get("target") or "")
        tgt = next((x for x in sess if x["live_id"] == tgt_id), None) if tgt_id else sess[0]
        if tgt is None:
            return self.send_json({"error": "指定的基准场不在所选里"}, 400)

        folders, detail = {}, []
        for x in sess:
            d = _sess_dir(x)
            if not x.get("folder") or not os.path.isdir(d):
                return self.send_json({"error": f"目录不在磁盘上：{x.get('folder') or '(空)'}"},
                                      404)
            rows = import_pack._read_existing(d)
            if not rows and int(x.get("records") or 0) > 0:
                return self.send_json(
                    {"error": f"这一场读出 0 条（库里写的是 {x['records']} 条），"
                              f"先别合并：{x.get('folder')}"}, 500)
            folders[x["live_id"]] = d
            detail.append({"live_id": x["live_id"], "title": x.get("title") or "",
                           "folder": x.get("folder") or "",
                           "start_ts": int(x.get("start_ts") or 0),
                           "stop_ts": int(x.get("stop_ts") or 0),
                           "records": len(rows)})
        if sum(d["records"] for d in detail) == 0:
            return self.send_json({"error": "所选场次都没有事件，没什么可合并的"}, 400)

        acc: list[dict] = []
        for x in sess:
            acc, _n = import_pack.merge_rows(acc, import_pack._read_existing(folders[x["live_id"]]),
                                             uid)
        acc.sort(key=lambda r: int(r.get("ts") or 0))
        st = _rows_stats(acc)
        start = int(sess[0].get("start_ts") or st["first"])
        stop = max([int(x.get("stop_ts") or 0) for x in sess] + [st["last"]])
        before = sum(d["records"] for d in detail)

        others = [x for x in sess if x["live_id"] != tgt["live_id"]]
        prev = {
            "ok": True, "dry_run": True, "channel_uid": uid,
            "target": {"live_id": tgt["live_id"], "title": tgt.get("title") or "",
                       "folder": tgt.get("folder") or ""},
            "sessions": detail,
            "records_before": before, "records_after": len(acc),
            "deduped": before - len(acc),
            "start_ts": start, "stop_ts": stop,
            "danmakus": st["danmaku"], "income": st["paid"],
            "archive": [x.get("folder") or "" for x in others],
        }
        if dry:
            return self.send_json(prev)

        import archive_recorder as AR
        stamp = time.strftime("%Y%m%d_%H%M%S")
        save = os.path.join(DB.root, "_backups", f"web_merge_{stamp}", str(uid))
        os.makedirs(save, exist_ok=True)
        for x in sess:                       # 改写前整目录留底（含基准场）
            src = folders[x["live_id"]]
            dst = os.path.join(save, os.path.basename(src))
            n = 2
            while os.path.exists(dst):
                dst = os.path.join(save, f"{os.path.basename(src)} ({n})")
                n += 1
            try:
                shutil.copytree(src, dst)
            except Exception as e:
                return self.send_json({"error": f"备份失败（{os.path.basename(src)}）：{e}"}, 500)

        # 基准场目录名里的时间要和开播时间一致（docs/05 §1）；改名失败就保留原名
        folder = folders[tgt["live_id"]]
        moved = ""
        if start != int(tgt.get("start_ts") or 0):
            base = time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(start / 1000))
            want = f"{base} {import_pack._safe_name(tgt.get('title') or '')}"
            newp = os.path.join(os.path.dirname(folder), want)
            if os.path.abspath(newp) != os.path.abspath(folder) and not os.path.exists(newp):
                try:
                    os.rename(folder, newp)
                    folder, moved = newp, want
                except OSError:
                    pass

        watch = sum(int(x.get("watch_count") or 0) for x in sess)
        maxon = max([int(x.get("max_online") or 0) for x in sess] + [0])
        ok, msg = AR.write_new_format(
            folder, acc, live_key=tgt["live_key"], live_id=tgt["live_id"],
            channel_uid=uid, channel_name=tgt.get("channel_name") or "",
            title=tgt.get("title") or "", start_ts=start, stop_ts=stop,
            total_income=st["paid"], cover_url=tgt.get("cover_url") or "",
            watch_count=watch, max_online=maxon)
        if not ok:
            return self.send_json({"error": f"写盘失败：{msg}（原目录已备份到 {save}）"}, 500)

        _write_session_meta(folder, {}, {
            "liveId": tgt["live_id"], "title": tgt.get("title") or "",
            "startDate": start, "stopDate": stop,
            "danmakusCount": st["danmaku"], "totalIncome": st["paid"],
        }, st, {"mergedFrom": [x.get("folder") or "" for x in others]})
        if moved:
            prev["folder_moved"] = moved

        sp = os.path.join(DB.root, "state.db")
        con = sqlite3.connect(sp, timeout=30)
        try:
            con.execute(
                "UPDATE sessions SET start_ts=?, stop_ts=?, records=?, danmakus=?, "
                "total_income=?, watch_count=?, max_online=?, folder=?, status='done', "
                "updated_at=? WHERE live_id=?",
                (start, stop, len(acc), st["danmaku"], st["paid"], watch, maxon,
                 os.path.basename(folder), time.strftime("%Y-%m-%dT%H:%M:%S"),
                 tgt["live_id"]))
            gone_keys = []
            for x in others:
                gone_keys.append(int(x["live_key"]))
                con.execute("DELETE FROM sessions WHERE live_id=?", (x["live_id"],))
            con.execute("UPDATE channels SET total_lives=(SELECT count(*) FROM sessions "
                        "WHERE channel_uid=? AND status='done') WHERE uid=?", (uid, uid))
            con.commit()
        except Exception as e:
            con.close()
            return self.send_json({"error": f"state.db 更新失败：{e}（原目录已备份到 {save}）"}, 500)
        con.close()

        # 其余目录整场移走（数据在备份里，随时能搬回来）
        for x in others:
            src = folders[x["live_id"]]
            try:
                shutil.move(src, os.path.join(save, os.path.basename(src)))
            except Exception:
                pass

        years = {time.strftime("%Y", time.localtime(int(x.get("start_ts") or 0) / 1000))
                 for x in others if x.get("start_ts")}
        note = _index_forget(gone_keys, uid, years)
        import_pack._queue_reindex(DB.root, [tgt["live_id"]])
        indexed = _kick_incremental_index()
        DB.drop_live_cache()          # 合并改了多场的记录，缓存整份作废
        prev.update({"ok": True, "dry_run": False, "folder": os.path.basename(folder),
                     "removed": [x["live_id"] for x in others],
                     "backup": save, "indexed": indexed, "index_note": note})
        return self.send_json(prev)

    def api_live_split_points(self, live_id: str):
        """这一场可以切在哪里：按「互动间隔」给出几个候选断点。

        跨天没关的会话里，真正的场次边界是「几个小时没有互动」，不是文件时间。
        这里只给候选，切不切由人决定。
        """
        sess = DB.find_session(live_id)
        if not sess:
            return self.send_json({"error": "没有这场直播"}, 404)
        folder = _sess_dir(sess)
        if not os.path.isdir(folder):
            return self.send_json({"error": "目录不在磁盘上"}, 404)
        rows = import_pack._read_existing(folder)
        rows.sort(key=lambda r: int(r.get("ts") or 0))
        if len(rows) < 2:
            return self.send_json({"ok": True, "total": len(rows), "points": []})
        pts = []
        for a, b in zip(rows, rows[1:]):
            gap = int(b.get("ts") or 0) - int(a.get("ts") or 0)
            if gap >= 20 * 60 * 1000:
                pts.append({"at_ts": int(b["ts"]), "gap_ms": gap,
                            "before": int(a["ts"])})
        pts.sort(key=lambda x: -x["gap_ms"])
        for i, pt in enumerate(pts[:8]):
            pt["before_n"] = sum(1 for r in rows if int(r.get("ts") or 0) < pt["at_ts"])
            pt["after_n"] = len(rows) - pt["before_n"]
        return self.send_json({"ok": True, "total": len(rows),
                               "start_ts": int(sess.get("start_ts") or 0),
                               "stop_ts": int(sess.get("stop_ts") or 0),
                               "points": pts[:8]})

    def api_live_shift(self, live_id: str):
        """整场时间偏移：所有事件的 ts 连同场次起止时间一起挪 N 秒（可负）。

        场景：回放只能给到「19点场」这种小时信息，导进来整场偏了近 1 小时；
        查到真实开播时间后，把这一场整体挪过去 —— **弹幕之间的相对间隔不变**，
        所以挪完仍是一场完整、顺序正确的数据。

        `dry_run=true` 只回报「挪前 / 挪后」的条数与时间范围，不写任何东西。
        """
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        try:
            body = self._transfer_body()
        except Exception as e:
            return self.send_json({"error": f"请求体不是 JSON：{e}"}, 400)
        try:
            seconds = int(body.get("seconds") or 0)
        except (TypeError, ValueError):
            return self.send_json({"error": "seconds 必须是整数"}, 400)
        if not seconds:
            return self.send_json({"error": "偏移量不能是 0"}, 400)
        if abs(seconds) > 12 * 3600:
            return self.send_json({"error": "偏移量最大 12 小时（再大就不是同一场了）"}, 400)
        move_start = body.get("move_start", True) is not False
        dry = bool(body.get("dry_run"))

        sess = DB.find_session(live_id)
        if not sess:
            return self.send_json({"error": "没有这场直播"}, 404)
        if (sess.get("status") or "") in ("recording", "live"):
            return self.send_json(
                {"error": "这一场还在录，等结束后再挪（免得和录制端抢写）"}, 409)
        if not sess.get("folder"):
            return self.send_json({"error": "这场没有目录，没有可挪的数据"}, 404)
        folder = os.path.join(DB.channel_dir(sess["channel_uid"]), sess["folder"])
        if not os.path.isdir(folder):
            return self.send_json({"error": "这一场的目录不在磁盘上"}, 404)

        RI = self._replay()
        rows = RI.read_folder_rows(folder)
        if not rows:
            return self.send_json(
                {"error": "这一场的目录里没有 records.extra（只剩封面/场次信息），没有可挪的弹幕"}, 400)

        delta = seconds * 1000
        tss = [int(r.get("ts") or 0) for r in rows if int(r.get("ts") or 0) > 0]
        if not tss:
            return self.send_json({"error": "这一场的记录里没有有效时间戳"}, 400)
        first, last = min(tss), max(tss)
        old_start, old_stop = int(sess.get("start_ts") or 0), int(sess.get("stop_ts") or 0)
        new_start = (old_start + delta) if (move_start and old_start) else old_start
        new_stop = (old_stop + delta) if (move_start and old_stop) else old_stop
        if first + delta <= 0 or new_start < 0:
            return self.send_json({"error": "挪完会跑到 1970 年之前，偏移量反了吧"}, 400)

        fmt = lambda ms: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ms / 1000)) if ms else ""
        preview = {"rows": len(rows), "seconds": seconds,
                   "first": {"before": first, "after": first + delta},
                   "last": {"before": last, "after": last + delta},
                   "start": {"before": old_start, "after": new_start},
                   "stop": {"before": old_stop, "after": new_stop},
                   "text": (f"{len(rows)} 条：{fmt(first)} → {fmt(first + delta)}"
                            + (f"；开播 {fmt(old_start)} → {fmt(new_start)}" if move_start else ""))}
        if dry:
            return self.send_json({"ok": True, "dry_run": True, **preview})

        # 1) 记录本体：ts 整体挪，元信息换新的起止时间（records.extra.jsonl.gz + events.parquet）
        paid = round(sum(float(r.get("price") or 0) for r in rows
                         if int(r.get("type") or 0) in (1, 2, 3)), 2)
        for r in rows:
            r["ts"] = int(r.get("ts") or 0) + delta
        try:
            import archive_recorder as AR   # noqa: PLC0415
            okk, info = AR.write_new_format(
                folder, rows, live_key=sess.get("live_key") or 0,
                live_id=sess["live_id"], channel_uid=int(sess["channel_uid"]),
                channel_name=sess.get("channel_name") or "", title=sess.get("title") or "",
                start_ts=new_start, stop_ts=new_stop,
                total_income=paid or float(sess.get("total_income") or 0),
                cover_url=sess.get("cover_url") or "")
        except Exception as e:
            return self.send_json({"ok": False, "error": f"写记录失败：{e}"}, 500)
        if not okk:
            return self.send_json({"ok": False, "error": f"写记录失败：{info}"}, 500)

        # 2) 场次信息.json（索引的场次行只认它）
        mp = os.path.join(folder, import_pack.META_NAME)
        try:
            with open(mp, encoding="utf-8") as f:
                meta = json.load(f)
        except Exception:
            meta = {}
        live = meta.setdefault("live", {})
        live.setdefault("liveId", sess["live_id"])
        if move_start and old_start:
            live["startDate"] = new_start
        if move_start and old_stop:
            live["stopDate"] = new_stop
        meta["shiftedBy"] = int(meta.get("shiftedBy") or 0) + abs(seconds) * (1 if seconds > 0 else -1)
        meta["shiftedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        try:
            tmp = mp + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
            os.replace(tmp, mp)
        except Exception as e:
            return self.send_json({"ok": False, "error": f"场次信息.json 写入失败：{e}"}, 500)

        # 3) 目录名里的时间跟着改（docs/05 §1：改了开播时间必须改目录名）
        folder_moved, move_note = "", ""
        if move_start and new_start and new_start != old_start:
            base = time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(new_start / 1000))
            new_name = f"{base} {import_pack._safe_name(sess.get('title') or '')}"
            new_path = os.path.join(os.path.dirname(folder), new_name)
            if os.path.abspath(new_path) != os.path.abspath(folder):
                if os.path.exists(new_path):
                    move_note = "目标目录已存在，未改名"
                else:
                    try:
                        os.rename(folder, new_path)
                        folder, folder_moved = new_path, new_name
                    except OSError as e:
                        move_note = f"目录改名失败（{e}）"

        # 4) state.db
        try:
            con = sqlite3.connect(os.path.join(DB.root, "state.db"), timeout=20)
            try:
                con.execute(
                    "UPDATE sessions SET start_ts=?, stop_ts=?, folder=?, updated_at=? "
                    "WHERE live_id=?",
                    (new_start, new_stop, os.path.basename(folder),
                     time.strftime("%Y-%m-%dT%H:%M:%S"), sess["live_id"]))
                con.commit()
            finally:
                con.close()
        except Exception as e:
            return self.send_json({"ok": False, "error": f"state.db 更新失败：{e}"}, 500)

        # 5) 索引：这一场的时段变了，剔掉旧分区再重建
        try:
            import_pack._queue_reindex(DB.root, [sess["live_id"]])
            kwargs = {"cwd": HERE}
            if os.name == "nt":
                kwargs["creationflags"] = 0x08000000
            subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "build_index.py"),
                              "--incremental", "--root", DB.root], **kwargs)
            indexed = True
        except Exception as e:
            indexed, move_note = False, (move_note + f" 索引未触发：{e}").strip()

        # 关键：接口一直按 live_id 缓存整场记录，不清的话页面上弹幕时间不会变
        DB.drop_live_cache(sess["live_id"])
        # 把「弹幕时间确实变了」写进提示里：以前只报「挪了几条」，
        # 页面上又因为缓存没刷新，看着像只改了开播时间（2026-12-11）。
        note = (f"整场{'后' if seconds > 0 else '前'}挪 {abs(seconds)} 秒，{len(rows)} 条"
                f"；弹幕时间 {fmt(first)} → {fmt(first + delta)}")
        if folder_moved:
            note += f"；目录已改名「{folder_moved}」"
        elif move_note:
            note += f"；{move_note}"
        return self.send_json({"ok": True, **preview, "folder": os.path.basename(folder),
                               "folder_moved": folder_moved, "indexed": indexed, "note": note})

    def api_live_delete(self, live_id: str):
        """删掉一整场：目录移进 `data/_backups/`，state.db / 录制库 / 索引里移除。

        **不真删文件** —— 和「删除主播」一个口径：随时能把目录搬回来。
        顺序也是「先删库和索引、最后移目录」，中途失败目录还在，可以直接重试。
        """
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        body = self._read_json_body()
        sess = DB.find_session(live_id)
        if not sess:
            return self.send_json({"error": "没有这场直播"}, 404)
        # 二次确认：必须把 live_id 原样打进来，避免手滑点掉整场
        if str(body.get("confirm") or "").strip() != str(sess["live_id"]):
            return self.send_json({"ok": False,
                                   "error": "确认字符串不对：要把这场 live_id 原样填进去"}, 400)

        uid = int(sess["channel_uid"] or 0)
        key = int(sess["live_key"] or 0)

        # 正在录这场？先让录制端停，等它真的停下来再删（抢写锁会把录制库锁死）
        try:
            rec = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=10)
            n_live = rec.execute(
                "SELECT count(*) FROM sessions WHERE live_key=? AND status='recording'",
                (key,)).fetchone()[0]
            rec.close()
        except Exception:
            n_live = 0
        if n_live:
            try:
                stop_path = os.path.join(REC_BASE, "data", "stop_rooms.jsonl")
                os.makedirs(os.path.dirname(stop_path), exist_ok=True)
                with open(stop_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"uid": uid, "room_id": int(sess.get("room_id") or 0),
                                        "at": int(time.time())}, ensure_ascii=False) + "\n")
            except Exception:
                pass
            return self.send_json({"ok": False, "pending_stop": 1,
                                   "error": "这场还在录，已经发了停止指令。等 30 秒左右确认停了，再删一次。"},
                                  409)

        ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_root = os.path.join(DB.root, "_backups", f"session_delete_{ts_tag}", str(uid))

        # 1) state.db：删场次行，主播场次数重算
        con = sqlite3.connect(DB.db_path, timeout=30)
        try:
            con.execute("PRAGMA busy_timeout=30000")
            gone_st = con.execute("DELETE FROM sessions WHERE live_id=?",
                                  (sess["live_id"],)).rowcount
            con.execute("UPDATE channels SET total_lives=(SELECT count(*) FROM sessions "
                        "WHERE channel_uid=? AND status='done') WHERE uid=?", (uid, uid))
            con.commit()
        except Exception as e:
            con.close()
            return self.send_json({"ok": False, "error": f"state.db 更新失败：{e}"}, 500)
        con.close()

        # 2) 录制库：这一场的会话与事件也清掉（否则页面「录制」里还挂着）
        rec_removed = 0
        try:
            con = sqlite3.connect(f"file:{REC_DB}?mode=rw", uri=True, timeout=15)
            rec_removed += con.execute("DELETE FROM events WHERE live_key=?", (key,)).rowcount
            rec_removed += con.execute("DELETE FROM sessions WHERE live_key=?", (key,)).rowcount
            con.commit()
            con.close()
        except Exception:
            pass

        # 3) 索引：场次表 + 事件分区各剔掉这一场
        yr = time.strftime("%Y", time.localtime(int(sess.get("start_ts") or 0) / 1000))
        note = _index_forget([key], uid, {yr})

        # 4) 最后才移目录：前面失败目录还在，能原样重试
        moved = ""
        folder = os.path.join(DB.root, str(uid), str(sess.get("folder") or ""))
        if sess.get("folder") and os.path.isdir(folder):
            try:
                os.makedirs(backup_root, exist_ok=True)
                dst = os.path.join(backup_root, os.path.basename(folder))
                n = 2
                while os.path.exists(dst):
                    dst = os.path.join(backup_root, f"{os.path.basename(folder)} ({n})")
                    n += 1
                shutil.move(folder, dst)
                moved = dst
            except Exception as e:
                return self.send_json({"ok": False, "moved": "",
                                       "error": f"库已删，但目录移动失败：{e}。"
                                                f"目录还在 {folder}，可以手动搬走。"}, 500)

        DB.drop_live_cache(sess["live_id"])
        indexed = _kick_incremental_index()
        return self.send_json({
            "ok": True, "live_id": sess["live_id"], "uid": uid,
            "title": sess.get("title") or "", "danmakus": int(sess.get("danmakus") or 0),
            "sessions_removed": gone_st, "recorder_removed": rec_removed,
            "moved_dir": moved, "backup_root": backup_root,
            "index_note": note, "indexing": indexed,
            "note": "已删除；目录备份在 " + (moved or backup_root) + "，需要的话搬回来就能恢复",
        })

    def api_live_split(self, live_id: str):
        """在某个时刻把一场切成两场：前半留在原场次，后半新建目录 + 新 live_id。

        数据一条不丢（前后两半条数相加 == 原来的条数），两边都重建索引。
        """
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        try:
            body = self._transfer_body()
        except Exception as e:
            return self.send_json({"error": f"请求体不是 JSON：{e}"}, 400)
        try:
            at = int(body.get("at_ts") or 0)
        except (TypeError, ValueError):
            return self.send_json({"error": "at_ts 不是整数毫秒"}, 400)
        dry = bool(body.get("dry_run"))
        sess = DB.find_session(live_id)
        if not sess:
            return self.send_json({"error": "没有这场直播"}, 404)
        if (sess.get("status") or "") == "recording":
            return self.send_json({"error": "这一场还在录，等结束后再切"}, 409)
        folder = _sess_dir(sess)
        if not os.path.isdir(folder):
            return self.send_json({"error": "目录不在磁盘上"}, 404)
        rows = import_pack._read_existing(folder)
        if not rows:
            return self.send_json({"error": "这一场没有事件，切不了"}, 400)
        rows.sort(key=lambda r: int(r.get("ts") or 0))
        head = [r for r in rows if int(r.get("ts") or 0) < at]
        tail = [r for r in rows if int(r.get("ts") or 0) >= at]
        if not head or not tail:
            return self.send_json({"error": "这个时间点一边是空的，切不开（要落在两条事件之间）"}, 400)

        uid = int(sess["channel_uid"])
        hs, ts_ = _rows_stats(head), _rows_stats(tail)
        h_start = int(sess.get("start_ts") or hs["first"])
        h_stop = hs["last"]
        t_start, t_stop = ts_["first"], max(int(sess.get("stop_ts") or 0), ts_["last"])
        title = str(body.get("title") or sess.get("title") or "")
        base_lid = sess["live_id"]
        new_lid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"split:{base_lid}:{t_start}"))
        if DB.find_session(new_lid):
            new_lid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"split:{base_lid}:{t_start}:b"))
        base_name = time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(t_start / 1000))
        new_name = f"{base_name} {import_pack._safe_name(title)}"
        cand, n = new_name, 2
        while os.path.exists(os.path.join(os.path.dirname(folder), cand)):
            cand = f"{new_name} ({n})"
            n += 1
        new_name = cand

        prev = {
            "ok": True, "dry_run": True, "live_id": base_lid,
            "head": {"start_ts": h_start, "stop_ts": h_stop, "records": len(head),
                     "danmakus": hs["danmaku"], "income": hs["paid"]},
            "tail": {"live_id": new_lid, "folder": new_name,
                     "start_ts": t_start, "stop_ts": t_stop, "records": len(tail),
                     "danmakus": ts_["danmaku"], "income": ts_["paid"]},
            "records_total": len(rows),
        }
        if dry:
            return self.send_json(prev)

        import archive_recorder as AR
        stamp = time.strftime("%Y%m%d_%H%M%S")
        save = os.path.join(DB.root, "_backups", f"web_split_{stamp}", str(uid))
        os.makedirs(save, exist_ok=True)
        try:
            shutil.copytree(folder, os.path.join(save, os.path.basename(folder)))
        except Exception as e:
            return self.send_json({"error": f"备份失败：{e}"}, 500)

        ok, msg = AR.write_new_format(
            folder, head, live_key=sess["live_key"], live_id=base_lid,
            channel_uid=uid, channel_name=sess.get("channel_name") or "",
            title=sess.get("title") or "", start_ts=h_start, stop_ts=h_stop,
            total_income=hs["paid"], cover_url=sess.get("cover_url") or "",
            watch_count=int(sess.get("watch_count") or 0),
            max_online=int(sess.get("max_online") or 0))
        if not ok:
            return self.send_json({"error": f"前半写盘失败：{msg}（已备份到 {save}）"}, 500)
        _write_session_meta(folder, {}, {
            "liveId": base_lid, "title": sess.get("title") or "",
            "startDate": h_start, "stopDate": h_stop,
            "danmakusCount": hs["danmaku"], "totalIncome": hs["paid"],
        }, hs, {"splitAt": at, "splitTo": new_lid})

        nd = os.path.join(os.path.dirname(folder), new_name)
        try:
            os.makedirs(nd, exist_ok=True)
            ok2, msg2 = AR.write_new_format(
                nd, tail, live_key=new_lid, live_id=new_lid,
                channel_uid=uid, channel_name=sess.get("channel_name") or "",
                title=title, start_ts=t_start, stop_ts=t_stop,
                total_income=ts_["paid"], cover_url=sess.get("cover_url") or "",
                watch_count=0, max_online=int(sess.get("max_online") or 0))
        except Exception as e:
            ok2, msg2 = False, f"{type(e).__name__}: {e}"
        if not ok2:
            # 前半已经写回去了：用备份把原目录还原，避免留下「切了一半」的状态
            try:
                shutil.rmtree(folder)
                shutil.copytree(os.path.join(save, os.path.basename(folder)), folder)
            except Exception:
                pass
            return self.send_json({"error": f"后半写盘失败：{msg2}（前半已还原）"}, 500)

        _write_session_meta(nd, {}, {
            "liveId": new_lid, "title": title, "startDate": t_start,
            "stopDate": t_stop, "danmakusCount": ts_["danmaku"],
            "totalIncome": ts_["paid"],
        }, ts_, {"splitFrom": sess.get("folder") or ""})
        cov = os.path.join(folder, import_pack.COVER_NAME)
        if os.path.exists(cov):
            try:
                shutil.copyfile(cov, os.path.join(nd, import_pack.COVER_NAME))
            except Exception:
                pass

        sp = os.path.join(DB.root, "state.db")
        con = sqlite3.connect(sp, timeout=30)
        try:
            con.execute(
                "UPDATE sessions SET stop_ts=?, records=?, danmakus=?, total_income=?, "
                "status='done', updated_at=? WHERE live_id=?",
                (h_stop, len(head), hs["danmaku"], hs["paid"],
                 time.strftime("%Y-%m-%dT%H:%M:%S"), base_lid))
            import_pack._register(con, {
                "live_id": new_lid, "channel_uid": uid,
                "channel_name": sess.get("channel_name") or "", "title": title,
                "start_ts": t_start, "stop_ts": t_stop, "danmakus": ts_["danmaku"],
                "total_income": ts_["paid"], "room_id": int(sess.get("room_id") or uid),
                "watch_count": 0, "max_online": int(sess.get("max_online") or 0),
                "cover_url": sess.get("cover_url") or "",
            }, new_name, len(tail))
            con.commit()
        except Exception as e:
            con.close()
            return self.send_json({"error": f"state.db 更新失败：{e}"}, 500)
        con.close()

        import_pack._queue_reindex(DB.root, [base_lid, new_lid])
        DB.drop_live_cache()          # 两场的记录都变了
        indexed = _kick_incremental_index()
        prev.update({"ok": True, "dry_run": False, "backup": save, "indexed": indexed})
        return self.send_json(prev)

    def api_emoji_learn(self):
        """对照页手工配的对 → 记进表情库（下次对照/导入直接认成同一条）。

        口径（用户确认过）：
            有方括号   [包名_表情] / [UPOWER_uid_名]  → 通用 / 充电 / 装扮收藏集 → 全局
            没方括号   打call                          → 直播间专属 → 只对这个主播生效
        """
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        try:
            body = self._transfer_body()
        except Exception as e:
            return self.send_json({"error": f"请求体不是 JSON：{e}"}, 400)
        try:
            uid = int(body.get("uid") or 0)
        except (TypeError, ValueError):
            uid = 0
        pairs = body.get("pairs") or []
        items = body.get("items") or []
        if not pairs and not items:
            return self.send_json({"ok": True, "learned": [], "skipped": [],
                                   "note": "没有要记的配对"})
        res = {"learned": [], "skipped": []}
        try:
            if items:
                r0 = emoji_map.learn_items(items, src="compare-manual")
                res["learned"] += r0.get("learned") or []
                res["skipped"] += r0.get("skipped") or []
            if pairs:
                r1 = emoji_map.learn_pairs(pairs, uid, src="compare-manual")
                res["learned"] += r1.get("learned") or []
                res["skipped"] += r1.get("skipped") or []
        except Exception as e:
            return self.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)
        g = [x for x in res["learned"] if x.get("scope") == "global"]
        rm = [x for x in res["learned"] if x.get("scope") == "room"]
        parts = []
        if g:
            parts.append(f"全局 {len(g)} 条")
        if rm:
            parts.append(f"本直播间 {len(rm)} 条")
        return self.send_json({"ok": True, "learned": res["learned"],
                               "skipped": res["skipped"],
                               "note": "已记入表情库：" + "、".join(parts) if parts else "没学到新内容"})

    def _kick_emoji_sweep(self):
        """后台补一次表情历史（增量，只扫新场次）。"""
        try:
            kwargs = {"cwd": HERE}
            if os.name == "nt":
                kwargs["creationflags"] = 0x08000000
            subprocess.Popen([sys.executable, "-u",
                              os.path.join(HERE, "emoji_sweep.py"), "--apply", "--quiet"],
                             **kwargs)
            return True
        except Exception:
            return False

    def _kick_crc_sweep(self, uids):
        """导入/新数据进来后，把「UID=xxxxxxxx（crc码）」的占位行再反查一遍。

        这些行「不知道是谁」是自锁的：字典是用归档里 uid>0 的记录建的，没人知道
        他的 uid 就永远进不了字典。只有新数据带来他的 uid 才能解开，所以每次
        导入都在后台补扫一次，能解多少解多少，解不开的原样留着等下一轮。
        """
        uids = [int(u) for u in (uids or []) if int(u or 0) > 0][:12]
        if not uids:
            return False
        try:
            kwargs = {"cwd": HERE}
            if os.name == "nt":
                kwargs["creationflags"] = 0x08000000
            args = [sys.executable, "-u", os.path.join(HERE, "crc_sweep.py"), "--apply"]
            for u in uids:
                args += ["--uid", str(u)]
            subprocess.Popen(args, **kwargs)
            return True
        except Exception:
            return False

    def api_transfer_import_run(self):
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        try:
            body = self._transfer_body()
        except Exception as e:
            return self.send_json({"error": f"请求体不是 JSON：{e}"}, 400)
        token = re.sub(r"[^0-9a-f]", "", str(body.get("token") or ""))[:32]
        root, note, tmpdir = self._import_root(body, token)
        if not root:
            return self.send_json({"error": note}, 400)
        merge = bool(body.get("merge", True))
        limit = self._transfer_limit(body)
        t0 = time.perf_counter()
        try:
            units = import_pack.scan(root, max_sessions=limit)
            res = import_pack.apply(DB.root, units, merge=merge)
        except Exception as e:
            return self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)
        res["ms"] = round((time.perf_counter() - t0) * 1000)
        res["note"] = note
        res["limit"] = limit
        # 导入会往已有场次的目录里追加数据：不清缓存，页面还显示导入前的条数
        if res.get("touched"):
            DB.drop_live_cache()
        # 队列里已经有这批 liveId 了，起一次增量索引（后台，不阻塞响应）
        if res.get("touched"):
            try:
                kwargs = {"cwd": HERE}
                if os.name == "nt":
                    kwargs["creationflags"] = 0x08000000
                subprocess.Popen([sys.executable, "-u",
                                  os.path.join(HERE, "build_index.py"),
                                  "--incremental", "--clean-staging",
                                  "--root", DB.root], **kwargs)
                res["indexing"] = True
            except Exception as e:
                res["indexing"] = False
                res["indexError"] = str(e)
        # 新数据进来后顺手补一次 crc 占位（后台跑，能解多少解多少）
        if res.get("touched"):
            try:
                con = sqlite3.connect(DB.db_path, timeout=20)
                ids = [str(x) for x in res["touched"][:800]]
                q = ",".join("?" * len(ids))
                rows = con.execute(
                    f"select channel_uid, count(*) c from sessions where live_id in ({q}) "
                    f"group by 1 order by c desc", ids).fetchall()
                con.close()
                res["crcSweep"] = self._kick_crc_sweep([r[0] for r in rows])
                res["emojiSweep"] = self._kick_emoji_sweep()
            except Exception as e:
                res["crcSweep"] = False
                res["crcSweepError"] = f"{type(e).__name__}: {e}"
        # 先把结果回出去，再清暂存区。
        # 以前是先删后回：清理一旦出问题（目录被占用、权限、外部安全策略拦截），
        # 响应就发不出去，浏览器只看到一句「Failed to fetch」——导入其实已经成功，
        # 用户却以为失败又点一次（2026-12-09 22:44 连点三次就是这么来的）。
        self.send_json(res)
        try:
            if token and not (body.get("path") or "").strip():
                shutil.rmtree(self._import_staging(token), ignore_errors=True)
            elif tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)
        except BaseException:
            pass          # 清不掉只是留下垃圾，绝不能影响「已经导入成功」这个事实
        return None

    def api_reveal(self):
        """在资源管理器里打开一个路径（只允许本机、只允许已存在的路径）。"""
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        try:
            body = self._transfer_body()
        except Exception:
            return self.send_json({"error": "请求体不是 JSON"}, 400)
        p = (body.get("path") or "").strip()
        if not p or not os.path.exists(p):
            return self.send_json({"error": "路径不存在"}, 404)
        try:
            if os.name == "nt":
                os.startfile(p)      # noqa: S606 —— 本机工具，行为与双击一致
            elif sys.platform == "darwin":
                subprocess.Popen(["open", p])
            else:
                subprocess.Popen(["xdg-open", p])
        except Exception as e:
            return self.send_json({"error": str(e)}, 500)
        return self.send_json({"ok": True, "path": p})

    def api_img_proxy(self):
        """B 站图床代理。图床对非白名单 Referer 返 403，这里由服务端取图。
        仅放行 hdslb.com，避免变成开放代理；表情图加载失败时前端回退到这里。"""
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        u = ((qs.get("u") or [""])[0]).strip()
        try:
            pu = urllib.parse.urlparse(u)
        except Exception:
            return self.send_json({"error": "bad url"}, 400)
        host = (pu.hostname or "").lower()
        if pu.scheme != "https" or not (host == "hdslb.com" or host.endswith(".hdslb.com")):
            return self.send_json({"error": "只允许 B 站图床"}, 403)
        try:
            req = urllib.request.Request(u, headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://live.bilibili.com/"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = resp.read()
                ct = (resp.headers.get("Content-Type") or "image/png").split(";")[0]
        except Exception as e:
            return self.send_json({"error": str(e)}, 502)
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=604800")
        self.end_headers()
        self.wfile.write(data)

    def send_file(self, path: str, ctype: str | None = None):
        if not os.path.exists(path):
            self.send_error(404)
            return
        size = os.path.getsize(path)
        self.send_response(200)
        self.send_header("Content-Type", ctype or MIME.get(os.path.splitext(path)[1],
                                                          "application/octet-stream"))
        self.send_header("Content-Length", str(size))
        # 前端 js/css/html 改完立刻生效，别让浏览器拿缓存（改样式后看不到变化很坑）
        if os.path.splitext(path)[1].lower() in (".css", ".js", ".html"):
            self.send_header("Cache-Control", "no-cache, must-revalidate")
        self.end_headers()
        with open(path, "rb") as f:
            while chunk := f.read(262144):
                self.wfile.write(chunk)

    # ---- 主播头像 -------------------------------------------------------
    # 头像地址在 B站 图床上（i0/i1/i2.hdslb.com/bfs/face/...），不是带签名的临时链，
    # 所以缓存下来就能长期用；但接口本身会被风控（-352/-412），必须多路兜底。
    # 前端用 referrerPolicy=no-referrer 直连，失败再回退 /api/img 服务端取图。

    def api_face(self, qs):
        uid = (qs.get("uid") or [""])[0].strip()
        room = (qs.get("room") or [""])[0].strip()
        if not uid.isdigit() or int(uid) <= 0:
            return self.send_json({"error": "uid 无效"}, 400)
        return self.send_json(face_lookup(int(uid), room))

    # ---- 扫码登录（原版 danmakus-client BilibiliAuthApi.ts 同款接口）

    def api_login(self, action: str):
        global _QR_SESSION
        if BILI_LOGIN is None:
            return self.send_json({"ok": False, "error": "bili_login 模块不可用"}, 500)
        try:
            if action == "start":
                s = BILI_LOGIN.create_qr_session()
                _QR_SESSION["token"] = s["qrcode_key"]
                _QR_SESSION["data"] = s
                _QR_SESSION["at"] = time.time()
                return self.send_json({
                    "ok": True,
                    "qr": BILI_LOGIN.qr_png_dataurl(s["url"]),
                    "url": s["url"],
                })

            if action == "poll":
                s = dict(_QR_SESSION.get("data") or {})
                if not s.get("qrcode_key") or time.time() - _QR_SESSION["at"] > 180:
                    return self.send_json({"ok": True, "status": "expired"})
                r = BILI_LOGIN.poll_qr(s["qrcode_key"], s["session_cookie"])
                s["session_cookie"] = r.get("session_cookie", s["session_cookie"])
                _QR_SESSION["data"] = s
                if r["status"] == "confirmed":
                    # 原版：cookie + refresh_token 落盘到独立凭证文件
                    BILI_LOGIN.save_auth(r["cookie"], r["refresh_token"])
                    # 同步 cookie 到录制端 config.json（不回显，网页只提示已设置）
                    try:
                        with open(REC_CFG_PATH, encoding="utf-8") as f:
                            cfg = json.load(f)
                    except Exception:
                        cfg = {}
                    cfg["cookie"] = r["cookie"]
                    _assign_cookie_to_accounts(cfg, r["cookie"])
                    with open(REC_CFG_PATH, "w", encoding="utf-8") as f:
                        json.dump(cfg, f, ensure_ascii=False, indent=1)
                    _QR_SESSION = {"token": "", "data": {}, "at": 0.0}
                return self.send_json({"ok": True, **{k: v for k, v in r.items()
                                                      if k != "session_cookie"}})

            if action == "refresh":
                r = BILI_LOGIN.maybe_refresh()
                if r.get("ok") and r.get("cookie") and r["reason"] in ("refreshed", "still-valid"):
                    try:
                        with open(REC_CFG_PATH, encoding="utf-8") as f:
                            cfg = json.load(f)
                    except Exception:
                        cfg = {}
                    cfg["cookie"] = r["cookie"]
                    _assign_cookie_to_accounts(cfg, r["cookie"])
                    with open(REC_CFG_PATH, "w", encoding="utf-8") as f:
                        json.dump(cfg, f, ensure_ascii=False, indent=1)
                return self.send_json({"ok": r.get("ok", False), "reason": r.get("reason", "")})
            return self.send_json({"ok": False, "error": "未知登录操作"}, 404)
        except Exception as e:
            return self.send_json({"ok": False, "error": str(e)[:200]}, 500)

    # ---- 24 小时常驻监控（网页「录制」页管理）
    def _watch_local(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost", "[::1]")

    def api_watch_get(self):
        return self.send_json(self._watch_payload())

    def _watch_payload(self) -> dict:
        d = _watch_read()
        targets = d["targets"]
        st = _watch_live_truth(targets) if targets else {}
        local_names = _local_name_map([t["uid"] for t in targets
                                       if not (st.get(t["uid"]) or {}).get("uname")
                                       and not t.get("uname")])
        items = []
        for t in targets:
            v = st.get(t["uid"]) or {}
            rid = int(v.get("room_id") or t["room_id"] or 0)
            items.append({
                "uid": t["uid"], "room_id": rid,
                "uname": v.get("uname") or t["uname"]
                         or local_names.get(t["uid"], ""),
                "title": v.get("title") or "",
                "area": "/".join(x for x in (v.get("area_v2_parent_name"),
                                             v.get("area_v2_name")) if x),
                "live": int(v.get("live_status") or 0) == 1,
                "server_start": int(v.get("live_time") or 0),
                "added_at": t["added_at"],
            })
        ctrl_on = RECORDER.controller_running()
        return {
            "ok": True, "kind": "watch", "label": WATCH_LABEL,
            "targets": items, "controller_running": ctrl_on,
            "note": ("规则层未运行：名单不会生效，请点「启动录制」" if not ctrl_on
                     else "全天保持连接监听，没开播也监控；开播自动切到正式录制场次；不依赖关注"),
        }

    def api_plist_get(self, kind: str):
        """优先录制 / 补位名单：目标 + 开播状态 + 是否在录。"""
        return self.send_json(self._plist_payload(kind))

    def _plist_payload(self, kind: str) -> dict:
        if kind == "watch":
            # 监控名单多一层「未开播也保持连接」的兜底，走原来的聚合逻辑
            return self._watch_payload()
        d = _plist_read(kind)
        targets = d["targets"]
        label = _list_label(kind)
        _dl = _default_list_label(kind)
        st = _plist_live_truth(kind, targets) if targets else {}
        local_names = _local_name_map([t["uid"] for t in targets
                                       if not (st.get(t["uid"]) or {}).get("uname")
                                       and not t.get("uname")])
        items = []
        for t in targets:
            v = st.get(t["uid"]) or {}
            items.append({
                "uid": t["uid"],
                "room_id": int(v.get("room_id") or t["room_id"] or 0),
                "uname": v.get("uname") or t["uname"]
                         or local_names.get(t["uid"], ""),
                "title": v.get("title") or "",
                "area": v.get("area") or "",
                "live": bool(v.get("live")),
                "recording": bool(v.get("recording")),
                "server_start": int(v.get("server_start") or 0),
                "added_at": t["added_at"],
            })
        ctrl_on = RECORDER.controller_running()
        return {
            "ok": True, "kind": kind, "label": label, "default_label": _dl, "targets": items,
            "controller_running": ctrl_on,
            "note": ("规则层未运行：名单不会生效，请点「启动录制」" if not ctrl_on
                     else "在播就录；在「录制优先级」里与其它名单/关注自由排序"),
        }

    def api_plist_add(self, kind: str):
        if not self._watch_local():
            return self.send_json({"error": "只允许本机操作"}, 403)
        try:
            body = json.loads(self.rfile.read(
                int(self.headers.get("Content-Length") or 0)) or "{}")
        except Exception:
            return self.send_json({"ok": False, "error": "请求体不是 JSON"}, 400)
        label = _list_label(kind)
        value = str(body.get("value") or body.get("uid")
                    or body.get("room_id") or "").strip()
        vkind = str(body.get("kind") or "uid").lower()
        if not value.isdigit() or int(value) <= 0:
            return self.send_json({"ok": False, "error": "请输入纯数字的 UID 或房间号"}, 400)
        num = int(value)
        uid, rid = num, 0
        if vkind in ("room", "room_id", "rid"):
            rid = num
            try:
                import room2uid
                uid = int(room2uid.resolve(rid) or 0)
            except Exception:
                uid = 0
            if uid <= 0:
                return self.send_json({"ok": False,
                                       "error": "房间号解析 UID 失败，请改用主播 UID"}, 400)
        with _WATCH_LOCK:
            d = _plist_read(kind)
            if any(int(t["uid"]) == uid for t in d["targets"]):
                return self.send_json({"ok": True, "already": True, "uid": uid,
                                       "note": "该主播已在%s名单里" % label})
            v = (_watch_status([uid]).get(uid) or {})
            try:
                rid = rid or int(v.get("room_id") or 0)
            except (TypeError, ValueError):
                pass
            uname = str(v.get("uname") or "")
            # 状态接口被风控（-412 / 空结果）时，按 UID 从本地库反查房间号和名字，
            # 别让名单里留下 room_id=0（否则控制端要等到接口恢复才认得出目标）。
            if not rid or not uname:
                try:
                    import room2uid
                    lrid, lname = room2uid.room_of_uid(uid)
                    rid = rid or lrid
                    uname = uname or lname
                except Exception:
                    pass
            d["targets"].append({"uid": uid, "room_id": rid,
                                 "uname": uname,
                                 "added_at": int(time.time())})
            try:
                _plist_write(kind, d)
            except Exception as e:
                return self.send_json({"ok": False, "error": "名单写入失败：" + str(e)[:120]}, 500)
            total = len(d["targets"])
        return self.send_json({"ok": True, "uid": uid, "room_id": rid,
                               "uname": v.get("uname") or "", "total": total,
                               "note": "已加入%s名单（共 %d 个）：规则层下一轮自动生效（无需重启录制）"
                                       % (label, total)})

    def api_plist_remove(self, kind: str):
        if not self._watch_local():
            return self.send_json({"error": "只允许本机操作"}, 403)
        try:
            body = json.loads(self.rfile.read(
                int(self.headers.get("Content-Length") or 0)) or "{}")
        except Exception:
            return self.send_json({"ok": False, "error": "请求体不是 JSON"}, 400)
        label = _default_list_label(kind)
        try:
            uid = int(body.get("uid") or 0)
        except (TypeError, ValueError):
            uid = 0
        if uid <= 0:
            return self.send_json({"ok": False, "error": "uid 无效"}, 400)
        with _WATCH_LOCK:
            d = _plist_read(kind)
            before = len(d["targets"])
            d["targets"] = [t for t in d["targets"] if int(t["uid"]) != uid]
            if len(d["targets"]) == before:
                return self.send_json({"ok": True, "already": False, "uid": uid,
                                       "note": "该主播不在%s名单里" % label})
            try:
                _plist_write(kind, d)
            except Exception as e:
                return self.send_json({"ok": False, "error": "名单写入失败：" + str(e)[:120]}, 500)
        note = "已移出%s；正在播的房间下一轮自动停止录制" % label \
            if kind == "watch" else "已移出%s名单；正在录的这场下一轮结束" % label
        return self.send_json({"ok": True, "uid": uid, "removed": True, "note": note})

    def api_watch_add(self):
        return self.api_plist_add("watch")

    def api_watch_remove(self):
        return self.api_plist_remove("watch")

    # ---- 路由

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        try:
            if u.path == "/api/replay/build":
                return self.api_replay_build()
            if u.path == "/api/replay/fixscan":
                return self.api_replay_fixscan()
            if u.path == "/api/replay/fixapply":
                return self.api_replay_fixapply()
            if u.path == "/api/transfer/export":
                return self.api_transfer_export()
            if u.path == "/api/transfer/import/probe":
                return self.api_transfer_import_probe()
            if u.path == "/api/transfer/import/upload":
                return self.api_transfer_import_upload(urllib.parse.parse_qs(u.query))
            if u.path == "/api/transfer/import/run":
                return self.api_transfer_import_run()
            if u.path == "/api/compare/run":
                return self.api_compare_run()
            if u.path == "/api/emoji/learn":
                return self.api_emoji_learn()
            if u.path == "/api/reveal":
                return self.api_reveal()
            if u.path == "/api/add":
                return self.api_add()
            if u.path == "/api/channels/manual":
                return self.api_manual_channel()
            if u.path == "/api/channels/remove":
                return self.api_remove_channel()
            if u.path == "/api/channel/alias":
                return self.api_channel_alias()
            if u.path == "/api/channel/alias/delete":
                return self.api_channel_alias_delete()
            if u.path == "/api/channel/rename":
                return self.api_channel_rename()
            if u.path == "/api/channel_action":
                return self.api_channel_action()
            if u.path in ("/api/list/create", "/api/list/delete", "/api/list/rename"):
                if not self._watch_local():
                    return self.send_json({"error": "只允许本机操作"}, 403)
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "{}")
                except Exception:
                    return self.send_json({"ok": False, "error": "请求体不是 JSON"}, 400)
                if u.path == "/api/list/rename":
                    # 改名 = 重命名 lists/<old>.txt → lists/<new>.txt。名字即唯一标识，
                    # 同步 priority_order 与查询间隔键；正在录制的房间下一轮按新名自动识别。
                    _old = str(body.get("kind") or body.get("from") or "").strip()
                    _new = str(body.get("name") or body.get("to") or "").strip()[:40]
                    _migrate_lists_once()
                    if not _valid_list_name(_old) or not os.path.exists(_plist_path(_old)):
                        return self.send_json({"ok": False, "error": "源名单不存在"}, 400)
                    if not _valid_list_name(_new):
                        return self.send_json({"ok": False,
                                               "error": "新名字不合法（不能是 watch/discover/follow，不能含 / \\ : * ? 等字符）"}, 400)
                    if _new == _old:
                        return self.send_json({"ok": True, "kind": _new, "name": _new, "same": True})
                    if os.path.exists(_plist_path(_new)):
                        return self.send_json({"ok": False, "error": "已存在同名名单"}, 400)
                    try:
                        with _WATCH_LOCK:
                            os.replace(_plist_path(_old), _plist_path(_new))
                        with open(REC_CFG_PATH, encoding="utf-8") as f:
                            cfg = json.load(f)
                        po = [(_new if x == _old else x) for x in (cfg.get("priority_order") or [])]
                        cfg["priority_order"] = po
                        # 查询间隔键跟着名字走
                        ok_old = _old + "_alive_interval"
                        if ok_old in cfg:
                            cfg[_new + "_alive_interval"] = cfg.pop(ok_old)
                        # 清掉残留的旧改名表（新模型不用它）
                        cfg.pop("list_names", None)
                        with open(REC_CFG_PATH, "w", encoding="utf-8") as f:
                            json.dump(cfg, f, ensure_ascii=False, indent=1)
                    except Exception as e:
                        return self.send_json({"ok": False, "error": "改名失败：" + str(e)[:120]}, 500)
                    return self.send_json({"ok": True, "kind": _new, "name": _new, "from": _old})
                if u.path == "/api/list/create":
                    # 新建名单：名字即文件名（lists/<名字>.txt，一行一个 uid），无数量上限。
                    _migrate_lists_once()
                    k = str(body.get("name") or body.get("kind") or "").strip()[:40]
                    if not _valid_list_name(k):
                        return self.send_json({"ok": False,
                                               "error": "名单名不合法（不能是 watch/discover/follow，不能含 / \\ : * ? 等字符）"}, 400)
                    if os.path.exists(_plist_path(k)):
                        return self.send_json({"ok": False, "error": "已存在同名名单"}, 400)
                    _plist_write(k, {"targets": []})
                    # 新名单默认排进 priority_order 末尾（在其它名单之后）
                    try:
                        with open(REC_CFG_PATH, encoding="utf-8") as f:
                            cfg = json.load(f)
                    except Exception:
                        cfg = {}
                    po = list(cfg.get("priority_order") or [])
                    if k not in po:
                        po.append(k)
                        cfg["priority_order"] = po
                        with open(REC_CFG_PATH, "w", encoding="utf-8") as f:
                            json.dump(cfg, f, ensure_ascii=False, indent=1)
                    return self.send_json({"ok": True, "kind": k, "name": k})
                # delete: 删除 lists/<名字>.txt，并从 priority_order 移除
                _k = str(body.get("kind") or "").strip()
                if not _valid_list_name(_k) or _k == "fill":
                    return self.send_json({"ok": False, "error": "只能删除自定义名单"}, 400)
                try:
                    os.remove(_plist_path(_k))
                except FileNotFoundError:
                    pass
                except Exception as e:
                    return self.send_json({"ok": False, "error": f"删除名单文件失败：{e}"}, 500)
                try:
                    with open(REC_CFG_PATH, encoding="utf-8") as f:
                        cfg = json.load(f)
                except Exception:
                    cfg = {}
                po = [x for x in (cfg.get("priority_order") or []) if x != _k]
                cfg["priority_order"] = po
                with open(REC_CFG_PATH, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=1)
                return self.send_json({"ok": True, "kind": _k})
            if u.path in ("/api/list/add", "/api/list/remove"):
                # 名单名走 query（?list=名单名），body 只放目标，避免二次读 body
                _qs = urllib.parse.parse_qs(u.query)
                _kind = str((_qs.get("list") or ["watch"])[0]).strip()
                if _kind != "watch" and not _valid_list_name(_kind):
                    return self.send_json({"ok": False,
                                           "error": "list 必须是已建名单的名字（或 watch）"}, 400)
                if u.path == "/api/list/add":
                    return self.api_plist_add(_kind)
                return self.api_plist_remove(_kind)
            if u.path == "/api/watch/add":
                return self.api_watch_add()
            if u.path == "/api/watch/remove":
                return self.api_watch_remove()
            if u.path in ("/api/recorder/room/stop", "/api/recorder/room/resume"):
                # 手动停止/恢复「某个直播间」的录制。
                # 与「拉黑」的区别：拉黑是按 uid 进寻播黑名单、影响所有场次；
                # 这里只认 room_id，停掉当前这场并归档，之后即使它还在播也不再开录，
                # 直到点「恢复录制」。
                if not self._local_only():
                    return self.send_json({"error": "只允许本机操作"}, 403)
                try:
                    body = self._transfer_body()
                except Exception as e:
                    return self.send_json({"error": f"请求体不是 JSON：{e}"}, 400)
                try:
                    rid = int(body.get("room_id") or 0)
                except (TypeError, ValueError):
                    rid = 0
                if rid <= 0:
                    return self.send_json({"error": "缺少 room_id"}, 400)
                rooms = _norec_load()
                key = str(rid)
                meta = _room_meta(rid)
                try:
                    uid = int(body.get("uid") or meta.get("uid") or 0)
                except (TypeError, ValueError):
                    uid = int(meta.get("uid") or 0)
                if u.path.endswith("stop"):
                    rooms[key] = {
                        "uid": uid,
                        "uname": str(body.get("uname") or meta.get("uname") or ""),
                        "title": str(body.get("title") or meta.get("title") or ""),
                        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    }
                    _norec_save(rooms)
                    _norec_write_cmd({"room_id": rid, "uid": uid, "exclude": True,
                                      "reason": "手动停止"})
                    return self.send_json({"ok": True, "room_id": rid,
                                           "note": "已停止这场录制（会归档），之后不再开录；"
                                                   "要恢复点「恢复录制」"})
                rooms.pop(key, None)
                _norec_save(rooms)
                _norec_write_cmd({"clear": True, "room_id": rid, "uid": uid})
                return self.send_json({"ok": True, "room_id": rid,
                                       "note": "已恢复：这个直播间会重新按规则录制"})
            if u.path == "/api/recorder/reconnect":
                # 手动重连一个房间：不改场次，只换 WS 连接，并补拉最近的历史弹幕。
                # 指令写进 stop_rooms.jsonl，worker 2 秒内消费（见 monitor._reconnect_room）。
                if not self._local_only():
                    return self.send_json({"error": "只允许本机操作"}, 403)
                try:
                    body = self._transfer_body()
                except Exception as e:
                    return self.send_json({"error": f"请求体不是 JSON：{e}"}, 400)
                try:
                    rid = int(body.get("room_id") or 0)
                except (TypeError, ValueError):
                    rid = 0
                if rid <= 0:
                    return self.send_json({"error": "缺少 room_id"}, 400)
                try:
                    qp = os.path.join(REC_BASE, "data", "stop_rooms.jsonl")
                    with open(qp, "a", encoding="utf-8") as f:
                        f.write(json.dumps({"reconnect": True, "room_id": rid,
                                            "at": int(time.time())},
                                           ensure_ascii=False) + "\n")
                except Exception as e:
                    return self.send_json({"error": f"写指令失败：{e}"}, 500)
                return self.send_json({"ok": True, "room_id": rid, "queued": True,
                                       "note": "已下发重连指令（2 秒内生效，会顺带补 10 条历史弹幕）"})
            if u.path == "/api/recorder/switch-account":
                # 切换某个直播间的录制账号：复用 reconnect 指令通道，多带一个 account。
                # monitor._reconnect_room(account=...) 会把 info["account"] 交给 _start_room
                # 强制用该账号重连（不结束场次、不拆 live_key），并补一段历史弹幕。
                if not self._local_only():
                    return self.send_json({"error": "只允许本机操作"}, 403)
                try:
                    body = self._transfer_body()
                except Exception as e:
                    return self.send_json({"error": f"请求体不是 JSON：{e}"}, 400)
                try:
                    rid = int(body.get("room_id") or 0)
                except (TypeError, ValueError):
                    rid = 0
                acct = str(body.get("account") or "").strip()
                if rid <= 0:
                    return self.send_json({"error": "缺少 room_id"}, 400)
                if not acct:
                    return self.send_json({"error": "缺少目标账号 account"}, 400)
                # 校验目标账号：必须在 accounts 里、启用、有 cookie
                try:
                    with open(REC_CFG_PATH, encoding="utf-8") as f:
                        _cfg = json.load(f)
                except Exception as e:
                    return self.send_json({"error": f"读取录制配置失败：{e}"}, 500)
                hit = None
                for a in (_cfg.get("accounts") or []):
                    if str(a.get("uid") or a.get("id") or "") == acct:
                        hit = a
                        break
                if hit is None:
                    return self.send_json({"error": f"账号 {acct} 不在配置里"}, 400)
                if not hit.get("enabled", True):
                    return self.send_json({"error": f"账号 {acct} 已停用，不能切换"}, 400)
                if not str(hit.get("cookie") or "").strip():
                    return self.send_json({"error": f"账号 {acct} 没有 Cookie，不能切换"}, 400)
                try:
                    qp = os.path.join(REC_BASE, "data", "stop_rooms.jsonl")
                    with open(qp, "a", encoding="utf-8") as f:
                        f.write(json.dumps({"reconnect": True, "room_id": rid,
                                            "account": acct, "at": int(time.time())},
                                           ensure_ascii=False) + "\n")
                except Exception as e:
                    return self.send_json({"error": f"写指令失败：{e}"}, 500)
                return self.send_json({"ok": True, "room_id": rid, "account": acct,
                                       "queued": True,
                                       "note": "已下发切换账号指令（2 秒内生效，不换场次）"})
            if u.path in ("/api/recorder/start", "/api/recorder/stop"):
                host = (self.headers.get("Host") or "").split(":")[0]
                if host not in ("127.0.0.1", "localhost", "[::1]"):
                    return self.send_json({"error": "只允许本机操作"}, 403)
                if u.path.endswith("start"):
                    return self.send_json(RECORDER.start())
                return self.send_json(RECORDER.stop())
            if u.path in ("/api/login/qrcode/start", "/api/login/qrcode/poll",
                          "/api/login/refresh"):
                # 扫码登录：只允许本机（与原版「本机桌面客户端」同信任级别）
                host = (self.headers.get("Host") or "").split(":")[0]
                if host not in ("127.0.0.1", "localhost", "[::1]"):
                    return self.send_json({"error": "只允许本机操作"}, 403)
                return self.api_login(u.path.rsplit("/", 1)[-1])
            if u.path == "/api/config":
                # 本机才能改配置
                host = (self.headers.get("Host") or "").split(":")[0]
                if host not in ("127.0.0.1", "localhost", "[::1]"):
                    return self.send_json({"error": "只允许本机操作"}, 403)
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "{}")
                except Exception:
                    return self.send_json({"ok": False, "error": "请求体不是 JSON"}, 400)
                # 每个名单（含任意 list<N>）都有自己的查询间隔配置键
                _list_interval_keys = {"%s_alive_interval" % k for k in _discover_list_kinds()}
                ints = {"poll_interval", "follow_ttl", "timeout", "max_rooms",
                        "follow_alive_interval", "batch_alive_interval",
                        "discover", "discover_below", "discover_interval",
                        "discover_idle_timeout", "discover_cooldown",
                        "discover_after_follow", "follow_wait_timeout",
                        "history_fallback_after", "history_poll_interval",
                        "history_retry_minutes"} | DISC_SRC_INT_KEYS | _list_interval_keys
                allowed = ints | {"proxy", "cookie", "account_strategy",
                                  "discover_title_kw", "discover_black_title_kw",
                                  "discover_black_uname_kw",
                                  "discover_black_uids",
                                  "discover_areas", "discover_black_areas",
                                  "follow_alive_interval", "batch_alive_interval",
                                  "list_names",
                                  "priority_order", "accounts"} | DISC_SRC_STR_KEYS
                try:
                    with open(REC_CFG_PATH, encoding="utf-8") as f:
                        cfg = json.load(f)
                except Exception:
                    cfg = {}
                changed = []
                for k, v in (body or {}).items():
                    if k not in allowed:
                        continue
                    if k in ("accounts", "priority_order"):
                        continue      # 有专门的处理块（含校验/防误清 cookie/优先级联动）
                    if v in (None, ""):
                        # 新增的寻播来源字段允许清空：空 = 继承全局 / 该来源不跑
                        if k in DISC_SRC_STR_KEYS and k not in ints:
                            if cfg.get(k) not in (None, ""):
                                cfg[k] = ""
                                changed.append(k)
                        continue
                    if k == "cookie" and str(v).startswith("••"):
                        continue      # 前端回显的打码值，不是新 cookie
                    try:
                        cfg[k] = int(v) if k in ints else str(v)
                        changed.append(k)
                    except (TypeError, ValueError):
                        return self.send_json({"ok": False, "error": f"{k} 需要数字"}, 400)
                # 多账号列表：整表覆盖（前端增删改后提交完整 accounts）。
                # 账号唯一标识 = B站 UID（数字）；name 只是备注。
                # cookie：掩码值("••…")= 保留旧值；空串 = 已有账号沿用旧值 / 新账号为空。
                posted_accounts = None
                if "accounts" in (body or {}) and isinstance(body.get("accounts"), list):
                    old_by_uid = {str(a.get("uid") or ""): a
                                  for a in _norm_accounts_web(cfg) if a.get("uid")}
                    norm_new = []
                    seen_uids: set[str] = set()
                    for i, a in enumerate(body.get("accounts") or []):
                        if not isinstance(a, dict):
                            continue
                        ck_raw = a.get("cookie")
                        ck = "" if ck_raw is None else str(ck_raw).strip()
                        uid = str(a.get("uid") or a.get("id") or "").strip()
                        # 没填 UID 时从 Cookie 的 DedeUserID 推断（粘贴 cookie 可省一步）
                        if not uid and ck and not ck.startswith("••"):
                            uid = _uid_from_cookie(ck)
                        if not uid:
                            return self.send_json(
                                {"ok": False,
                                 "error": f"第 {i + 1} 个账号缺少 UID（B站数字 UID；可粘贴含 DedeUserID 的 Cookie 自动识别）"}, 400)
                        if not uid.isdigit():
                            return self.send_json(
                                {"ok": False, "error": f"账号 UID 需为 B 站数字 UID：{uid}"}, 400)
                        if uid in seen_uids:
                            return self.send_json({"ok": False, "error": f"账号 UID 重复：{uid}"}, 400)
                        seen_uids.add(uid)
                        # Cookie 与 UID 一致性校验（只校验新粘贴的明文 cookie）
                        if ck and not ck.startswith("••"):
                            ck_uid = _uid_from_cookie(ck)
                            if ck_uid and ck_uid != uid:
                                return self.send_json(
                                    {"ok": False, "error": f"UID {uid} 的 Cookie 属于 UID {ck_uid}，请核对"}, 400)
                        # 原 UID（前端改 UID 时带过来）：cookie 留空也沿用原账号的 cookie
                        orig_uid = str(a.get("orig_uid") or "").strip()
                        old = old_by_uid.get(uid) or old_by_uid.get(orig_uid) or {}
                        if ck.startswith("••") or ck == "":
                            ck = str(old.get("cookie") or "")
                        try:
                            lim = int(a.get("max_rooms", 100) if a.get("max_rooms") not in (None, "") else 100)
                        except (TypeError, ValueError):
                            return self.send_json({"ok": False, "error": f"账号 {uid} 的 max_rooms 需要数字"}, 400)
                        if "follow_enabled" in a:
                            fe = bool(a.get("follow_enabled"))
                        else:
                            fe = bool(old.get("follow_enabled", False))
                        norm_new.append({
                            "uid": uid,
                            "name": str(a.get("name") or "").strip() or uid,
                            "cookie": ck,
                            "enabled": bool(a.get("enabled", True)),
                            "max_rooms": max(0, lim),
                            "follow_enabled": fe,
                        })
                    cfg["accounts"] = norm_new
                    posted_accounts = norm_new
                    changed.append("accounts")
                # 名单名 = 文件名（lists/<名字>.txt），改名走 /api/list/rename；
                # 旧的 list_names 改名表已废弃，收到也不再写回，避免制造第二套名字。
                # 录制优先级自由排序（高→低 token 列表；watch/discover 固定位不收）
                if "priority_order" in (body or {}) and isinstance(body.get("priority_order"), list):
                    toks = []
                    for t in body.get("priority_order") or []:
                        t = str(t or "").strip()
                        if t and t not in ("watch", "discover") and t not in toks:
                            toks.append(t)
                    cfg["priority_order"] = toks
                    changed.append("priority_order")
                # 关注录制开关 / 账号增删 与 priority_order 自动同步：
                #   参与关注录制（且启用、有 cookie）的账号 → follow:<uid> 必须在优先级里（缺的补末尾）
                #   取消勾选 / 停用 / 删除账号 → 对应 follow:<uid> 从优先级里移除
                if posted_accounts is not None:
                    follow_uids = {a["uid"] for a in posted_accounts
                                   if a.get("follow_enabled") and a.get("enabled", True)
                                   and (a.get("cookie") or "").strip()}
                    cur_po = [str(t) for t in (cfg.get("priority_order") or [])]
                    po = [t for t in cur_po
                          if not (t.startswith("follow:") and t.split(":", 1)[1] not in follow_uids)]
                    for a in posted_accounts:
                        if a["uid"] in follow_uids:
                            tok = "follow:" + a["uid"]
                            if tok not in po:
                                po.append(tok)
                    if po != cur_po:
                        cfg["priority_order"] = po
                        changed.append("priority_order")
                with open(REC_CFG_PATH, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=1)
                dropped = [k for k in (body or {}) if k not in allowed]
                # 拆分模式下生效方式不同：
                #   规则类 → controller 每轮 _reload_cfg 热载，下一轮（≤poll_interval）生效
                #   连接类 → 只有 monitor 进程建 WS 时读，必须重启 worker
                conn_keys = {"cookie", "proxy", "timeout"}
                need_restart = [k for k in changed if k in conn_keys]
                auto_keys = [k for k in changed if k not in conn_keys]
                notes = []
                if "accounts" in changed:
                    # 账号表是热加载的（monitor 每轮 _maybe_reload_cfg 会重建账号表，
                    # 已有连接保持不动，新开房间按新表选号）；不强制重启。
                    if "proxy" in changed or "timeout" in changed:
                        need_restart.append("accounts")
                    else:
                        notes.append("账号表已保存，录制端下一轮热加载生效（现有连接不动）")
                if auto_keys:
                    if not (auto_keys == ["accounts"]):
                        notes.append("规则类已生效（下一轮 ≤%s 秒，无需重启）"
                                     % int(cfg.get("poll_interval") or 30))
                if need_restart:
                    notes.append("连接类（%s）需重启录制端：点「重启录制」或重启后台录制端"
                                 % "、".join([k for k in need_restart]))
                # 去重（同一个 key 可能被 allowed 循环和专门处理块各 append 一次）
                _seen_c = []
                for _c in changed:
                    if _c not in _seen_c:
                        _seen_c.append(_c)
                changed = _seen_c
                resp = {"ok": True, "changed": changed,
                        "restart_required": need_restart,
                        "note": "；".join(notes) or "没有改动"}
                if dropped:
                    # 绝不静默丢弃：告诉前端哪些字段没被接受，避免「假装保存成功」
                    resp["dropped"] = dropped
                    resp["note"] += "；警告：这些字段未被接受：" + ",".join(dropped)
                return self.send_json(resp)
            if u.path == "/api/recorder/blacklist":
                # 寻播拉黑：把 uid 追加进 discover_black_uids（本机才能操作）
                host = (self.headers.get("Host") or "").split(":")[0]
                if host not in ("127.0.0.1", "localhost", "[::1]"):
                    return self.send_json({"error": "只允许本机操作"}, 403)
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "{}")
                except Exception:
                    return self.send_json({"ok": False, "error": "请求体不是 JSON"}, 400)
                try:
                    uid = int(body.get("uid") or 0)
                except (TypeError, ValueError):
                    uid = 0
                if uid <= 0:
                    return self.send_json({"ok": False, "error": "uid 无效"}, 400)
                # remove=true = 取消拉黑（主播页的「已拉黑」按钮点第二下会走这里）
                remove = bool(body.get("remove"))
                bl = _black_read()
                if remove:
                    if uid not in bl:
                        return self.send_json({"ok": True, "already": False,
                                               "black_uids": sorted(bl),
                                               "note": "该 uid 不在黑名单里"})
                    bl.discard(uid)
                    _black_write(bl)
                    # worker 内存里还留着这个 uid / 房间号（拉黑时加的），
                    # 不通知它就得等录制端重启才会放开；clear 指令两条都摘。
                    try:
                        _rid = int(body.get("room_id") or 0)
                    except (TypeError, ValueError):
                        _rid = 0
                    try:
                        _norec_write_cmd({"clear": True, "uid": uid, "room_id": _rid})
                    except Exception:
                        pass
                    return self.send_json({"ok": True, "removed": True,
                                           "black_uids": sorted(bl),
                                           "note": "已取消拉黑；之后寻播可以再录到他"})
                if uid in bl:
                    return self.send_json({"ok": True, "already": True,
                                           "black_uids": sorted(bl),
                                           "note": "该 uid 已在黑名单里"})
                bl.add(uid)
                _black_write(bl)
                # 拉黑 = 明确不要这个主播：常驻监控/优先/补位三张名单也摘掉，
                # 否则 monitor 会把「常驻监控」当例外照常开录，点了拉黑却没反应。
                dropped = _lists_drop_uid(uid)
                norec_gone = _norec_drop_uid(uid)
                # 实时停录指令：前端带 room_id 最好；没带就从录制库查这个 uid 正在录的房间
                rid = 0
                try:
                    rid = int(body.get("room_id") or 0)
                except (TypeError, ValueError):
                    rid = 0
                if not rid and os.path.exists(REC_DB):
                    try:
                        con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=5)
                        r = con.execute(
                            "SELECT room_id FROM sessions WHERE uid=? AND status='recording' "
                            "ORDER BY server_start DESC LIMIT 1", (uid,)).fetchone()
                        con.close()
                        rid = int(r[0]) if r else 0
                    except Exception:
                        rid = 0
                stopped = False
                try:
                    stop_path = os.path.join(REC_BASE, "data", "stop_rooms.jsonl")
                    os.makedirs(os.path.dirname(stop_path), exist_ok=True)
                    with open(stop_path, "a", encoding="utf-8") as f:
                        f.write(json.dumps({"uid": uid, "room_id": rid,
                                            "at": int(time.time())},
                                           ensure_ascii=False) + "\n")
                    stopped = rid > 0
                except Exception:
                    pass
                return self.send_json({"ok": True, "black_uids": sorted(bl),
                                       "stop_sent": stopped,
                                       "dropped_lists": dropped,
                                       "norec_cleared": norec_gone,
                                       "note": "已加入寻播黑名单"
                                               + ("，正在停止该场录制" if stopped else "")
                                               + ("，已移出" + "、".join(
                                                   _list_label(k) for k in dropped)
                                                  if dropped else "")})
            if u.path == "/api/sessions/merge":
                return self.api_sessions_merge()
            m = re.match(r"^/api/live/([0-9a-fA-F-]{8,40})/meta$", u.path)
            if m:
                return self.api_live_meta_update(m.group(1))
            m = re.match(r"^/api/live/([0-9a-fA-F-]{8,40})/split$", u.path)
            if m:
                return self.api_live_split(m.group(1))
            m = re.match(r"^/api/live/([0-9a-fA-F-]{8,40})/delete$", u.path)
            if m:
                return self.api_live_delete(m.group(1))
            m = re.match(r"^/api/live/([0-9a-fA-F-]{8,40})/shift$", u.path)
            if m:
                return self.api_live_shift(m.group(1))
            m = re.match(r"^/api/live/([0-9a-fA-F-]{8,40})/dedupe$", u.path)
            if m:
                # 整场去重：同一指纹（同毫秒+同类型+同 uid+同内容）只留一条。
                # 删掉「删除单条弹幕」之后，这里是处理重复的唯一入口（真删行）。
                host = (self.headers.get("Host") or "").split(":")[0]
                if host not in ("127.0.0.1", "localhost", "[::1]"):
                    return self.send_json({"error": "只允许本机操作"}, 403)
                sess = DB.find_session(m.group(1))
                if not sess:
                    return self.send_json({"error": "没有这场直播"}, 404)
                try:
                    import dedupe_session as DD
                    before, after, gone = DD.process_one(dict(sess), apply=True)
                except Exception as e:
                    return self.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)
                DB.drop_live_cache(m.group(1))     # 不清就是旧数据（页面上看不出变化）
                return self.send_json({"ok": True, "before": before,
                                       "after": after, "removed": gone})

            m = re.match(r"^/api/live/([0-9a-fA-F-]{8,40})/danmaku-delete$", u.path)
            if m:
                # 单条弹幕删除（墓碑）：写 _deleted_danmaku.json，/api/live 读取时过滤。
                # 不改源文件、不改索引；删错了把 _deleted_danmaku.json 里对应项去掉即可恢复。
                if not self._local_only():
                    return self.send_json({"error": "只允许本机操作"}, 403)
                try:
                    body = self._transfer_body()
                except Exception as e:
                    return self.send_json({"ok": False, "error": f"请求体不是 JSON：{e}"}, 400)
                keys = body.get("keys") or ([body.get("key")] if body.get("key") else [])
                keys = [str(k) for k in keys if k]
                if not keys:
                    return self.send_json({"ok": False, "error": "缺少 keys"}, 400)
                # key 形如 live_id|ts|type|uid|message；live_id 必须和路由一致
                lid = m.group(1)
                keys = [k for k in keys if k.startswith(lid + "|")]
                if not keys:
                    return self.send_json({"ok": False, "error": "key 不属于这一场"}, 400)
                n = deleted_add(keys)
                return self.send_json({"ok": True, "deleted": n, "keys": len(keys)})

            if u.path == "/api/channel/delete":
                # 删除主播：整频道退场。数据不真删——目录移进 _backups 保存，
                # 库表/索引里移除；可随时手工搬回去恢复
                host = (self.headers.get("Host") or "").split(":")[0]
                if host not in ("127.0.0.1", "localhost", "[::1]"):
                    return self.send_json({"error": "只允许本机操作"}, 403)
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "{}")
                except Exception:
                    return self.send_json({"ok": False, "error": "请求体不是 JSON"}, 400)
                try:
                    uid = int(body.get("uid") or 0)
                except (TypeError, ValueError):
                    uid = 0
                if uid <= 0:
                    return self.send_json({"ok": False, "error": "uid 无效"}, 400)
                chan_dir = DB.channel_dir(uid)
                if not os.path.isdir(chan_dir):
                    return self.send_json({"ok": False, "error": "backup 里没有这个主播的目录"}, 404)

                # 1) 正在录他的话先停掉（走拉黑指令通道）
                rec = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=10)
                rec.row_factory = sqlite3.Row
                try:
                    live_rooms = [dict(r) for r in rec.execute(
                        "SELECT room_id, live_key FROM sessions WHERE uid=? AND status='recording'",
                        (uid,)).fetchall()]
                except Exception:
                    live_rooms = []
                rec.close()
                try:
                    stop_path = os.path.join(REC_BASE, "data", "stop_rooms.jsonl")
                    os.makedirs(os.path.dirname(stop_path), exist_ok=True)
                    with open(stop_path, "a", encoding="utf-8") as f:
                        for x in live_rooms:
                            f.write(json.dumps({"uid": uid, "room_id": x["room_id"],
                                                "at": int(time.time())},
                                               ensure_ascii=False) + "\n")
                except Exception:
                    pass
                if live_rooms:
                    # 已经发了停录指令，但录制端是异步响应的（轮询）——
                    # 这时候继续删就会和录制端抢录制库的写锁，2026-12-09 那次
                    # 6 小时锁库就是这样加重的。先让用户等一下再点一次。
                    return self.send_json({
                        "ok": False,
                        "pending_stop": len(live_rooms),
                        "error": f"这个主播还在录（{len(live_rooms)} 场），已经发了停止指令。"
                                 f"等 30 秒左右确认停下来了，再点一次删除。",
                    }, 409)

                ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
                dest_root = os.path.join(DB.root, "_backups",
                                         f"channel_delete_{ts_tag}")
                moved_dir = ""

                # 3) state.db：删 sessions / channels
                st_removed = 0
                con = sqlite3.connect(DB.db_path, timeout=30)
                try:
                    st_removed = con.execute(
                        "DELETE FROM sessions WHERE channel_uid=?", (uid,)).rowcount
                    con.execute("DELETE FROM channels WHERE uid=?", (uid,))
                    con.commit()
                finally:
                    con.close()

                # 4) 录制库：删该 uid 的场次和事件
                rec_removed = 0
                con = sqlite3.connect(REC_DB, timeout=30)
                try:
                    # 这里没有 row_factory，必须按下标取；以前写 r["live_key"] 会抛
                    # TypeError，导致「目录和 state.db 已删、录制库/索引没清」的半删除。
                    keys = [r[0] for r in con.execute(
                        "SELECT live_key FROM sessions WHERE uid=?", (uid,)).fetchall()]
                    for k in keys:
                        rec_removed += con.execute(
                            "DELETE FROM events WHERE live_key=?", (k,)).rowcount
                    rec_removed += con.execute(
                        "DELETE FROM sessions WHERE uid=?", (uid,)).rowcount
                    con.commit()
                finally:
                    con.close()

                # 5) 索引：删该频道的事件分区/用户表/staging，重写 sessions.parquet
                ev_dir = os.path.join(DB.root, "_index", "events", f"channel={uid}")
                if os.path.isdir(ev_dir):
                    shutil.rmtree(ev_dir, ignore_errors=True)
                for extra in (os.path.join(DB.root, "_index", "actors", f"channel={uid}.parquet"),
                              os.path.join(DB.root, "_index", "actors", f"{uid}.parquet")):
                    if os.path.exists(extra):
                        try: os.remove(extra)
                        except OSError: pass
                for g in glob.glob(os.path.join(DB.root, "_index", "_staging", f"{uid}_*")):
                    shutil.rmtree(g, ignore_errors=True)
                sess_path = os.path.join(DB.root, "_index", "sessions.parquet")
                sess_removed = 0
                if os.path.exists(sess_path):
                    import duckdb
                    dcon = duckdb.connect()
                    try:
                        dcon.execute(f"""
                            COPY (SELECT * FROM read_parquet('{sess_path.replace(chr(92), "/")}')
                                  WHERE channel_uid <> {uid}
                                  ORDER BY start_ts DESC)
                            TO '{sess_path.replace(chr(92), "/")}.tmp'
                            (FORMAT PARQUET, COMPRESSION ZSTD)""")
                    finally:
                        dcon.close()
                    os.replace(sess_path + ".tmp", sess_path)
                # 6) 最后才移数据目录：前面几步失败时目录还在，可以原样重试。
                # （以前先移目录，一旦后面抛错就变成「半删除」，重试还会 404）
                if os.path.abspath(chan_dir).startswith(os.path.abspath(DB.root)):
                    os.makedirs(dest_root, exist_ok=True)
                    dst = os.path.join(dest_root, os.path.basename(chan_dir))
                    n = 2
                    while os.path.exists(dst):
                        dst = os.path.join(dest_root, f"{os.path.basename(chan_dir)} ({n})")
                        n += 1
                    try:
                        shutil.move(chan_dir, dst)
                        moved_dir = dst
                    except Exception as e:
                        return self.send_json({"ok": False, "error": f"目录移动失败: {e}"}, 500)

                return self.send_json({"ok": True, "uid": uid,
                                       "sessions_removed": st_removed,
                                       "events_removed": rec_removed,
                                       "moved_dir": moved_dir,
                                       "note": "主播已删除；数据备份在 " + (moved_dir or dest_root)})

            self.send_json({"error": "未知接口"}, 404)
        except ConnectionError:
            pass        # 浏览器断开（Windows 上是 ConnectionAbortedError），不必回包
        except Exception as e:
            try:
                import traceback
                traceback.print_exc()          # 500 时把栈打到控制台，否则只看到一行错误
                self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)
            except Exception:
                pass

    def api_add(self):
        """把主播加入「要抓」清单。唯一的写操作，只接受本机请求。"""
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost", "[::1]"):
            return self.send_json({"error": "只允许本机操作"}, 403)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode("utf-8", "replace") if n else "{}"
        try:
            body = json.loads(raw or "{}")
        except Exception:
            body = {}
        spec = body.get("uids") or body.get("uid") or ""
        if isinstance(spec, list):
            spec = ",".join(str(x) for x in spec)
        spec = str(spec)
        uids = [x for x in re.split(r"[,\s]+", spec) if x.strip().isdigit()]
        if not uids:
            return self.send_json({"error": "没识别到数字 UID"}, 400)

        cmd = [sys.executable, "-u", os.path.join(HERE, "backup_many.py"),
               "--db", os.path.join(DB.root, "state.db"), "--out", DB.root,
               "--add", ",".join(uids)]
        try:
            r = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=180)
            out = (r.stdout or "") + (r.stderr or "")
            return self.send_json({"ok": r.returncode == 0, "uids": uids,
                                   "log": out.strip().splitlines()[-12:]})
        except subprocess.TimeoutExpired:
            return self.send_json({"ok": False, "error": "拉取超时（源站太慢），稍后再试",
                                   "uids": uids}, 504)

    def _local_only(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost", "[::1]")

    def _read_json_body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode("utf-8", "replace") if n else "{}"
        try:
            body = json.loads(raw or "{}")
            return body if isinstance(body, dict) else {}
        except Exception:
            return {}

    def api_channel_resolve(self, uid):
        """uid → 主播名 / 直播间号（现问 B站，不写库）。

        首页「添加主播」面板用：填 uid 就自动把房间号、昵称带出来，
        顺便告诉用户本地库里是不是已经有了、有多少场。
        """
        try:
            u = int(str(uid or "").strip())
        except (TypeError, ValueError):
            return self.send_json({"ok": False, "error": "uid 只能是数字"}, 400)
        if u <= 0:
            return self.send_json({"ok": False, "error": "uid 无效"}, 400)
        try:
            d = _face_http(f"https://api.live.bilibili.com/live_user/v1/Master/info?uid={u}",
                           f"https://live.bilibili.com/{u}")
        except Exception as e:
            return self.send_json({"ok": False, "error": f"查询失败：{type(e).__name__}"}, 502)
        if int(d.get("code") or 0) != 0:
            return self.send_json({"ok": False,
                                   "error": d.get("message") or "B站说这个 UID 查不到"}, 404)
        data = d.get("data") or {}
        info = data.get("info") or {}
        if not (info.get("uname") or data.get("room_id")):
            # B站对不存在的 mid 也会返回 code 0，只是 info 空 —— 别让前端以为查到人了
            return self.send_json({"ok": False, "error": "B站查不到这个 UID"}, 404)
        # 本地已有的话把现状带回去，免得重复添加时用户不知道
        local = {}
        try:
            row = sqlite3.connect(DB.db_path, timeout=10).execute(
                "select coalesce(name,''), coalesce(room_id,0), coalesce(total_lives,0) "
                "from channels where uid=?", (u,)).fetchone()
            if row:
                local = {"name": row[0], "room_id": int(row[1] or 0),
                         "lives": int(row[2] or 0)}
        except Exception:
            pass
        return self.send_json({"ok": True, "uid": u,
                               "name": info.get("uname") or "",
                               "room_id": int(data.get("room_id") or 0),
                               "face": info.get("face") or "",
                               "follower": int(data.get("follower_num") or 0),
                               "local": local})

    def api_manual_channel(self):
        """手动加入主播：只写 channels 名单，不拉接口、不要求有场次。"""
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        body = self._read_json_body()
        spec = body.get("uids") or body.get("uid") or ""
        if isinstance(spec, list):
            spec = ",".join(str(x) for x in spec)
        uids = [int(x) for x in re.split(r"[,\s，]+", str(spec)) if str(x).strip().isdigit()]
        uids = [u for u in dict.fromkeys(uids) if 0 < u < 10**18]
        if not uids:
            return self.send_json({"ok": False, "error": "没识别到数字 UID"}, 400)
        if len(uids) > 200:
            return self.send_json({"ok": False, "error": "一次最多 200 个 UID"}, 400)

        name = str(body.get("name") or "").strip()[:80] if len(uids) == 1 else ""
        room = body.get("room_id") or body.get("roomId") or 0
        room_id = 0
        if len(uids) == 1 and str(room).strip():
            if not str(room).strip().isdigit():
                return self.send_json({"ok": False, "error": "直播间号只能是数字"}, 400)
            room_id = int(str(room).strip())
        wanted = body.get("wanted", True)
        if isinstance(wanted, str):
            wanted = wanted.strip().lower() not in ("0", "false", "no", "否", "")
        else:
            wanted = bool(wanted)

        items, errors = [], []
        for uid in uids:
            try:
                items.append(DB.upsert_manual_channel(uid, name, room_id, wanted))
            except Exception as e:
                errors.append(f"{uid}: {e}")
        return self.send_json({"ok": bool(items), "items": items, "errors": errors,
                               "note": "已写入主播名单，下次以 --wanted 模式备份时会自动带上"
                                       if wanted else "已写入主播名单（未加入备份队列）"})

    def api_remove_channel(self):
        """把无场次的主播从名单移除；有场次的不允许在这里删。"""
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        body = self._read_json_body()
        uid = body.get("uid")
        if not str(uid or "").isdigit() or int(uid) <= 0:
            return self.send_json({"ok": False, "error": "uid 无效"}, 400)
        try:
            return self.send_json(DB.remove_channel_from_list(int(uid)))
        except Exception as e:
            return self.send_json({"ok": False, "error": str(e)}, 500)

    def api_channel_alias(self):
        """给主播补曾用名：写 channels.name_former（顺带写 主播信息.json 的 names）。"""
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        body = self._read_json_body()
        uid, name = body.get("uid"), str(body.get("name") or "").strip()
        if not str(uid or "").isdigit() or int(uid) <= 0:
            return self.send_json({"ok": False, "error": "uid 无效"}, 400)
        try:
            return self.send_json(DB.add_former_name(int(uid), name))
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception as e:
            return self.send_json({"ok": False, "error": str(e)}, 500)

    def api_channel_alias_delete(self):
        """删掉一个曾用名：`channels.name_former` 和 `主播信息.json` 的 names 一起删。"""
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        body = self._read_json_body()
        uid, name = body.get("uid"), str(body.get("name") or "").strip()
        if not str(uid or "").isdigit() or int(uid) <= 0:
            return self.send_json({"ok": False, "error": "uid 无效"}, 400)
        if not name:
            return self.send_json({"ok": False, "error": "要删除的曾用名不能为空"}, 400)
        try:
            return self.send_json(DB.del_former_name(int(uid), name))
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception as e:
            return self.send_json({"ok": False, "error": str(e)}, 500)

    def api_channel_rename(self):
        """改主播昵称：直接改 channels.name 这一列（顺带写 主播信息.json 的 currentName）。

        场次信息.json 一个字都不动——每场「当时叫什么」保持原样。
        `reset: true` 表示恢复成最新一场用的名字。
        """
        if not self._local_only():
            return self.send_json({"error": "只允许本机操作"}, 403)
        body = self._read_json_body()
        try:
            uid = int(body.get("uid") or 0)
        except (TypeError, ValueError):
            uid = 0
        if uid <= 0:
            return self.send_json({"ok": False, "error": "uid 无效"}, 400)
        try:
            if body.get("reset"):
                out = DB.reset_channel_name(uid)
                out["note"] = "已恢复成最新一场用的名字"
                return self.send_json(out)
            try:
                room = int(body.get("room_id") or 0)
            except (TypeError, ValueError):
                room = 0
            out = DB.set_channel_name(uid, body.get("name") or "", room_id=room,
                                      base=str(body.get("fallback") or ""))
            return self.send_json(out)
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception as e:
            return self.send_json({"ok": False, "error": str(e)[:160]}, 500)

    def api_channel_action(self):
        """对单个主播：暂停 / 继续 / 插队 / 取消插队。"""
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost", "[::1]"):
            return self.send_json({"error": "只允许本机操作"}, 403)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode("utf-8", "replace") if n else "{}"
        try:
            body = json.loads(raw or "{}")
        except Exception:
            body = {}
        uid, action = body.get("uid"), body.get("action")
        if not str(uid).isdigit() or not action:
            return self.send_json({"error": "缺少 uid 或 action"}, 400)
        out = DB.set_channel_flag(int(uid), str(action))
        if not out:
            return self.send_json({"error": "动作无效或没有这个主播"}, 400)
        return self.send_json({"ok": True, "channel": out})

    def blind_stats(self, live: str = "", uid: str = "", source: str = "", top: int = 10) -> dict:
        """盲盒盈亏统计（读录制库 gift_records，主播名走 backup/state.db）。"""
        if not os.path.exists(REC_DB):
            return {"error": "录制库不存在"}
        try:
            con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
        except Exception as e:
            return {"error": str(e)}
        try:
            # 主播名：历史场次在 backup/state.db
            try:
                con.execute("ATTACH ? AS bak", (DB.db_path,))
                has_bak = True
            except Exception:
                has_bak = False
            join_sql = ("LEFT JOIN bak.sessions bs ON bs.live_id=g.live_key "
                        "LEFT JOIN bak.channels bc ON bc.uid=bs.channel_uid "
                        "LEFT JOIN sessions s ON s.live_key=g.live_key") if has_bak else \
                       "LEFT JOIN sessions s ON s.live_key=g.live_key"
            name_sql = "coalesce(bc.name, s.uname)" if has_bak else "s.uname"
            title_sql = "coalesce(bs.title, s.title)" if has_bak else "s.title"

            cond = ["is_blind=1"]
            args: list = []
            if live:
                cond.append("live_key=?")
                args.append(live)
            if uid:
                cond.append("uid=?")
                args.append(int(uid))
            if source in ("archive", "recorder"):
                cond.append("source=?")
                args.append(source)
            where = " AND ".join(cond)

            tot = con.execute(
                f"SELECT count(*) c, coalesce(sum(gift_value_coin),0) gv, "
                f"coalesce(sum(paid_value_coin),0) pv, count(DISTINCT live_key) n "
                f"FROM gift_records WHERE {where}", args).fetchone()

            users_gain = con.execute(
                f"SELECT uid, uname, count(*) c, sum(gift_value_coin) gv, sum(paid_value_coin) pv "
                f"FROM gift_records WHERE {where} GROUP BY uid "
                f"ORDER BY (sum(gift_value_coin)-sum(paid_value_coin)) DESC LIMIT ?",
                args + [top]).fetchall()
            users_loss = con.execute(
                f"SELECT uid, uname, count(*) c, sum(gift_value_coin) gv, sum(paid_value_coin) pv "
                f"FROM gift_records WHERE {where} GROUP BY uid "
                f"ORDER BY (sum(gift_value_coin)-sum(paid_value_coin)) ASC LIMIT ?",
                args + [top]).fetchall()
            sess = con.execute(
                f"SELECT g.live_key, {name_sql} AS uname, {title_sql} AS title, "
                f"count(*) c, sum(g.gift_value_coin) gv, sum(g.paid_value_coin) pv "
                f"FROM gift_records g {join_sql} WHERE g.is_blind=1"
                + (" AND g.live_key=?" if live else "")
                + (" AND g.uid=?" if uid else "")
                + (" AND g.source=?" if source in ("archive", "recorder") else "")
                + " GROUP BY g.live_key ORDER BY max(g.ts) DESC LIMIT ?",
                [x for x in (live or None, int(uid) if uid else None,
                             source if source in ("archive", "recorder") else None) if x is not None] + [top]
            ).fetchall()

            def u2d(r):
                return {"uid": r["uid"], "uname": r["uname"], "count": r["c"],
                        "gift_value": round((r["gv"] or 0) / 1000, 2),
                        "paid_value": round((r["pv"] or 0) / 1000, 2),
                        "profit": round(((r["gv"] or 0) - (r["pv"] or 0)) / 1000, 2)}

            def s2d(r):
                return {"live_key": r["live_key"], "uname": r["uname"] or "", "title": r["title"] or "",
                        "count": r["c"], "gift_value": round((r["gv"] or 0) / 1000, 2),
                        "paid_value": round((r["pv"] or 0) / 1000, 2),
                        "profit": round(((r["gv"] or 0) - (r["pv"] or 0)) / 1000, 2)}

            return {
                "summary": {
                    "count": tot["c"] or 0,
                    "gift_value": round((tot["gv"] or 0) / 1000, 2),
                    "paid_value": round((tot["pv"] or 0) / 1000, 2),
                    "profit": round(((tot["gv"] or 0) - (tot["pv"] or 0)) / 1000, 2),
                    "sessions": tot["n"] or 0,
                },
                "users_gain": [u2d(r) for r in users_gain],
                "users_loss": [u2d(r) for r in users_loss],
                "sessions": [s2d(r) for r in sess],
            }
        except Exception as e:
            return {"error": str(e)[:200]}
        finally:
            con.close()

    def redpacket_stats(self, uid: str = "", live: str = "", source: str = "",
                        top: int = 50, recent: int = 600) -> dict:
        """红包统计（读录制库 events 里 type=14 的行）：每人/每场 发送的每种红包的 次数/金额。

        速度：走 `idx_ev_type_ts(type, ts)` 索引；默认只统计最近 recent 秒（600 = 10 分钟）
        —— 「十分钟内发的红包」，WHERE type=14 AND ts>=? 走索引，实测毫秒级。
        recent=0 表示不限时间（最近全部，会退化为全表扫，慢）。
        聚合仍只扫一次后 Python 聚合（别写成多条聚合 SQL）。
        """
        try:
            recent = int(recent)
        except (TypeError, ValueError):
            recent = 600
        if not os.path.exists(REC_DB):
            return {"error": "录制库不存在"}
        try:
            con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=10)
        except Exception as e:
            return {"error": str(e)}
        try:
            cols = {r[1] for r in con.execute("PRAGMA table_info(events)")}
            has_extra = "extra" in cols
            cond = ["type=14"]
            args: list = []
            if live:
                cond.append("live_key=?")
                args.append(live)
            if uid:
                try:
                    cond.append("uid=?")
                    args.append(int(uid))
                except (TypeError, ValueError):
                    pass
            since_ms = 0
            if recent and recent > 0:
                since_ms = int((time.time() - recent) * 1000)
                cond.append("ts>=?")
                args.append(since_ms)
            where = " AND ".join(cond)
            sel = "SELECT live_key, ts, uid, uname, price" + (", extra" if has_extra else "")
            rows = con.execute(f"{sel} FROM events WHERE {where}", args).fetchall()
            # 场次主播名/标题（sessions 表小，直接全取）
            smeta = {}
            try:
                for lk, un, tt in con.execute("SELECT live_key, uname, title FROM sessions").fetchall():
                    smeta[lk] = (un or "", tt or "")
            except Exception:
                pass
            total_c = 0
            total_amt = 0.0
            total_ppl = 0
            sessions_set = set()
            senders_set = set()
            by_type = {}
            users = {}
            sess = {}
            type_names: dict = {}
            for lk, ts, uid2, uname, price, extra in (rows if has_extra else [r + ("",) for r in rows]):
                ex = {}
                if extra:
                    try:
                        ex = json.loads(extra) or {}
                    except Exception:
                        ex = {}
                rt = int(ex.get("rp_type", -1)) if ex.get("rp_type") is not None else -1
                _nm0 = str(ex.get("rp_type_name") or "")
                if _nm0:
                    type_names.setdefault(rt, _nm0)
                ppl = int(ex.get("rp_num") or 0)
                amt = float(price or 0)
                total_c += 1; total_amt += amt; total_ppl += ppl
                sessions_set.add(lk); senders_set.add(uid2 or 0)
                b = by_type.setdefault(rt, {"count": 0, "amount": 0.0, "people": 0})
                b["count"] += 1; b["amount"] += amt; b["people"] += ppl
                uu = users.setdefault(int(uid2 or 0), {"uid": int(uid2 or 0), "uname": uname or "", "count": 0,
                                                       "amount": 0.0, "people": 0, "by_type": {}})
                uu["count"] += 1; uu["amount"] += amt; uu["people"] += ppl
                ub = uu["by_type"].setdefault(str(rt), {"count": 0, "amount": 0.0})
                ub["count"] += 1; ub["amount"] += amt
                ss = sess.setdefault(lk, {"live_key": lk, "count": 0, "amount": 0.0, "people": 0,
                                          "ts": 0, "by_type": {}})
                ss["count"] += 1; ss["amount"] += amt; ss["people"] += ppl
                ss["ts"] = max(ss["ts"], int(ts or 0))
                sb = ss["by_type"].setdefault(str(rt), {"count": 0, "amount": 0.0})
                sb["count"] += 1; sb["amount"] += amt
            users_out = sorted(users.values(), key=lambda x: -x["amount"])[:int(top)]
            for u2 in users_out:
                u2["amount"] = round(u2["amount"], 2)
                for k2 in u2["by_type"]:
                    u2["by_type"][k2]["amount"] = round(u2["by_type"][k2]["amount"], 2)
            sess_out = sorted(sess.values(), key=lambda x: -x["ts"])[:int(top)]
            for x in sess_out:
                x["amount"] = round(x["amount"], 2)
                for k2 in x["by_type"]:
                    x["by_type"][k2]["amount"] = round(x["by_type"][k2]["amount"], 2)
                nm, ttl = smeta.get(x["live_key"], ("", ""))
                x["uname"] = nm; x["title"] = ttl
            return {
                "summary": {"count": total_c, "amount": round(total_amt, 2),
                            "sessions": len(sessions_set), "senders": len(senders_set),
                            "people": total_ppl},
                "has_extra": has_extra,
                "recent": recent, "since_ms": since_ms,
                "by_type": [{"type": t, "name": type_names.get(t, ""), "count": v["count"],
                             "amount": round(v["amount"], 2),
                             "people": v["people"]} for t, v in
                            sorted(by_type.items(), key=lambda kv: -kv[1]["count"])],
                "type_names": {str(k): v for k, v in type_names.items()},
                "users": users_out,
                "sessions": sess_out,
            }
        except Exception as e:
            return {"error": str(e)[:200]}
        finally:
            con.close()

    def user_blind(self, uid: int, top: int = 12) -> dict:
        """单个用户的盲盒盈亏（读录制库 gift_records，主播名走 backup/state.db）。"""
        if not os.path.exists(REC_DB):
            return {"error": "录制库不存在"}
        try:
            con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
        except Exception as e:
            return {"error": str(e)}
        try:
            try:
                con.execute("ATTACH ? AS bak", (DB.db_path,))
                has_bak = True
            except Exception:
                has_bak = False
            join_sql = ("LEFT JOIN bak.sessions bs ON bs.live_id=g.live_key "
                        "LEFT JOIN bak.channels bc ON bc.uid=bs.channel_uid "
                        "LEFT JOIN sessions s ON s.live_key=g.live_key") if has_bak else \
                       "LEFT JOIN sessions s ON s.live_key=g.live_key"
            name_sql = "coalesce(bc.name, s.uname)" if has_bak else "s.uname"
            title_sql = "coalesce(bs.title, s.title)" if has_bak else "s.title"

            tot = con.execute(
                "SELECT count(*) c, coalesce(sum(num),0) n, "
                "coalesce(sum(gift_value_coin),0) gv, coalesce(sum(paid_value_coin),0) pv, "
                "count(DISTINCT live_key) s "
                "FROM gift_records WHERE is_blind=1 AND uid=?", (uid,)).fetchone()

            gifts = con.execute(
                "SELECT gift_name, sum(num) n, sum(gift_value_coin) gv, "
                "sum(paid_value_coin) pv FROM gift_records "
                "WHERE is_blind=1 AND uid=? GROUP BY gift_name "
                "ORDER BY gv DESC LIMIT ?", (uid, top)).fetchall()

            sess = con.execute(
                f"SELECT g.live_key, {name_sql} AS uname, {title_sql} AS title, "
                f"{'coalesce(bc.uid, s.uid)' if has_bak else 's.uid'} AS channel, "
                f"count(*) c, sum(g.gift_value_coin) gv, sum(g.paid_value_coin) pv, "
                f"max(g.ts) t FROM gift_records g {join_sql} "
                f"WHERE g.is_blind=1 AND g.uid=? GROUP BY g.live_key "
                f"ORDER BY t DESC LIMIT ?", (uid, top)).fetchall()

            def coin(v):
                return round((v or 0) / 1000, 2)

            return {
                "uid": uid,
                "summary": {
                    "count": tot["c"] or 0,
                    "boxes": tot["n"] or 0,
                    "gift_value": coin(tot["gv"]),
                    "paid_value": coin(tot["pv"]),
                    "profit": round(coin(tot["gv"]) - coin(tot["pv"]), 2),
                    "sessions": tot["s"] or 0,
                },
                "gifts": [{"name": r["gift_name"] or "未知礼物", "num": r["n"] or 0,
                           "gift_value": coin(r["gv"]), "paid_value": coin(r["pv"]),
                           "profit": round(coin(r["gv"]) - coin(r["pv"]), 2)} for r in gifts],
                "sessions": [{"live_key": r["live_key"], "uname": r["uname"] or "",
                              "channel": r["channel"], "title": r["title"] or "",
                              "count": r["c"],
                              "gift_value": coin(r["gv"]), "paid_value": coin(r["pv"]),
                              "profit": round(coin(r["gv"]) - coin(r["pv"]), 2)} for r in sess],
            }
        except Exception as e:
            return {"error": str(e)[:200]}
        finally:
            con.close()

    def user_redpacket(self, uid: int, top: int = 12) -> dict:
        """单个用户发过的红包统计（读录制库 events type=14；走 idx_ev_uid(uid, ts) 快）。"""
        if not os.path.exists(REC_DB):
            return {"error": "录制库不存在"}
        try:
            con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=10)
        except Exception as e:
            return {"error": str(e)}
        try:
            cols = {r[1] for r in con.execute("PRAGMA table_info(events)")}
            has_extra = "extra" in cols
            sel = "SELECT live_key, ts, price" + (", extra" if has_extra else "")
            rows = con.execute(f"{sel} FROM events WHERE type=14 AND uid=?", (int(uid),)).fetchall()
            if not rows:
                return {"uid": int(uid), "summary": {"count": 0, "amount": 0.0, "sessions": 0,
                                                     "people": 0, "by_type": []}}
            # 场次 → 主播名/标题
            smeta = {}
            try:
                for lk, un, tt in con.execute("SELECT live_key, uname, title FROM sessions").fetchall():
                    smeta[lk] = (un or "", tt or "")
            except Exception:
                pass
            total_c = 0; total_amt = 0.0; total_ppl = 0
            by_type = {}; sess = {}
            for lk, ts, price, extra in (rows if has_extra else [r + ("",) for r in rows]):
                ex = {}
                if extra:
                    try:
                        ex = json.loads(extra) or {}
                    except Exception:
                        ex = {}
                rt = int(ex.get("rp_type", -1)) if ex.get("rp_type") is not None else -1
                nm = str(ex.get("rp_type_name") or "")
                ppl = int(ex.get("rp_num") or 0)
                amt = float(price or 0)
                total_c += 1; total_amt += amt; total_ppl += ppl
                b = by_type.setdefault(rt, {"type": rt, "name": nm, "count": 0, "amount": 0.0, "people": 0})
                if nm and not b["name"]:
                    b["name"] = nm
                b["count"] += 1; b["amount"] += amt; b["people"] += ppl
                ss = sess.setdefault(lk, {"live_key": lk, "count": 0, "amount": 0.0, "people": 0, "ts": 0, "by_type": {}})
                ss["count"] += 1; ss["amount"] += amt; ss["people"] += ppl
                ss["ts"] = max(ss["ts"], int(ts or 0))
                sb = ss["by_type"].setdefault(str(rt), {"count": 0, "amount": 0.0})
                sb["count"] += 1; sb["amount"] += amt
            sess_out = sorted(sess.values(), key=lambda x: -x["ts"])[:int(top)]
            for x in sess_out:
                x["amount"] = round(x["amount"], 2)
                for k in x["by_type"]:
                    x["by_type"][k]["amount"] = round(x["by_type"][k]["amount"], 2)
                nm, ttl = smeta.get(x["live_key"], ("", ""))
                x["uname"] = nm; x["title"] = ttl
            return {
                "uid": int(uid),
                "summary": {"count": total_c, "amount": round(total_amt, 2),
                            "sessions": len(sess), "people": total_ppl,
                            "by_type": [{"type": t, "name": v["name"], "count": v["count"],
                                         "amount": round(v["amount"], 2), "people": v["people"]}
                                        for t, v in sorted(by_type.items(), key=lambda kv: -kv[1]["count"])]},
                "sessions": sess_out,
            }
        except Exception as e:
            return {"error": str(e)[:200]}
        finally:
            con.close()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        path, qs = u.path, urllib.parse.parse_qs(u.query)
        try:
            if path.startswith("/api/"):
                return self.api(path, qs)
            if path == "/cover":
                return self.cover(qs)
            if path == "/" or path == "/index.html":
                return self.send_file(os.path.join(WEB_DIR, "index.html"))
            if path.startswith("/web/"):
                return self.send_file(os.path.join(WEB_DIR, path[5:]))
            return self.send_file(os.path.join(WEB_DIR, path.lstrip("/")))
        except BrokenPipeError:
            pass
        except ConnectionError:
            # Windows 上客户端强行断开抛 ConnectionAbortedError（不是 BrokenPipeError），
            # 再往里 send_json 只会二次抛错刷一屏 traceback，直接忽略。
            pass
        except Exception as e:
            try:
                self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)
            except Exception:
                pass

    def cover(self, qs):
        """封面：先找本地，没有就用站点记录的地址抓一次并归档。"""
        live = (qs.get("live") or [""])[0]
        uid = (qs.get("uid") or [""])[0]
        folder = (qs.get("folder") or [""])[0]

        if live:
            row = DB.cover_row(live)
            if row:
                uid, folder, url = row
                if folder:
                    p = os.path.join(DB.channel_dir(uid), folder, "封面.jpg")
                else:
                    p = os.path.join(DB.root, "_covers", live + ".jpg")
            else:
                self.send_error(404)
                return
        else:
            url = DB.cover_url(uid, folder) if uid.isdigit() and folder else ""
            p = os.path.join(DB.channel_dir(uid), folder, "封面.jpg") if folder else ""

        if p and not os.path.exists(p) and url:
            try:
                data = DB.fetch(url)
                if data and len(data) > 1024:
                    os.makedirs(os.path.dirname(p), exist_ok=True)
                    with open(p, "wb") as f:
                        f.write(data)
            except Exception:
                pass
        if not p or not os.path.exists(p):
            # 没有封面就返回一张 1x1 占位，前端自己画渐变
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_file(p, "image/jpeg")

    # ---- 直播回放 → 可导入 XML -------------------------------------------
    # 以前是独立服务（replay_import_web.py，8805）。集成进来的好处是：
    # 用站点自己的主播表搜人、场次/时间都取同一份 state.db、生成完直接给下载。
    # 字典只取本站归档观众（build_dict(with_fans=False)），不依赖粉丝牌库。

    def _replay(self):
        global _RI
        if _RI is None:
            import replay_import_web as RI   # noqa: PLC0415
            _RI = RI
        return _RI

    def api_replay_search(self, q):
        """主播联想：站点主播表（当前名 + 曾用名 + uid）。"""
        q = (q or "").strip()
        if not q:
            return {"ok": True, "items": []}
        out = []
        try:
            for x in (DB.channels(q, size=8).get("items") or []):
                out.append({"uid": int(x["uid"]), "name": x.get("name") or "",
                            "room_id": int(x.get("room_id") or 0),
                            "sessions": int(x.get("n") or 0)})
        except Exception:
            pass
        if not out and q.isdigit():
            out = [{"uid": int(q), "name": "", "room_id": 0, "sessions": 0}]
        return {"ok": True, "items": out}

    def api_replay_info(self, uid_s):
        if not self._local_only():
            return self.send_json({"ok": False, "error": "只允许本机操作"}, 403)
        if not str(uid_s or "").strip().isdigit():
            return self.send_json({"ok": False, "error": "uid 得是数字"}, 400)
        uid = int(uid_s)
        try:
            RI = self._replay()
            info = RI.channel_info(uid)
            reps = RI.list_replays(uid)
        except Exception as e:
            return self.send_json(
                {"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)
        if not reps:
            return self.send_json({
                "ok": False,
                "error": "这个主播的空间「系列」里没找到直播回放"
                         "（回放不在投稿列表里，也不一定每个主播都有）"}, 404)
        sess = RI.session_starts(uid)
        for v in reps:
            st, fd, ms = RI.suggest_start(v["title"], sess)
            v["suggest_start"] = st
            # 「有记录」看场次状态，不看目录：pending 大部分只有 state.db 一行，
            # 但开播秒是录制端记的真值，照样能用来对时间。
            v["matched"] = bool(ms)
            v["match_status"] = ms or ""
            v["folder"] = fd
            v["match_dir"] = bool(fd) and os.path.isdir(
                os.path.join(DB.root, str(uid), fd))
        return self.send_json({"ok": True, "info": info, "replays": reps,
                               "sessions": len(sess)})

    def api_replay_build(self):
        """{uid, room_id, items:[{bvid,title,start}]} → 生成 XML + zip，返回统计。"""
        if not self._local_only():
            return self.send_json({"ok": False, "error": "只允许本机操作"}, 403)
        body = self._read_json_body()
        try:
            uid = int(body.get("uid") or 0)
        except (TypeError, ValueError):
            uid = 0
        if uid <= 0:
            return self.send_json({"ok": False, "error": "uid 无效"}, 400)
        items = []
        for it in (body.get("items") or []):
            try:
                st = int(it.get("start") or 0)
            except (TypeError, ValueError):
                st = 0
            if st <= 0 or not str(it.get("bvid") or "").strip():
                continue
            items.append({"bvid": str(it["bvid"]).strip(),
                          "title": str(it.get("title") or ""),
                          "start": st})
        if not items:
            return self.send_json({"ok": False, "error": "没有可生成的场次（先勾选）"}, 400)
        # 几十场拉分P + 弹幕串行要几十秒~几分钟：同步等着，前端只会一直显示
        # 「生成中…」，看起来像点了没反应，用户还会再点一次 → 两份任务抢接口。
        # 改成后台任务：立刻返回 job id，进度用 /api/replay/job 轮询。
        try:
            r = self._replay().job_start(
                {"uid": uid, "room_id": body.get("room_id") or 0, "items": items},
                with_fans=False)
        except Exception as e:
            import traceback
            traceback.print_exc()
            return self.send_json(
                {"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)
        if r.get("ok") is False:
            return self.send_json(r, 400)
        return self.send_json(r)

    def api_replay_job(self, jid):
        """查询回放生成任务进度（前端每 1~2 秒轮一次）。"""
        if not self._local_only():
            return self.send_json({"ok": False, "error": "只允许本机操作"}, 403)
        try:
            j = self._replay().job_get(jid)
        except Exception as e:
            return self.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)
        if not j:
            return self.send_json({"ok": False, "error": "任务不存在或已过期"}, 404)
        return self.send_json(j)

    def api_replay_fixscan(self):
        """{uid} → 该主播所有场次的 crc 占位弹幕清单（预演，只读不写）。"""
        if not self._local_only():
            return self.send_json({"ok": False, "error": "只允许本机操作"}, 403)
        body = self._read_json_body()
        try:
            uid = int(body.get("uid") or 0)
        except (TypeError, ValueError):
            uid = 0
        if uid <= 0:
            return self.send_json({"ok": False, "error": "uid 无效"}, 400)
        try:
            # 和生成 XML 用同一份字典（只算归档观众），免得「生成时说查不到、
            # 回填时又查得到」这种对不上的情况
            return self.send_json(self._replay().fix_scan_all(uid, with_fans=False))
        except Exception as e:
            import traceback
            traceback.print_exc()
            return self.send_json(
                {"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)

    def api_replay_fixapply(self):
        """{uid, folders:[...]} → 把 crc 占位弹幕写回真实 uid/uname。

        每场都是整场原子重写（records.extra.jsonl.gz + events.parquet），
        写完后踢一次增量索引，站点的查询才能看到新 uid。
        """
        if not self._local_only():
            return self.send_json({"ok": False, "error": "只允许本机操作"}, 403)
        body = self._read_json_body()
        try:
            uid = int(body.get("uid") or 0)
        except (TypeError, ValueError):
            uid = 0
        if uid <= 0:
            return self.send_json({"ok": False, "error": "uid 无效"}, 400)
        folders = [str(x) for x in (body.get("folders") or []) if str(x or "").strip()]
        if not folders:
            return self.send_json({"ok": False, "error": "没有选中任何场次"}, 400)
        if len(folders) > 40:
            return self.send_json({"ok": False, "error": "一次最多 40 场，分批来"}, 400)
        try:
            r = self._replay().fix_apply_many(uid, folders, with_fans=False)
        except Exception as e:
            import traceback
            traceback.print_exc()
            return self.send_json(
                {"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)
        if r.get("fixed"):
            r["index_kicked"] = _kick_incremental_index()
        return self.send_json(r)

    def api_replay_zip(self, name):
        """只让下载本站生成的包，别拿它当任意文件读取。"""
        name = os.path.basename(str(name or ""))
        if not re.match(r"^replay_\d+_\d{8}-\d{6}\.zip$", name):
            return self.send_json({"ok": False, "error": "文件名不对"}, 400)
        p = os.path.join(REPLAY_OUT, name)
        if not os.path.exists(p):
            return self.send_json({"ok": False, "error": "这个包已经不在磁盘上了"}, 404)
        extra = {"Content-Disposition": f'attachment; filename="{name}"'}
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(os.path.getsize(p)))
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        with open(p, "rb") as f:
            while chunk := f.read(262144):
                self.wfile.write(chunk)

    # ---- API

    def api(self, path: str, qs):
        g = lambda k, d="": (qs.get(k) or [d])[0]
        gi = lambda k, d=0: int((qs.get(k) or [d])[0] or d)

        if path == "/api/avatar":
            return self.api_face(qs)

        if path == "/api/overview":
            return self.send_json(DB.overview())

        if path == "/api/channel/resolve":
            return self.api_channel_resolve(g("uid"))

        if path == "/api/replay/info":
            return self.api_replay_info(g("uid"))
        if path == "/api/replay/job":
            return self.api_replay_job(g("id"))
        if path == "/api/replay/zip":
            return self.api_replay_zip(g("name"))
        if path == "/api/replay/search":
            return self.send_json(self.api_replay_search(g("q")))

        if path == "/api/channels":
            return self.send_json(DB.channels(g("q"), g("sort", "sessions"),
                                              gi("page", 1), min(gi("size", 48), 200)))
        m = re.match(r"^/api/channel/(\d+)$", path)
        if m:
            uid = int(m.group(1))
            info = DB.channel(uid)
            if not info:
                # 不在早期频道名单里（比如录制端新抓的主播），回退录制库
                rec = RECDB.channel_info(uid)
                if rec:
                    # 主播页「拉黑主播」按钮要靠这个字段决定显示「拉黑」还是「已拉黑」
                    rec["black"] = uid in _black_read()
                    return self.send_json(rec)
                return self.send_json({"error": "没有这个频道"}, 404)
            sess = DB.sessions_of(uid)
            # 录制端新录的场次也要出现在主页：backup 完全没有这个主播时上面已回退，
            # 但「有备份历史 + 刚用录制端录了新场」的情况，sessions_of 只看 backup，
            # 新场次就被漏掉了——按 liveKey 去重后并进来。
            try:
                rec = RECDB.channel_info(uid)
                if rec:
                    # 去重键用 liveId（uuid5），不是 liveKey —— 两边格式不同
                    # （归档是 int，录制端是 "room_startTs" 字符串），以前拿 liveKey
                    # 比永远不命中，只是因为 RecDb 那边只返回 archived=0 才没露出重复。
                    backup_ids = {s.get("liveId") for s in sess if s.get("liveId")}
                    for rs in rec["sessions"]:
                        rid = recorder_live_id(rs.get("liveKey"))
                        if rid and rid in backup_ids:
                            continue          # 这场已经归档了，归档那份更全，不要重复列
                        rs["from_recorder"] = True
                        sess.append(rs)
                    sess.sort(key=lambda x: (x["start"] or 0), reverse=True)
            except Exception:
                pass
            total_dm = sum(s["danmakus"] for s in sess)
            total_in = sum(s["income"] for s in sess)
            span = (min((s["start"] for s in sess if s["start"]), default=0),
                    max((s["start"] for s in sess if s["start"]), default=0))
            info.update({"sessions": sess,
                         "black": uid in _black_read(),
                         "stats": {"count": len(sess), "danmaku": total_dm,
                                   "income": round(total_in, 2), "first": span[0],
                                   "last": span[1],
                                   "done": sum(1 for s in sess if s["status"] == "done")}})
            return self.send_json(info)

        m = re.match(r"^/api/live/([0-9a-fA-F-]{8,40})$", path)
        if m:
            sess = DB.find_session(m.group(1))
            if not sess:
                return self.send_json({"error": "没有这场直播"}, 404)
            if not os.path.isdir(os.path.join(DB.channel_dir(sess["channel_uid"]),
                                              sess["folder"] or "")):
                return self.send_json({"error": "这场还没下载", "meta": sess}, 409)
            src_req = (g("src", "auto") or "auto").strip().lower()
            if src_req not in ("auto", "parquet", "json", "msgpack", "extra"):
                src_req = "auto"
            recs, src_used, src_ms = DB.load_records(sess, src_req)
            if src_req != "auto" and src_used != src_req:
                return self.send_json({
                    "error": f"这一场没有 {DB.SRC_LABELS.get(src_req, src_req)} 这份数据",
                    "meta": sess,
                    "available": [k for k, _ in DB.available_sources(
                        os.path.join(DB.channel_dir(sess["channel_uid"]), sess["folder"] or ""))],
                }, 409)
            kw = g("kw").strip().lower()
            # 按表情名过滤时，URL 形态的同一表情（message="[https://...]"）也要算命中
            kw_urls = {"[" + u + "]" for u in emoji_urls_for_text(kw)} if kw else set()
            uid = g("uid").strip()
            types = [int(x) for x in g("types").split(",") if x.strip().isdigit()]
            hide_enter = g("enter", "0") == "0"
            # 2026-12-23：去掉 /api/live 的「自动去重」。之前默认把 type=0 弹幕按
            # (ts,type,uid,message) 合并成 1 条，结果前端「显示原始数据」点了和没点
            # 视觉上没区别，用户还以为数据丢了。现在按源数据原样返回（重叠的文件级
            # 重复已在索引层清理），是否去重交给"去重"按钮（真删行）决定。
            _dm_tomb = deleted_map()
            out = []
            for r in recs:
                t = r.get("type")
                if hide_enter and t == 4:
                    continue
                if types and t not in types:
                    continue
                if uid and str(r.get("uid")) != uid:
                    continue
                if kw and kw not in (r.get("message") or "").lower() \
                        and (r.get("message") or "") not in kw_urls:
                    continue
                # 墓碑：用户手动删过的单条，不再列出（源文件不动，只隐藏）
                if _dm_tomb.get(_del_key(sess.get("live_id") or "", r)):
                    continue
                out.append(r)
            offset, limit = gi("offset", 0), min(gi("limit", 200), 1000)
            order = (g("order", "desc") or "desc").strip().lower()
            # 默认最新在前（desc）：按 ts 显式排序，不依赖源文件的原始顺序
            out.sort(key=lambda r: int(r.get("ts") or 0), reverse=(order != "asc"))
            page = out[offset:offset + limit]
            _lid = sess.get("live_id") or ""
            return self.send_json({
                "meta": sess, "total": len(out), "offset": offset,
                "src": src_used, "srcLabel": DB.SRC_LABELS.get(src_used, src_used),
                "srcReq": src_req, "srcMs": round(src_ms, 1),
                "srcRaw": len(recs),
                "items": [{"ts": r.get("ts"), "type": r.get("type"),
                           "typeName": r.get("typeName") or TYPE_NAMES.get(r.get("type"), ""),
                           "uid": r.get("uid"), "uname": r.get("uname") or "",
                           "message": r.get("message") or "",
                           "emoji": r.get("emoji") or "",
                           # 房间维度：同一表情名在不同直播间是两张图，补图要按主播区分
                           "channel": sess.get("channel_uid"),
                           "payloadKind": r.get("payloadKind"),
                           "price": r.get("price") if r.get("type") in (1, 2, 3) else 0,
                           "delKey": _del_key(_lid, r)}
                          for r in page]})

        m = re.match(r"^/api/live/([0-9a-fA-F-]{8,40})/cover$", path)
        if m:
            return self.api_live_cover(m.group(1))

        m = re.match(r"^/api/export/([0-9a-fA-F-]{8,40})$", path)
        if m:
            return self.api_export(m.group(1), g)

        if path == "/api/img":
            return self.api_img_proxy()

        m = re.match(r"^/api/live/([0-9a-fA-F-]{8,40})/split-points$", path)
        if m:
            return self.api_live_split_points(m.group(1))

        m = re.match(r"^/api/live/([0-9a-fA-F-]{8,40})/sources$", path)
        if m:
            sess = DB.find_session(m.group(1))
            if not sess:
                return self.send_json({"error": "没有这场直播"}, 404)
            folder = os.path.join(DB.channel_dir(sess["channel_uid"]), sess["folder"] or "")
            avail = DB.available_sources(folder)
            got = {}
            for key, path_ in avail:
                recs, _used, ms = DB.load_records(sess, key, use_cache=False)
                got[key] = (recs, ms, path_)
            # 合并基准：所有来源的并集，按 (ts,type,uid,message) 去重。
            # 各来源缺多少条，就是它相对真实总量少了多少 —— 这正是判断
            # 「某个格式是否残缺」的唯一可靠依据。
            seen, merged = set(), []
            for key in _SRC_ORDER:
                for r in (got.get(key) or ([], 0, ""))[0]:
                    k = (r.get("ts"), r.get("type"), r.get("uid"), r.get("message") or "")
                    if k in seen:
                        continue
                    seen.add(k)
                    merged.append(r)
            rows = []
            base_n = len(merged)
            for key, path_ in avail:
                recs, ms, _p = got[key]
                by = {}
                for r in recs:
                    t = int(r.get("type") or 0)
                    by[t] = by.get(t, 0) + 1
                rows.append({
                    "src": key, "label": DB.SRC_LABELS.get(key, key),
                    "file": os.path.basename(path_),
                    "bytes": os.path.getsize(path_) if os.path.exists(path_) else 0,
                    "records": len(recs), "ms": round(ms, 1),
                    "danmaku": by.get(0, 0), "enter": by.get(4, 0),
                    "gift": by.get(1, 0), "guard": by.get(2, 0), "sc": by.get(3, 0),
                    "byType": {str(k): v for k, v in sorted(by.items())},
                    "missing": base_n - len(recs),
                    "sameAsBase": len(recs) == base_n,
                    "isBase": False,
                })
            by = {}
            for r in merged:
                t = int(r.get("type") or 0)
                by[t] = by.get(t, 0) + 1
            rows.append({
                "src": "union", "label": "合并基准（实时并集）", "file": "—", "bytes": 0,
                "records": base_n, "ms": 0, "danmaku": by.get(0, 0), "enter": by.get(4, 0),
                "gift": by.get(1, 0), "guard": by.get(2, 0), "sc": by.get(3, 0),
                "byType": {str(k): v for k, v in sorted(by.items())},
                "missing": 0, "sameAsBase": True, "isBase": True,
            })
            return self.send_json({"meta": sess, "sources": rows,
                                   "base": base_n,
                                   "hasParquet": any(r["src"] == "parquet" for r in rows)})

        m = re.match(r"^/api/live/([0-9a-fA-F-]{8,40})/top$", path)
        if m:
            sess = DB.find_session(m.group(1))
            if not sess:
                return self.send_json({"error": "没有这场直播"}, 404)
            recs = DB.records(sess)
            dm, pay, names = {}, {}, {}
            for r in recs:
                u = r.get("uid")
                if not u:
                    continue
                if r.get("type") == 0:
                    dm[u] = dm.get(u, 0) + 1
                    names[u] = r.get("uname") or names.get(u, "")
                elif r.get("type") in (1, 2, 3):
                    pay[u] = pay.get(u, 0) + float(r.get("price") or 0)
                    names[u] = r.get("uname") or names.get(u, "")
            top_dm = sorted(dm.items(), key=lambda x: -x[1])[:100]
            top_pay = sorted(pay.items(), key=lambda x: -x[1])[:100]
            return self.send_json({
                "danmaku": [{"uid": u, "uname": names.get(u, ""), "value": v} for u, v in top_dm],
                "paid": [{"uid": u, "uname": names.get(u, ""), "value": round(v, 2)}
                         for u, v in top_pay]})

        m = re.match(r"^/api/user/(\d+)/redpacket$", path)
        if m:
            return self.send_json(self.user_redpacket(int(m.group(1))))
        m = re.match(r"^/api/user/(\d+)/blind$", path)
        if m:
            return self.send_json(self.user_blind(int(m.group(1))))

        m = re.match(r"^/api/user/(\d+)/export$", path)
        if m:
            return self.api_user_export(int(m.group(1)), g)

        m = re.match(r"^/api/user/(\d+)$", path)
        if m:
            uid = int(m.group(1))
            if not DB.has_index:
                return self.send_json({"error": "还没有检索索引", "needIndex": True}, 409)
            ch = g("channel")
            types = [int(x) for x in g("types").split(",") if x.strip().lstrip("-").isdigit()]
            _order = (g("order", "desc") or "desc").strip().lower()
            data = DB.user_activity(
                uid,
                int(ch) if ch.isdigit() else None,
                types,
                gi("offset", 0),
                min(gi("limit", 300), 1000),
                order=_order,
            )
            # 录制端抓的场次不在备份索引里，这里并进来，否则只在录制里出现过的人查不到。
            # ⚠️ 同一场次录完后会被归档进索引，录制库里还留着一份，直接拼接会出现
            #    「同一秒同一条弹幕两条」（用户反馈过）。按 (uid, ts, message, type) 去重。
            try:
                rec = RECDB.user_events(uid, min(gi("limit", 300), 1000), gi("offset", 0),
                                        types, int(ch) if ch.isdigit() else None,
                                        order=_order)
                if rec["items"]:
                    merged = data["items"] + rec["items"]
                    seen, uniq = set(), []
                    for x in sorted(merged, key=lambda e: e["ts"], reverse=(_order != "asc")):
                        k = (x.get("uid"), x.get("ts"), x.get("message"), x.get("type"))
                        if k in seen:
                            continue
                        seen.add(k)
                        uniq.append(x)
                    dup = len(merged) - len(uniq)
                    data["items"] = uniq[:min(gi("limit", 300), 1000)]
                    data["total"] = max(0, (data.get("total") or 0) + rec["total"] - dup)
                    st = data.setdefault("stats", {})
                    st["sessions"] = (st.get("sessions") or 0) + len(
                        {x["live_key"] for x in rec["items"]})
            except Exception:
                pass
            return self.send_json({"uid": uid, **data})

        if path == "/api/search":
            q = g("q").strip()
            ch = resolve_channel_uid(g("channel"))
            uname = g("uname").strip() or None
            _uids = g("uid").strip()
            uid = int(_uids) if _uids.isdigit() and int(_uids) > 0 else None
            _order = (g("order", "desc") or "desc").strip().lower()
            _order = "asc" if _order == "asc" else "desc"
            # 四个条件（弹幕内容 q / 主播 channel / 发言人 uname 或 uid）只要有一个非空就查：
            # 以前要求 q 必填，用户想「只看某主播/某发言人的弹幕」还得先打个字。
            if not (q or ch or uname or uid):
                return self.send_json({"q": "", "channels": [], "sessions": [], "danmaku": [],
                                       "hits": 0, "index": DB.has_index})
            # 指定主播时，主播卡片和场次列表也只留这个人的——否则页面上半截还是
            # 全站结果，看着就像「指定主播没生效」；q 为空时卡片按空词不显示
            chs = DB.channels(q, size=12, uid=ch)["items"] if (q and ch) else (
                DB.channels(q, size=12)["items"] if q else [])
            sess = DB.search_sessions(q, 30, ch) if q else []
            out = {"q": q, "channels": chs, "sessions": sess, "danmaku": [],
                   "hits": 0, "index": DB.has_index}
            # 单字 LIKE 要把 5,174 万条全扫一遍（实测 7~14 s），没别的条件就明确提示，
            # 别静默返回 0 条让人以为「搜索坏了 / 指定主播没生效」。
            if len(q) < 2 and not (ch or uname or uid):
                out["note"] = "单字搜索太慢（全库要扫 5,000 多万条），请至少输入 2 个字，或加上「指定主播 / 发言人」缩小范围。"
                return self.send_json(out)
            if not DB.has_index:
                # 索引还没建，至少让录制内容可搜
                tsel0 = [x for x in g("types").split(",") if x.strip()]
                extra0 = RECDB.search(q, tsel0, 200, 0, ch)
                if extra0:
                    out["danmaku"] = extra0
                    out["hits"] = len(extra0)
                    out["recHits"] = len(extra0)
            else:
                try:
                    tsel = [x for x in g("types").split(",") if x.strip()]
                    exact = g("exact") == "1"
                    lim = max(1, min(gi("limit", 50), 200))   # 首屏默认 50 条，够看且省序列化
                    out["types"] = tsel or ["0"]
                    out["limit"] = lim
                    want_count = g("count") != "0"
                    if want_count:
                        out["danmaku"], hits, capped = DB.search_text(
                            q, ch, lim, tsel, 0, uname, exact,
                            with_total=True, count_cap=1000, uid=uid, order=_order)
                    else:
                        # 首屏也走「整批缓存」：一次扫出最多 1000 条，首屏 50 + 后续
                        # 「加载更多」都从内存切片（全扫只做一次，翻页不用再等）。
                        out["danmaku"] = DB.search_text_cached_page(
                            q, ch, tsel, 0, lim, uname, exact, uid=uid, order=_order)
                        hits, capped = 0, False
                    out["idxCount"] = len(out["danmaku"])   # 索引里这批的条数（翻页 offset 用它）
                    out["hits"] = hits
                    out["hitsCapped"] = capped             # True = 「至少 1000 条」，没数完
                    extra = RECDB.search(q, tsel, 50, 0, ch, exact)
                    if extra:
                        out["danmaku"] = sorted(out["danmaku"] + extra,
                                                key=lambda x: x["ts"], reverse=True)[:lim]
                        out["hits"] = (out["hits"] or 0) + len(extra)
                        out["recHits"] = len(extra)
                    # 索引里没有 emoji 列，名字形态的弹幕要在这里折算成图；
                    # 按每条的时间取「当时那张图」（主播换过表情包就不会张冠李戴）
                    enrich_emoji(out["danmaku"])
                except Exception as e:
                    msg = str(e)
                    out["indexError"] = msg[:200]
                    # 索引正在被别的进程重建（build_index 占着文件）时，读连接会开不出来。
                    # 以前这里只留一句 indexError，页面显示「0 条命中」，看着像搜索坏了。
                    if "already open" in msg or "正在使用此文件" in msg:
                        out["note"] = ("索引正在重建（另一个进程占着 danmakus.duckdb），"
                                       "这一下没搜到归档，等它跑完再搜一次即可。")
                        out["rebuilding"] = True
            return self.send_json(out)

        if path == "/api/search_count":
            # 首屏先出结果，条数单独再问一次（全站扫一遍 5~10 秒，不该挡着看内容）
            q = g("q").strip()
            _ch = resolve_channel_uid(g("channel"))
            _un = g("uname").strip() or None
            _u = g("uid").strip()
            _uid = int(_u) if _u.isdigit() and int(_u) > 0 else None
            if not (q or _ch or _un or _uid):
                return self.send_json({"hits": 0, "capped": False})
            try:
                hits, capped = DB.count_hits_capped(
                    q, _ch,
                    [x for x in g("types").split(",") if x.strip()],
                    _un, g("exact") == "1", cap=1000, uid=_uid)
            except Exception as e:
                return self.send_json({"hits": 0, "capped": False, "error": str(e)[:120]})
            return self.send_json({"hits": hits, "capped": capped})

        if path == "/api/search_danmaku":
            q = g("q").strip()
            tsel = [x for x in g("types").split(",") if x.strip()]
            offset = gi("offset", 0)
            limit = min(gi("limit", 200), 500)
            # 翻页必须带上和第一页一样的过滤条件，否则「加载更多」会翻出一堆别的直播间
            ch = resolve_channel_uid(g("channel"))
            uname = g("uname").strip() or None
            _u = g("uid").strip()
            uid = int(_u) if _u.isdigit() and int(_u) > 0 else None
            exact = g("exact") == "1"
            _order = (g("order", "desc") or "desc").strip().lower()
            _order = "asc" if _order == "asc" else "desc"
            items, total = [], 0
            # 单字也放行——翻页场景手上已经有过滤条件（主播 / 发言人），成本可控
            if (q or ch or uname or uid) and DB.has_index:
                try:
                    # 翻页不再数总数：页面首屏已经单独问过条数了，这里再数一遍
                    # 就是白扫 5,000 万行（实测多 5 秒）。
                    items = DB.search_text_cached_page(q, ch, tsel, offset, limit, uname, exact, uid=uid, order=_order)
                    total = 0
                except Exception as e:
                    return self.send_json({"items": [], "total": 0, "error": str(e)[:80]})
            if q and offset == 0:
                try:
                    extra = RECDB.search(q, tsel, limit, offset, ch, exact)
                    if extra:
                        merged = items + extra
                        seen, uniq = set(), []
                        for x in sorted(merged, key=lambda e: e["ts"], reverse=True):
                            k = (x.get("uid"), x.get("ts"), x.get("message"), x.get("type"))
                            if k in seen:
                                continue
                            seen.add(k)
                            uniq.append(x)
                        items = uniq[:limit]
                except Exception:
                    pass
            enrich_emoji(items)          # 翻页同样按时间折算表情
            return self.send_json({"items": items, "total": total,
                                   "offset": offset, "q": q, "types": tsel or ["0"]})

        if path == "/api/channel_progress":
            return self.send_json(DB.channel_progress(g("active") == "1"))

        if path == "/api/progress":
            return self.send_json(DB.progress())

        if path == "/api/health":
            return self.send_json(DB.health())

        if path == "/api/areas":
            # 分区目录（大分区 + 子分区），给设置页的树形分区选择用；一天缓存
            return self.send_json({"areas": area_tree(), "at": _AREA_TREE["at"]})

        if path == "/api/config" and self.command == "GET":
            try:
                with open(REC_CFG_PATH, encoding="utf-8") as f:
                    cfg = json.load(f)
            except Exception:
                cfg = {}
            safe = {k: (v if k != "cookie" else "") for k, v in cfg.items()
                    if k in ("poll_interval", "follow_ttl", "timeout", "max_rooms",
                             "proxy", "cookie", "recording_dir",
                             "discover", "discover_below", "discover_title_kw",
                             "discover_black_title_kw",
                             "discover_black_uname_kw", "discover_black_uids",
                             "discover_interval", "discover_idle_timeout",
                             "discover_cooldown", "discover_areas", "discover_black_areas",
                             "discover_after_follow", "follow_wait_timeout",
                             "priority_alive_interval", "fill_alive_interval")
                    or k in DISC_SRC_STR_KEYS | DISC_SRC_INT_KEYS}
            safe["cookie_set"] = bool(cfg.get("cookie"))
            # 录制优先级自由排序（高→低）；watch/discover 固定位不在此列
            safe["priority_order"] = list(cfg.get("priority_order") or [])
            # 名单自定义名称 {kind: 名称}（现在来自 recorder/lists/*.json 的 name 字段）
            try:
                safe["list_names"] = _list_names()
            except Exception:
                safe["list_names"] = {}
            # 哪些名单当前非空（前端据此隐藏空名单卡片与排序项）
            safe["list_has_targets"] = {k: _list_exists(k) for k in _all_list_kinds()}
            # 多账号配置：返回脱敏后的账号表（页面编辑用）+ 是否已启用多账号
            try:
                accts = _norm_accounts_web(cfg)
                safe["accounts"] = [{
                    "uid": a["uid"], "name": a["name"],
                    "enabled": bool(a["enabled"]),
                    "max_rooms": int(a["max_rooms"]),
                    "follow_enabled": bool(a.get("follow_enabled", True)),
                    "cookie_set": bool(a["cookie"]),
                    "cookie_hint": _mask_cookie(a["cookie"]),
                } for a in accts]
                safe["accounts_multi"] = bool(cfg.get("accounts"))
                safe["account_strategy"] = str(cfg.get("account_strategy") or "load")
                safe["max_rooms_total"] = _accounts_total(cfg) if cfg.get("accounts") else int(cfg.get("max_rooms") or 0)
                safe["accounts_config"] = [{
                    "uid": a["uid"], "name": a["name"], "enabled": bool(a["enabled"]),
                    "max_rooms": int(a["max_rooms"]),
                    "follow_enabled": bool(a.get("follow_enabled", True)),
                } for a in accts]
            except Exception:
                safe["accounts"] = []
            # 扫码登录状态（原版凭证文件）：已登录 / 可续期 / 已过期
            try:
                if BILI_LOGIN is not None:
                    auth = BILI_LOGIN.load_auth()
                    safe["login"] = {
                        "logged_in": bool(auth.get("cookie")),
                        "has_refresh_token": bool(auth.get("refresh_token")),
                        "updated_at": auth.get("updated_at") or 0,
                    }
                else:
                    safe["login"] = {"logged_in": False, "has_refresh_token": False, "updated_at": 0}
            except Exception:
                safe["login"] = {"logged_in": False, "has_refresh_token": False, "updated_at": 0}
            return self.send_json(safe)

        if path == "/api/stats":
            return self.send_json(DB.stats())

        if path == "/api/recorder":
            return self.send_json(RECORDER.status())

        if path == "/api/watch":
            return self.api_watch_get()

        if path == "/api/blacklist":
            # 寻播黑名单列表（设置页「黑名单主播」列表用）：uid + 本地已知昵称
            try:
                bl = sorted(_black_read())
            except Exception:
                bl = []
            names = {}
            try:
                names = _local_name_map(bl) or {}
            except Exception:
                names = {}
            # 主库没有的再从录制库 sessions 补一次
            miss = [u for u in bl if not str(names.get(u) or "").strip()]
            if miss and os.path.exists(REC_DB):
                try:
                    con = sqlite3.connect(f"file:{REC_DB}?mode=ro", uri=True, timeout=5)
                    qs = ",".join("?" for _ in miss)
                    for uid, uname in con.execute(
                            f"SELECT uid, uname FROM sessions WHERE uid IN ({qs}) "
                            f"AND COALESCE(uname,'')<>'' ORDER BY server_start DESC", miss):
                        u = int(uid)
                        if u not in names and str(uname or "").strip():
                            names[u] = str(uname).strip()
                    con.close()
                except Exception:
                    pass
            items = [{"uid": int(u), "uname": names.get(int(u)) or "",
                      "home": f"https://space.bilibili.com/{int(u)}"} for u in bl]
            return self.send_json({"ok": True, "count": len(items), "items": items})

        if path == "/api/lists":
            # 名单一次给全（24h 监控 / 优先录制 / 补位 / 名单1~3），录制页 10 秒刷一次
            try:
                cfg_now = json.load(open(REC_CFG_PATH, encoding="utf-8"))
            except Exception:
                cfg_now = {}
            accts = _norm_accounts_web(cfg_now)
            # 标签 = 各名单文件里的 name 字段（_list_label 自带默认名兜底）
            _kinds = _all_list_kinds()
            labels = {k: _list_label(k) for k in ["watch"] + _kinds}
            payload = {
                "ok": True,
                "list_labels": labels,
                "active_kinds": _list_active_kinds(),
                "watch_targets": len((_plist_read("watch").get("targets") or [])),
                "watch": self._watch_payload(),
                "accounts": [{"uid": a["uid"], "name": a.get("name") or a["uid"],
                              "enabled": bool(a.get("enabled", True)),
                              "cookie_set": bool(a.get("cookie")),
                              "follow_enabled": bool(a.get("follow_enabled", True))} for a in accts],
                "priority_order": list(cfg_now.get("priority_order") or []),
                "intervals": {
                    "follow_alive_interval": int(_cfg_int("follow_alive_interval", 30)),
                },
            }
            # 每个名单的 payload + 查询间隔，按当前已建名单动态生成（数量不限）
            for k in _kinds:
                payload[k] = self._plist_payload(k)
                payload["intervals"][k] = int(_cfg_int(k + "_alive_interval", 60))
            return self.send_json(payload)

        if path == "/api/list":
            _k = str((qs.get("kind") or qs.get("list") or ["watch"])[0]).strip()
            if _k != "watch" and not _valid_list_name(_k):
                return self.send_json({"ok": False, "error": "kind 无效（应为已建名单名）"}, 400)
            return self.send_json(self._plist_payload(_k))

        if path == "/api/blind":
            # 盲盒盈亏：实时录制 + 历史回填（gift_records 表）
            g = lambda k: (qs.get(k) or [""])[0]
            return self.send_json(self.blind_stats(
                g("live"), g("uid"), g("source"), min(int(g("top") or 10), 200)))

        if path == "/api/redpacket":
            # 红包统计（录制库 events type=14：每人/每场 各类型红包的 次数/金额）
            g = lambda k: (qs.get(k) or [""])[0]
            # recent：只统计最近 N 秒的红包（默认 600 = 10 分钟）；recent=0 = 不限时间
            _rec = g("recent") or "600"
            try:
                _rec_i = int(_rec)
            except (TypeError, ValueError):
                _rec_i = 600
            return self.send_json(self.redpacket_stats(
                g("uid"), g("live"), g("source"), min(int(g("top") or 50), 500), _rec_i))

        m = re.match(r"^/api/recorder/live/([A-Za-z0-9_\-]+)$", path)
        if m:
            d = RECORDER.session_detail(m.group(1), gi("offset", 0), min(gi("limit", 300), 1000))
            if d is None:
                return self.send_json({"error": "没有这场录制"}, 404)
            return self.send_json(d)

        if path == "/api/compare/recent":
            return self.api_compare_recent()

        if path == "/api/status":
            ov = DB.overview()
            # 多账号实时负载（未运行录制端/无账号时为空数组）
            try:
                _rs = _recorder_state()
                _stats = _rs.get("stats") if isinstance(_rs, dict) else {}
                _stats = _stats if isinstance(_stats, dict) else {}
                _by: dict[str, int] = {}
                for _r in ((_rs.get("rooms") if isinstance(_rs, dict) else None) or []):
                    _a = str((_r or {}).get("account") or "")
                    if _a:
                        _by[_a] = _by.get(_a, 0) + 1
                _out = []
                try:
                    with open(REC_CFG_PATH, encoding="utf-8") as _f:
                        _wc = json.load(_f)
                except Exception:
                    _wc = {}
                for _a in _norm_accounts_web(_wc):
                    _aid = _a["uid"]
                    _st = _stats.get(_aid) if isinstance(_stats.get(_aid), dict) else {}
                    _out.append({
                        "uid": _aid, "name": _a["name"],
                        "enabled": bool(_a["enabled"]),
                        "cookie_set": bool(_a["cookie"]),
                        "follow_enabled": bool(_a.get("follow_enabled", True)),
                        "max_rooms": int(_a["max_rooms"]),
                        "active": int(_st.get("active") if _st.get("active") is not None
                                      else _by.get(_aid, 0)),
                        "risked": bool(_st.get("risked", False)),
                        "risk_until": float(_st.get("risk_until") or 0),
                    })
                ov["accounts"] = _out
            except Exception:
                ov["accounts"] = []
            ov["pending"] = 0
            if DB.has_db:
                try:
                    ov["pending"] = DB.con.execute(
                        "SELECT count(*) FROM sessions WHERE status IN ('pending','meta')"
                    ).fetchone()[0]
                except Exception:
                    pass
            return self.send_json(ov)

        return self.send_json({"error": "未知接口"}, 404)


def _migrate_old_overrides() -> None:
    """旧版 data/_name_overrides.json → channels.name（一次性）。"""
    p = os.path.join(DB.root, "_name_overrides.json")
    if not os.path.exists(p):
        return
    try:
        with open(p, encoding="utf-8") as f:
            raw = json.load(f) or {}
    except Exception:
        raw = {}
    moved = 0
    for k, v in (raw.items() if isinstance(raw, dict) else []):
        try:
            uid = int(k)
        except (TypeError, ValueError):
            continue
        nm = DB._clean_name((v or {}).get("name") if isinstance(v, dict) else v)
        prev = (v or {}).get("prev", "") if isinstance(v, dict) else ""
        if not nm:
            continue
        try:
            DB.set_channel_name(uid, nm, base=str(prev or ""))
            moved += 1
        except Exception:
            continue
    try:
        os.replace(p, p + ".migrated")
    except Exception:
        pass
    log(f"旧改名表已迁移 {moved} 条（写进 channels.name + 主播信息.json，文件改名 .migrated）")


def _emoji_sweep_loop(period: int = 900):
    """每 15 分钟补一次表情历史（增量：只扫新出现/改过的场次）。

    面板抓取只能发现「现在变了」，改的时间点要靠归档记录里的时间戳；
    录制端一存档，这里就能把切换点钉准，不用等下次对照才想起来。
    """
    time.sleep(90)                       # 起来时先让索引/录制端安顿一下
    while True:
        try:
            kwargs = {"cwd": HERE}
            if os.name == "nt":
                kwargs["creationflags"] = 0x08000000
            subprocess.Popen([sys.executable, "-u",
                              os.path.join(HERE, "emoji_sweep.py"), "--apply", "--quiet"],
                             **kwargs)
        except Exception:
            pass
        time.sleep(max(60, int(period)))


def main(argv=None) -> int:
    import argparse
    p = argparse.ArgumentParser(description="BiliLiveDanmakuRec 本地站点（仿原站网页版）")
    p.add_argument("--root", default=DATA)
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--no-browser", action="store_true")
    a = p.parse_args(argv)

    global DB
    if not os.path.isdir(a.root):
        print(f"[!] 数据目录不存在：{a.root}（可先跑录制端产生，或把 data/ 拷进来）")
        return 1
    # 新用户（分发版不带 data/）第一次启动时还没有 state.db：自动建空库，
    # 不然首页/主播列表全部是「没有找到 state.db」。
    if ensure_state_db(os.path.join(a.root, "state.db")):
        print(f"[i] 已新建空数据库：{os.path.join(a.root, 'state.db')}")
    DB = Db(a.root)
    # 旧版把改名写在 data/_name_overrides.json；现在名字就是 channels.name，
    # 启动时搬一次然后把文件改名退休（当前通常是空的，搬完什么都不用做）。
    try:
        _migrate_old_overrides()
    except Exception as _e:
        log(f"旧改名表迁移跳过：{type(_e).__name__}: {_e}")
    try:
        _migrate_accounts_once()
    except Exception as _e:
        log(f"账号配置迁移跳过：{type(_e).__name__}: {_e}")

    port, srv = a.port, None
    # Windows 上 allow_reuse_address 会让第二个实例"共用"同一个端口，
    # 请求随机落到旧进程（表现为刚改的接口 501）。这里关掉，冲突就换端口。
    if os.name == "nt":
        ThreadingHTTPServer.allow_reuse_address = False
    for p in range(a.port, a.port + 12):        # 端口被占用就往后找一个
        try:
            srv = ThreadingHTTPServer((a.host, p), Handler)
            port = p
            break
        except OSError:
            continue
    if srv is None:
        print(f"[!] {a.host} 上 {a.port}~{a.port + 11} 都被占用了，换 --port 再试")
        return 1
    url = f"http://{a.host}:{port}/"
    print(f"BiliLiveDanmakuRec 本地站点：{url}")
    print(f"数据目录：{DB.root}")
    print(f"state.db：{'有' if DB.has_db else '没有'}｜检索索引：{'有' if DB.has_index else '没有'}")
    print("按 Ctrl+C 停止")
    # 录制端：网页起来顺手把它拉起来（已在跑则跳过，避免开第二个）
    # 但用户手动点过「停止录制」的，不要自作主张再拉起来。
    if os.path.exists(REC_STOP_MARK):
        print("录制端：上次是手动停止的（.recorder_stopped），本次不自动启动")
        r = {"ok": True, "already": True}
    else:
        try:
            r = RECORDER.start()
            if r.get("ok"):
                print(f"录制端：{'已在运行' if r.get('already') else '已启动 pid=' + str(r.get('pid'))}")
            else:
                print(f"录制端：启动失败 {r.get('error')}")
        except Exception as e:
            print(f"录制端：启动异常 {e}")
    # 看门狗：录制端万一自己崩了，30 秒内拉回来（用户主动停止时跳过）
    threading.Thread(target=_recorder_watchdog, daemon=True, name="recorder-watchdog").start()
    # 独立看门狗进程（watchdog.py）：webapp 自己被外部杀掉时也能把网页+录制端拉回来
    # （2026-12-27 06:53 webapp+worker+controller 被一起杀掉，网页内线程级看门狗也跟着死，
    #  停了 1 小时没人管）。这里 spawn 一个脱离进程组的 watchdog，没活才起。
    try:
        _spawn_watchdog()
    except Exception as _e:
        print(f"独立看门狗启动失败：{_e}")
    # 表情历史：新场次一进来就把「名字→图」的变化按记录时间补上
    threading.Thread(target=_emoji_sweep_loop, daemon=True, name="emoji-sweep").start()

    if not a.no_browser:
        try:
            import webbrowser
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    return 0


if __name__ == "__main__":
    sys.exit(main())
