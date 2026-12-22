"""B 站直播弹幕 WebSocket 协议：封包 / 解包 / 消息归一化。

包结构（大端，16 字节头）：
    uint32 总长度 | uint16 头长度(16) | uint16 版本 | uint32 op | uint32 seq
版本：0 普通 JSON、1 心跳/普通、2 zlib、3 brotli
op：  2 心跳、3 心跳回应、5 通知(弹幕)、7 认证、8 认证回应
"""
import json
import struct
import zlib

try:
    import brotli
except ImportError:      # 只影响 ver=3 的房间，protover 会退到 2
    brotli = None

HEADER_LEN = 16

OP_HEARTBEAT = 2
OP_HEARTBEAT_REPLY = 3
OP_NOTIFY = 5
OP_AUTH = 7
OP_AUTH_REPLY = 8


def pack(op: int, body: bytes = b"", ver: int = 1) -> bytes:
    return struct.pack(">IHHII", HEADER_LEN + len(body), HEADER_LEN, ver, op, 1) + body


def unpack(data: bytes) -> list[tuple[int, int, bytes]]:
    """返回 [(op, ver, body)]；压缩包会递归展开成多个。"""
    out: list[tuple[int, int, bytes]] = []
    while len(data) >= HEADER_LEN:
        plen, hlen, ver, op, _seq = struct.unpack(">IHHII", data[:HEADER_LEN])
        if plen < HEADER_LEN or plen > len(data):
            break
        body = data[hlen:plen]
        if ver == 2 and body:
            out.extend(unpack(zlib.decompress(body)))
        elif ver == 3 and body and brotli is not None:
            out.extend(unpack(brotli.decompress(body)))
        else:
            out.append((op, ver, body))
        data = data[plen:]
    return out


def auth_body(room_id: int, token: str, uid: int = 0, buvid: str = "") -> bytes:
    # 逐字对齐原版 BilibiliLiveWsAuthApi.ts 的 hi 对象：
    #   const hi = { uid, roomid, protover, platform: "web", type: 2 };
    #   if (key) hi.key = key; if (buvid) hi.buvid = buvid;
    # 原版没有 clientver 字段（老版 bilibili-live-ws 遗留，新版库已删）。
    payload = {
        "uid": uid,
        "roomid": room_id,
        "protover": 3 if brotli else 2,
        "platform": "web",
        "type": 2,
        "key": token,
    }
    if buvid:
        payload["buvid"] = buvid
    return json.dumps(payload, separators=(",", ":")).encode()


def heartbeat_body() -> bytes:
    # 原版 @laplace.live/ws 的 encoder("heartbeat") 默认 body=""（16 字节头 + 空 body）。
    # "[object Object]" 是老版 bilibili-live-ws 的遗留写法，新版库已不用。
    return b""


# ---------------------------------------------------------------- protobuf 通用解码
# B 站新版消息（INTERACT_WORD_V2 等）的 data.pb 是 base64 的 protobuf。
# 原版靠服务端下发 schema 解析；这里用 protobuf 线格式（wire format）通用解码，
# 只取我们需要的字段号（字段号来自实测：1=uid 2=uname 5=msg_type 6=roomid 7=ts 8=ts_ms）。
# 线格式是公开规范：tag=(field<<3)|wire_type，0=varint 1=64bit 2=len 5=32bit。

def _pb_varint(buf: bytes, i: int):
    r = s = 0
    while i < len(buf):
        x = buf[i]
        i += 1
        r |= (x & 0x7F) << s
        if not (x & 0x80):
            return r, i
        s += 7
    raise ValueError("truncated varint")


def pb_decode(buf: bytes, depth: int = 0) -> dict[int, list]:
    """解一层 protobuf，返回 {字段号: [(类型, 值)]}；嵌套消息递归解到 2 层。"""
    out: dict[int, list] = {}
    i = 0
    while i < len(buf):
        try:
            tag, i = _pb_varint(buf, i)
        except ValueError:
            break
        fn, wt = tag >> 3, tag & 7
        if wt == 0:
            v, i = _pb_varint(buf, i)
            out.setdefault(fn, []).append(("varint", v))
        elif wt == 2:
            ln, i = _pb_varint(buf, i)
            raw = buf[i:i + ln]
            i += ln
            try:
                s = raw.decode("utf-8")
                printable = bool(s) and all(ord(c) >= 32 or ord(c) in (9, 10, 13) for c in s)
            except Exception:
                printable, s = False, ""
            if printable:
                out.setdefault(fn, []).append(("str", s))
            else:
                sub = None
                if depth < 2 and raw:
                    try:
                        sub = pb_decode(raw, depth + 1)
                    except Exception:
                        sub = None
                out.setdefault(fn, []).append(
                    ("msg", sub) if sub else ("bytes", raw[:40].hex()))
        elif wt == 5:
            v = int.from_bytes(buf[i:i + 4], "little")
            i += 4
            out.setdefault(fn, []).append(("i32", v))
        elif wt == 1:
            v = int.from_bytes(buf[i:i + 8], "little")
            i += 8
            out.setdefault(fn, []).append(("i64", v))
        else:
            break
    return out


