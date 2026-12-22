# -*- coding: utf-8 -*-
"""归档格式解码：原始 msgpack 包 → 事件列表。

从 danmakus_backup.py 抽出的三个符号（decode_full / read_raw / CHANNEL_INFO）
是全项目唯一还在被依赖的部分；其余约 1100 行站点下载器已归档到 _unused/。
"""
from __future__ import annotations

import gzip
import os
import re

import msgpack

TYPE_NAMES = {
    0: "弹幕", 1: "礼物", 2: "舰长", 3: "醒目留言", 4: "进入直播间",
    5: "标题变更", 6: "分区变更", 7: "暂停", 8: "继续", 9: "封禁",
    10: "警告", 11: "录制开始", 12: "录制中断", 13: "房主", 14: "红包",
}


def _num(v, default=0):
    return v if isinstance(v, (int, float)) else default


def decode_full(raw: bytes, include_enter: bool = True) -> dict:
    """把 /full 返回的 MessagePack 解成 {channel, live, danmakus}。"""
    data = msgpack.unpackb(raw, raw=False, strict_map_key=False)
    ch, lv, dn = data[0], data[1], data[2]

    channel = {"uId": _num(ch[0]), "uName": ch[1] or "", "roomId": _num(ch[2])}

    extra = lv[17] if len(lv) > 17 else None
    online_rank = word_cloud = None
    if isinstance(extra, list) and len(extra) >= 2:
        online_rank, word_cloud = extra[0], extra[1]
    elif isinstance(extra, dict):
        online_rank, word_cloud = extra.get("onlineRank"), extra.get("wordCloud")

    versions = []
    if len(lv) > 18 and isinstance(lv[18], list):
        for v in lv[18]:
            # [liveId, startDate, stopDate, danmakusCount, userName, userId,
            #  isOfficial, isFull, rangeDanmakusCount, isFinish]
            try:
                versions.append({
                    "liveId": v[0], "startDate": _num(v[1], None), "stopDate": v[2] or None,
                    "danmakusCount": _num(v[3]), "userName": v[4], "userId": _num(v[5]),
                    "isOfficial": bool(v[6]), "isFull": bool(v[7]),
                    "rangeDanmakusCount": _num(v[8]),
                    "isFinish": bool(v[9]) if len(v) > 9 and v[9] is not None else (v[2] or 0) > 0,
                })
            except Exception:
                continue

    live = {
        "liveId": lv[0], "title": lv[1] or "", "coverUrl": lv[2] or "",
        "startDate": _num(lv[3], None), "stopDate": lv[4] or None,
        "isFinish": bool(lv[5]), "isFull": bool(lv[6]), "isMerged": bool(lv[7]),
        "danmakusCount": _num(lv[8]), "totalDanmakusCount": _num(lv[9]),
        "interactionCount": _num(lv[10]), "watchCount": _num(lv[11]),
        "totalIncome": round(_num(lv[12]) / 1000.0, 2), "maxOnlineCount": _num(lv[13]),
        "commentCount": _num(lv[14]), "area": lv[15] or "", "parentArea": lv[16] or "",
        "onlineRank": online_rank, "wordCloud": word_cloud,
        "latestSeq": lv[19] if len(lv) > 19 else None,
        "versions": versions,
    }

    start_ts, actors, emojis, records = dn[0], dn[1], dn[2], dn[3]
    items: list[dict] = []
    t = _num(start_ts)
    for seq, r in enumerate(records):
        delta, typ, actor_idx, uploader, kind, payload = (list(r) + [None] * 6)[:6]
        t += _num(delta)
        uid, uname = 0, ""
        if isinstance(actor_idx, int) and actor_idx > 0:
            if actor_idx <= len(actors):
                uid, uname = _num(actors[actor_idx - 1][0]), actors[actor_idx - 1][1] or ""
        item = {
            "seq": seq, "ts": t, "type": _num(typ),
            "typeName": TYPE_NAMES.get(_num(typ), str(typ)),
            "uid": uid, "uname": uname,
        }
        try:
            item.update(_decode_payload(_num(kind), payload, emojis))
        except Exception:
            item["payloadRaw"] = payload
        if not include_enter and item["type"] == 4:
            continue
        items.append(item)

    return {
        "channel": channel, "live": live, "danmakus": items,
        "recordStartTs": start_ts,
        "actorCount": len(actors),
        "roomEmojiCount": len(emojis) if isinstance(emojis, list) else 0,
    }


