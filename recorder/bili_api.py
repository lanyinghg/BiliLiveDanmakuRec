"""B 站接口封装：设备指纹、WBI 签名、弹幕鉴权、关注列表、批量开播状态。

指纹层逐项对齐原版 danmakus-client（BilibiliUserAgent.ts / BilibiliLiveWsAuthApi.ts）：
- Chrome 版本池（真实发布的 Windows x64 版本），启动时随机选一个，UA 与 Sec-Ch-Ua 严格对应
- 每个请求带完整浏览器头：Accept / Accept-Language / Origin / Referer / Sec-Ch-Ua-* / Sec-Fetch-*
  （Origin/Referer 按「目标 URL 是不是 live 域」解析，同原版 resolveBilibiliSiteContext）
- CookieJar 持久化：B 站每次响应的 Set-Cookie 自动合并进后续请求（原版 cookieJar 行为）
- 弹幕鉴权 getDanmuInfo：-352 时检测 Gaia v_voucher——有 voucher = 人机校验，
  **绝不重试**（重放只会加重风控），抛 GaiaRiskError；
  无 voucher 或缺 buvid3 才允许「强制换新设备指纹（SPI + getbuvid 回退）重试一次」
全程只要一个 cookie（可为空）。关注列表必须登录；
「批量查开播状态」和「弹幕鉴权」用游客 buvid3 + WBI 即可，所以没登录也能录已知房间。
"""
import base64
import http.cookiejar
import json
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

import wbi

# 真实发布的主流 Chrome Windows x64 版本池（Major, Full Version）——对齐原版 BilibiliUserAgent.ts
CHROME_PROFILES = [
    (144, "144.0.7559.59"),
    (143, "143.0.7499.41"),
    (142, "142.0.7444.60"),
    (141, "141.0.7390.55"),
    (140, "140.0.7339.81"),
]
_MAJOR, _FULL = random.choice(CHROME_PROFILES)
UA = f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{_FULL} Safari/537.36"

STATUS_API = "https://api.live.bilibili.com/room/v1/Room/get_status_info_by_uids"
DANMU_INFO_API = "https://api.live.bilibili.com/xlive/web-room/v1/index/getDanmuInfo"
FOLLOW_API = "https://api.bilibili.com/x/relation/followings"
LIVE_WEB_LIST = "https://api.live.bilibili.com/xlive/web-ucenter/v1/xfetter/GetWebList"
SEARCH_LIVE_API = "https://api.bilibili.com/x/web-interface/search/type"
AREA_CATEGORY_API = "https://api.live.bilibili.com/room/v1/Area/getAreaCategoryList"
AREA_LIST_API = "https://api.live.bilibili.com/room/v1/Area/getList"
# 历史弹幕接口（2026-12-20 新增）：app 版 gethistory 一次给 50 条 + 表情/勋章等字段，
# 比 web 版（约 10 条、字段少）强。web 版保留为降级回退。
APP_HISTORY_API = "https://api.live.bilibili.com/xlive/app-room/v1/dM/gethistory"
APP_HISTORY_UA = "bili/9.14.0 (Android)"
APP_HISTORY_STATISTICS = '{"appId":1,"platform":3,"version":"9.14.0","abtest":""}'
# 实 测（2026-12-20）：不带 access_key 的请求时灵时不灵（同一房间连续 8 次里可能 0 条），
# 带上一个 access_key 后连续 8 次全部 50 条。它不校验 sign（带不带、乱填都 code=0）。
#
# 2026-12-27 排查：12-23 18:04 之后 app 版 gethistory 长期返回 code=0 但 room=[]（0 条），
# 于是每次都降级 web 版 10 条。该接口会「开窗/关窗」式限流：窗口内同一请求连续 50 条，
# 关窗后不管带不带 sign、换不换 access_key 都返回空（code=0/room=[]）；与 access_key 无关
# （新旧 AK 都在窗口内能拿 50）。轮换多个 AK 只是增加命中窗口的机会，不能根治。
# 保留第二个 AK（用户 2026-12-27 提供）。
APP_HISTORY_ACCESS_KEYS = [
    ("947a5d85fbb804b560006ea7fc08e8c2CjDRci5fQaL8fP4dkga9GlFWE-"
     "NaBrMOHZeGkrd0gqUwo4XyWQi7l25w-K-ishFLq1ASVnJabHUzSjFCVHpVdGZzVUpna1lJ"
     "cXFPNVVnQ1l3bDZ1dnhVTWxlSkp1VWNUcFNmdmd6OWNLMXdmODhhcmZFdmtxSmJCMUN3Q"
     "WNlckdYcDdYVmMtS3VnIIEC"),
    # 2026-12-27 用户提供
    ("d7cac957ddf6ac6229b07a4ad51f7ac2CjAuVH-52bggznnwUAb1rphvsg04RdmEa8SJNChzN47zMir4AJ6"
     "cfnxrfPRm7tdppIISVl9IaEdzcERjUWljMlB3dXl1ZjNVSHMzejFXTVZSMWpGaHg2ZS11VjktUl85SUFX"
     "c1ItZUd6NzhYMGQ2S1hFM2NPTm5lcV8tR29EYXc1cndRSU4za0pRIIEC"),
]
# 兼容旧引用（单 AK）
APP_HISTORY_ACCESS_KEY = APP_HISTORY_ACCESS_KEYS[0]
# 分区页（真实列表接口的入口页）：HTML 里嵌着 Gaia 签发的 w_webid JWT
AREA_PAGE = "https://live.bilibili.com/p/eden/area-tags"
AREA_LIST_V2 = "https://api.live.bilibili.com/xlive/web-interface/v1/second/getList"
# 页面里 RS256 JWT（w_webid）的形态
_HTML_JWT_RE = re.compile(r"eyJhbGciOiJSUzI1NiIs[A-Za-z0-9_\-\.]{50,}")
NAV_API = "https://api.bilibili.com/x/web-interface/nav"
SPI_API = "https://api.bilibili.com/x/frontend/finger/spi"
GETBUVID_API = "https://api.bilibili.com/x/web-frontend/getbuvid"


class GaiaRiskError(RuntimeError):
    """-352 且带 Gaia v_voucher：账号/IP 已被人机校验拦截，重放只会加重。

    原版语义：请在浏览器登录该账号完成验证后同步 Cookie。
    """

    def __init__(self, room_id: int, voucher: str):
        self.room_id = room_id
        self.voucher = voucher
        super().__init__(
            f"房间 {room_id} 鉴权被风控拦截（-352 Gaia 人机校验）。"
            f"请在浏览器登录该账号完成验证后同步 Cookie。")


