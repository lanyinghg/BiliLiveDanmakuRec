"""B 站扫码登录 + Cookie 自动续期——逐字对齐原版 danmakus-client 的
BilibiliAuthApi.ts / cli/auth.ts / CoreControlBilibiliTab.vue。

接口（全部原版原值，无自造）：
  二维码生成  GET  https://passport.bilibili.com/x/passport-login/web/qrcode/generate
  二维码轮询  GET  https://passport.bilibili.com/x/passport-login/web/qrcode/poll?qrcode_key=...&source=main-fe-header
  续期检查    GET  https://passport.bilibili.com/x/passport-login/web/cookie/info?csrf=...
  取 csrf     GET  https://www.bilibili.com/correspond/1/<correspondPath>
  cookie 刷新 POST https://passport.bilibili.com/x/passport-login/web/cookie/refresh
  确认刷新    POST https://passport.bilibili.com/x/passport-login/web/confirm/refresh

注意：Passport 接口的 Set-Cookie 必须合并进后续请求（原版 readMergedCookie），
urllib 默认不合并，这里用 http.cookiejar.CookieJar 手动管理。
"""
import base64
import json
import os
import re
import time
import urllib.parse
import urllib.request
import http.cookiejar

from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import load_der_public_key

# 原版 BilibiliAuthApi.ts 的 BILIBILI_COOKIE_REFRESH_SPKI_BASE64（原样复制）
_REFRESH_SPKI_B64 = (
    'MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDLgd2OAkcGVtoE3ThUREbio0Eg'
    'Uc/prcajMKXvkCKFCWhJYJcLkcM2DKKcSeFpD/j6Boy538YXnR6VhcuUJOhH2x71'
    'nzPjfdTcqMz7djHum0qSZA0AyCBDABUqCrfNgCiJ00Ra7GmRj+YCK1NJEuewlb40'
    'JNrRuoEUXpabUzGB8QIDAQAB'
)
UA_REAL = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
           '(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36')

# 凭证文件：与录制端 config.json 同目录（recorder/data/bili-auth.json）
AUTH_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         'recorder', 'data', 'bili-auth.json')


# Set-Cookie 属性名（大小写不敏感），不能当成 cookie 键值对存进 cookie
_COOKIE_ATTRS = {
    'expires', 'max-age', 'path', 'domain', 'secure', 'httponly',
    'samesite', 'priority', 'partitioned', 'sameparty',
}


def _cookie_to_dict(cookie: str) -> dict:
    d = {}
    for part in (cookie or '').split(';'):
        k, _, v = part.strip().partition('=')
        k, v = k.strip(), v.strip()
        if k and v and k.lower() not in _COOKIE_ATTRS and not k.startswith('$'):
            d[k] = v
    return d


def _dict_to_cookie(d: dict) -> str:
    return '; '.join(f'{k}={v}' for k, v in d.items() if v)


def _parse_set_cookie(header: str) -> dict:
    """解析一条 Set-Cookie：只在「逗号后紧跟 name=」处切分，
    避免 Expires=Wed, 21 Oct ... 里的逗号把 cookie 截断。"""
    out = {}
    for seg in re.split(r',(?=\s*[A-Za-z0-9_$!#%&\'*+.`|~-]+\s*=)', header or ''):
        seg = seg.strip()
        if '=' not in seg:
            continue
        name, _, rest = seg.partition('=')
        name = name.strip()
        if not name or name.lower() in _COOKIE_ATTRS or name.startswith('$'):
            continue
        value = rest.split(';', 1)[0].strip()
        if value:
            out[name] = value
    return out