def _decode_payload(kind: int, payload, emojis) -> dict:
    """payloadKind: 0 None / 1 Text / 2 RoomEmoji / 3 Gift / 4 Guard / 5 SC
    6 TitleChange / 7 AreaChange / 8 Warning / 9 RecordStart / 10 RecordInterrupt / 11 Enter"""
    def s(i, default=""):
        v = payload[i] if isinstance(payload, list) and len(payload) > i else None
        return v if isinstance(v, str) else default

    def n(i, default=0):
        v = payload[i] if isinstance(payload, list) and len(payload) > i else None
        return v if isinstance(v, (int, float)) else default

    out: dict = {"payloadKind": kind}
    if kind == 0:
        return out
    if kind == 1:
        out["message"] = s(0)
    elif kind == 2:
        emoji_id = n(0)
        path = ""
        if isinstance(emojis, list) and 0 < emoji_id <= len(emojis):
            entry = emojis[emoji_id - 1]
            if isinstance(entry, list) and entry:
                path = entry[0] or ""
            elif isinstance(entry, str):
                path = entry
        if path.startswith("/"):
            path = "https://i0.hdslb.com" + path
        out["message"] = f"[{path}]" if path else "[表情]"
        out["emoji"] = path or None
    elif kind == 3:  # 礼物
        out["message"] = s(0)
        out["count"] = int(n(1, 1) or 1)
        out["price"] = round(n(2) / 1000.0, 3)
        if s(3):
            out["mysteryBoxName"] = s(3)
        if n(4):
            out["mysteryBoxPrice"] = round(n(4) / 1000.0, 3)
    elif kind in (4, 5):  # 舰长 / SC
        out["message"] = s(0)
        out["count"] = int(n(1, 1) or 1) if kind == 4 else 1
        out["price"] = round(n(2 if kind == 4 else 1) / 1000.0, 3)
    elif kind == 6:  # 标题变更
        old, new = s(0), s(1)
        out["message"] = f"[{old} => {new}]" if old.strip() else new
    elif kind == 7:  # 分区变更
        p1, p2, p3, p4 = s(0), s(1), s(2), s(3)
        if not p1.strip() and not p2.strip():
            out["message"] = f"[{p3} | {p4}]" if p3.strip() else p4
        else:
            out["message"] = f"[{p1} | {p2}] => [{p3} | {p4}]" if p3.strip() else p4
    elif kind in (8, 9, 10):  # 警告 / 录制开始 / 录制中断
        out["message"] = s(0)
    elif kind == 11:  # 进入直播间
        out["count"] = int(n(0)) or None
    else:
        out["payloadRaw"] = payload
    return out


