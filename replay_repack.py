#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把「散落一地的 *.xml」重排成 danmakus 导入能识别的目录结构。

为什么需要：网页「导入」只认两种东西 ——
    ① 目录里叫 `互动数据.xml` 的文件（一个目录 = 一场）
    ② 录播姬命名 `录制-<roomId>-<日期>-<时间>-<毫秒>-<标题>.xml`
你自己生成的 `2026-10-16 18-41-49 【直播回放】xxx.xml` 两个都不占，
扫描器会静默忽略，页面就显示「识别 0 场」。

本脚本按 XML 里的 <metadata> 把它排成：
    <out>/<主播uid>/<YYYY-MM-DD HH-MM-SS 标题>/互动数据.xml

用法
    python replay_repack.py "D:\\下载\\一堆xml"                  # 预演
    python replay_repack.py "D:\\下载\\一堆xml" --apply          # 真正落地
    python replay_repack.py "D:\\下载\\一堆xml" --apply --zip    # 顺手打个包
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sqlite3
import sys
import time
import zipfile
from datetime import datetime, timedelta, timezone
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lib.paths import DATA, STATE_DB  # noqa: E402

TZ = timezone(timedelta(hours=8))
SAFE_RE = re.compile(r'[\\/:*?"<>|\r\n\t]')


def room_uid_map() -> dict[int, int]:
    m: dict[int, int] = {}
    if os.path.exists(STATE_DB):
        con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True, timeout=20)
        for rid, uid in con.execute("select room_id, uid from channels where room_id>0"):
            m[int(rid)] = int(uid or 0)
        con.close()
    return m


def meta_of(path: str) -> dict:
    r = ET.parse(path).getroot()

    def tag(t):
        e = r.find(f"metadata/{t}")
        return (e.text or "").strip() if e is not None else ""

    start = 0
    try:
        start = int(tag("live_start_time") or 0)
    except ValueError:
        pass
    return {"room_id": tag("room_id"), "title": tag("room_title"),
            "name": tag("user_name"), "start_ms": start}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("src", help="装着 xml 的目录（或单个 xml）")
    ap.add_argument("--out", help="输出根目录，默认 data/_replay_import/repacked_<时间>")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--zip", action="store_true", help="顺带打一个 zip")
    a = ap.parse_args(argv)

    src = os.path.abspath(a.src)
    if os.path.isfile(src):
        files = [src]
    else:
        files = []
        for cur, _d, fs in os.walk(src):
            files += [os.path.join(cur, f) for f in fs if f.lower().endswith(".xml")]
    files.sort()
    print(f"找到 {len(files)} 个 xml")

    stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
    out = os.path.abspath(a.out or os.path.join(HERE, "data", "_replay_import", f"repacked_{stamp}"))
    rooms = room_uid_map()

    done = skipped = 0
    plan = []
    for p in files:
        try:
            m = meta_of(p)
        except Exception as e:
            print(f"  ! 解析失败 {os.path.basename(p)}: {type(e).__name__}")
            skipped += 1
            continue
        rid = int(m["room_id"] or 0)
        uid = rooms.get(rid, 0)
        if not uid:
            # 目录名恰好是 uid 的话退一步用它
            try:
                uid = int(os.path.basename(os.path.dirname(p)))
            except ValueError:
                uid = 0
        if not uid or not m["start_ms"]:
            print(f"  ! 缺 room_id/开播时间，跳过 {os.path.basename(p)[:40]}")
            skipped += 1
            continue
        d = datetime.fromtimestamp(m["start_ms"] / 1000, TZ)
        title = SAFE_RE.sub("_", m["title"] or os.path.splitext(os.path.basename(p))[0])[:60]
        sname = f"{d:%Y-%m-%d %H-%M-%S} {title}".strip()
        plan.append((p, uid, sname, m))

    print(f"可重排 {len(plan)} 个，跳过 {skipped} 个")
    for p, uid, sname, m in plan[:5]:
        print(f"  {os.path.basename(p)[:34]:36s} → {uid}/{sname[:40]}/互动数据.xml")
    if len(plan) > 5:
        print(f"  … 其余 {len(plan) - 5} 个同理")

    if not a.apply:
        print("\n预演结束，加 --apply 落地")
        return 0

    for p, uid, sname, _m in plan:
        d = os.path.join(out, str(uid), sname)
        os.makedirs(d, exist_ok=True)
        shutil.copy2(p, os.path.join(d, "互动数据.xml"))
        done += 1
    print(f"\n✓ 已重排 {done} 场 → {out}")

    if a.zip:
        zp = out + ".zip"
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
            for cur, _dd, fs in os.walk(out):
                for f in fs:
                    full = os.path.join(cur, f)
                    z.write(full, os.path.relpath(full, out).replace("\\", "/"))
        print(f"✓ 打包 {zp}")
    print(f"\n接着在网页「导入」里把这个目录/zip 选进去，或直接：\n"
          f'  python import_xml.py "{out}" --apply')
    return 0


if __name__ == "__main__":
    sys.exit(main())
