# -*- coding: utf-8 -*-
"""B 站直播弹幕 WebSocket 探针 —— 独立的小脚本，用来「看」一个直播间到底推了哪些 cmd。

为什么需要它：项目里 `recorder/proto.py` 的 normalize() 只认 7 种 cmd
（DANMU_MSG / SEND_GIFT / SEND_GIFT_V2 / GUARD_BUY / SUPER_CHAT_MESSAGE /
INTERACT_WORD / INTERACT_WORD_V2），其余 cmd 直接丢弃。遇到「发红包」这类
还没映射的事件时，需要先知道它在 WS 里到底长什么样（cmd 名 + payload）。
DevTools 的 Network 面板对 B 站弹幕帧只能显示成 Binary message（帧头 16 字节
+ zlib/brotli 压缩），没法直接看到 JSON；这个脚本帮你连上去、解包、按 cmd 打印。

用法（在 D:\\Danmakus 目录下）：
    python bili_ws_probe.py --room 1796127188
    python bili_ws_probe.py --room 1796127188 --seconds 180 --out probe_out.jsonl
    python bili_ws_probe.py --room 1796127188 --all        # 打印所有 cmd（默认只打未知的）
    python bili_ws_probe.py --room 1796127188 --dump-all   # 所有原始 JSON 写进 jsonl 文件

监听期间去发红包 / 做你要观察的操作，脚本会把：
  · 未识别的 cmd（normalize 返回 None）连同完整 payload 打印出来（★ 这就是要找的）
  · 已识别的 cmd 只打一行（除非 --all）
结束时打印每个 cmd 的出现次数统计。

说明：
  · 复用 recorder/bili_api.py 的 danmu_info() 拿 token + 弹幕服务器地址
    （游客即可，不需要登录 Cookie；被 -352 风控时可能拿不到）。
  · 复用 recorder/proto.py 的 pack / unpack / auth_body / normalize 解包。
  · 不写库、不影响正在运行的录制端。
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import struct
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "recorder"))

import proto  # noqa: E402
from bili_api import BiliApi, UA  # noqa: E402

try:
    import websocket  # websocket-client
except ImportError:
    websocket = None

HEARTBEAT_SEC = 30
# 刷屏的系统类未知 cmd（不可能是红包）：默认只计数不打印，--all 才逐条打
NOISY_CMDS = ("STOP_LIVE_ROOM_LIST", "LOG_IN_NOTICE", "WATCHED_CHANGE", "ONLINE_RANK",
              "HOT_RANK", "DANMU_AGGREGATION", "ENTRY_EFFECT", "WELCOME", "COMBO_SEND",
              "NOTICE_MSG", "ROOM_REAL_TIME", "ROOM_RANK", "LIVE", "PREPARING",
              "PK_BATTLE", "PK_WIDGET_BANNER",
              "WIDGET_BANNER", "LIVE_INTERACTIVE_GAME", "ROOM_CHANGE", "ROOM_SKIN")


def _try_auth(ws, room_id, token, uid, buvid):
    """先发认证包，等 op=8 认证回应；返回 True/False。"""
    ws.send(proto.pack(proto.OP_AUTH, proto.auth_body(room_id, token, uid, buvid)),
            opcode=websocket.ABNF.OPCODE_BINARY)
    ws.settimeout(10)
    for _ in range(6):
        raw = ws.recv()
        if isinstance(raw, str):
            raw = raw.encode("utf-8", "replace")
        for op, _ver, body in proto.unpack(raw):
            if op != proto.OP_AUTH_REPLY:
                continue
            try:
                code = int(json.loads(body.decode("utf-8", "replace")).get("code", -1))
            except Exception:
                code = struct.unpack(">i", body[:4])[0] if len(body) >= 4 else -1
            return code == 0, code
    return False, "timeout"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="B站直播弹幕 WS 探针：打印未识别 cmd（找红包之类事件）")
    ap.add_argument("--room", type=int, required=True, help="直播间 room_id（真实房间号，不是短号）")
    ap.add_argument("--seconds", type=int, default=120, help="监听多久后自动退出（默认 120 秒）")
    ap.add_argument("--all", action="store_true", help="打印所有 cmd（默认只打未识别的）")
    ap.add_argument("--dump-all", action="store_true", help="把每条 notify 的原始 JSON 写进 --out 的 jsonl")
    ap.add_argument("--out", default="", help="输出 jsonl 文件路径（默认 bili_ws_probe_<room>.jsonl）")
    ap.add_argument("--full", action="store_true", help="未知 cmd 打印完整 JSON（默认截断 1200 字）")
    ap.add_argument("--no-cookie", action="store_true", help="不带登录 cookie（游客模式，只能收到 LOG_IN_NOTICE）")
    a = ap.parse_args(argv)

    if websocket is None:
        print("缺少依赖 websocket-client：pip install websocket-client")
        return 2

    out_path = a.out or os.path.join(HERE, f"bili_ws_probe_{a.room}.jsonl")
    outf = open(out_path, "a", encoding="utf-8")

    print("=" * 64)
    print(f"BiliLiveDanmakuRec · 弹幕 WS 探针   room={a.room}   监听 {a.seconds}s")
    print(f"  · 未识别的 cmd 会全部打印（带 payload）")
    print(f"  · 原始 JSON 追加写到：{out_path}")
    print("=" * 64)

    # ---- 拿 token + 弹幕服务器（复用项目的 BiliApi）
    # 登录态：默认用 recorder/config.json 里的 cookie（游客连接只能收到 LOG_IN_NOTICE，
    # 弹幕流不推送；带登录 cookie 才能正常收到别人的弹幕/事件）。可用 --no-cookie 覆盖。
    cookie = ""
    if not a.no_cookie:
        try:
            with open(os.path.join(HERE, "recorder", "config.json"), encoding="utf-8") as f:
                cookie = str(json.load(f).get("cookie") or "")
        except Exception:
            cookie = ""
    api = BiliApi(cookie=cookie, timeout=15)
    try:
        token, hosts = api.danmu_info(a.room)
    except Exception as e:
        print(f"✗ 拿不到弹幕鉴权（可能被风控）：{e}")
        return 1
    uid, buvid = api.auth_identity()
    print(f"鉴权 OK · {len(hosts)} 个弹幕服务器 · uid={uid} buvid={buvid[:12]}…")

    # ---- 连 WS（依次试 hosts）
    ws = None
    last_err = None
    for h in hosts:
        url = f"wss://{h.host}:{h.wss_port}/sub"
        print(f"→ 连接 {url} …")
        try:
            ws = websocket.create_connection(
                url, timeout=15, origin="https://live.bilibili.com",
                header=[f"User-Agent: {UA}"], sslopt={"cert_reqs": ssl.CERT_NONE})
            ok, code = _try_auth(ws, a.room, token, uid, buvid)
            if not ok:
                last_err = f"认证被拒 code={code}"
                ws.close(); ws = None
                continue
            print(f"✓ 已认证 connected（{h.host}）")
            break
        except Exception as e:
            last_err = e
            try:
                ws.close()
            except Exception:
                pass
            ws = None
    if ws is None:
        print(f"✗ 连接失败：{last_err}")
        return 1

    # ---- 心跳线程（每 30 秒发一次，保持连接）
    stop = threading.Event()

    def hb_loop():
        while not stop.wait(HEARTBEAT_SEC):
            try:
                ws.send(proto.pack(proto.OP_HEARTBEAT, proto.heartbeat_body()),
                        opcode=websocket.ABNF.OPCODE_BINARY)
            except Exception:
                return

    threading.Thread(target=hb_loop, daemon=True).start()
    # 认证后立即发一次心跳
    try:
        ws.send(proto.pack(proto.OP_HEARTBEAT, proto.heartbeat_body()),
                opcode=websocket.ABNF.OPCODE_BINARY)
    except Exception:
        pass

    # ---- 主循环：收消息
    t0 = time.time()
    ws.settimeout(2)
    cmd_counts: dict[str, int] = {}
    unknown_seen: set[str] = set()
    unknown_like = 0
    total_frames = 0
    last_log = time.time()
    while time.time() - t0 < a.seconds:
        try:
            raw = ws.recv()
        except websocket.WebSocketTimeoutException:
            # 超时就继续等；顺手每隔 30 秒打印心跳
            if time.time() - last_log > 30:
                last_log = time.time()
                print(f"  …{int(time.time() - t0)}s  已收 {total_frames} 帧  cmd 种类 {len(cmd_counts)}")
            continue
        except Exception as e:
            print(f"✗ 连接断开：{type(e).__name__}: {e}")
            break
        if not raw:
            continue
        if isinstance(raw, str):
            raw = raw.encode("utf-8", "replace")
        try:
            packets = proto.unpack(raw)
        except Exception as e:
            continue
        for op, _ver, body in packets:
            if op == proto.OP_HEARTBEAT_REPLY:
                continue                      # 人气值心跳回包
            if op != proto.OP_NOTIFY:
                continue
            total_frames += 1
            try:
                payload = json.loads(body.decode("utf-8", "replace"))
            except Exception:
                continue
            cmd = str(payload.get("cmd") or "")
            base_cmd = cmd.split(":")[0]       # 去掉 ":<后缀>"
            cmd_counts[base_cmd] = cmd_counts.get(base_cmd, 0) + 1
            recv_ms = int(time.time() * 1000)
            try:
                ev = proto.normalize(base_cmd, payload, recv_ms)
            except Exception:
                ev = None
            ts = time.strftime("%H:%M:%S")
            if ev is not None:
                if a.all:
                    print(f"[{ts}] {base_cmd} → {ev.get('type')} {(ev.get('uname') or '')[:12]}: "
                          f"{(ev.get('message') or '')[:40]}")
            else:
                # ★ 未识别的 cmd：这是发包观察的重点
                unknown_seen.add(base_cmd)
                noisy = cmd.startswith(NOISY_CMDS)
                if noisy and not a.all:
                    if cmd.startswith(("DANMU_MSG", "SEND_GIFT", "GUARD_BUY", "SUPER_CHAT",
                                       "INTERACT_WORD", "COMBO_SEND", "WELCOME", "ENTRY_EFFECT",
                                       "NOTICE_MSG", "ROOM_REAL_TIME")):
                        unknown_like += 1
                    continue                 # 常见系统消息不刷屏（--all 才打）
                s = json.dumps(payload, ensure_ascii=False)
                if not a.full and len(s) > 1200:
                    s = s[:1200] + f"…（截断，共 {len(s)} 字）"
                print(f"[{ts}] {'·' if noisy else '★'}未识别 cmd=「{base_cmd}」 {s}")
            # 原始 JSON 落盘（可选：--dump-all 或未知 cmd 总是写）
            if a.dump_all or ev is None:
                try:
                    outf.write(json.dumps({"t": ts, "cmd": cmd, "payload": payload},
                                          ensure_ascii=False) + "\n")
                    outf.flush()
                except Exception:
                    pass

    stop.set()
    try:
        ws.close()
    except Exception:
        pass
    outf.close()

    # ---- 统计
    print("=" * 64)
    print(f"监听结束：共 {total_frames} 条通知帧，{len(cmd_counts)} 种 cmd")
    print("cmd 计数（出现最多在前）：")
    for k, v in sorted(cmd_counts.items(), key=lambda kv: -kv[1]):
        print(f"  {k:<28} {v}")
    if unknown_seen:
        print("未识别 cmd（★ 重点看这些是不是红包）：", ", ".join(sorted(unknown_seen)))
    print(f"原始 JSON 已写入：{out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
