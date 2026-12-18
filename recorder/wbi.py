"""B 站 WBI 签名（2023 年起 getDanmuInfo 等接口需要）。"""
import hashlib
import time
import urllib.parse

MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52,
]


def _mixin_key(img_key: str, sub_key: str) -> str:
    raw = img_key + sub_key
    return ''.join(raw[i] for i in MIXIN_KEY_ENC_TAB if i < len(raw))[:32]


def _key_from_url(url: str) -> str:
    """https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png → 文件名"""
    name = url.rsplit('/', 1)[-1]
    return name.split('.')[0]


def sign(params: dict, img_url: str, sub_url: str) -> str:
    """返回签好名的 query string。"""
    mixin = _mixin_key(_key_from_url(img_url), _key_from_url(sub_url))
    data = {k: str(v) for k, v in params.items()}
    data['wts'] = str(int(time.time()))
    # 过滤 !'()* 这几个字符，否则签名对不上
    data = {k: ''.join(ch for ch in v if ch not in "!'()*") for k, v in data.items()}
    data = dict(sorted(data.items()))
    query = urllib.parse.urlencode(data)
    data['w_rid'] = hashlib.md5((query + mixin).encode()).hexdigest()
    return urllib.parse.urlencode(data)
