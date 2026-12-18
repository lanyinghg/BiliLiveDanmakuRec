# -*- coding: utf-8 -*-
"""主播名 / 曾用名的只读出口 —— 给「网页以外」的脚本用。

名字只有一份，就是 `data/state.db` 的 `channels.name`：

    name         当前昵称。网页「改昵称」直接改它，没有额外的覆盖表/标记位，
                 所以私信机器人、导入识别、room2uid 查到的和网页上是同一个名字。
    name_former  曾用名 JSON 数组 [{"name": "...", "firstSeen": "...", "lastSeen": "..."}]

`name_former` 由 `webapp.py` 首次启动时 `ALTER TABLE` 补出来。没打开过网页的老库
可能还没有这一列，所以本模块一律先查 `PRAGMA table_info`，缺列就当空处理，绝不
抛异常——私信机器人、导入识别这些旁路不能因为网页功能没初始化就崩。

历史：早期版本把改名放在 `name_custom` 覆盖列（还有更早的 `_name_overrides.json`），
结果「网页改了、机器人口径没改」。现在名字只有一个字段，改这里一处，全站一致。
"""
from __future__ import annotations

import json
import sqlite3


def parse_former(raw) -> list[str]:
    """`name_former` 列 → 干净的名字列表。容错：JSON 数组 / 逗号分隔 / 单个字符串。"""
    if not raw:
        return []
    items = raw
    if isinstance(raw, str):
        try:
            items = json.loads(raw)
        except Exception:
            items = [x for x in raw.replace("，", ",").split(",")]
    if isinstance(items, dict):
        items = [items]
    out: list[str] = []
    seen: set[str] = set()
    for it in items or []:
        nm = ""
        if isinstance(it, dict):
            nm = str(it.get("name") or "").strip()
        elif isinstance(it, str):
            nm = it.strip()
        if not nm or nm.isdigit() or nm in seen:
            continue           # 纯数字是 uid 兜底，不是曾用名
        seen.add(nm)
        out.append(nm)
    return out


def cols(con: sqlite3.Connection) -> set[str]:
    """channels 表的列名；表不存在/库打不开就返回空集合。"""
    try:
        return {r[1] for r in con.execute("PRAGMA table_info(channels)")}
    except Exception:
        return set()


def for_uid(con: sqlite3.Connection, uid: int) -> dict:
    """单个主播的 `{"name": ..., "former": [...]}`；查不到就是空 dict。"""
    cs = cols(con)
    if not cs:
        return {}
    sel_f = "COALESCE(name_former,'')" if "name_former" in cs else "''"
    try:
        row = con.execute(f"SELECT COALESCE(name,''), {sel_f} FROM channels WHERE uid=?",
                          (int(uid),)).fetchone()
    except Exception:
        return {}
    if not row:
        return {}
    return {"name": str(row[0] or "").strip(), "former": parse_former(row[1])}


def display(con: sqlite3.Connection, uid: int, base: str = "") -> str:
    """当前名：库里的 channels.name；查不到就用调用方手里的 base。"""
    hit = for_uid(con, uid)
    return hit.get("name") or (base or "")


def match(con: sqlite3.Connection, kw: str) -> list[tuple[int, str]]:
    """按「当前名 / 曾用名」找人，返回 `[(uid, 当前名)]`。

    顺序：当前名精确 → 当前名模糊 → 曾用名模糊。改名后旧名也能找到人，
    这对私信机器人（用户按记忆里的名字找主播）很重要。
    """
    kw = (kw or "").strip()
    if not kw:
        return []
    cs = cols(con)
    if not cs:
        return []
    sel_f = "COALESCE(name_former,'')" if "name_former" in cs else "''"
    try:
        rows = con.execute(f"SELECT uid, COALESCE(name,''), {sel_f} FROM channels").fetchall()
    except Exception:
        return []
    low = kw.lower()
    exact, fuzzy, former = [], [], []
    for uid, nm, raw_former in rows:
        nm = str(nm or "").strip()
        if nm and nm.lower() == low:
            exact.append((int(uid), nm))
        elif nm and low in nm.lower():
            fuzzy.append((int(uid), nm))
        elif any(low in f.lower() for f in parse_former(raw_former)):
            former.append((int(uid), nm))
    return exact + fuzzy + former
