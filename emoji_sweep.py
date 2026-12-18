#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""增量补表情历史：新场次一进来，就把「名字 → 图」的变化按记录时间记下来。

为什么是「按记录」而不是「按面板」
  面板只能告诉你**现在**这张图是什么，改的时间点它不告诉你。
  而归档记录里每条带 emoji 的弹幕都自带毫秒时间戳 —— 那是唯一能精确定位
  「几点几分换的图」的证据。所以：
    · 面板（_refresh_room_emoji）负责发现「变了」，顺手记一条「现在是这样」；
    · 这个脚本负责把切换点**钉准**：按记录里第一条用新图的弹幕下刀。

怎么跑
  · 站点每次导入后自动踢一次（webapp → api_transfer_import_run）
  · 站点后台每 15 分钟自动扫一次新场次（webapp 的 emoji-sweep 线程）
  · 也可以手动：
      python emoji_sweep.py              # 预演
      python emoji_sweep.py --apply      # 写
      python emoji_sweep.py --uid 123 --apply
      python emoji_sweep.py --all --apply --rebuild   # 全量重算 + 重建目录

增量怎么判断
  data/_emoji_sources/sweep_state.json 存每个场次目录上次扫描时的 mtime，
  只碰新出现或改过的目录；--all 才全扫。
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lib import emoji_map as EM          # noqa: E402
from lib.paths import DATA, STATE_DB     # noqa: E402

STATE = os.path.join(EM.SRC_DIR, "sweep_state.json")
LOCK = os.path.join(EM.SRC_DIR, ".emoji_sweep.lock")
MAX_IV = 24