def _pb_get(decoded: dict, fn: int, default=None):
    vals = decoded.get(fn)
    return vals[0][1] if vals else default


# ---------------------------------------------------------------- 消息归一化
# type 与 danmakus 一致：0 弹幕 1 礼物 2 舰长 3 醒目留言 4 进场

def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def normalize(cmd: str, d: dict, recv_ms: int) -> dict | None:
    """把原始 cmd 转成统一事件；不认识的消息返回 None。"""
    if cmd == "DANMU_MSG":
        info = d.get("info") or []
        if len(info) < 3:
            return None
        head = info[0] if isinstance(info[0], list) else []
        user = info[2] if isinstance(info[2], list) else []
        text = info[1] if isinstance(info[1], str) else ""
        # 结构（实测）：
        #   info[0] = [模式, 字号, 颜色, 时间戳ms(1796231140019), ...]
        #   info[1] = 弹幕文本
        #   info[2] = [uid, uname, 房管, ...]
        ts_raw = _num(head[4]) if len(head) > 4 else 0.0
        if ts_raw > 1e11:            # 毫秒
            ts = int(ts_raw)
        elif ts_raw > 0:             # 秒
            ts = int(ts_raw * 1000)
        else:
            ts = recv_ms
        # 表情包：文本只有 [表情名]，真实图片地址在 info[0][13]
        # {"emoticon_unique":..., "url":"https://i0.hdslb.com/bfs/garb/xxx.png", ...}
        # emoticon_unique 是表情的规范名（原版 client 的 roomEmojiName 就是它），
        # 必须一起留下：只存 URL 会导致同一表情在不同来源无法对齐（URL vs [名称]）。
        emoji = emoji_name = ""
        if len(head) > 13 and isinstance(head[13], dict):
            em = head[13]
            emoji = em.get("url") or ""
            emoji_name = em.get("emoticon_unique") or ""
        return {
            "type": 0, "ts": ts,
            "uid": int(_num(user[0])) if user else 0,
            "uname": (user[1] if len(user) > 1 and isinstance(user[1], str) else "") or "",
            "message": text,
            "emoji": emoji,
            "emoji_name": emoji_name,
            "price": 0.0, "count": 1,
        }
    if cmd == "SEND_GIFT":
        data = d.get("data") or {}
        # 金瓜子 1000 = 1 元；银瓜子不计入消费
        price = _num(data.get("price")) / 1000 if data.get("coin_type") == "gold" else 0.0
        return {
            "type": 1, "ts": int(_num(data.get("timestamp"), recv_ms / 1000) * 1000),
            "uid": int(_num(data.get("uid"))), "uname": data.get("uname") or "",
            "message": data.get("giftName") or "",
            "price": round(price * _num(data.get("num"), 1), 2),
            "count": int(_num(data.get("num"), 1)),
            # 老格式无盲盒字段，价值=实付
            "gift_id": int(_num(data.get("giftId"))),
            "gift_value_coin": int(_num(data.get("price")) * _num(data.get("num"), 1)),
            "paid_value_coin": int(_num(data.get("price")) * _num(data.get("num"), 1)),
            "is_blind": 0,
        }
    if cmd == "SEND_GIFT_V2":
        # 新格式：data.pb 是 base64 protobuf（6 条真实样本实测确认的字段号）
        #   顶层: 1=uid 2=uname 3=face
        #   field 8: 盲盒抽出的虚拟物品（id/名字），不是消费额
        #   field 10: 礼物本体 1=giftId 2=giftName 4=数量 5=单价(金瓜子)
        #             8=coinType 9=giftTid 10=时间戳(秒)
        # 实测：粉丝团灯牌 100 金瓜子=0.1 元、喜欢你 9900 金瓜子=9.9 元，与 B 站标价一致
        data = d.get("data") or {}
        raw = data.get("pb") or ""
        if not raw:
            return None
        try:
            import base64
            top = pb_decode(base64.b64decode(raw))
        except Exception:
            return None
        gift = _pb_get(top, 10)
        if not isinstance(gift, dict):
            return None
        name = str(_pb_get(gift, 2, "") or "")
        # 字段实测（60 分钟 239 条真实样本验证，零冲突）：
        #   f3  = 数量（批量送礼时=一次送几个，如人气票 f3=100）
        #   f4  = 开出物数量（盲盒时=开出几个，非抽奖次数）⚠️ 不能当数量用
        #   f5  = 礼物价值单价（金瓜子）
        #   f7  = 本条**总扣费**（=f5×f3 或 盲盒价×f3），已经是总价，不要再乘
        #   f36 = 盲盒标价（存在即盲盒；值=f5）
        qty = int(_pb_get(gift, 3, 1) or 1)          # 真正的数量
        f5 = _pb_get(gift, 5, 0)
        f7 = _pb_get(gift, 7, None)
        f36 = _pb_get(gift, 36, None)
        unit = _num(f5)
        coin = str(_pb_get(gift, 8, "") or "")
        price = unit / 1000 if coin == "gold" else 0.0   # 金瓜子 1000 = 1 元
        num = qty
        ts_s = int(_pb_get(gift, 10, 0) or 0)
        # 金瓜子整数值，供 gift_records 精确记账（events 表只用 price/count）
        # ⚠️ 只有 gold（金瓜子）才是真实货币；silver（银瓜子）是免费货币，不计收入
        is_gold = coin == "gold"
        value_coin = int(_num(f5)) * qty if is_gold else 0    # 礼物价值 = 单价 × 数量
        # f7 已是本条总扣费；缺失时按 单价×数量 兜底
        paid_coin = (int(_num(f7)) if f7 else value_coin) if is_gold else 0
        return {
            "type": 1,
            "ts": ts_s * 1000 if ts_s else recv_ms,
            "uid": int(_pb_get(top, 1, 0) or 0),
            "uname": str(_pb_get(top, 2, "") or ""),
            "message": name,
            "price": round(price * num, 2),
            "count": num,
            # ---- 盲盒监控用（gift_records）----
            "gift_id": int(_pb_get(gift, 1, 0) or 0),
            "gift_value_coin": value_coin,
            "paid_value_coin": paid_coin,
            "is_blind": 1 if f36 is not None else 0,   # f36 存在才是真盲盒
        }
    if cmd == "GUARD_BUY":
        data = d.get("data") or {}
        return {
            "type": 2, "ts": int(_num(data.get("start_time"), recv_ms / 1000) * 1000),
            "uid": int(_num(data.get("uid"))), "uname": data.get("username") or "",
            "message": data.get("gift_name") or "舰长",
            "price": _num(data.get("price")) / 1000,
            "count": int(_num(data.get("num"), 1)),
        }
    if cmd == "SUPER_CHAT_MESSAGE":
        data = d.get("data") or {}
        ui = data.get("user_info") or {}
        return {
            "type": 3, "ts": int(_num(data.get("ts"), recv_ms / 1000) * 1000),
            "uid": int(_num(data.get("uid"))), "uname": ui.get("uname") or "",
            "message": data.get("message") or "",
            "price": _num(data.get("price")), "count": 1,
        }
    if cmd in ("POPULARITY_RED_POCKET_NEW", "POPULARITY_RED_POCKET_V2_NEW"):
        # 发送红包（人气红包/礼物红包）—— 2026-12-22 用 bili_ws_probe.py 抓包实测：
        #   POPULARITY_RED_POCKET_NEW    老格式：price=元（20 = 20 元？实测 price 20 对应 price_gold 2000）
        #   POPULARITY_RED_POCKET_V2_NEW 新格式：多一个 price_gold（金瓜子，2000=2 元）
        #   两条是同一事件的两个版本（同一秒各来一条），归一化后内容一致，靠 store 的秒级指纹去重。
        #   rp_type: 0=礼物红包、3=电池红包、4=亲密度红包（用户 2026-12-22 确认）——V2 的 gift_name 带类型名；v1 的 gift_name 都是「红包」。
        #   START / V2_START 是「红包开始」广播（无 uid/金额含义按 lot 计），不归事件。
        data = d.get("data") or {}
        rp_type = int(_num(data.get("rp_type")))
        name = {0: "礼物红包", 3: "电池红包", 4: "亲密度红包"}.get(rp_type) or (data.get("gift_name") or "红包")
        gold = _num(data.get("price_gold"))
        if gold <= 0:
            gold = _num(data.get("price")) * 100      # v1 只有 price（元）
        ts_s = _num(data.get("start_time")) or _num(data.get("current_time"))
        return {
            "type": 14, "ts": int(ts_s * 1000) if ts_s else recv_ms,
            "uid": int(_num(data.get("uid"))), "uname": data.get("uname") or "",
            "message": str(name),
            "price": round(gold / 1000.0, 2),
            "count": int(_num(data.get("num"), 1)),
            "rp_type": rp_type, "lot_id": int(_num(data.get("lot_id"))),
            # 结构化附加信息（events.extra，JSON）；人数/条件由 monitor 合并 START 后补齐
            "extra": {"rp_type": rp_type, "rp_type_name": name,
                      "rp_price": round(gold / 1000.0, 2),
                      "rp_lot": int(_num(data.get("lot_id")))},
        }
    if cmd in ("POPULARITY_RED_POCKET_START", "POPULARITY_RED_POCKET_V2_START"):
        # 红包开始广播：带份数（awards[].num = 能被抢的份数，实测 2元/20人）。
        # 只作为「红包 NEW 的补丁」用（NEW 先到、START 后到 1 秒）：monitor 用 lot_id 关联后
        # 会给对应事件 message 加上「·N人」，本身不单独入库（_rp_start=1 标记，monitor 拦截）。
        data = d.get("data") or {}
        num = 0
        for a in (data.get("awards") or []):
            try:
                num = int(a.get("num") or 0)
            except Exception:
                num = 0
            if num:
                break
        rp_type = int(_num(data.get("rp_type")))
        name = {0: "礼物红包", 3: "电池红包", 4: "亲密度红包"}.get(rp_type) or "红包"
        ts_s = _num(data.get("start_time")) or _num(data.get("current_time"))
        # 参与条件：danmu 非空 = 发弹幕参与；need_follow = 需关注；rp_guard_info 非空 = 需大航海；
        # join_requirement 原值存档（语义未公开，实测 2 = 无额外条件、1 的例子带口令弹幕）。
        _danmu = str(data.get("danmu") or "")
        _need_follow = bool(data.get("need_follow"))
        _guard = data.get("rp_guard_info")
        _cond = []
        if _danmu:
            _cond.append("发弹幕：" + _danmu)
        if _need_follow:
            _cond.append("关注主播")
        if _guard:
            _cond.append("需大航海")
        _join = int(_num(data.get("join_requirement")))
        _cond_txt = "；".join(_cond) if _cond else "无（直接参与）"
        return {
            "type": 14, "ts": int(ts_s * 1000) if ts_s else recv_ms,
            "uid": int(_num(data.get("sender_uid"))), "uname": data.get("sender_name") or "",
            "message": "", "price": round(_num(data.get("total_price")) / 1000.0, 2),
            "count": num, "_rp_start": 1,
            "rp_type": rp_type, "lot_id": int(_num(data.get("lot_id"))), "rp_num": num,
            "rp_cond": _cond_txt, "rp_join": _join,
            "rp_danmu": _danmu, "rp_follow": 1 if _need_follow else 0,
            "rp_guard": 1 if _guard else 0,
            "rp_end": int(_num(data.get("end_time"))), "rp_last": int(_num(data.get("last_time"))),
        }
    if cmd == "INTERACT_WORD":
        data = d.get("data") or {}
        if int(_num(data.get("msg_type"))) not in (1, 2):   # 1 进入 2 关注
            return None
        return {
            "type": 4, "ts": int(_num(data.get("timestamp"), recv_ms / 1000) * 1000),
            "uid": int(_num(data.get("uid"))), "uname": data.get("uname") or "",
            "message": "", "price": 0.0, "count": 1,
        }
    if cmd == "INTERACT_WORD_V2":
        # 新格式：data.pb 是 base64 的 protobuf（原版靠服务端下发 schema 解析）。
        # 实测字段：1=uid 2=uname 5=msg_type(1进场 2关注 3分享 4特别关注) 6=roomid 7=ts(s) 8=ts(ms)
        data = d.get("data") or {}
        raw = data.get("pb") or ""
        if not raw:
            return None
        try:
            import base64
            top = pb_decode(base64.b64decode(raw))
        except Exception:
            return None
        msg_type = int(_pb_get(top, 5, 0) or 0)
        if msg_type not in (1, 2):
            return None
        # 时间优先用 field 7（秒级，实测稳定）。field 8 虽然多数是毫秒，
        # 但偶发会变成别的值（实测出现过 +3.8h / +5.9h 的未来时间），不可靠。
        ts_s = int(_pb_get(top, 7, 0) or 0)
        ts_ms = ts_s * 1000 if ts_s else int(_pb_get(top, 8, 0) or 0) or recv_ms
        return {
            "type": 4, "ts": ts_ms,
            "uid": int(_pb_get(top, 1, 0) or 0),
            "uname": str(_pb_get(top, 2, "") or ""),
            "message": "", "price": 0.0, "count": 1,
        }
    return None
