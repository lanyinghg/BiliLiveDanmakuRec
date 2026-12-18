#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""长时间守候：抓盲盒礼物样本（SEND_GIFT_V2）。

不靠 giftId 白名单——普通礼物 field 10 的 f5=f6=f7=f14 四个价格字段相等，
盲盒很可能不等（f5=开出物标价，某字段=实付）。只要出现不等，立即落盘原始 pb。

输出（增量写，断线不丢）：
    _blind_watch.jsonl   每条一行 {ts, room, giftId, name, f4, f5, f6, f7, f14, pb}
    _blind_hits.jsonl    疑似盲盒（价格字段不一致 或 名字含"盲盒"）的完整记录

用法：python watch_blindbox.py [分钟]
"""
import base64
import json
import os
import ssl
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import proto
import websocket
from bili_api import BiliApi, UA

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_ALL = os.path.join(HERE, "_blind_watch.jsonl")
OUT_HIT = os.path.join(HERE, "_blind_hits.jsonl")

ROOMS = [25034104, 1791260716, 1603600, 26545331, 27627985,
         1963653498, 1881082532, 27585820, 1972361913, 30037007]
BLIND_IDS = {32251, 35206, 36276, 36277, 36278, 36279, 36280, 36281, 36282,
             36283, 36284, 36285, 36286, 33673, 34635, 34379, 34549}

_lock = threading.Lock()
_stop_at = 0.0


def _w(path, obj):
    with _lock:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")
            f.flush()


def watch(rid: int, api: BiliApi):
    while time.time() < _stop_at:
        try:
            mode, token, hosts = api.danmu_auth(rid)
            ws = websocket.create_connection(
                "wss://" + hosts[0].host + "/sub", timeout=20,
                origin="https://live.bilibili.com",
                header=["User-Agent: " + UA],
                sslopt={"cert_reqs": ssl.CERT_NONE})
            uid, buvid = api.auth_identity()
            ws.send(proto.pack(proto.OP_AUTH, proto.auth_body(rid, token, uid, buvid)),
                    opcode=websocket.ABNF.OPCODE_BINARY)
            ws.settimeout(60)
            last_hb = time.time()
            while time.time() < _stop_at:
                if time.time() - last_hb > 30:
                    try:
                        ws.send(proto.pack(proto.OP_HEARTBEAT, proto.heartbeat_body()),
                                opcode=websocket.ABNF.OPCODE_BINARY)
                        last_hb = time.time()
                    except Exception:
                        break
                try:
                    raw = ws.recv()
                except Exception:
                    break
                if isinstance(raw, str):
                    raw = raw.encode()
                try:
                    packets = proto.unpack(raw)
                except Exception:
                    continue
                for op, ver, body in packets:
                    if op != proto.OP_NOTIFY:
                        continue
                    try:
                        d = json.loads(body.decode("utf-8", "replace"))
                    except Exception:
                        continue
                    cmd = str(d.get("cmd") or "").split(":")[0]
                    if cmd not in ("SEND_GIFT", "SEND_GIFT_V2"):
                        continue
                    raw_pb = (d.get("data") or {}).get("pb")
                    if not raw_pb:
                        continue
                    try:
                        top = proto.pb_decode(base64.b64decode(raw_pb))
                    except Exception:
                        continue
                    g = (top.get(10) or [(None, None)])[0][1]
                    if not isinstance(g, dict):
                        continue

                    def gv(fn):
                        x = g.get(fn)
                        return x[0][1] if x else None

                    rec = {
                        "ts": int(time.time() * 1000), "room": rid,
                        "giftId": gv(1), "name": gv(2), "num": gv(4),
                        "f5": gv(5), "f6": gv(6), "f7": gv(7), "f14": gv(14),
                        "coin": gv(8), "giftTid": gv(9), "pb": raw_pb,
                    }
                    _w(OUT_ALL, rec)
                    # 疑似盲盒判定：只比 f5(标价) 与 f7(实付)。
                    # 注意 f14 是连击累计值（100→200→…），普通连击也会变，不能作为判据。
                    suspicious = (isinstance(rec["f5"], int) and isinstance(rec["f7"], int)
                                  and rec["f5"] != rec["f7"]) \
                        or (rec["giftId"] in BLIND_IDS) \
                        or ("盲盒" in str(rec["name"] or ""))
                    if suspicious:
                        _w(OUT_HIT, rec)
                        print(f"[{time.strftime('%H:%M:%S')}] ★疑似盲盒 room {rid} "
                              f"id={rec['giftId']} name={rec['name']} "
                              f"f5={rec['f5']} f6={rec['f6']} f7={rec['f7']} f14={rec['f14']}",
                              flush=True)
            try:
                ws.close()
            except Exception:
                pass
        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] room {rid} 重连: {str(e)[:60]}", flush=True)
        time.sleep(5)


def main():
    global _stop_at
    minutes = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    _stop_at = time.time() + minutes * 60
    # 清空旧文件
    for p in (OUT_ALL, OUT_HIT):
        open(p, "w", encoding="utf-8").close()
    api = BiliApi(cookie="")   # 游客，不影响录制端
    print(f"开始守候 {minutes} 分钟，{len(ROOMS)} 个房间", flush=True)
    ts = [threading.Thread(target=watch, args=(r, api), daemon=True) for r in ROOMS]
    for t in ts:
        t.start()
    while time.time() < _stop_at:
        time.sleep(10)
    print("守候结束", flush=True)


if __name__ == "__main__":
    main()