# ---------------------------------------------------------------- 连接节流 + 全局熔断
# 参数全部取自原版 danmakus-client/danmakus-core/src/core/DanmakuClient.ts：
#   ROOM_CONNECT_START_INTERVAL = 10_000        —— 每个新房间连接至少间隔 10 秒
#   GAIA_RISK_CONTROL_BACKOFF_MS = [5,15,30,60] 分钟（Gaia 人机校验，逐次递增）
#   GENERIC_RISK_CONTROL_BACKOFF_MS = [1,5,15,30] 分钟（普通 -352，逐次递增）
# 触发后暂停**所有**新建连接（不是某个房间各自重试），Cookie 换新则清零重来。
ROOM_CONNECT_START_INTERVAL = 10.0
GAIA_RISK_BACKOFF = [300, 900, 1800, 3600]
GENERIC_RISK_BACKOFF = [60, 300, 900, 1800]

_CONNECT_LOCK = threading.Lock()
# 多账号：熔断/节流状态按账号作用域（scope）隔离。
#   _TS / _RS / _DS 的 key 是 scope，默认 "default" 兼容旧数据。
_TS = {"default": {"next": 0.0}}
_RS = {"default": {"strikes": 0, "until": 0.0, "sig": ""}}
_DS = {"default": {"info_down_until": 0.0}}

# 兼容别名（外部/旧代码若直接读写这些名字，等价于 default 作用域）
_risk_until = 0.0           # 全局熔断截止时间
_risk_strikes = 0           # 连续 -352 次数（Cookie 变化时清零）
_risk_sig = ""              # 触发熔断时的凭证签名
_info_down_until = 0.0      # 方案1（getDanmuInfo）被风控的冷却期，期间直接走方案2

INFO_DOWN_SECONDS = 600     # 方案1被 -352 后，10 分钟内不再白试它

# 兼容别名（旧代码若直接读写这些名字，等价于 default 作用域）
_risk_until = 0.0           # 全局熔断截止时间
_risk_strikes = 0           # 连续 -352 次数（Cookie 变化时清零）
_risk_sig = ""              # 触发熔断时的凭证签名
_info_down_until = 0.0      # 方案1（getDanmuInfo）被风控的冷却期，期间直接走方案2


def _scope_key(k) -> str:
    """把传进来的 scope（可为 None/BiliApi）归一成作用域字符串。"""
    if k is None:
        return "default"
    if isinstance(k, BiliApi):
        return getattr(k, "scope", "") or "default"
    k = str(k).strip()
    return k or "default"


def _st_t(k):
    """该作用域下一次允许发起鉴权的时间（可写）。"""
    return _TS.setdefault(_scope_key(k), {"next": 0.0})


def _st_r(k):
    """该作用域的风控状态 dict（可写）。"""
    return _RS.setdefault(_scope_key(k), {"strikes": 0, "until": 0.0, "sig": ""})


def _st_d(k):
    """该作用域方案1冷却状态 dict（可写）。"""
    return _DS.setdefault(_scope_key(k), {"info_down_until": 0.0})


def _clear_risk(k=None) -> None:
    """鉴权成功时清零熔断（说明账号/IP 对弹幕可用，不该继续暂停新连接）。

    多账号下按作用域清零：A 账号成功不影响 B 账号的独立熔断状态。
    """
    r = _st_r(k)
    with _CONNECT_LOCK:
        r["until"] = 0.0
        r["strikes"] = 0
        r["sig"] = ""


# ---------------------------------------------------------------- 全局风控门（2026-12-31）
# 用户要求：连续 -412/-352 时暂停「状态轮询 + 历史补拉」1 分钟，别自己继续往上撞。
# 这是进程级、跨账号的：一个接口被风控说明本机 IP 已经被盯上，所有账号一起停。
_RISK_GATE = {"until": 0.0, "code": 0, "at": 0.0, "hits": 0}
RISK_GATE_SECONDS = 60.0


def risk_gate_hit(code) -> None:
    """记录一次 -412/-352：从现在起 RISK_GATE_SECONDS 内暂停轮询与补拉。"""
    try:
        c = int(code or 0)
    except (TypeError, ValueError):
        return
    if c not in (-412, -352):
        return
    import time as _t
    with _CONNECT_LOCK:
        _RISK_GATE["until"] = max(float(_RISK_GATE.get("until") or 0), _t.time() + RISK_GATE_SECONDS)
        _RISK_GATE["code"] = c
        _RISK_GATE["at"] = _t.time()
        _RISK_GATE["hits"] = int(_RISK_GATE.get("hits") or 0) + 1


def risk_gate_active() -> bool:
    """当前是否处于风控暂停窗口内。"""
    import time as _t
    return _t.time() < float(_RISK_GATE.get("until") or 0)


def risk_gate_info() -> dict:
    """给 UI/调试用：{active, code, until, hits}。"""
    import time as _t
    now = _t.time()
    return {"active": now < float(_RISK_GATE.get("until") or 0),
            "code": int(_RISK_GATE.get("code") or 0),
            "until": float(_RISK_GATE.get("until") or 0),
            "left": max(0.0, float(_RISK_GATE.get("until") or 0) - now),
            "hits": int(_RISK_GATE.get("hits") or 0)}


def _cred_signature(cookie: str) -> str:
    import hashlib
    return hashlib.md5((cookie or "").encode("utf-8")).hexdigest()


@dataclass
class DanmuHost:
    host: str
    wss_port: int
    ws_port: int


def _bilibili_site(url: str) -> tuple[str, str]:
    """对齐原版 resolveBilibiliSiteContext：live 域返回 live 的 Origin/Referer。"""
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
        if host == "live.bilibili.com" or host.endswith(".live.bilibili.com"):
            return "https://live.bilibili.com", "https://live.bilibili.com/"
    except Exception:
        pass
    return "https://www.bilibili.com", "https://www.bilibili.com/"