def _lock(ttl: int = 600) -> bool:
    try:
        if os.path.exists(LOCK) and time.time() - os.path.getmtime(LOCK) < ttl:
            return False
        os.makedirs(EM.SRC_DIR, exist_ok=True)
        with open(LOCK, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        return True
    except Exception:
        return True


def _unlock():
    try:
        os.remove(LOCK)
    except Exception:
        pass


def _load_state() -> dict:
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _save_state(st: dict):
    try:
        os.makedirs(EM.SRC_DIR, exist_ok=True)
        tmp = STATE + ".part"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(tmp, STATE)
    except Exception:
        pass


def name_of(msg: str) -> str:
    m = (msg or "").strip()
    if not m or "http" in m:
        return ""
    if m.startswith("[") and m.endswith("]"):
        n = m.strip("[]").strip()
        return n if 0 < len(n) <= 80 else ""
    if len(m) <= EM.BARE_MAX_LEN and not m.startswith("["):
        return m
    return ""


def scan_folder(path: str) -> dict[str, list[tuple[int, str]]]:
    """一场里「名字 → [(ts, 图)]」。只读带 emoji 的行，别的直接跳过。"""
    p = os.path.join(path, "records.extra.jsonl.gz")
    if not os.path.exists(p):
        return {}
    out: dict[str, list[tuple[int, str]]] = {}
    try:
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            for line in fh:
                if '"emoji"' not in line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                if int(e.get("type") or 0) != 0:
                    continue
                url = EM.norm_url(e.get("emoji") or "")
                if not url:
                    continue
                msg = (e.get("message") or "").strip()
                # 带中括号 = 通用表情 / 表情包·收藏集 / 充电（全局的，不该按房间记）；
                # 房间专属表情没有中括号（一条弹幕就是一个裸名字）→ 只扫裸名，
                # 否则会把通用/包/充电表情重复写进每个主播的 learned.rooms。
                if not msg or msg.startswith("[") or "http" in msg:
                    continue
                nm = name_of(msg)
                ts = int(e.get("ts") or 0)
                if not nm or not ts:
                    continue
                out.setdefault(nm, []).append((ts, url))
    except (OSError, EOFError, UnicodeDecodeError):
        return {}
    return out


def merge_intervals(old: list, hits: list[tuple[int, str]]) -> list:
    """把「已有的区间」和「这次扫到的点」合在一起，重新切段。

    比的是 img_key（文件名）不是完整 URL：同一张图挂在 /bfs/live 和 /bfs/garb
    两个桶上很常见，那不算换图。最后再 collapse 一遍，把秒级抖动并掉。
    """
    pts: list[tuple[int, str]] = []
    for a, b, u in (old or []):
        pts.append((int(a), u))
    pts.extend(hits)
    pts.sort(key=lambda x: x[0])
    iv: list[list] = []
    cur_key = ""
    for ts, u in pts:
        k = EM.img_key(u)
        if not iv:
            cur_key = k
            iv.append([0, 0, u])
            continue
        if k == cur_key:
            iv[-1][2] = u
            continue
        iv[-1][1] = ts
        iv.append([ts, 0, u])
        cur_key = k
    iv = EM.collapse(iv)
    if len(iv) > MAX_IV:
        iv = iv[-MAX_IV:]
        iv[0][0] = 0
    return iv


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--uid", type=int, action="append", default=[])
    ap.add_argument("--all", action="store_true", help="所有场次都重扫（不只看新的）")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--rebuild", action="store_true", help="写完后重建表情目录")
    args = ap.parse_args()

    if not _lock():
        if not args.quiet:
            print("已有另一个 emoji_sweep 在跑，跳过")
        return 0
    try:
        st = {} if args.all else _load_state()
        con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True, timeout=20)
        rows = con.execute(
            "select channel_uid, folder from sessions "
            "where folder is not null and folder<>'' and coalesce(channel_uid,0)>0").fetchall()
        con.close()

        learned = EM._read_learned()
        hist = learned.setdefault("history", {})
        rooms_all = learned.setdefault("rooms", {})
        learned_glob = learned.get("global") or {}
        cat = EM.catalog()
        cat_rooms = cat.get("rooms") or {}
        cat_glob = cat.get("global") or {}

        touched: dict[str, int] = {}          # uid → 新增/变更的名字数
        seed: dict[str, dict] = {}
        scanned = changed_dirs = 0
        for uid, folder in rows:
            if args.uid and int(uid) not in args.uid:
                continue
            d = os.path.join(DATA, str(uid), folder)
            if not os.path.isdir(d):
                continue
            try:
                mt = int(os.path.getmtime(os.path.join(d, "records.extra.jsonl.gz")))
            except OSError:
                continue
            key = f"{uid}/{folder}"
            if not args.all and st.get(key) == mt:
                continue
            hits = scan_folder(d)
            st[key] = mt
            scanned += 1
            if not hits:
                continue
            changed_dirs += 1
            room = hist.get(str(uid)) or {}
            learned_room = rooms_all.setdefault(str(uid), {})
            c_room = cat_rooms.get(str(uid)) or {}
            for nm, lst in hits.items():
                last_url = sorted(lst)[-1][1]
                # 和通用/包/充电同图同 URL 的裸名字按全局算，不是房间专属；
                # 同名但 URL 不同才是主播自己换过图的房间专属覆盖，保留。
                gurl = cat_glob.get(nm) or learned_glob.get(nm)
                if gurl and EM.norm_url(gurl) == last_url:
                    continue
                old = room.get(nm) or []
                new = merge_intervals(old, lst)
                # 只有一段就是「一直没换过」，没必要占位置（rooms 里已有最新图）
                if len(new) < 2 and not old:
                    new = []
                if new and new != old:
                    if not room:
                        room = hist.setdefault(str(uid), {})
                    room[nm] = new
                    touched[str(uid)] = touched.get(str(uid), 0) + 1
                if nm not in learned_room:
                    learned_room[nm] = last_url
                if nm not in c_room and nm not in cat_glob:
                    seed.setdefault(str(uid), {})[nm] = last_url

        if not touched and not seed:
            if not args.quiet:
                print(f"扫了 {scanned} 个新目录，没有表情变化")
            if args.apply:
                _save_state(st)
            return 0

        if not args.quiet:
            print(f"扫了 {scanned} 个目录（{changed_dirs} 个有表情数据）")
            for uid, n in sorted(touched.items(), key=lambda x: -x[1]):
                room = hist.get(uid) or {}
                sw = sum(len(v) - 1 for v in room.values() if len(v) > 1)
                print(f"  uid {uid}：{n} 个名字更新，累计 {sw} 次切换")

        if not args.apply:
            if not args.quiet:
                print("预演，加 --apply 才写")
            return 0

        for _u, _m in list(hist.items()):
            # 只有一段 = 从来没换过，rooms 里已经有最新图，历史不必留
            for _n in [k for k, v in _m.items() if len(v) < 2]:
                _m.pop(_n, None)
            if not _m:
                hist.pop(_u, None)      # 别留一堆空字典把 learned.json 撑大
        EM._atomic_json(EM.LEARNED, learned)
        if seed:
            EM._patch_catalog({}, seed)
        _save_state(st)
        if args.rebuild:
            os.system(f'"{sys.executable}" "{os.path.join(HERE, "emoji_catalog.py")}" --merge')
        if not args.quiet:
            print("已写入", EM.LEARNED)
        return 0
    finally:
        _unlock()


if __name__ == "__main__":
    raise SystemExit(main())
