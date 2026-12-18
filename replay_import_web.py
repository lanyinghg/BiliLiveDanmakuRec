#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""直播回放 → danmakus 可导入 XML 的本地工具（带网页界面）。

流程
    输入主播 uid
      → 从空间「系列」里展开全部直播回放（不是投稿列表，全站搜索也搜不到）
      → 汇总两边的身份字典：
           danmakus  该主播所有场次出现过的观众 (uid, uname)
           bilifansmedal  该主播有牌子的粉丝 (viewer_uid, name)
      → 把回放弹幕里的 crc32 反查成 uid（查不到就写 uid="0"）
      → 按你手填的「直播开始时间」+ 分P 偏移，还原绝对时间戳
      → 输出 v3 格式 XML，直接 `python import_xml.py <文件> --apply` 导入

启动
    python replay_import_web.py            # 默认 127.0.0.1:8801
    python replay_import_web.py --port 9000
"""
from __future__ import annotations

import argparse
import html
import io
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
import zipfile
import zlib
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "recorder"))

import wbi  # noqa: E402
import archive_recorder as AR  # noqa: E402

TZ = timezone(timedelta(hours=8))
CFG = os.path.join(HERE, "recorder", "config.json")
STATE_DB = os.path.join(HERE, "data", "state.db")
OUT_DIR = os.path.join(HERE, "data", "_replay_import")
FAN_DB = r"D:\bilifansmedal\fan_medal.sqlite3"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
TITLE_TIME_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日(\d{1,2})点")
SAFE_RE = re.compile(r'[\\/:*?"<>|\r\n\t]')

_cache: dict[str, tuple[float, object]] = {}


def _ck(key: str, ttl: float, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    v = fn()
    _cache[key] = (time.time(), v)
    return v


# ───────────────────────── 生成任务（后台线程 + 进度） ─────────────────────────
# 一场要拉「分P 列表 + 每个分P 的弹幕 XML」，几十场串行要几十秒到几分钟。
# 以前 `/api/replay/build` 是同步请求：前端 await 干等，看起来就是「点了没反应」，
# 而且用户以为没生效会再点一次，又起一份任务抢 B 站接口，两边都更慢。
# 现在 POST 立刻返回 job_id，后台线程跑 build，进度写进 _JOBS，前端轮询。
_JOBS: dict[str, dict] = {}
_JOBS_LOCK = threading.Lock()
_JOB_TTL = 1800          # 完成/失败的任务保留 30 分钟，够前端来取结果


def _job_cleanup(now: float | None = None) -> None:
    now = now or time.time()
    for jid in [k for k, v in _JOBS.items()
                if v.get("done") and now - float(v.get("finished") or v.get("started") or 0) > _JOB_TTL]:
        _JOBS.pop(jid, None)


def job_start(payload: dict, with_fans: bool = True) -> dict:
    """起一个后台生成任务，立刻返回 job_id。"""
    uid = int(payload.get("uid") or 0)
    items = payload.get("items") or []
    if uid <= 0:
        return {"ok": False, "error": "uid 无效"}
    if not items:
        return {"ok": False, "error": "没有可生成的场次"}
    with _JOBS_LOCK:
        _job_cleanup()
        # 同一套参数（主播 + 勾选的场次）还在跑 → 直接返回那个任务，
        # 别让用户点两次起两份互相抢 B 站接口。
        sig = (uid, tuple(sorted((str(x.get("bvid") or ""), int(x.get("start") or 0))
                                 for x in items)))
        for j in _JOBS.values():
            if (not j.get("done") and int(j.get("uid") or 0) == uid
                    and j.get("sig") == sig):
                return {"ok": True, "job": j["job"], "already": True,
                        "note": "同一批场次已经有一个生成任务在跑，接着等它"}
        jid = uuid.uuid4().hex[:12]
        job = {"job": jid, "uid": uid, "sig": sig, "total": len(items), "done_n": 0,
               "current": "", "started": time.time(), "finished": 0.0,
               "done": False, "ok": None, "result": None, "error": ""}
        _JOBS[jid] = job

    def work():
        t0 = time.time()
        res = None
        try:
            r = build(payload, with_fans=with_fans, on_progress=None, job=job)
            job["ok"] = bool(r.get("ok", True))
            res = r
            if r.get("ok") is False:
                job["error"] = r.get("error") or "生成失败"
        except Exception as e:
            import traceback
            traceback.print_exc()
            job["error"] = f"{type(e).__name__}: {e}"
            job["ok"] = False
        finally:
            job["finished"] = time.time()
            job["elapsed"] = round(job["finished"] - t0, 1)
            if isinstance(res, dict):
                res["elapsed"] = job["elapsed"]
            job["result"] = res
            job["done"] = True

    threading.Thread(target=work, daemon=True, name="replay-build-" + jid).start()
    return {"ok": True, "job": jid, "total": len(items)}


def job_get(jid: str) -> dict | None:
    _job_cleanup()
    with _JOBS_LOCK:
        j = _JOBS.get(str(jid or ""))
        if not j:
            return None
        return dict(j)


def cookie() -> str:
    try:
        return json.load(open(CFG, encoding="utf-8")).get("cookie", "")
    except Exception:
        return ""


def _hdr(ref: str) -> dict:
    return {"User-Agent": UA, "Referer": ref, "Cookie": cookie(),
            "Accept-Encoding": "identity"}


def jget(url: str, ref: str = "https://space.bilibili.com/") -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers=_hdr(ref)), timeout=20) as f:
        return json.loads(f.read().decode("utf-8"))


def bget(url: str, ref: str = "https://www.bilibili.com/") -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=_hdr(ref)), timeout=60) as f:
        return f.read()


def dm_xml(cid: int) -> str:
    b = bget(f"https://api.bilibili.com/x/v1/dm/list.so?oid={cid}")
    for w in (-15, 15):
        try:
            return zlib.decompress(b, w).decode("utf-8", "replace")
        except Exception:
            pass
    return b.decode("utf-8", "replace")


def crc32_of(uid: int) -> int:
    return zlib.crc32(str(uid).encode()) & 0xFFFFFFFF


def esc(s: str) -> str:
    return html.escape(s or "", quote=True)


# ───────────────────────── 主播 / 回放 ─────────────────────────

def channel_info(uid: int) -> dict:
    con = sqlite3.connect(STATE_DB, timeout=20)
    r = con.execute("select uid,name,room_id from channels where uid=?", (uid,)).fetchone()
    n_sess = con.execute("select count(*) from sessions where channel_uid=? and status='done'",
                         (uid,)).fetchone()[0]
    con.close()
    name, room = (r[1], r[2]) if r else ("", 0)
    if not room:
        try:
            d = jget(f"https://api.live.bilibili.com/live_user/v1/UserInfo/get_anchor_in_room?roomid=0&uid={uid}")
            room = int((d.get("data") or {}).get("room_id") or 0)
        except Exception:
            pass
    return {"uid": uid, "name": name or "", "room_id": int(room or 0), "sessions": n_sess}


def search_streamers(q: str, limit: int = 20) -> list[dict]:
    """主播名联想：danmakus 已录名单 + 粉丝库（现用名/曾用名/勋章名）。

    和 bilifansmedal 的 search_streamers 一个思路，但合进了本项目的主播表，
    这样「录过的」和「只见过牌子没录过」的都能搜到，后者也能点进去试。
    """
    q = (q or "").strip()
    if not q:
        return []
    like = f"%{q}%"
    out: dict[int, dict] = {}

    if os.path.exists(STATE_DB):
        con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True, timeout=20)
        for uid, name, room in con.execute(
                "select uid, coalesce(name,''), coalesce(room_id,0) from channels "
                "where name like ? or cast(uid as text)=? or cast(room_id as text)=? limit 40",
                (like, q, q)):
            out[int(uid)] = {"uid": int(uid), "name": name, "room_id": int(room or 0),
                             "recorded": True, "kind": "已录", "matched": name}
        con.close()

    if os.path.exists(FAN_DB):
        try:
            con = sqlite3.connect(f"file:{FAN_DB}?mode=ro", uri=True, timeout=20)
            rows = con.execute("""
                select s.uid, coalesce(s.name,''), coalesce(s.room_id,0), h.name, h.kind
                  from streamer s join (
                        select uid as euid, name, '现用名' as kind from streamer where name like ?
                        union all
                        select entity_uid, name, '曾用名' from name_history
                          where entity_type='streamer' and name like ?
                        union all
                        select streamer_uid, medal_name, '勋章' from medal_name_history
                          where medal_name like ?
                       ) h on h.euid = s.uid
                 limit 80""", (like, like, like)).fetchall()
            con.close()
            for uid, name, room, matched, kind in rows:
                k = int(uid)
                if k in out:
                    continue
                out[k] = {"uid": k, "name": name or "", "room_id": int(room or 0),
                          "recorded": False, "kind": kind, "matched": matched}
        except Exception:
            pass

    # 粉丝库命中但 danmakus 那边没被名字命中的（比如靠勋章名搜到的），
    # 再回查一次 channels，把「已录」和真实昵称补上
    left = [k for k, v in out.items() if not v["recorded"]]
    if left and os.path.exists(STATE_DB):
        try:
            con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True, timeout=20)
            mark = ",".join("?" * len(left))
            for uid, name, room in con.execute(
                    f"select uid, coalesce(name,''), coalesce(room_id,0) from channels "
                    f"where uid in ({mark})", left):
                it = out[int(uid)]
                it["recorded"] = True
                it["name"] = it["name"] or name
                it["room_id"] = it["room_id"] or int(room or 0)
            con.close()
        except Exception:
            pass

    items = list(out.values())
    items.sort(key=lambda x: (0 if x["name"] == q else 1, 0 if x["recorded"] else 1,
                              -len(x["name"] or "")))
    return items[:limit]


def list_replays(uid: int) -> list[dict]:
    # 翻系列页会 sleep(0.35) 逐页请求，几十~几百条回放要好几秒~几分钟；
    # 页面刷新/重复搜索时全量重拉毫无意义，缓存 5 分钟。
    return _ck(f"replays:{uid}", 300, lambda: _list_replays_raw(uid))


def _list_replays_raw(uid: int) -> list[dict]:
    d = jget(f"https://api.bilibili.com/x/space/series/list?mid={uid}&page_num=1&page_size=20")
    out: list[dict] = []
    for s in ((d.get("data") or {}).get("list") or []):
        m = s.get("meta") or {}
        if "回放" not in (m.get("name") or "") and "录像" not in (m.get("name") or ""):
            continue
        sid, total = m.get("series_id"), m.get("total") or 0
        pn = 1
        while len(out) < total + 30:
            a = jget(f"https://api.bilibili.com/x/series/archives?mid={uid}&series_id={sid}"
                     f"&only_normal=true&sort=desc&pn={pn}&ps=30")
            batch = ((a.get("data") or {}).get("archives") or [])
            if not batch:
                break
            for v in batch:
                out.append({"bvid": v.get("bvid"), "title": v.get("title") or "",
                            "duration": int(v.get("duration") or 0),
                            "pubdate": int(v.get("pubdate") or 0), "series": m.get("name") or ""})
            pn += 1
            time.sleep(0.35)
            if pn > 40:
                break
    out.sort(key=lambda v: v["pubdate"], reverse=True)
    return out


def session_starts(uid: int) -> list[tuple[int, str, int, str]]:
    """该主播所有场次：(开播秒, 目录名, 记录数, 状态)，只要 start_ts 有效就纳入。

    两个放宽都很重要：
    1. 不再只取 status='done'：库里有大批 pending/meta 场次（没数据或只剩封面），
       但开播时间是录制端记下来的**真实秒**。
    2. 不再要求 folder 非空：pending 场次里有一大批只有 state.db 记录、没建目录
       （灰泽满 223 场全是这种），时间照样是准的，只是没有弹幕可对齐。
    """
    con = sqlite3.connect(STATE_DB, timeout=20)
    rows = con.execute(
        "select coalesce(start_ts,0), coalesce(folder,''), coalesce(records,0), coalesce(status,'') "
        "from sessions where channel_uid=? and coalesce(start_ts,0)>0",
        (uid,)).fetchall()
    con.close()
    out = [(int(st) // 1000, fd, int(n or 0), stt or "") for st, fd, n, stt in rows if st]
    # 同一开播秒命中多个目录时，优先有数据的 done，其次记录数多的
    out.sort(key=lambda x: (x[0], x[3] != "done", -x[2]))
    return out


def suggest_start(title: str, sessions: list[tuple]) -> tuple[int, str, str]:
    """用归档场次把标题的「HH点」收紧到真实的开播秒；匹配不上就退回整点。

    返回 (开播秒, 目录名, 场次状态)。状态为空表示「没匹配到任何场次」，
    非空但目录没数据时，调用方据此判断时间可信、但没有原始弹幕可对齐。
    """
    m = TITLE_TIME_RE.search(title or "")
    if not m:
        return 0, "", ""
    try:
        base = int(datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4]), tzinfo=TZ).timestamp())
    except ValueError:
        return 0, "", ""
    best, folder, status = 0, "", ""
    for row in sessions:
        st, fd = row[0], row[1]
        stt = row[3] if len(row) > 3 else ""
        if abs(st - base) > 5400:
            continue
        d = abs(st - base)
        # 更近的优先；一样近时 done 优先于 pending/meta
        if (not best or d < abs(best - base)
                or (d == abs(best - base) and stt == "done" and status != "done")):
            best, folder, status = st, fd, stt
    return (best or base), folder, status


# ───────────────────────── crc32 字典 ─────────────────────────

def build_dict(uid: int, with_fans: bool = True) -> tuple[dict[int, tuple[int, str]], dict]:
    """crc32 → (uid, uname)。默认两块都查；主站集成时 with_fans=False，只用归档观众。"""
    d: dict[int, tuple[int, str]] = {}
    stat = {"archive": 0, "fans": 0}

    try:
        import duckdb
        con = sqlite3.connect(STATE_DB, timeout=20)
        folders = [r[0] for r in con.execute(
            "select folder from sessions where channel_uid=? and status='done' "
            "and folder is not null", (uid,))]
        con.close()
        paths = []
        for f in folders:
            p = f if os.path.isabs(f) else os.path.join(HERE, "data", str(uid), f, "events.parquet")
            if os.path.exists(p):
                paths.append(p.replace("\\", "/"))
        if paths:
            dk = duckdb.connect()
            dk.execute("set threads=4")
            for u, n in dk.execute(
                    f"select uid, any_value(uname) from read_parquet({paths!r}, union_by_name=true) "
                    f"where uid>0 group by uid").fetchall():
                if u:
                    d[crc32_of(int(u))] = (int(u), n or "")
            stat["archive"] = len(d)
    except Exception as e:
        stat["archive_err"] = f"{type(e).__name__}: {e}"

    if with_fans and os.path.exists(FAN_DB):
        try:
            con = sqlite3.connect(f"file:{FAN_DB}?mode=ro", uri=True, timeout=20)
            # 现役粉丝 + 已掉牌但被观测过的（observation 里还留着名字）
            rows = con.execute("""
                select uid, max(name) from (
                  select m.viewer_uid as uid, v.name as name from fan_medal m
                    left join viewer v on v.uid = m.viewer_uid where m.streamer_uid = ?
                  union all
                  select o.viewer_uid as uid, v.name as name from medal_observation o
                    left join viewer v on v.uid = o.viewer_uid where o.streamer_uid = ?
                ) group by uid""", (uid, uid)).fetchall()
            con.close()
            stat["fans_total"] = len(rows)
            n = 0
            for u, nm in rows:
                if u:
                    k = crc32_of(int(u))
                    if k not in d:
                        d[k] = (int(u), nm or "")
                        n += 1
            stat["fans"] = n
        except Exception as e:
            stat["fan_err"] = f"{type(e).__name__}: {e}"
    return d, stat


# ───────────────────────── 单场 crc32 校对 ─────────────────────────

# 和 replay_fixuid.py 保持同一套标记：UID=xxxxxxxx（crc码），兼容旧的 crc_xxxxxxxx
MARK_RE = re.compile(r"^(?:UID=([0-9a-fA-F]{8})(?:（crc码）)?|crc_([0-9a-fA-F]{8}))$")


def read_folder_rows(folder: str) -> list[dict]:
    import gzip
    gz = os.path.join(folder, "records.extra.jsonl.gz")
    jl = os.path.join(folder, "records.extra.jsonl")
    if os.path.exists(gz):
        f = gzip.open(gz, "rt", encoding="utf-8")
    elif os.path.exists(jl):
        f = open(jl, encoding="utf-8")
    else:
        return []
    out = []
    with f:
        for line in f:
            if line.strip():
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    return out

def list_sessions(uid: int) -> list[dict]:
    con = sqlite3.connect(STATE_DB, timeout=20)
    rows = con.execute(
        "select live_id, folder, title, start_ts, stop_ts, coalesce(records,0), "
        "coalesce(total_income,0), coalesce(cover_url,''), status from sessions "
        "where channel_uid=? and folder is not null and folder<>'' "
        "order by start_ts desc", (uid,)).fetchall()
    con.close()
    return [{"live_id": r[0], "folder": r[1], "title": r[2] or "", "start": int(r[3] or 0),
             "stop": int(r[4] or 0), "records": int(r[5] or 0),
             "income": float(r[6] or 0), "cover": r[7] or "", "status": r[8] or ""}
            for r in rows]


def _session_dir(uid: int, folder: str) -> str:
    """只允许 state.db 里登记过的 folder，挡住 ../ 穿越。"""
    ok = {s["folder"] for s in list_sessions(uid)}
    if folder not in ok:
        raise ValueError("这个场次不属于该主播")
    return os.path.join(HERE, "data", str(uid), folder)


def _dict_key(uid: int, with_fans: bool) -> str:
    """字典缓存键：带粉丝牌库和不带是两份，别互相污染。"""
    return f"dict:{uid}:{'fans' if with_fans else 'nofans'}"


def _scan_marks(d: str, dic: dict[int, tuple[int, str]]) -> tuple[int, int]:
    """一场里 crc 占位弹幕的 (总数, 当前字典能补回的条数)。

    先用字符串粗筛（只有含 `UID=`/`crc_` 的行才 parse json），一场几万条
    记录也是毫秒级；不像 read_folder_rows 那样把整场都展开成 dict。
    """
    import gzip
    gz = os.path.join(d, "records.extra.jsonl.gz")
    jl = os.path.join(d, "records.extra.jsonl")
    if os.path.exists(gz):
        f = gzip.open(gz, "rt", encoding="utf-8")
    elif os.path.exists(jl):
        f = open(jl, encoding="utf-8")
    else:
        return 0, 0
    mark = fix = 0
    try:
        with f:
            for line in f:
                if '"UID=' not in line and '"crc_' not in line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                m = MARK_RE.match((e.get("uname") or "").strip())
                if not m:
                    continue
                mark += 1
                if int(m.group(1) or m.group(2), 16) in dic:
                    fix += 1
    except (OSError, EOFError, UnicodeDecodeError):
        pass
    return mark, fix


def fix_scan_all(uid: int, with_fans: bool = True) -> dict:
    """扫这个主播**所有场次**里的 crc 占位弹幕，给一份可回填清单。

    回填是「名单涨了以后把之前 uid=0 的人补回来」，本来就不该一场一场点，
    所以主站直接给全量清单，再由前端分批写回。
    """
    dic, dstat = _ck(_dict_key(uid, with_fans), 300,
                     lambda: build_dict(uid, with_fans))
    sess = list_sessions(uid)
    rows = []
    for s in sess:
        d = os.path.join(HERE, "data", str(uid), s["folder"])
        mark, fix = _scan_marks(d, dic)
        if mark:
            rows.append({"folder": s["folder"], "title": s["title"],
                         "start": s["start"], "records": s["records"],
                         "mark": mark, "fix": fix})
    rows.sort(key=lambda r: (-(r["fix"]), -r["start"]))
    return {"ok": True, "uid": uid, "sessions": rows, "scanned": len(sess),
            "mark": sum(r["mark"] for r in rows), "fix": sum(r["fix"] for r in rows),
            "dict_size": len(dic), "dict": dstat}


def fix_apply_many(uid: int, folders: list[str], with_fans: bool = True) -> dict:
    """批量写回；一场失败不影响后面的场次。"""
    out, fixed = [], 0
    for f in folders:
        try:
            r = fix_apply(uid, f, with_fans)
        except Exception as e:                     # 单场出错就记下来，继续下一场
            r = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        n = int(r.get("fixed") or 0)
        fixed += n
        out.append({"folder": f, "ok": bool(r.get("ok")), "fixed": n,
                    "note": r.get("note") or r.get("error") or ""})
    return {"ok": True, "fixed": fixed, "done": len(out), "items": out}


def fix_scan(uid: int, folder: str, limit_samples: int = 12,
             with_fans: bool = True) -> dict:
    """预演：这一场里有多少 uid=0 的 crc 占位弹幕，能补回多少。"""
    d = _session_dir(uid, folder)
    recs = read_folder_rows(d)
    if not recs:
        return {"ok": True, "folder": folder, "total": 0, "mark": 0, "fix": 0,
                "samples": [], "note": "没读到 records 文件"}
    dic, dstat = _ck(_dict_key(uid, with_fans), 300,
                     lambda: build_dict(uid, with_fans))
    marks = []
    for r in recs:
        m = MARK_RE.match((r.get("uname") or "").strip())
        if m:
            marks.append((r, int(m.group(1) or m.group(2), 16)))
    fixed = [(r, crc) for r, crc in marks if crc in dic]
    samples = []
    for r, crc in marks[:limit_samples]:
        who = dic.get(crc)
        samples.append({"ts": int(r.get("ts") or 0), "crc": f"{crc:08x}",
                        "msg": (r.get("message") or "")[:60],
                        "uid": int(who[0]) if who else 0,
                        "name": (who[1] if who else "") or ""})
    return {"ok": True, "folder": folder, "total": len(recs), "mark": len(marks),
            "fix": len(fixed), "samples": samples, "dict": dstat,
            "dict_size": len(dic)}


def fix_apply(uid: int, folder: str, with_fans: bool = True) -> dict:
    """把命中的人写回 uid/uname，整场原子重写。"""
    d = _session_dir(uid, folder)
    recs = read_folder_rows(d)
    if not recs:
        return {"ok": False, "error": "没读到 records 文件"}
    dic, _ = _ck(_dict_key(uid, with_fans), 300,
                 lambda: build_dict(uid, with_fans))
    con = sqlite3.connect(STATE_DB, timeout=20)
    row = con.execute(
        "select live_id, title, start_ts, stop_ts, coalesce(total_income,0), "
        "coalesce(cover_url,'') from sessions where channel_uid=? and folder=? limit 1",
        (uid, folder)).fetchone()
    name = (con.execute("select coalesce(name,'') from channels where uid=?",
                        (uid,)).fetchone() or [""])[0]
    con.close()
    if not row:
        return {"ok": False, "error": "state.db 里找不到这个场次"}
    live_id, title, start_ts, stop_ts, income, cover = row
    fixed = 0
    for r in recs:
        m = MARK_RE.match((r.get("uname") or "").strip())
        if not m:
            continue
        who = dic.get(int(m.group(1) or m.group(2), 16))
        if who:
            r["uid"], r["uname"] = int(who[0]), who[1] or ""
            fixed += 1
    if not fixed:
        return {"ok": True, "fixed": 0, "note": "没有能补的，未改动"}
    paid = round(sum(float(x.get("price") or 0) for x in recs
                     if int(x.get("type") or 0) in (1, 2, 3)), 2)
    okk, info = AR.write_new_format(
        d, recs, live_key=AR._live_key(live_id), live_id=live_id,
        channel_uid=int(uid), channel_name=name or "", title=title or "",
        start_ts=int(start_ts or 0), stop_ts=int(stop_ts or 0),
        total_income=paid or income or 0, cover_url=cover or "")
    return {"ok": bool(okk), "fixed": fixed if okk else 0,
            "error": None if okk else info, "note": info}


# ───────────────────────── 生成 XML ─────────────────────────

DM_RE = re.compile(r'<d p="([^"]+)"[^>]*>(.*?)</d>', re.S)


def _iter_archive_msgs(folder: str):
    """按优先级产出一场的弹幕记录 (ts, uid, uname, message)。

    records.extra → events.parquet → 互动数据.json → 原始数据.msgpack。
    后面几种是「这个场次归档了、但没有 records.extra」时唯一的原时间来源，
    早先只看 records.extra，这些场次就退化成 crc32 猜 uid + 估算时间。
    """
    import gzip

    gz = os.path.join(folder, "records.extra.jsonl.gz")
    jl = os.path.join(folder, "records.extra.jsonl")
    pq = os.path.join(folder, "events.parquet")
    jp = os.path.join(folder, "互动数据.json")

    def _from_jsonl(openf):
        try:
            with openf() as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        e = json.loads(line)
                    except Exception:
                        continue
                    yield e
        except (OSError, EOFError, UnicodeDecodeError):
            # gz 还没写完 / 被截断：读到多少用多少
            return

    if os.path.exists(gz):
        yield from _from_jsonl(lambda: gzip.open(gz, "rt", encoding="utf-8"))
        return
    if os.path.exists(jl):
        yield from _from_jsonl(lambda: open(jl, encoding="utf-8"))
        return

    if os.path.exists(pq) and os.path.getsize(pq) > 500:
        try:
            import duckdb
            c = duckdb.connect()
            c.execute("set threads=2")
            rows = c.execute(
                f"select ts, uid, coalesce(uname,''), coalesce(message,'') "
                f"from read_parquet('{pq.replace(chr(92), '/')}') where type=0").fetchall()
            c.close()
            for ts, u, un, m in rows:
                yield {"ts": ts, "type": 0, "uid": u, "uname": un, "message": m}
            return
        except Exception:
            pass

    if os.path.exists(jp):
        try:
            with open(jp, encoding="utf-8") as f:
                for e in json.load(f).get("records") or []:
                    yield e
            return
        except Exception:
            pass

    try:
        from lib.event import read_raw, decode_full
        for e in decode_full(read_raw(folder), include_enter=False).get("danmakus") or []:
            yield e
    except Exception:
        return


def load_text_index(folder: str):
    """归档场次里「弹幕文本 → 原始(ts, uid, uname)」，外加「(uid,文本)」索引。

    回放里的弹幕本来就是从这场直播迁移过去的，所以拿文本就能把
    **原始毫秒时间戳和 uid** 找回来 —— 比 crc32 反查更准，也让
    导入时的去重键 (ts,type,uid,message) 能真正命中。
    """
    idx: dict[str, list[tuple[int, int, str]]] = {}
    by_uid: dict[tuple[int, str], list[tuple[int, int, str]]] = {}
    for e in _iter_archive_msgs(folder):
        if int(e.get("type") or 0) != 0:
            continue
        m = (e.get("message") or "").strip()
        if not m:
            continue
        rec = (int(e.get("ts") or 0), int(e.get("uid") or 0), e.get("uname") or "")
        idx.setdefault(m, []).append(rec)
        if rec[1]:
            by_uid.setdefault((rec[1], m), []).append(rec)
    for v in idx.values():
        v.sort()
    for v in by_uid.values():
        v.sort()
    return idx, by_uid


def _match_ts(lst: list, est_ms: int, used: list[bool], win: int = 3_600_000) -> int:
    """在候选里挑一个没被用过、且离估算时间最近的。"""
    import bisect
    keys = [c[0] for c in lst]
    i = bisect.bisect_left(keys, est_ms)
    best, bd = -1, win + 1
    for j in (i - 1, i, i + 1, i - 2, i + 2, i - 3, i + 3):
        if 0 <= j < len(lst) and not used[j]:
            d = abs(keys[j] - est_ms)
            if d < bd:
                best, bd = j, d
    return best


def collect(v: dict, start_ts: int, dic: dict, folder: str = "") -> dict:
    """把一个回放（多分P）的弹幕还原成绝对时间。"""
    # 缓存里可能是旧版本留下的单值（dict），这里统一强制成二元组，
    # 否则 `idx, by_uid = {...}` 会抛 "not enough values to unpack (expected 2, got 0)"
    pair = _ck(f"idx:{folder}", 900, lambda: load_text_index(folder)) if folder else ({}, {})
    if not (isinstance(pair, tuple) and len(pair) == 2):
        pair = ({}, {})
    idx, by_uid = pair
    if not isinstance(idx, dict):
        idx = {}
    if not isinstance(by_uid, dict):
        by_uid = {}
    used: dict[str, list[bool]] = {k: [False] * len(x) for k, x in idx.items()}
    used2: dict[tuple[int, str], list[bool]] = {k: [False] * len(x) for k, x in by_uid.items()}
    pl = jget(f"https://api.bilibili.com/x/player/pagelist?bvid={v['bvid']}")
    pages = pl.get("data") or []
    rows: list[tuple[int, int, str, str, int]] = []
    hit = miss = exact = 0
    offset_s = 0.0
    for p in pages:
        try:
            x = dm_xml(int(p["cid"]))
        except Exception as e:
            print(f"  ! {v['bvid']} P{p.get('page')} 拉取失败 {e}")
            continue
        items = []
        for pm, text in DM_RE.findall(x):
            f = pm.split(",")
            try:
                rel = float(f[0])
                crc = int(f[6], 16) if len(f) > 6 else 0
            except ValueError:
                continue
            msg = html.unescape(re.sub(r"<[^>]+>", "", text or "")).strip()
            if msg:
                items.append((rel, crc, msg))
        items.sort(key=lambda t: t[0])

        # 用本P前 800 条估一次偏移（分P之间的空档会被这一步吃掉）
        est_off = offset_s
        if idx:
            import collections
            cand = collections.Counter()
            for rel, _c, msg in items[:800]:
                for ts, _u, _n in (idx.get(msg) or ())[:12]:
                    d = ts / 1000.0 - (start_ts + est_off + rel)
                    if -1800 < d < 1800:
                        cand[round(d)] += 1
            if cand:
                est_off += cand.most_common(1)[0][0]

        for rel, crc, msg in items:
            est_ms = int((start_ts + est_off + rel) * 1000)
            u, un = 0, ""
            ts = est_ms
            who = dic.get(crc)                 # crc32 先反查出是谁
            if who:
                lst2 = by_uid.get((who[0], msg))   # 同一人 + 同一句话，几乎唯一
                if lst2:
                    j = _match_ts(lst2, est_ms, used2[(who[0], msg)])
                    if j >= 0:
                        used2[(who[0], msg)][j] = True
                        ts, u, un = lst2[j]
                        # 归档里可能有 uid=0 的旧记录，那种不算「对齐成功」
                        if u:
                            exact += 1
                        else:
                            u, un = 0, ""
            if not u:                          # 再退到纯文本匹配
                lst = idx.get(msg)
                if lst:
                    j = _match_ts(lst, est_ms, used[msg])
                    if j >= 0:
                        used[msg][j] = True
                        t2, u2, n2 = lst[j]
                        ts = t2
                        if u2:
                            u, un = u2, n2
                            exact += 1
            if not u:
                if who:
                    u, un = who
                    hit += 1
                else:
                    # 名单里没有这个人：uid 留 0，把 crc 码写进名字，
                    # 以后粉丝/观众名单更新了，按这个名字就能把弹幕捞出来重新反查
                    u, un = 0, f"UID={crc:08x}（crc码）"
                    miss += 1
            rows.append((ts, int(u or 0), un or "", msg, crc))
        offset_s += float(p.get("duration") or 0)
        time.sleep(0.25)
    rows.sort(key=lambda r: r[0])
    return {"rows": rows, "hit": hit, "miss": miss, "exact": exact,
            "pages": len(pages), "offset": offset_s, "idx": len(idx)}


def to_xml(meta: dict, rows: list[tuple[int, int, str, str, int]], start_ts: int) -> str:
    o = ['<?xml version="1.0" encoding="utf-8"?>', "<i>", "  <metadata>",
         f"    <room_id>{meta['room_id']}</room_id>",
         f"    <user_name>{esc(meta['name'])}</user_name>",
         f"    <room_title>{esc(meta['title'])}</room_title>",
         f"    <live_start_time>{start_ts * 1000}</live_start_time>",
         f"    <source>danmakus-replay</source>",
         f"    <bvid>{meta['bvid']}</bvid>",
         "  </metadata>"]
    for ts, u, un, msg, crc in rows:
        rel = round((ts / 1000.0) - start_ts, 3)
        # uid=0 的行，un 已经是「UID=xxxxxxxx（crc码）」，原样写进 user 属性
        label = un if u else (un or f"UID={crc:08x}（crc码）")
        o.append(f'  <d p="{rel},1,25,16777215,0,0,{crc:08x},0" uid="{u}" '
                 f'user="{esc(label)}" timestamp="{ts}">{esc(msg)}</d>')
    o.append("</i>")
    return "\n".join(o)


def build(payload: dict, with_fans: bool = True, on_progress=None, job: dict | None = None) -> dict:
    uid = int(payload["uid"])
    items = payload.get("items") or []
    if job is not None:
        job["total"] = len(items)
        job["current"] = "读取观众字典…"
    info = channel_info(uid)
    room_id = int(payload.get("room_id") or info["room_id"] or 0)
    if not room_id:
        return {"ok": False, "error": "拿不到该主播的房间号，无法生成可导入的 XML"}
    dic, dstat = build_dict(uid, with_fans)
    os.makedirs(OUT_DIR, exist_ok=True)
    sess = session_starts(uid)

    files, preview_lines = [], []
    total = thit = tmiss = texact = 0
    stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
    # 目录结构必须是 <uid>/<日期 时间 标题>/互动数据.xml：
    # import_pack 只认「互动数据.xml」或录播姬命名，散落的 <标题>.xml 会被静默忽略。
    batch = os.path.join(OUT_DIR, f"batch_{stamp}")
    for idx_it, it in enumerate(items):
        title = it.get("title") or ""
        start_ts = int(it["start"])
        if job is not None:
            job["current"] = (title or it.get("bvid") or "")[:40]
        if on_progress:
            try:
                on_progress(idx_it, len(items), title)
            except Exception:
                pass
        v = {"bvid": it["bvid"], "title": title}
        _st, folder, _ms = suggest_start(title, sess)
        # state.db 的 folder 只是「日期 标题」，真实路径还要带上 uid 这一层
        fdir = ""
        if folder:
            fp = folder if os.path.isabs(folder) else os.path.join(HERE, "data", str(uid), folder)
            if os.path.isdir(fp):
                fdir = fp
        r = collect(v, start_ts, dic, fdir)
        # 匹配到库里某一场、但拿不到原始弹幕 → 时间可信，数据只能靠 crc 反查。
        # 目录里没数据时导入是「补」，有数据但时间对不上才是「重复」。
        approx = bool(_ms) and r.get("idx", 0) == 0
        if not r["rows"]:
            files.append({"bvid": it["bvid"], "title": title, "count": 0, "hit": 0, "miss": 0,
                          "approx": approx})
            if job is not None:
                job["done_n"] = idx_it + 1
            continue
        d = datetime.fromtimestamp(start_ts, TZ)
        sname = f"{d:%Y-%m-%d %H-%M-%S} {SAFE_RE.sub('_', title)[:60]}".strip()
        xml = to_xml({"room_id": room_id, "name": info["name"], "title": title,
                      "bvid": it["bvid"]}, r["rows"], start_ts)
        sdir = os.path.join(batch, str(uid), sname)
        os.makedirs(sdir, exist_ok=True)
        path = os.path.join(sdir, "互动数据.xml")
        with open(path, "w", encoding="utf-8") as f:
            f.write(xml)
        total += len(r["rows"])
        thit += r["hit"]
        tmiss += r["miss"]
        texact += r["exact"]
        files.append({"bvid": it["bvid"], "title": title, "count": len(r["rows"]),
                      "hit": r["hit"], "miss": r["miss"], "exact": r["exact"],
                      "pages": r["pages"], "approx": approx, "idx": r.get("idx", 0),
                      "file": os.path.join(str(uid), sname, "互动数据.xml").replace("\\", "/"),
                      "download": sname, "start": start_ts,
                      "end": int(r["rows"][-1][0] / 1000)})
        if len(preview_lines) < 24:
            preview_lines += xml.split("\n")[:24]
        if job is not None:
            job["done_n"] = idx_it + 1

    if job is not None:
        job["current"] = "打包 zip…"
    zpath = os.path.join(OUT_DIR, f"replay_{uid}_{stamp}.zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            p = os.path.join(batch, f["file"].replace("/", os.sep)) if f.get("file") else ""
            if p and os.path.exists(p):
                z.write(p, f["file"])
    return {"ok": True, "uid": uid, "name": info["name"], "room_id": room_id,
            "files": files, "total": total, "hit": thit, "miss": tmiss, "exact": texact,
            "approx": sum(1 for f in files if f.get("approx")),
            "dict": dstat, "zip": os.path.basename(zpath),
            "preview": "\n".join(preview_lines),
            "batch": batch, "out_dir": OUT_DIR}


# ───────────────────────── HTTP ─────────────────────────

class H(BaseHTTPRequestHandler):
    server_version = "replay-import/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/":
            return self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        if u.path == "/api/info":
            try:
                uid = int(q.get("uid", ["0"])[0])
                if not uid:
                    return self._json({"ok": False, "error": "uid 不合法"})
                info = channel_info(uid)

                def _load():
                    reps = list_replays(uid)
                    sess = session_starts(uid)
                    for v in reps:
                        st, fd, ms = suggest_start(v["title"], sess)
                        v["suggest_start"] = st
                        # 「有记录」看状态，不看目录：pending 场次常常没建目录，
                        # 但开播秒仍然是录制端的真实值，不能因为没目录就当没这回事。
                        v["matched"] = bool(ms)
                        v["folder"] = fd
                        v["match_status"] = ms or ""
                        v["match_dir"] = bool(fd) and os.path.isdir(
                            os.path.join(HERE, "data", str(uid), fd))
                    return reps, len(sess)

                reps, nsess = _ck(f"rep:{uid}", 300, _load)
                dic, dstat = _ck(_dict_key(uid, True), 300,
                                 lambda: build_dict(uid, True))
                return self._json({"ok": True, "info": info, "replays": reps,
                                   "sessions": nsess,
                                   "dict": {"size": len(dic), **dstat}})
            except Exception as e:
                return self._json({"ok": False, "error": f"{type(e).__name__}: {e}"})
        if u.path == "/api/search":
            try:
                return self._json({"ok": True, "items": search_streamers(
                    q.get("q", [""])[0], int(q.get("limit", ["20"])[0]))})
            except Exception as e:
                return self._json({"ok": False, "error": f"{type(e).__name__}: {e}"})
        if u.path == "/api/sessions":
            try:
                uid = int(q.get("uid", ["0"])[0])
                if not uid:
                    return self._json({"ok": False, "error": "uid 不合法"})
                return self._json({"ok": True, "sessions": list_sessions(uid)})
            except Exception as e:
                return self._json({"ok": False, "error": f"{type(e).__name__}: {e}"})
        if u.path == "/download":
            name = os.path.basename(q.get("f", [""])[0])
            p = os.path.join(OUT_DIR, name)
            if not os.path.exists(p):
                return self._send(404, b"not found", "text/plain")
            data = open(p, "rb").read()
            return self._send(200, data, "application/octet-stream",
                              {"Content-Disposition": f'attachment; filename="{name}"'})
        return self._send(404, b"not found", "text/plain")

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        except Exception as e:
            return self._json({"ok": False, "error": f"bad json: {e}"})
        if u.path == "/api/build":
            try:
                return self._json(build(payload))
            except Exception as e:
                import traceback
                tb = traceback.format_exc()
                traceback.print_exc()
                # 落一份带行号的堆栈，下次报错不用再靠猜
                try:
                    lp = os.path.join(OUT_DIR, "last_error.log")
                    os.makedirs(OUT_DIR, exist_ok=True)
                    with open(lp, "a", encoding="utf-8") as f:
                        f.write(f"\n[{datetime.now(TZ):%Y-%m-%d %H:%M:%S}] uid="
                                f"{payload.get('uid')} items={len(payload.get('items') or [])}\n{tb}")
                except Exception:
                    pass
                lines = [l.strip() for l in tb.strip().split("\n") if l.strip().startswith("File ")]
                where = lines[-1] if lines else ""
                return self._json({"ok": False,
                                   "error": f"{type(e).__name__}: {e}",
                                   "where": where})
        if u.path == "/api/fixscan":
            try:
                return self._json(fix_scan(int(payload["uid"]), payload["folder"]))
            except Exception as e:
                return self._json({"ok": False, "error": f"{type(e).__name__}: {e}"})
        if u.path == "/api/fixapply":
            try:
                return self._json(fix_apply(int(payload["uid"]), payload["folder"]))
            except Exception as e:
                return self._json({"ok": False, "error": f"{type(e).__name__}: {e}"})
        return self._json({"ok": False, "error": "unknown"}, 404)


PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>直播回放 → danmakus XML</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f6f7f9;color:#1f2328;font:14px/1.55 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:28px 22px 80px}
h1{font-size:19px;margin:0 0 4px;font-weight:600}
.sub{color:#6b7280;font-size:12.5px;margin-bottom:20px}
.card{background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:18px 20px;margin-bottom:16px}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
input[type=text],input[type=number],input[type=datetime-local]{
  border:1px solid #d5d9df;border-radius:8px;padding:7px 10px;font:13px/1.4 inherit;background:#fff;color:#1f2328}
input[type=datetime-local]{font-variant-numeric:tabular-nums}
button{border:1px solid #d5d9df;background:#fff;border-radius:8px;padding:7px 14px;font:13px inherit;cursor:pointer;color:#1f2328}
button.primary{background:#1f6feb;border-color:#1f6feb;color:#fff}
button.primary:disabled{opacity:.5;cursor:default}
button:hover:not(:disabled){filter:brightness(.97)}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;font-weight:500;color:#6b7280;font-size:12px;padding:6px 8px;border-bottom:1px solid #eceff3;position:sticky;top:0;background:#fff}
td{padding:7px 8px;border-bottom:1px solid #f2f4f7;vertical-align:middle}
tr.sel td{background:#f3f7ff}
.tbl{max-height:440px;overflow:auto;border:1px solid #eceff3;border-radius:10px}
.tag{display:inline-block;font-size:11px;padding:1px 6px;border-radius:5px;background:#eef2f6;color:#57606a}
.tag.ok{background:#e7f6ec;color:#1a7f37}
.tag.warn{background:#fff4e5;color:#9a6700}
.mono{font-family:ui-monospace,Consolas,monospace;font-size:12px}
pre{background:#0f172a;color:#d6e2f0;border-radius:10px;padding:14px;overflow:auto;font-size:12px;line-height:1.5;max-height:340px}
.kpi{display:flex;gap:26px;flex-wrap:wrap;margin:6px 0 12px}
.kpi div b{font-size:19px;font-weight:600;font-variant-numeric:tabular-nums}
.kpi div span{display:block;color:#6b7280;font-size:11.5px}
.hint{color:#6b7280;font-size:12px}
.err{color:#b42318;background:#fff1f0;border:1px solid #ffd7d5;padding:10px 12px;border-radius:8px;font-size:13px}
.spin{display:inline-block;width:13px;height:13px;border:2px solid #cfd6df;border-top-color:#1f6feb;border-radius:50%;animation:s 1s linear infinite;vertical-align:-2px;margin-right:6px}
@keyframes s{to{transform:rotate(360deg)}}
.acbox{position:relative}
.sug{position:absolute;left:0;top:calc(100% + 6px);width:392px;background:#fff;border:1px solid #e5e7eb;
  border-radius:10px;box-shadow:0 10px 28px rgba(15,23,42,.10);max-height:336px;overflow:auto;z-index:40;padding:5px}
.sug .it{display:flex;align-items:center;gap:8px;padding:7px 9px;border-radius:7px;cursor:pointer;font-size:13px}
.sug .it:hover,.sug .it.on{background:#f3f7ff}
.sug .nm{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sug .uid{color:#8b949e;font:11.5px ui-monospace,Consolas,monospace}
.sug .em{color:#8b949e;font-size:12.5px;padding:10px 9px}
</style></head>
<body><div class="wrap">
<h1>直播回放 → danmakus 可导入 XML</h1>
<div class="sub">空间「系列」里的直播回放 · crc32 反查 uid（查不到写 0）· 手填开播时间
  <span style="color:#8b949e;font:11.5px ui-monospace,Consolas,monospace">v2026-12-11.0355</span></div>

<div class="card">
  <div class="row">
    <div class="acbox">
      <input id="uid" type="text" placeholder="主播名 / uid / 房间号" style="width:300px"
             autocomplete="off" spellcheck="false">
      <div id="sug" class="sug" style="display:none"></div>
    </div>
    <button class="primary" id="go">展开回放</button>
    <span class="hint" id="tip"></span>
  </div>
  <div id="who" style="margin-top:12px"></div>
</div>

<div id="listcard" class="card" style="display:none">
  <div class="row" style="justify-content:space-between;margin-bottom:10px">
    <div class="row">
      <b id="cnt"></b>
      <span class="hint" style="margin-left:6px">筛选</span>
      <label class="hint"><input type="radio" name="flt" value="all" checked> 全部</label>
      <label class="hint"><input type="radio" name="flt" value="old"> 只看已归档</label>
      <label class="hint"><input type="radio" name="flt" value="new"> 只看未归档</label>
    </div>
    <div class="row">
      <button id="all">全选</button><button id="none">清空</button>
    </div>
  </div>
  <div class="tbl"><table><thead><tr>
    <th style="width:30px"></th><th style="width:86px">日期</th><th>标题</th>
    <th style="width:64px">时长</th><th style="width:210px">直播开始时间</th><th style="width:88px">归档</th>
  </tr></thead><tbody id="tb"></tbody></table></div>
  <div class="row" style="margin-top:14px">
    <button class="primary" id="build">生成 XML</button>
    <span class="hint">每行的时间默认按标题整点 / 已归档场次自动填，可以改</span>
  </div>
</div>

<div id="out" class="card" style="display:none"></div>

<div class="card" id="fixcard">
  <div class="row" style="justify-content:space-between">
    <b>单场 crc32 校对</b>
    <span class="hint">把 uid=0 的「UID=xxxxxxxx（crc码）」按当前名单反查回来</span>
  </div>
  <div class="row" style="margin-top:10px">
    <input id="fuid" type="text" placeholder="主播 uid（留空则沿用上面的）" style="width:230px">
    <button id="flist">列场次</button>
    <select id="fsess" style="max-width:560px;border:1px solid #d5d9df;border-radius:8px;padding:7px 10px;font:13px inherit"></select>
    <button id="fscan">扫描</button>
  </div>
  <div id="fout" style="margin-top:12px"></div>
</div>

<script>
const $=s=>document.querySelector(s);
let DATA=null;

function fmtDur(s){const h=Math.floor(s/3600),m=Math.floor(s%3600/60);
  return h?`${h}:${String(m).padStart(2,'0')}`:`${m} 分`;}
function toLocal(ts){const d=new Date(ts*1000);const p=n=>String(n).padStart(2,'0');
  return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;}
function fromLocal(v){return Math.floor(new Date(v).getTime()/1000);}

/* ── 主播名联想 ───────────────────────────────────────────── */
let sugList=[], sugAt=-1, sugT=null;
const sugBox=$('#sug'), uidIn=$('#uid');
function hideSug(){ sugBox.style.display='none'; sugAt=-1; }
function drawSug(){
  if(!sugList.length){ sugBox.innerHTML='<div class="em">没找到匹配的主播</div>'; sugBox.style.display='block'; return; }
  sugBox.innerHTML=sugList.map((s,i)=>`<div class="it${i===sugAt?' on':''}" data-i="${i}">
    <span class="nm">${(s.name||'(无名)').replace(/[<>&]/g,c=>({'<':'&lt;','>':'&gt;','&':'&amp;'}[c]))}</span>
    <span class="tag ${s.recorded?'ok':''}">${s.recorded?'已录':(s.kind||'粉丝库')}</span>
    <span class="uid">${s.uid}</span></div>`).join('');
  sugBox.style.display='block';
  const on=sugBox.querySelector('.it.on'); if(on) on.scrollIntoView({block:'nearest'});
}
async function doSearch(v){
  try{
    const r=await fetch('/api/search?q='+encodeURIComponent(v)).then(x=>x.json());
    sugList=r.items||[]; sugAt=-1;
    if(sugList.length===1 && sugList[0].name===v){ pick(0); return; }
    drawSug();
  }catch(e){}
}
uidIn.addEventListener('input',()=>{
  const v=uidIn.value.trim();
  clearTimeout(sugT);
  if(!v){ hideSug(); return; }
  sugT=setTimeout(()=>doSearch(v),200);
});
uidIn.addEventListener('keydown',e=>{
  if(sugBox.style.display==='none'){
    if(e.key==='Enter') $('#go').click();
    return;
  }
  if(e.key==='ArrowDown'){ e.preventDefault(); sugAt=Math.min(sugAt+1,sugList.length-1); drawSug(); }
  else if(e.key==='ArrowUp'){ e.preventDefault(); sugAt=Math.max(sugAt-1,0); drawSug(); }
  else if(e.key==='Enter'){ e.preventDefault(); if(sugAt>=0) pick(sugAt); else hideSug(); }
  else if(e.key==='Escape'){ hideSug(); }
});
sugBox.addEventListener('mousedown',e=>{
  const it=e.target.closest('.it'); if(!it) return;
  e.preventDefault(); pick(+it.dataset.i);
});
document.addEventListener('click',e=>{ if(!e.target.closest('.acbox')) hideSug(); });
function pick(i){
  const s=sugList[i]; if(!s) return;
  uidIn.value=s.uid; hideSug(); $('#go').click();
}

$('#go').onclick=async()=>{
  let uid=$('#uid').value.trim(); if(!uid) return;
  // 输入的是名字：先搜一次取第一个结果
  if(!/^\d+$/.test(uid)){
    try{
      const r=await fetch('/api/search?q='+encodeURIComponent(uid)).then(x=>x.json());
      const it=(r.items||[])[0];
      if(!it){ $('#who').innerHTML='<div class="err">没搜到「'+uid+'」这个主播</div>'; return; }
      uid=String(it.uid); $('#uid').value=uid;
    }catch(e){ return; }
  }
  $('#go').disabled=true; $('#tip').innerHTML='<span class="spin"></span>正在展开系列与构建字典…';
  $('#who').innerHTML=''; $('#listcard').style.display='none'; $('#out').style.display='none';
  try{
    const r=await fetch('/api/info?uid='+encodeURIComponent(uid)).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||'失败');
    DATA=r;
    $('#who').innerHTML=`<div class="kpi">
      <div><b>${r.info.name||'?'}</b><span>主播</span></div>
      <div><b>${r.info.room_id}</b><span>房间号</span></div>
      <div><b>${r.replays.length}</b><span>回放</span></div>
      <div><b>${r.sessions}</b><span>归档场次</span></div>
      <div><b>${r.dict.size.toLocaleString()}</b><span>crc32 字典</span></div>
    </div><div class="hint">字典来源：归档观众 ${r.dict.archive.toLocaleString()} 人 + 有牌子粉丝 ${(r.dict.fans_total||0).toLocaleString()} 人
    （其中 ${(r.dict.fans||0).toLocaleString()} 人不在归档观众里，是粉丝库补进来的）</div>`;
    render();
    $('#listcard').style.display='block';
  }catch(e){ $('#who').innerHTML='<div class="err">'+e.message+'</div>'; }
  $('#go').disabled=false; $('#tip').textContent='';
};

function render(){
  const mode=(document.querySelector('input[name=flt]:checked')||{value:'all'}).value;
  // 只有「库里有行 + 有归档数据」才算真已归档；有记录无数据的仍归到未归档那侧
  const stored=v=> v.matched && v.match_status==='done' && v.match_dir;
  const rs=DATA.replays.filter(v=> mode==='all' ? true : (mode==='old' ? stored(v) : !stored(v)));
  const nDone=DATA.replays.filter(stored).length;
  const nMeta=DATA.replays.filter(v=>v.matched && v.match_status!=='done').length;
  const tag=mode==='old'?'已归档':mode==='new'?'未归档':'全部';
  $('#cnt').textContent=`共 ${DATA.replays.length} 条，${tag} ${rs.length} 条`
    + (nMeta?`（其中 ${nMeta} 条库里有记录、但目录没原始数据，时间仍可取）`:'');
  $('#tb').innerHTML=rs.map((v,i)=>{
    const d=new Date(v.pubdate*1000);
    const ds=`${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
    const st=v.suggest_start?toLocal(v.suggest_start):'';
    // 匹配到库里的场次才算「有时间依据」；库里有行但目录空 → 只有时间、没有弹幕可对齐
    const tg = !v.matched ? '<span class="tag warn" title="库里没有这场，时间按标题整点估算">未归档</span>'
      : (v.match_status==='done' && v.match_dir)
        ? '<span class="tag ok" title="有归档数据，时间取自场次记录">已归档</span>'
        : `<span class="tag warn" title="库里有这场（${v.match_status||'无状态'}），开播时间取自场次记录${v.match_dir?'，但目录里没有原始弹幕':'，但这场的目录不存在'}">有记录·无数据</span>`;
    const stTip = v.matched ? '开播时间来自场次记录（精确到秒）' : '标题整点估算，可手动改';
    return `<tr data-bv="${v.bvid}">
      <td><input type="checkbox" class="ck"></td>
      <td class="mono">${ds}</td>
      <td title="${v.title.replace(/"/g,'&quot;')}">${v.title}</td>
      <td class="mono">${fmtDur(v.duration)}</td>
      <td><input type="datetime-local" step="1" class="st" value="${st}" title="${stTip}"></td>
      <td>${tg}</td>
    </tr>`;
  }).join('');
  $('#tb').querySelectorAll('tr').forEach(tr=>{
    tr.querySelector('.ck').onchange=e=>tr.classList.toggle('sel',e.target.checked);
  });
}

document.querySelectorAll('input[name=flt]').forEach(r=>r.onchange=render);
$('#all').onclick=()=>$('#tb').querySelectorAll('tr').forEach(tr=>{
  if(tr.style.display==='none')return; tr.querySelector('.ck').checked=true; tr.classList.add('sel');});
$('#none').onclick=()=>$('#tb').querySelectorAll('tr').forEach(tr=>{
  tr.querySelector('.ck').checked=false; tr.classList.remove('sel');});

$('#build').onclick=async()=>{
  const items=[];
  $('#tb').querySelectorAll('tr').forEach(tr=>{
    const ck=tr.querySelector('.ck'); if(!ck.checked) return;
    const v=DATA.replays.find(x=>x.bvid===tr.dataset.bv);
    const val=tr.querySelector('.st').value;
    if(!val){ alert('有一行没填直播开始时间：'+v.title); throw new Error('no time'); }
    items.push({bvid:v.bvid,title:v.title,start:fromLocal(val)});
  });
  if(!items.length) return alert('先勾选要导出的回放');
  $('#build').disabled=true; const old=$('#build').textContent; $('#build').textContent='生成中…';
  try{
    const r=await fetch('/api/build',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({uid:DATA.info.uid,room_id:DATA.info.room_id,items})}).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||'失败'+(r.where?'\n'+r.where:''));
    const rows=r.files.map(f=>`<tr><td class="mono">${f.bvid}</td><td>${f.title.slice(0,40)}
      ${f.approx?'<span class="tag warn" title="库里这场没有原始弹幕，时间来自场次记录，数据只能靠 crc 反查">⚠ 无原始数据</span>':''}</td>
      <td class="mono">${f.count}</td><td class="mono">${f.exact}</td><td class="mono">${f.hit}</td><td class="mono">${f.miss}</td></tr>`).join('');
    $('#out').style.display='block';
    $('#out').innerHTML=`
      ${r.approx?`<div class="err" style="margin-bottom:12px">有 ${r.approx} 场在库里有记录、但拿不到原始弹幕（目录不存在或只剩封面）。
        开播时间取自场次记录（准确），弹幕只能靠 crc32 反查 uid。这类场次导入属于补数据，
        条数可能少于原场（B站回放弹幕池只留尾部）；如果原件还在备份里，先找回来再导更稳。</div>`:''}
      <div class="kpi">
        <div><b>${r.total.toLocaleString()}</b><span>弹幕总数</span></div>
        <div><b>${r.exact.toLocaleString()}</b><span>文本对齐(取回原时间/uid)</span></div>
        <div><b>${r.hit.toLocaleString()}</b><span>crc32 反查</span></div>
        <div><b>${r.miss.toLocaleString()}</b><span>uid=0</span></div>
        <div><b>${Math.min(100,(r.exact+r.hit)*100/Math.max(r.total,1)).toFixed(1)}%</b><span>合计命中</span></div>
      </div>
      <div class="row" style="margin-bottom:10px">
        <a href="/download?f=${encodeURIComponent(r.zip)}"><button class="primary">下载 ZIP</button></a>
        <span class="hint mono">${r.out_dir}\\${r.zip}</span>
      </div>
      <table><thead><tr><th>BV</th><th>标题</th><th>条数</th><th>对齐</th><th>crc32</th><th>uid=0</th></tr></thead><tbody>${rows}</tbody></table>
      <div class="hint" style="margin:14px 0 6px">XML 预览（单文件前 24 行）</div>
      <pre>${r.preview.replace(/[<>&]/g,c=>({'<':'&lt;','>':'&gt;','&':'&amp;'}[c]))}</pre>
      <div class="hint" style="margin-top:12px">
        导入：<span class="mono">python import_xml.py "${r.out_dir}" --apply</span>
      </div>`;
    $('#out').scrollIntoView({behavior:'smooth'});
  }catch(e){ alert('生成失败：'+e.message); }
  $('#build').disabled=false; $('#build').textContent=old;
};

/* ── 单场 crc32 校对 ───────────────────────────────────────── */
let FIX=null;
$('#flist').onclick=async()=>{
  const uid=($('#fuid').value.trim()||$('#uid').value.trim());
  if(!uid) return alert('先填主播 uid');
  $('#flist').disabled=true;
  try{
    const r=await fetch('/api/sessions?uid='+encodeURIComponent(uid)).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||'失败');
    FIX={uid:Number(uid),sessions:r.sessions};
    $('#fsess').innerHTML=r.sessions.map(s=>{
      const d=new Date(s.start),p=n=>String(n).padStart(2,'0');
      const t=`${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
      return `<option value="${s.folder.replace(/"/g,'&quot;')}">${t}  ${(s.title||'').slice(0,30)} · ${s.records.toLocaleString()} 条</option>`;
    }).join('') || '<option value="">（该主播没有场次）</option>';
    $('#fout').innerHTML='';
  }catch(e){ alert('列出失败：'+e.message); }
  $('#flist').disabled=false;
};

$('#fscan').onclick=async()=>{
  if(!FIX) return alert('先点「列场次」');
  const folder=$('#fsess').value; if(!folder) return;
  $('#fscan').disabled=true; $('#fout').innerHTML='<span class="spin"></span>扫描中…';
  try{
    const r=await fetch('/api/fixscan',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({uid:FIX.uid,folder})}).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||'失败');
    const rows=r.samples.map(s=>`<tr>
      <td class="mono">${new Date(s.ts).toLocaleString('zh-CN',{hour12:false})}</td>
      <td class="mono">${s.crc}</td><td>${s.msg}</td>
      <td>${s.uid?`${s.uid} <span class="tag ok">${s.name||''}</span>`:'<span class="tag warn">仍未知</span>'}</td></tr>`).join('');
    $('#fout').innerHTML=`<div class="kpi">
      <div><b>${r.total.toLocaleString()}</b><span>本场记录</span></div>
      <div><b>${r.mark.toLocaleString()}</b><span>crc 占位</span></div>
      <div><b>${r.fix.toLocaleString()}</b><span>可补回</span></div>
      <div><b>${r.dict_size.toLocaleString()}</b><span>字典 uid</span></div>
    </div>
    ${r.mark?`<div class="tbl" style="max-height:300px"><table><thead><tr>
      <th style="width:170px">时间</th><th style="width:90px">crc</th><th>弹幕</th><th style="width:220px">反查结果</th>
      </tr></thead><tbody>${rows}</tbody></table></div>`:'<div class="hint">这场没有 crc 占位弹幕，不用处理。</div>'}
    ${r.fix?`<div class="row" style="margin-top:12px">
      <button class="primary" id="fapply">写回 ${r.fix} 条</button>
      <span class="hint">整场原子重写（parquet + jsonl.gz），不可撤销</span></div>`:''}`;
    if(r.fix) $('#fapply').onclick=()=>doFixApply(folder);
  }catch(e){ $('#fout').innerHTML='<div class="err">'+e.message+'</div>'; }
  $('#fscan').disabled=false;
};

async function doFixApply(folder){
  if(!confirm('确认写回？会重写这一场的数据文件。')) return;
  const b=$('#fapply'); b.disabled=true; b.textContent='写入中…';
  try{
    const r=await fetch('/api/fixapply',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({uid:FIX.uid,folder})}).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||'失败');
    alert(`已补 ${r.fixed} 条`+(r.note?`\n${r.note}`:''));
    $('#fscan').click();
  }catch(e){ alert('写回失败：'+e.message); b.disabled=false; b.textContent='重试'; }
}
</script></body></html>"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8801)
    a = ap.parse_args()
    os.makedirs(OUT_DIR, exist_ok=True)
    srv = ThreadingHTTPServer((a.host, a.port), H)
    print(f"→ http://{a.host}:{a.port}   输出目录 {OUT_DIR}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
