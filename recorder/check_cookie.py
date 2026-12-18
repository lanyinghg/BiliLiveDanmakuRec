"""检查 config.json 里的 cookie 是否还有效。用法：python check_cookie.py"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from bili_api import BiliApi


def main():
    cfg = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))
    api = BiliApi(cookie=cfg.get("cookie", ""), proxy=cfg.get("proxy", ""), timeout=20)
    d = api.get("https://api.bilibili.com/x/web-interface/nav")
    data = d.get("data") or {}
    if data.get("isLogin"):
        print(f"✓ 登录有效：{data.get('uname')} (UID {data.get('mid')}, 等级 {data.get('level')})")
        try:
            uids = api.following_uids()
            print(f"✓ 关注列表可读：{len(uids)} 人")
            st = api.live_status(uids[:50])
            live = [v for v in st.values() if v.get("live_status") == 1]
            print(f"  前 50 人里在播 {len(live)} 个")
            for v in live[:5]:
                print(f"    {v.get('uname')} room={v.get('room_id')}")
        except Exception as e:
            print(f"! 关注列表读取失败：{e}")
        return 0
    print(f"✗ 登录无效 code={d.get('code')}：SESSDATA 已失效，请重新复制")
    return 1


if __name__ == "__main__":
    sys.exit(main())