def merge_cookies(base: str, set_cookie_headers: list[str]) -> str:
    """原版 readMergedCookie：把响应 Set-Cookie 合并进现有 cookie（同名覆盖）。"""
    out = _cookie_to_dict(base)
    for header in set_cookie_headers or []:
        out.update(_parse_set_cookie(header))
    return _dict_to_cookie(out)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Passport 的 302 里也带 Set-Cookie，得拿到响应头。"""
    pass


def _request(url: str, cookie: str = '', method: str = 'GET',
             body: bytes | None = None, headers: dict | None = None,
             timeout: int = 15) -> tuple[dict | str, list[str], int]:
    """返回 (解析后的 json 或文本, Set-Cookie 列表, HTTP status)。"""
    h = {
        'User-Agent': UA_REAL,
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
    }
    if cookie:
        h['Cookie'] = cookie
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode('utf-8', 'replace')
            sets = r.headers.get_all('Set-Cookie') or []
            status = r.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode('utf-8', 'replace')
        sets = e.headers.get_all('Set-Cookie') or []
        status = e.code
    try:
        parsed = json.loads(raw)
    except Exception:
        parsed = raw
    return parsed, sets, status


def create_qr_session() -> dict:
    """原版 createQrLoginSession()。返回 {url, qrcode_key, session_cookie}。"""
    data, sets, status = _request(
        'https://passport.bilibili.com/x/passport-login/web/qrcode/generate')
    if status != 200 or not isinstance(data, dict) or data.get('code') != 0:
        msg = data.get('message') if isinstance(data, dict) else str(data)[:100]
        raise RuntimeError(f'获取二维码失败: {msg or "HTTP " + str(status)}')
    d = data.get('data') or {}
    url, key = (d.get('url') or '').strip(), (d.get('qrcode_key') or '').strip()
    if not url or not key:
        raise RuntimeError('获取二维码数据失败')
    return {
        'url': url,
        'qrcode_key': key,
        'session_cookie': merge_cookies('', sets),
    }


def poll_qr(qrcode_key: str, session_cookie: str) -> dict:
    """原版 pollQrLogin()。状态：waiting/scanned/expired/unknown/confirmed。"""
    url = ('https://passport.bilibili.com/x/passport-login/web/qrcode/poll'
           f'?qrcode_key={urllib.parse.quote(qrcode_key)}&source=main-fe-header')
    data, sets, status = _request(url, cookie=session_cookie)
    next_cookie = merge_cookies(session_cookie, sets)
    if not isinstance(data, dict) or not isinstance(data.get('data'), dict):
        raise RuntimeError('获取登录信息失败')
    d = data['data']
    code = d.get('code')
    if code != 0:
        return {
            'status': {86038: 'expired', 86090: 'scanned', 86101: 'waiting'}.get(code, 'unknown'),
            'session_cookie': next_cookie,
        }
    if not next_cookie:
        raise RuntimeError('无法获取 Cookie (Set-Cookie Header missing)')
    return {
        'status': 'confirmed',
        'cookie': next_cookie,
        'refresh_token': d.get('refresh_token') or '',
        'session_cookie': next_cookie,
    }


def qr_png_dataurl(url: str) -> str:
    """把扫码链接生成二维码 PNG 的 data URL（原版 QRCode.toDataURL，width=220 margin=1）。"""
    import io
    import qrcode
    img = qrcode.make(url, box_size=8, border=1)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()


def load_auth() -> dict:
    try:
        with open(AUTH_FILE, encoding='utf-8') as f:
            d = json.load(f)
        return {'cookie': d.get('cookie') or '', 'refresh_token': d.get('refresh_token') or '',
                'updated_at': d.get('updated_at') or 0}
    except Exception:
        return {'cookie': '', 'refresh_token': '', 'updated_at': 0}


def save_auth(cookie: str, refresh_token: str) -> None:
    """原版 saveCliAuthCredentials：原子写（临时文件 + rename），权限 0o600。"""
    os.makedirs(os.path.dirname(AUTH_FILE), exist_ok=True)
    tmp = f'{AUTH_FILE}.{os.getpid()}.tmp'
    payload = json.dumps({'cookie': cookie.strip(), 'refresh_token': refresh_token.strip(),
                          'updated_at': int(time.time())}, ensure_ascii=False, indent=2)
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(payload + '\n')
    try:
        os.chmod(tmp, 0o600)
    except Exception:
        pass
    os.replace(tmp, AUTH_FILE)


def correspond_path(timestamp: int) -> str:
    """原版 generateBilibiliCorrespondPath：RSA-OAEP/SHA-256 加密 `refresh_<ts>` → hex。"""
    pub = load_der_public_key(base64.b64decode(_REFRESH_SPKI_B64))
    encrypted = pub.encrypt(f'refresh_{int(timestamp)}'.encode(),
                            padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()),
                                         algorithm=hashes.SHA256(), label=None))
    return encrypted.hex()


def check_refresh(cookie: str) -> dict:
    """原版 getCookieRefreshInfo()：{logged_in, refresh, timestamp}。"""
    csrf = _cookie_to_dict(cookie).get('bili_jct', '')
    url = 'https://passport.bilibili.com/x/passport-login/web/cookie/info'
    if csrf:
        url += '?csrf=' + urllib.parse.quote(csrf)
    data, sets, status = _request(url, cookie=cookie)
    if status != 200 or not isinstance(data, dict):
        raise RuntimeError(f'检查 Cookie 续期状态失败: HTTP {status}')
    code = data.get('code')
    if code == -101:
        return {'logged_in': False, 'refresh': False, 'timestamp': 0}
    if code != 0:
        raise RuntimeError(f'检查 Cookie 续期状态失败: {data.get("message") or code}')
    d = data.get('data') or {}
    ts = int(d.get('timestamp') or 0)
    return {'logged_in': True, 'refresh': bool(d.get('refresh')), 'timestamp': ts}


def get_refresh_csrf(correspond: str, cookie: str) -> str:
    """原版 getRefreshCsrf()：GET /correspond/1/<path>，抓 <div id="1-name">。"""
    data, sets, status = _request(
        f'https://www.bilibili.com/correspond/1/{urllib.parse.quote(correspond)}',
        cookie=cookie,
        headers={'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'})
    html = data if isinstance(data, str) else ''
    m = re.search(r'<div\b[^>]*\bid=["\']1-name["\'][^>]*>([^<]+)</div>', html, re.I)
    if not m:
        raise RuntimeError('获取 refresh_csrf 失败: 页面未返回 1-name')
    return m.group(1).strip()


def refresh_cookie(cookie: str, refresh_token: str, timestamp: int = 0) -> dict:
    """原版 refreshCookie() + confirmCookieRefresh()。返回新 {cookie, refresh_token}。"""
    ck = _cookie_to_dict(cookie)
    bili_jct = ck.get('bili_jct', '')
    if not bili_jct or not refresh_token:
        raise RuntimeError('续期失败: 缺少 bili_jct 或 refresh_token')
    if not timestamp:
        info = check_refresh(cookie)
        if not info['logged_in']:
            raise RuntimeError('续期失败: 登录状态已失效')
        timestamp = info['timestamp'] or int(time.time())
    csrf = get_refresh_csrf(correspond_path(timestamp), cookie)
    body = urllib.parse.urlencode({
        'csrf': bili_jct, 'refresh_csrf': csrf,
        'source': 'main_web', 'refresh_token': refresh_token,
    }).encode()
    data, sets, status = _request(
        'https://passport.bilibili.com/x/passport-login/web/cookie/refresh',
        cookie=cookie, method='POST', body=body,
        headers={'Content-Type': 'application/x-www-form-urlencoded'})
    if not isinstance(data, dict) or data.get('code') != 0:
        raise RuntimeError(f'刷新 Cookie 失败: {data.get("message") if isinstance(data, dict) else data}')
    d = data.get('data') or {}
    new_token = (d.get('refresh_token') or '').strip()
    if not new_token:
        raise RuntimeError('刷新 Cookie 失败: 响应未返回新的 refresh_token')
    if not sets:
        raise RuntimeError('刷新 Cookie 失败: 响应未包含 Set-Cookie')
    new_cookie = merge_cookies(cookie, sets)
    # 原版：先落盘新凭证，再 confirm 旧 token（confirm 失败不回滚）
    save_auth(new_cookie, new_token)
    try:
        confirm_body = urllib.parse.urlencode(
            {'csrf': _cookie_to_dict(new_cookie).get('bili_jct', ''),
             'refresh_token': refresh_token}).encode()
        _request('https://passport.bilibili.com/x/passport-login/web/confirm/refresh',
                 cookie=new_cookie, method='POST', body=confirm_body,
                 headers={'Content-Type': 'application/x-www-form-urlencoded'})
    except Exception:
        pass    # 原版 confirm 失败不回滚已更新的本地凭据
    return {'cookie': new_cookie, 'refresh_token': new_token}


def maybe_refresh(force: bool = False) -> dict:
    """启动/定时调用：凭证存在且可续期时续期。返回 {ok, reason, ...}。"""
    auth = load_auth()
    if not auth['cookie']:
        return {'ok': False, 'reason': '未登录'}
    try:
        info = check_refresh(auth['cookie'])
        if not info['logged_in']:
            return {'ok': False, 'reason': '登录状态已失效，请重新扫码'}
        if not force and not info['refresh']:
            # 原版：Cookie 还能用（未到续期窗口），把已存 cookie 同步到 config
            return {'ok': True, 'reason': 'still-valid', 'cookie': auth['cookie']}
        if not force and auth['refresh_token']:
            r = refresh_cookie(auth['cookie'], auth['refresh_token'], info['timestamp'])
            return {'ok': True, 'reason': 'refreshed', **r}
        return {'ok': True, 'reason': 'still-valid', 'cookie': auth['cookie']}
    except Exception as e:
        return {'ok': False, 'reason': str(e)[:120]}