class BiliApi:
    # 传给 BiliApi 实例的账号作用域：多账号模式下每个账号一个 BiliApi，
    # 节流/熔断按 _scope_key 各自独立（单账号/旧数据 = "default"，行为与改造前完全一致）。
    def __init__(self, cookie: str = "", proxy: str = "", timeout: int = 15, scope: str = ""):
        self.cookie = (cookie or "").strip()
        # 账号作用域标识：空 = 兼容旧行为（用全局 connection/risk 命名空间）
        self.scope = str(scope or "").strip() or "default"
        self.timeout = timeout
        self._img_url = ""
        self._sub_url = ""
        self._wbi_at = 0.0
        self._warm_at = 0.0
        # 分区页 w_webid 缓存：(parent_area_id, area_id) → (JWT, 过期时间戳)
        # 分区列表接口（second/getList）的唯一钥匙，详情见 area_webid()
        self._webid_cache: dict[tuple[int, int], tuple[str, float]] = {}
        # 分区列表接口的风控冷却截止时间：命中 -352 后一段时间内不再请求，
        # 直接走推荐流兜底（Gaia 按 spm/IP 限流，越撞冷却越久）
        self.area_risk_until = 0.0
        # CookieJar：config 里的 cookie 种进去，之后 Set-Cookie 由 jar 自动持久化
        self._cj = http.cookiejar.CookieJar()
        self._seed_cookie()
        self._opener = self._make_opener(proxy)
        self._last_resp_headers = None
        # live_now() 最近一次拉到的关注在播总数 / 是否拿全；供 controller 判断
        # 本轮能不能安全补寻播（列表不完整时不能把未知关注主播的位置让给寻播）
        self.last_live_total = 0
        self.last_live_complete = True

    # ---------------------------------------------------------------- 底层
    def _seed_cookie(self) -> None:
        self._cj.clear()
        for part in self.cookie.split(";"):
            name, _, value = part.strip().partition("=")
            if not name:
                continue
            c = http.cookiejar.Cookie(
                0, name, value, None, False,
                ".bilibili.com", True, True, "/", False,
                False, None, False, None, None, {})
            self._cj.set_cookie(c)

    def _make_opener(self, proxy: str):
        if proxy:
            return urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(self._cj),
                urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        # 显式禁用代理：环境里常有 http_proxy，B 站是国内服务，
        # 绕代理既慢又容易让风控看到异地 IP。
        return urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._cj),
            urllib.request.ProxyHandler({}))

    def _headers(self, url: str) -> dict:
        """完整浏览器头（对齐原版 populateBilibiliBrowserHeaders）。"""
        origin, referer = _bilibili_site(url)
        return {
            "User-Agent": UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
            "Origin": origin,
            "Referer": referer,
            "Sec-Ch-Ua": f'"Not A(Brand";v="8", "Chromium";v="{_MAJOR}", "Google Chrome";v="{_MAJOR}"',
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Windows"',
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-site",
        }

    def get(self, url: str, referer: str = "https://www.bilibili.com/", retries: int = 2) -> dict:
        """GET 并解析 JSON（referer 参数保留兼容旧调用；头按 URL 解析）。Cookie 由 jar 管理。"""
        last = None
        for i in range(retries + 1):
            try:
                data, _hdrs = self._get_raw(url)
                try:
                    risk_gate_hit((data or {}).get("code"))
                except Exception:
                    pass
                return data
            except Exception as e:      # 网络抖动直接重试，别把上层搞挂
                last = e
                if i < retries:
                    time.sleep(1.5 * (i + 1))
        raise RuntimeError(f"请求失败 {url}: {last}")

    def _get_raw(self, url: str, retries: int = 2) -> tuple[dict, object]:
        """GET 返回 (json, response_headers)。HTTP 错误也尽量把 body 的 JSON 带回去。"""
        last = None
        for i in range(retries + 1):
            req = urllib.request.Request(url, headers=self._headers(url))
            try:
                with self._opener.open(req, timeout=self.timeout) as resp:
                    self._last_resp_headers = resp.headers
                    return json.loads(resp.read().decode("utf-8", "replace")), resp.headers
            except urllib.error.HTTPError as e:
                # HTTP 412（Precondition Failed）/ 429：风控。触发全局风控门（2026-12-31）
                try:
                    if int(getattr(e, "code", 0) or 0) in (412, 429):
                        risk_gate_hit(-412)
                except Exception:
                    pass
                # HTTP 错误码下 body 也可能是 JSON（风控接口有时这么返回）
                try:
                    data = json.loads(e.read().decode("utf-8", "replace"))
                    self._last_resp_headers = e.headers
                    try:
                        risk_gate_hit((data or {}).get("code"))
                    except Exception:
                        pass
                    return data, e.headers
                except Exception:
                    last = e
            except Exception as e:
                last = e
                if i < retries:
                    time.sleep(1.5 * (i + 1))
        raise RuntimeError(f"请求失败 {url}: {last}")

    def _jar_cookie(self, name: str) -> str:
        for c in self._cj:
            if c.name == name:
                return c.value or ""
        return ""

    def _set_jar_cookie(self, name: str, value: str) -> None:
        c = http.cookiejar.Cookie(
            0, name, value, None, False,
            ".bilibili.com", True, True, "/", False,
            False, None, False, None, None, {})
        self._cj.set_cookie(c)

    # ---------------------------------------------------------------- 设备指纹（对齐原版 warmupBiliSession）
    def warmup(self, force: bool = False) -> None:
        """保证 jar 里有 buvid3/buvid4。force=True 强制换新（原版 warmupBiliSession(true)）。"""
        now = time.time()
        b3 = self._jar_cookie("buvid3")
        b4 = self._jar_cookie("buvid4")
        if not force and b3 and (b4 or (self._warm_at and now - self._warm_at < 600)):
            self._warm_at = now
            return
        if not force and self._warm_at and now - self._warm_at < 600:
            return

        b3_new = b4_new = ""
        try:
            d, _ = self._get_raw(SPI_API, retries=1)
            if int(d.get("code") or 0) == 0:
                data = d.get("data") or {}
                b3_new = (data.get("b_3") or "").strip()
                b4_new = (data.get("b_4") or "").strip()
        except Exception:
            pass
        if not b3_new:
            # 原版回退：x/web-frontend/getbuvid
            try:
                d, _ = self._get_raw(GETBUVID_API, retries=1)
                if int(d.get("code") or 0) == 0:
                    b3_new = ((d.get("data") or {}).get("buvid") or "").strip()
            except Exception:
                pass
        # SPI/getbuvid 响应一般不带 Set-Cookie，必须显式写进 jar（原版注释同款）
        if b3_new:
            self._set_jar_cookie("buvid3", b3_new)
        if b4_new:
            self._set_jar_cookie("buvid4", b4_new)
        self._warm_at = now

    def ensure_buvid(self) -> None:
        """兼容旧调用名。"""
        self.warmup()

    def refresh_device(self) -> None:
        """强制换新设备指纹（原版 warmupBiliSession(true)）。"""
        self.warmup(force=True)

    # ---------------------------------------------------------------- WBI
    def _refresh_wbi(self, force: bool = False) -> None:
        if not force and self._img_url and time.time() - self._wbi_at < 3600:
            return
        d = self.get(NAV_API)
        w = (d.get("data") or {}).get("wbi_img") or {}
        if w.get("img_url") and w.get("sub_url"):
            self._img_url, self._sub_url = w["img_url"], w["sub_url"]
            self._wbi_at = time.time()

    def signed_query(self, params: dict) -> str:
        self._refresh_wbi()
        if not self._img_url:
            return urllib.parse.urlencode(params)
        return wbi.sign(params, self._img_url, self._sub_url)

    # ---------------------------------------------------------------- 连接节流 + 全局熔断
    def _throttle(self, priority: bool = False) -> None:
        """发起鉴权前的排队：每 10 秒才放行一个；熔断期内该账号的房间一起等。

        多账号下每个 BiliApi 有自己的 scope：A 账号熔断了，只暂停 A 账号的新连接，
        B 账号照常按自己的 10 秒节奏放行（互不拖累）。

        priority=True 只给「网页手动重连单个房间」用：跳过排队立即鉴权。
        批量调用绝不能带这个标记，否则就是自己撞 -352。
        """
        if priority:
            return
        sc = self.scope
        sig = _cred_signature(self.cookie)
        t = _st_t(sc)
        r = _st_r(sc)
        while True:
            with _CONNECT_LOCK:
                if r["sig"] and sig != r["sig"]:
                    # Cookie 换新 → 熔断清零立即重试（原版：凭证签名变化清零 strike）
                    r["strikes"] = 0
                    r["until"] = 0.0
                    r["sig"] = ""
                now = time.time()
                target = max(t["next"], r["until"])
                if now >= target:
                    t["next"] = now + ROOM_CONNECT_START_INTERVAL
                    return
                wait = min(target - now, 5.0)
            time.sleep(wait)

    def _risk_control(self, gaia: bool) -> float:
        """-352 触发该账号的熔断（原版 applyRiskControlCooldown）。返回熔断秒数。"""
        r = _st_r(self.scope)
        with _CONNECT_LOCK:
            r["strikes"] += 1
            table = GAIA_RISK_BACKOFF if gaia else GENERIC_RISK_BACKOFF
            ms = table[min(r["strikes"] - 1, len(table) - 1)]
            r["until"] = time.time() + ms
            r["sig"] = _cred_signature(self.cookie)
            return ms

    # ---------------------------------------------------------------- 账号状态快照（多账号调度用）
    def risk_snapshot(self) -> dict:
        """返回该账号当前的风控状态：{strikes, risk_until, info_down_until, next_connect_at}。"""
        sc = self.scope
        t, r, d = _st_t(sc), _st_r(sc), _st_d(sc)
        with _CONNECT_LOCK:
            return {
                "scope": sc,
                "strikes": int(r.get("strikes") or 0),
                "risk_until": float(r.get("until") or 0),
                "info_down_until": float(d.get("info_down_until") or 0),
                "next_connect_at": float(t.get("next") or 0),
            }

    def risked(self) -> bool:
        """该账号是否正处于熔断期（不能发起新的鉴权）。"""
        return time.time() < float(self.risk_snapshot().get("risk_until") or 0)

    def clear_risk(self) -> None:
        _clear_risk(self.scope)

    # ---------------------------------------------------------------- 弹幕鉴权（三套并行降级）
    _auth_modes = ("danmuinfo", "getconf")

    def danmu_auth(self, room_id: int, priority: bool = False) -> tuple[str, str, list[DanmuHost]]:
        """返回 (mode, token, hosts)。三套方案按优先级降级：

        1. danmuinfo —— 原版接口（getDanmuInfo + WBI）
        2. getconf   —— 老接口 getConf（不需要 WBI，风控口径不同）
        都过不了 → 抛 GaiaRiskError，由 ws_recorder 转「历史弹幕轮询」（第 3 套）
        """
        self._throttle(priority)   # 该账号排队：10 秒放行一个（手动重连可跳过）
        err: Exception | None = None
        # 方案1 刚被 -352 过 → 冷却期内直接走方案2，别再白试（否则每试一次都要熔断 5 分钟）
        _d = _st_d(self.scope)
        if time.time() >= float(_d.get("info_down_until") or 0):
            try:
                token, hosts = self._danmu_via_info(room_id)
                _clear_risk(self.scope)
                return "danmuinfo", token, hosts
            except GaiaRiskError as e:
                err = e
                _d["info_down_until"] = time.time() + INFO_DOWN_SECONDS
            except Exception as e:
                err = e
        try:
            token, hosts = self.danmu_conf(room_id)
            # 方案2 成功说明弹幕可用，清掉方案1失败留下的熔断
            _clear_risk(self.scope)
            return "getconf", token, hosts
        except Exception:
            pass
        raise err or RuntimeError("所有鉴权接口均失败")

    def danmu_info(self, room_id: int, priority: bool = False) -> tuple[str, list[DanmuHost]]:
        """兼容旧调用：只返回 (token, hosts)。"""
        _mode, token, hosts = self.danmu_auth(room_id, priority)
        return token, hosts

    def _danmu_via_info(self, room_id: int) -> tuple[str, list[DanmuHost]]:
        """原版流程：getDanmuInfo + WBI，-352 时按 Gaia 语义处理。"""
        self.warmup()
        for attempt in range(2):
            qs = self.signed_query({"id": str(room_id), "type": "0", "web_location": "444.8"})
            url = f"{DANMU_INFO_API}?{qs}"
            try:
                d, hdrs = self._get_raw(url, retries=1)
            except Exception:
                if attempt == 0:
                    self._refresh_wbi(force=True)
                    self.warmup(force=True)
                    continue
                raise
            voucher = ""
            if hdrs is not None:
                voucher = (hdrs.get("X-Bili-Gaia-VVoucher")
                           or hdrs.get("x-bili-gaia-vvoucher") or "").strip()
            if not voucher and isinstance(d, dict):
                voucher = str((d.get("data") or {}).get("v_voucher") or "").strip()
            if int(d.get("code") or 0) == 0:
                data = d.get("data") or {}
                token = data.get("token") or ""
                hosts = [
                    DanmuHost(h.get("host", ""), int(h.get("wss_port") or 443), int(h.get("ws_port") or 2244))
                    for h in (data.get("host_list") or []) if h.get("host")
                ]
                if not hosts:
                    hosts = [DanmuHost("broadcastlv.chat.bilibili.com", 443, 2244)]
                return token, hosts
            if int(d.get("code") or 0) == -352:
                if voucher:
                    # Gaia 人机校验：原版语义——不重试（重放只会加重）
                    self._risk_control(gaia=True)
                    raise GaiaRiskError(room_id, voucher)
                if attempt == 0:
                    self._risk_control(gaia=False)
                    self._refresh_wbi(force=True)
                    self.warmup(force=True)
                    continue
            raise RuntimeError(f"getDanmuInfo 失败 code={d.get('code')} msg={d.get('message')}")
        raise RuntimeError("getDanmuInfo 失败：重试后仍被风控")

    def danmu_conf(self, room_id: int) -> tuple[str, list[DanmuHost]]:
        """第 2 套：老接口 getConf（不需要 WBI）。

        注意它的服务器列表字段叫 host_server_list（不是 host_list）。
        """
        d = self.get(
            "https://api.live.bilibili.com/room/v1/Danmu/getConf"
            f"?room_id={room_id}&platform=web&player=web",
            referer=f"https://live.bilibili.com/{room_id}")
        if int(d.get("code") or 0) != 0:
            raise RuntimeError(f"getConf 失败 code={d.get('code')}")
        data = d.get("data") or {}
        token = data.get("token") or ""
        raw_hosts = data.get("host_list") or data.get("host_server_list") or []
        hosts = [
            DanmuHost(h.get("host", ""), int(h.get("wss_port") or 443), int(h.get("ws_port") or 2244))
            for h in raw_hosts if h.get("host")
        ]
        if not token or not hosts:
            raise RuntimeError("getConf 返回缺 token/hosts")
        return token, hosts

    @staticmethod
    def _app_history_aks() -> list[str]:
        """候选 access_key 列表（去重、非空）。成功过的排前面（调用方会调整顺序）。"""
        out = []
        for k in APP_HISTORY_ACCESS_KEYS:
            if k and k not in out:
                out.append(k)
        return out

    def _app_history_once(self, room_id: int, access_key: str = "") -> list[dict]:
        """app 版 gethistory 一次请求（单次，不重试；由调用方决定重试/回退）。

        返回 (raw_room_list, code)：code != 0 时列表为空。
        参数：只需要 room_id/room_type=0 + 固定的 android 客户端字段；
        sign 实测服务端不校验；access_key 用候选列表里的（空=调用方没指定，取第一个）。
        """
        params = {
            "access_key": access_key or APP_HISTORY_ACCESS_KEY,
            "actionKey": "appkey", "appkey": "1d8b6e7d45233436",
            "build": "9140400", "c_locale": "zh-Hans_CN",
            "channel": "oppo_tv.danmaku.bili_20200623", "device": "android",
            "disable_rcmd": "0", "mobi_app": "android", "platform": "android",
            "room_id": str(int(room_id)), "room_type": "0",
            "s_locale": "zh-Hans_CN", "scene": "1",
            "statistics": APP_HISTORY_STATISTICS,
            "ts": str(int(time.time())), "version": "9.14.0",
        }
        url = APP_HISTORY_API + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={
            "User-Agent": APP_HISTORY_UA,
            "Accept": "application/json",
            "Referer": "https://live.bilibili.com/",
        })
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                d = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception:
            return [], -1
        code = int(d.get("code") or 0)
        if code != 0:
            return [], code
        return ((d.get("data") or {}).get("room") or []), 0

    @staticmethod
    def _history_item_to_event(x: dict, now: float, today: time.struct_time) -> dict | None:
        """把 gethistory 的单条 room 项转成与 WS 事件一致的形状（新旧接口通用）。"""
        text = x.get("text") or ""
        if not text:
            return None
        # 实际发送时间：优先 check_info.ts（秒级 Unix 时间戳，最准），
        # 其次 timeline。新版 timeline 是 "YYYY-MM-DD HH:MM:SS"，老版才是
        # "HH:MM:SS"。以前只按老版解析，新版必失败 → 全部退化成同一刻的
        # now，看起来就像「时间戳是爬到的时间」。
        ts = 0
        info = x.get("check_info") or {}
        try:
            ts = int(float(info.get("ts"))) * 1000
        except (TypeError, ValueError):
            ts = 0
        if not ts:
            tl = str(x.get("timeline") or "")
            try:
                if len(tl.split("-")) >= 3:          # 2026-12-06 16:32:28
                    base = time.mktime(time.strptime(tl, "%Y-%m-%d %H:%M:%S"))
                else:                                # 16:32:28（老版）
                    hh, mm, ss = (int(v) for v in tl.split(":"))
                    base = time.mktime((today.tm_year, today.tm_mon, today.tm_mday,
                                        hh, mm, ss, 0, 0, -1))
                    if base > now + 3600:
                        base -= 86400
                ts = int(base * 1000)
            except Exception:
                ts = int(now * 1000)
        # 表情名字 → 图 URL：app 版 emots 是 {"[名字]": {"url": ...}} 的映射；
        # 老接口没有这个字段。前端按 message 里的 [名字] 换图。
        emo_map = {}
        emots = x.get("emots")
        if isinstance(emots, dict):
            for name, v in emots.items():
                u = (v or {}).get("url") if isinstance(v, dict) else ""
                if u and name:
                    emo_map[str(name)] = u
        # 表情弹幕（dm_type=1，app 版 gethistory 带 emoticon.url / emoticon_unique）：
        # 与 WS 实时解析（proto.normalize 的 emoji/emoji_name）对齐，否则历史补进来的
        # 表情包会变成一条没有图 URL 的纯文字，前端显示成 [文字名]。
        emoji = emoji_name = ""
        emo = x.get("emoticon")
        if isinstance(emo, dict):
            emoji = emo.get("url") or ""
            emoji_name = emo.get("emoticon_unique") or ""
        ev = {
            "type": 0, "ts": ts,
            "uid": int(x.get("uid") or 0),
            "uname": x.get("nickname") or "",
            "message": text,
            "emoji": emoji,
            "price": 0.0, "count": 1,
        }
        if emoji_name:
            ev["emoji_name"] = emoji_name
        if emo_map:
            ev["emoji_map"] = emo_map
        return ev

    def danmu_history(self, room_id: int) -> list[dict]:
        """历史弹幕接口（第 3 套兜底）。

        先走 app 版 gethistory（一次最多 50 条，带 emots 表情映射、check_info.ts
        秒级时间），它异常/空时降级回旧 web 版（约 10 条）——
        两者都只是「此刻往前若干条」，都不给翻页/更早历史。
        """
        now = time.time()
        today = time.localtime(now)
        # ---- 1) app 版（新）----
        # 2026-12-27：同一 AK 连发会被服务端临时冷却成空（code=0/room=[]），
        # 换一个 AK 再试通常立刻能拿到 50；所以候选列表挨个试，拿到非空就返回。
        # 顺序按上一次成功的那条第 1 个优先，减少无效请求。
        for _ak in self._app_history_aks():
            try:
                raw, code = self._app_history_once(room_id, _ak)
                if code == 0 and raw:
                    out = []
                    for x in raw:
                        ev = self._history_item_to_event(x, now, today)
                        if ev is not None:
                            out.append(ev)
                    if out:
                        # 记住成功的 AK：下次优先用它
                        try:
                            if _ak in APP_HISTORY_ACCESS_KEYS:
                                APP_HISTORY_ACCESS_KEYS.insert(0, APP_HISTORY_ACCESS_KEYS.pop(
                                    APP_HISTORY_ACCESS_KEYS.index(_ak)))
                        except Exception:
                            pass
                        return out
            except Exception:
                pass
        # ---- 2) web 版（旧，降级回退）----
        d = self.get(
            f"https://api.live.bilibili.com/xlive/web-room/v1/dM/gethistory"
            f"?roomid={room_id}&room_type=0",
            referer=f"https://live.bilibili.com/{room_id}")
        if int(d.get("code") or 0) != 0:
            raise RuntimeError(f"gethistory 失败 code={d.get('code')}")
        data = d.get("data") or {}
        out = []
        for x in data.get("room") or []:
            ev = self._history_item_to_event(x, now, today)
            if ev is not None:
                out.append(ev)
        return out

    def discover_candidates(self, page: int = 1) -> list[dict]:
        """主动寻播候选：直播首页推荐的「加载更多」第 page 页（每页约 12 个）。

        跟浏览器往下刷推荐是一回事：一次只取一页，由调用方逐轮翻页，
        不再每轮把首页第一屏（22 个）整锅端——那样每 3 分钟建十几个新房间，
        鉴权量远超原版，会把 IP 打进风控（2026-12-03 事故）。
        推荐流自带分区名（area_v2_*），分区筛选/黑名单直接可用。
        """
        d = self.get("https://api.live.bilibili.com/xlive/web-interface/v1/webMain/"
                     f"getMoreRecList?platform=web&p={int(page)}")
        if int(d.get("code") or 0) != 0:
            return []
        data = d.get("data") or {}
        out = []
        for x in data.get("recommend_room_list") or []:
            room = x.get("roomid")
            if not room:
                continue
            out.append({
                "room_id": int(room),
                "uid": int(x.get("uid") or 0),
                "uname": x.get("uname") or "",
                "title": x.get("title") or "",
                "live_time": x.get("live_time") or "",
                "parent_area_id": int(x.get("area_v2_parent_id") or 0),
                "area_id": int(x.get("area_v2_id") or 0),
                "parent_area_name": x.get("area_v2_parent_name") or "",
                "area_name": x.get("area_v2_name") or "",
                "_src": "rec_more",
            })
        return out

    def area_directory(self) -> list[dict]:
        """分区目录（大分区 + 子分区）。

        数据源：room/v1/Area/getList —— 一次请求就带全部子分区（每项自带 list 字段），
        2026-12 实测可用；老的 getAreaCategoryList 已失效（1000003），保留为兜底。
        返回 [{"id": 大分区id, "name": 名, "subs": [{"id","name","parent_id"}]}]
        """
        for url in (AREA_LIST_API, AREA_CATEGORY_API):
            try:
                d = self.get(url, retries=1)
            except Exception:
                continue
            if int(d.get("code") or 0) != 0 or not isinstance(d.get("data"), list):
                continue
            out = []
            for cat in d["data"]:
                if not cat.get("id"):
                    continue
                subs = []
                for s in (cat.get("list") or []):
                    if not s.get("id"):
                        continue
                    try:
                        subs.append({"id": int(s.get("id") or 0),
                                     "name": s.get("name") or "",
                                     "parent_id": int(s.get("parent_id") or cat["id"])})
                    except (TypeError, ValueError):
                        continue
                try:
                    cid = int(cat["id"])
                except (TypeError, ValueError):
                    continue
                out.append({"id": cid, "name": cat.get("name") or "", "subs": subs})
            if out:
                return out
        return []

    def area_webid(self, parent_area_id: int = 0, area_id: int = 0,
                   force: bool = False) -> str:
        """取分区页 HTML 里 Gaia 签发的 w_webid（RS256 JWT，TTL 一天）。

        为什么需要它：分区列表接口 second/getList 只认这个参数，缺了就是 -352
        （WBI 签名、Cookie、新 buvid 全都换过也没用，2026-12-07 实测）。
        JWT 无法伪造（私钥在 Gaia），但分区页 HTML 里直接嵌着一枚，按
        (大分区, 子分区) 缓存，按 token 自带 created_at+ttl 过期，提前 10 分钟刷新。
        """
        key = (int(parent_area_id), int(area_id))
        now = time.time()
        hit = self._webid_cache.get(key)
        if hit and not force and hit[1] - 600 > now:
            return hit[0]
        # 子分区页拿不到 token 时退回大分区页（同一 spm_id 的 token 通常通用）
        for pid, aid in ((key[0], key[1]), (key[0], 0)):
            got = self._fetch_webid(pid, aid)
            if got:
                self._webid_cache[key] = got
                return got[0]
        return ""

    def _fetch_webid(self, parent_area_id: int, area_id: int):
        """抓分区页 HTML 提取 w_webid，返回 (token, 过期时间戳) 或 None。"""
        url = f"{AREA_PAGE}?parentAreaId={int(parent_area_id)}&areaId={int(area_id)}"
        try:
            req = urllib.request.Request(url, headers={
                **self._headers(url),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            })
            with self._opener.open(req, timeout=self.timeout) as resp:
                html = resp.read().decode("utf-8", "replace")
        except Exception:
            return None
        m = _HTML_JWT_RE.search(html or "")
        if not m:
            return None
        tok = m.group(0)
        exp = time.time() + 3600
        try:
            p = tok.split(".")[1]
            p += "=" * (-len(p) % 4)
            info = json.loads(base64.urlsafe_b64decode(p))
            exp = float(info.get("created_at") or 0) + float(info.get("ttl") or 86400)
        except Exception:
            pass
        return tok, exp

    def _area_direct(self, parent_area_id: int, area_id: int,
                     sort: str, page: int):
        """真·分区列表接口。返回房间列表；拿不到 w_webid / 冷却中 / 接口非 0
        时返回 None（调用方转兜底实现）。字段映射与 discover_candidates 同形状。
        """
        if time.time() < self.area_risk_until:
            return None                     # 风控冷却中：不发请求，直接用兜底
        token = self.area_webid(parent_area_id, area_id)
        if not token:
            return None
        st = "live_time" if sort == "latest" else "online"
        params = {
            "platform": "web",
            "parent_area_id": str(int(parent_area_id)),
            "area_id": str(int(area_id)),
            "sort_type": st,
            "page": str(int(page)),
            "web_location": "444.253",
            "w_webid": token,
        }
        d = self.get(f"{AREA_LIST_V2}?{self.signed_query(params)}", retries=0)
        code = int(d.get("code") or 0)
        if code != 0:
            if code == -352:
                # 短时冷却/风控：丢弃这枚 token（新 token 往往立刻可用），
                # 并整体退避 10 分钟——期间分区来源走推荐流兜底，绝不重试
                self._webid_cache.pop((int(parent_area_id), int(area_id)), None)
                self.area_risk_until = time.time() + 600
            return None
        out = []
        for x in (d.get("data") or {}).get("list") or []:
            room = x.get("roomid")
            if not room:
                continue
            out.append({
                "room_id": int(room),
                "uid": int(x.get("uid") or 0),
                "uname": x.get("uname") or "",
                "title": x.get("title") or "",
                # 分区列表不返回开播时刻，留给 controller 兜底（发现时刻）
                "live_time": 0,
                "parent_area_id": int(x.get("area_v2_parent_id")
                                      or x.get("parent_id") or 0),
                "area_id": int(x.get("area_v2_id") or x.get("area_id") or 0),
                "parent_area_name": x.get("area_v2_parent_name")
                                    or x.get("parent_name") or "",
                "area_name": x.get("area_v2_name") or x.get("area_name") or "",
                "_src": "area",
            })
        return out

    def area_candidates(self, probe_pairs, page: int = 1, sort: str = "latest") -> list[dict]:
        """分区候选：优先走真分区列表接口，失败才走推荐流兜底。

          · probe_pairs —— [(parent_area_id, area_id)]，area_id=0 表示整个大分区
          · sort=latest → sort_type=live_time（最新开播）
          · sort=rec    → sort_type=online（热门/推荐）

        真接口需要 w_webid（见 area_webid）；任何一步拿不到（HTML 没 token /
        接口非 0）就退回旧方案：推荐流深页 + 客户端按分区过滤，保证功能不空转。
        """
        pairs = [(int(p), int(a)) for p, a in (probe_pairs or [])]
        out: list[dict] = []
        fallback: list[tuple[int, int]] = []
        for pid, aid in pairs:
            rooms = None
            try:
                rooms = self._area_direct(pid, aid, sort, page)
            except Exception:
                rooms = None
            if rooms is None:
                fallback.append((pid, aid))
            else:
                out.extend(rooms)
        if fallback:
            out.extend(self._area_feed_fallback(fallback, page, sort))
        return out

    def _area_feed_fallback(self, probe_pairs, page: int = 1,
                            sort: str = "latest") -> list[dict]:
        """兜底：推荐流深页 + 客户端按分区过滤（真接口不可用时）。"""
        pairs = {(int(p), int(a)) for p, a in (probe_pairs or [])}
        d = self.get("https://api.live.bilibili.com/xlive/web-interface/v1/webMain/"
                     f"getMoreRecList?platform=web&p={int(page)}")
        if int(d.get("code") or 0) != 0:
            return []
        out = []
        for x in (d.get("data") or {}).get("recommend_room_list") or []:
            room = x.get("roomid")
            if not room:
                continue
            out.append({
                "room_id": int(room),
                "uid": int(x.get("uid") or 0),
                "uname": x.get("uname") or "",
                "title": x.get("title") or "",
                "live_time": x.get("live_time") or 0,
                "parent_area_id": int(x.get("area_v2_parent_id") or 0),
                "area_id": int(x.get("area_v2_id") or 0),
                "parent_area_name": x.get("area_v2_parent_name") or "",
                "area_name": x.get("area_v2_name") or "",
                "_src": "area",
            })
        if pairs:
            def _hit(c):
                if (c["parent_area_id"], c["area_id"]) in pairs:
                    return True
                # area_id=0 = 只配了大分区 → 该大分区下所有子分区都算命中
                return any(p == c["parent_area_id"] and a == 0 for p, a in pairs)
            out = [c for c in out if _hit(c)]
        if sort == "latest":
            # 推荐流条目本来就没有开播时间，这里只按已有字段排（真接口由服务端
            # sort_type=live_time 保证顺序）。以前这里会批量查 live_status 补时间，
            # 但那是每个分区条目一次请求，会把状态接口打成 -412，已去掉。
            def _lt(c):
                try:
                    return float(c.get("live_time") or 0)
                except (TypeError, ValueError):
                    return 0.0
            out.sort(key=_lt, reverse=True)
        return out

    def search_live(self, keyword: str, page: int = 1) -> list[dict]:
        """直播搜索候选（search/type?search_type=live，需要 WBI 签名）。

        相当于在 B 站搜索页选「直播」类型。只返回正在播的房间；
        标题里的 <em class="keyword"> 高亮标签在这里剥掉。
        搜索接口在 www 域、对风控更敏感：请求前先 warmup 保证有 buvid3；
        返回 -412 直接抛错让 controller 跳过本轮，绝不重试（重放只会加重）。
        """
        self.warmup()
        params = {"search_type": "live", "keyword": str(keyword or ""), "page": int(page)}
        d = self.get(f"{SEARCH_LIVE_API}?{self.signed_query(params)}")
        code = int(d.get("code") or 0)
        if code == -412:
            raise RuntimeError("搜索被风控拦截（-412），本轮跳过")
        if code != 0:
            return []
        # data.result 是按类型分组的 dict：{"live_room": [...], "live_user": [...]}
        # （实测 2026-12；老版本曾直接是 list，两种都兼容）
        res = (d.get("data") or {}).get("result")
        if isinstance(res, dict):
            rooms = res.get("live_room") or []
        elif isinstance(res, list):
            rooms = [x for x in res if isinstance(x, dict)]
        else:
            rooms = []
        out = []
        for x in rooms:
            room = x.get("roomid")
            if not room:
                continue
            # 有 live_status 字段就必须 =1（在播）；老结果缺该字段时用 online>0 兜底
            if "live_status" in x:
                if int(x.get("live_status") or 0) != 1:
                    continue
            elif int(x.get("online") or 0) <= 0:
                continue
            # live_time 是 "YYYY-MM-DD HH:MM:SS" 开播时刻，转成时间戳（本地时区）
            lt = 0
            raw = str(x.get("live_time") or "")
            if raw:
                try:
                    lt = int(time.mktime(time.strptime(raw, "%Y-%m-%d %H:%M:%S")))
                except ValueError:
                    lt = 0
            out.append({
                "room_id": int(room),
                "uid": int(x.get("uid") or 0),
                "uname": re.sub(r"<[^>]+>", "", x.get("uname") or ""),
                "title": re.sub(r"<[^>]+>", "", x.get("title") or ""),
                "live_time": lt,
                "parent_area_id": 0,
                "area_id": 0,
                "parent_area_name": "",
                "area_name": x.get("cate_name") or "",
                "_src": "search",
            })
        return out

    def auth_identity(self) -> tuple[int, str]:
        """从 cookie 里取 (DedeUserID, buvid3)，认证包要用。"""
        uid, buvid = 0, ""
        for part in (self.cookie or "").split(";"):
            key, _, val = part.strip().partition("=")
            if key == "DedeUserID":
                try:
                    uid = int(val.strip())
                except ValueError:
                    uid = 0
            elif key == "buvid3":
                buvid = val.strip()
        if not buvid:
            buvid = self._jar_cookie("buvid3")
        return uid, buvid

    # ---------------------------------------------------------------- 关注 / 开播
    def following_uids(self, max_pages: int = 60) -> list[int]:
        """拉全部关注 uid。

        以前写死 20 页 = 1000 人，关注 2000+ 的账号会漏掉一半，
        表现就是「B 站显示 14 个在播，本地只录到 4 个」。
        现在先问 total，再按实际页数并发翻，几秒就能拉完 2000 人。
        """
        from concurrent.futures import ThreadPoolExecutor
        from math import ceil

        if not self.cookie or "DedeUserID=" not in self.cookie:
            raise RuntimeError("拉关注列表需要登录 cookie")
        uid = 0
        for part in self.cookie.split(";"):
            if part.strip().startswith("DedeUserID="):
                uid = int(part.split("=", 1)[1].strip() or 0)
        if uid <= 0:
            raise RuntimeError("cookie 里没有 DedeUserID")

        page_size = 50
        first = self.get(f"{FOLLOW_API}?vmid={uid}&ps={page_size}&pn=1"
                         "&order=desc&order_type=attention")
        if first.get("code") != 0:
            raise RuntimeError(f"关注列表失败: {first.get('message')}")
        data = first.get("data") or {}
        total = int(data.get("total") or 0)
        pages = max(1, min(max_pages, ceil((total or page_size) / page_size)))

        out: list[int] = []

        def collect(item: dict) -> None:
            try:
                m = int(item.get("mid") or 0)
            except (TypeError, ValueError):
                return
            if m > 0:
                out.append(m)

        for item in (data.get("list") or []):
            collect(item)
        if pages <= 1:
            return out

        def fetch_page(pn: int):
            try:
                d = self.get(f"{FOLLOW_API}?vmid={uid}&ps={page_size}&pn={pn}"
                             "&order=desc&order_type=attention", retries=2)
                if d.get("code") != 0:
                    return []
                return (d.get("data") or {}).get("list") or []
            except Exception:
                return []

        with ThreadPoolExecutor(max_workers=5) as ex:
            for lst in ex.map(fetch_page, range(2, pages + 1)):
                for item in lst:
                    collect(item)

        # 去重，保持顺序
        seen = set()
        uniq: list[int] = []
        for u in out:
            if u not in seen:
                seen.add(u)
                uniq.append(u)
        return uniq

    def live_now(self, max_pages: int = 100) -> tuple[list[dict], int]:
        """当前在播的关注主播 + 服务器时间戳。

        这是直播中心「我的关注」页的数据源（link.bilibili.com/p/center），
        只返回在播的，比逐个 uid 查状态快得多，也少撞 412 风控。

        注意两个坑：
          1. 这接口**每页固定 10 条**，`page_size=30` 不生效。旧版写死
             `range(1, 11)`，因此关注在播 >100 时后面的主播永远看不到，
             名额空出来又被寻播占走。现在读 `data.count` 翻到全部页。
          2. `live_time` 是「已播秒数」，不是时间戳；开播时间 = 服务器时间 -
             live_time，用响应头的 Date 保证不受本地时钟影响。
             兜底分支用的 get_status_info_by_uids 返回的 live_time 是绝对时间戳，
             会在这里统一换算成已播秒数。

        `last_live_total` / `last_live_complete` 供调用方判断本轮是否拿全，
        没拿全时不要拿空出来的名额去跑寻播。
        """
        import email.utils
        from math import ceil

        # 每页实际条数；page_size 传多少都没用，按 10 算页数最准
        page_size = 10
        out: list[dict] = []
        seen_rooms: set[int] = set()
        seen_uids: set[int] = set()
        server_ts = 0
        total = 0
        pages = max(1, int(max_pages or 1))

        for page in range(1, pages + 1):
            url = f"{LIVE_WEB_LIST}?page={page}&page_size={page_size}"
            try:
                data, hdrs = self._get_raw(url, retries=1)
                if not server_ts and hdrs is not None:
                    raw_date = hdrs.get("Date")
                    if raw_date:
                        try:
                            server_ts = int(
                                email.utils.parsedate_to_datetime(raw_date).timestamp())
                        except Exception:
                            server_ts = 0
            except Exception as e:
                if page == 1:       # 第一页就失败 = 接口不可用，让调用方知道
                    raise RuntimeError(f"在播列表请求失败: {e}")
                break
            if int(data.get("code") or 0) != 0:
                if page == 1:
                    raise RuntimeError(f"在播列表返回 code={data.get('code')}")
                break
            body = data.get("data") or {}
            if page == 1:
                total = int(body.get("count") or 0)
                if total:
                    pages = min(pages, max(1, ceil(total / page_size)))
            lst = body.get("list") or []
            new = 0
            for item in lst:
                try:
                    rid = int(item.get("room_id") or item.get("roomid") or 0)
                except (TypeError, ValueError):
                    continue
                if int(item.get("live_status") or 0) != 1 or rid <= 0 or rid in seen_rooms:
                    continue
                seen_rooms.add(rid)
                try:
                    uid = int(item.get("uid") or 0)
                except (TypeError, ValueError):
                    uid = 0
                if uid:
                    seen_uids.add(uid)
                out.append(item)
                new += 1
            # 空页、拿够 count、或整页都是重复房间（接口忽略 page）就停
            if not lst or (total and len(out) >= total):
                break
            if page > 1 and new == 0:
                break

        # 兜底：分页没拿全（接口抖动 / 超过 max_pages）时，用关注 uid + 批量状态补齐。
        # 只在确实缺人时跑，避免每轮都触发 get_status_info_by_uids 的 412 风控。
        if total > len(out):
            try:
                missing = [u for u in self.following_uids() if u not in seen_uids]
                if missing:
                    st = self.live_status(missing)
                    now = server_ts or int(time.time())
                    for uid, v in st.items():
                        if int(v.get("live_status") or 0) != 1:
                            continue
                        try:
                            rid = int(v.get("room_id") or 0)
                        except (TypeError, ValueError):
                            continue
                        if rid <= 0 or rid in seen_rooms:
                            continue
                        item = dict(v)
                        try:
                            lt = int(v.get("live_time") or 0)
                        except (TypeError, ValueError):
                            lt = 0
                        # STATUS_API 的 live_time 是绝对 Unix 秒；统一成「已播秒数」
                        if lt > 100_000_000:
                            lt = max(0, now - lt)
                        item["live_time"] = lt
                        seen_rooms.add(rid)
                        out.append(item)
            except Exception:
                pass

        self.last_live_total = total
        self.last_live_complete = (total <= len(out))
        return out, server_ts or int(time.time())

    def room_live_status(self, room_id: int) -> dict:
        """按房间号查开播状态（room_init），作为 get_status_info_by_uids 的兜底。

        后者按 UID 批量查但常被 -412 风控；room_init 按单个房间号查，实测仍可用。
        只给少量目标（常驻监控）用，不要在寻播/关注的大批量场景调用。
        返回 {live_status, uid, uname, room_id}，失败返回 {}。
        """
        try:
            d = self.get(f"https://api.live.bilibili.com/room/v1/Room/room_init?id={int(room_id)}",
                         retries=1)
        except Exception:
            return {}
        if int(d.get("code") or 0) != 0:
            return {}
        data = d.get("data") or {}
        ri = data.get("room_info") or data
        return {"live_status": int(ri.get("live_status") or data.get("live_status") or 0),
                "uid": int(data.get("uid") or ri.get("uid") or 0),
                "uname": (ri.get("uname") or data.get("uname") or ""),
                "room_id": int(ri.get("room_id") or data.get("room_id") or room_id),
                # room_init 在根级给 live_time（绝对 Unix 秒），就是开播时间
                "live_time": int(data.get("live_time") or ri.get("live_time") or 0),
                "title": (data.get("title") or ri.get("title") or ""),
                "live_id": str(data.get("live_id") or ri.get("live_id") or "")}

    def live_status(self, uids: list[int], batch: int = 50, workers: int = 5) -> dict[int, dict]:
        """批量查开播状态，返回 {uid: {...}}。免登录可用。

        1000 个关注要 20 批，串行会被单个慢请求拖死，这里小并发跑。
        """
        from concurrent.futures import ThreadPoolExecutor

        chunks = [uids[i:i + batch] for i in range(0, len(uids), batch)]
        result: dict[int, dict] = {}

        def one(chunk: list[int]) -> dict:
            qs = "&".join(f"uids[]={u}" for u in chunk)
            try:
                d = self.get(f"{STATUS_API}?{qs}", retries=1)
                return d.get("data") or {} if d.get("code") == 0 else {}
            except Exception:
                return {}

        with ThreadPoolExecutor(max_workers=workers) as ex:
            for part in ex.map(one, chunks):
                for key, v in part.items():
                    try:
                        result[int(key)] = v
                    except (TypeError, ValueError):
                        continue
        return result