def encode_full(channel: dict, live: dict, items: list[dict]) -> bytes:
    """把事件列表编回 /full 的 MessagePack 结构（与 decode_full 对称）。

    用途：原件（原始数据.msgpack）当初没下载下来、或已归档到别处时，
    用完整事件重新生成一份 —— 格式合法，能被 decode_full / 本项目的导入器读回。

    结构：[channel, live, [起始时间, actors, emojis, records]]
    records 每行：[delta_ms, type, actor_idx(1基), uploader, payloadKind, payload]

    表情：官方格式里表情弹幕不是文本，而是 payloadKind=2 + payload=[表情id]，
    图片地址放在第 3 段 emojis 表里（每项 ["/bfs/live/xxx.png"]，id 从 1 开始）。
    这里必须按官方形状还原 —— 否则对方客户端拿到的是 "打call" 这种裸名字，
    只能当普通文字显示（这就是「导出后表情变成原始文本」的原因）。
    """
    # ---- 表情表：url → 1 基 id，按首次出现顺序
    emojis: list[list] = []
    emoji_idx: dict[str, int] = {}

    def emoji_id(url: str) -> int:
        path = _emoji_path(url)
        if not path:
            return 0
        got = emoji_idx.get(path)
        if got:
            return got
        emojis.append([path])
        emoji_idx[path] = len(emojis)      # 1 基，与 decode_full / 官方归档一致
        return emoji_idx[path]

    actors: list[list] = []
    idx: dict[int, int] = {}
    for it in items:
        uid = int(it.get("uid") or 0)
        if uid <= 0 or uid in idx:
            continue
        actors.append([uid, it.get("uname") or ""])
        idx[uid] = len(actors)          # 1 基

    start = int(items[0].get("ts") or 0) if items else 0
    recs: list[list] = []
    prev = start
    for it in items:
        ts = int(it.get("ts") or 0)
        delta, prev = ts - prev, ts
        typ = int(it.get("type") or 0)
        ai = idx.get(int(it.get("uid") or 0), 0)
        msg = it.get("message") or ""
        price = float(it.get("price") or 0) * 1000
        cnt = int(it.get("count") or 1) or 1
        if typ == 0:
            # 表情弹幕：优先用 emoji 字段；老数据里可能只剩 "[https://...]" 文本
            url = it.get("emoji") or ""
            if not url:
                m = _EMOJI_TEXT.match(msg.strip())
                if m:
                    url = m.group(1)
            eid = emoji_id(url) if url else 0
            if eid:
                kind, payload = 2, [eid]
            else:
                kind, payload = 1, [msg]
        elif typ == 1:                                   # 礼物
            kind, payload = 3, [msg, cnt, int(round(price)), "", 0]
        elif typ == 2:                                   # 舰长
            kind, payload = 4, [msg, cnt, int(round(price))]
        elif typ == 3:                                   # 醒目留言
            kind, payload = 5, [msg, int(round(price))]
        elif typ == 4:                                   # 进场
            kind, payload = 11, [cnt]
        else:
            kind, payload = 1, [msg]
        recs.append([delta, typ, ai, 0, kind, payload])

    live_row = [
        live.get("liveId") or "", live.get("title") or "", live.get("coverUrl") or "",
        int(live.get("startDate") or 0), int(live.get("stopDate") or 0),
        bool(live.get("isFinish")), bool(live.get("isFull", True)), False,
        int(live.get("danmakusCount") or 0), int(live.get("danmakusCount") or 0),
        0, int(live.get("watchCount") or 0),
        int(round(float(live.get("totalIncome") or 0) * 1000)),
        int(live.get("maxOnlineCount") or 0), 0,
        live.get("area") or "", live.get("parentArea") or "",
        None,                      # onlineRank / wordCloud
        [],                        # versions
        None,                      # latestSeq
    ]
    ch_row = [int(channel.get("uId") or 0), channel.get("uName") or "",
              int(channel.get("roomId") or 0)]
    data = [ch_row, live_row, [start, actors, emojis, recs]]
    return msgpack.packb(data, use_bin_type=True)


# 归档里的表情只有相对路径（"/bfs/live/x.png"），对外一律是图床绝对地址；
# 反过来写回归档时要还原成相对路径，官方客户端才认（它自己拼 i0.hdslb.com）。
_EMOJI_TEXT = re.compile(r"^\[(https?://[^\]\s]+)\]$")


def _emoji_path(url: str) -> str:
    """图床地址 → 归档内的相对路径；不是图床地址就原样保留。"""
    u = (url or "").strip()
    if not u:
        return ""
    m = re.match(r"^https?://([^/]+)(/.*)$", u)
    if m:
        # 只有 B 站图床才拆成 /bfs/...（官方客户端会自己拼 i0.hdslb.com）；
        # 外链原样保留，客户端认绝对地址，拆了反而变成另一个图。
        return m.group(2) if m.group(1).lower().endswith("hdslb.com") else u
    return u if u.startswith("/") else "/" + u



RAW_NAMES = ("原始数据.msgpack", "原始数据.msgpack.gz", "原始数据.msgpack.xz")


def read_raw(folder: str) -> bytes:
    """读取原始数据，兼容 .gz/.xz 压缩存档。"""
    for name in RAW_NAMES:
        p = os.path.join(folder, name)
        if os.path.exists(p):
            with open(p, "rb") as f:
                data = f.read()
            if name.endswith(".gz"):
                data = gzip.decompress(data)
            elif name.endswith(".xz"):
                import lzma
                data = lzma.decompress(data)
            return data
    raise FileNotFoundError(f"{folder} 下没有 原始数据.msgpack*")


CHANNEL_INFO = "主播信息.json"
