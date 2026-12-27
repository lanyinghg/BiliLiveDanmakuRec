# -*- coding: utf-8 -*-
"""独立看门狗：网页 / 录制端 被外部杀死后自动拉起。

背景（2026-12-27）：06:53 左右 webapp(111756) + worker(136004) + controller(134388)
三个进程一起消失（没有 traceback、系统日志也没有关机记录，疑似外部强杀/清理），
而原来的看门狗 `_recorder_watchdog()` 是 webapp 里的一条线程 —— webapp 一死它也没了，
结果从 06:53 到 07:52 整整一小时没人录。

这个脚本是**独立于 webapp 的进程**：webapp 启动时顺手 spawn 它（若没活），
start_backend.py / 启动后台.vbs 也会带上它；stop_backend.py 会按 watchdog.pid 停掉它。
它只做两件事（每 10 秒一轮）：

  1. 8787 端口没监听 → 拉起 webapp（`python -u webapp.py --root data --port 8787 --no-browser`）
  2. 8787 在监听但 monitor.heartbeat 超过 90 秒没更新（= 录制端死了）→
     POST http://127.0.0.1:8787/api/recorder/start 让 webapp 走它自己的启动逻辑；
     若存在用户手动「停止录制」留下的 `.recorder_stopped` 标记则尊重它，不拉起。

单实例保护：watchdog.pid（内容=pid）+ 存活检查。日志写 recorder/data/watchdog.log。
"""
from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REC_DATA = os.path.join(HERE, "recorder", "data")
PID_FILE = os.path.join(REC_DATA, "watchdog.pid")
LOG_FILE = os.path.join(REC_DATA, "watchdog.log")
HEARTBEAT = os.path.join(REC_DATA, "monitor.heartbeat")
STOP_MARK = os.path.join(REC_DATA, ".recorder_stopped")
PORT = 8787
TICK = 10          # 秒
HEARTBEAT_STALE = 90   # 秒：这之上认为录制端死了（worker 每 5 秒写一次心跳）
_LOG_LOCK = threading.Lock()


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    with _LOG_LOCK:
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass
        try:
            print(line, flush=True)
        except Exception:
            pass


def _pid_alive(pid: int) -> bool:
    """进程是否存活（与 recorder/monitor.py 的 _pid_alive 同款，Windows 用 OpenProcess）。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        code = ctypes.c_ulong(0)
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259          # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def _port_open(port: int = PORT) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    except OSError:
        return False
    finally:
        s.close()


def _heartbeat_age() -> float | None:
    try:
        return time.time() - os.path.getmtime(HEARTBEAT)
    except OSError:
        return None


def _spawn_detached(args: list[str], cwd: str, logfile: str = "") -> int:
    """以「不随父进程死」的方式起子进程（DETACHED + 新进程组 + 无窗口）。"""
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200 | 0x08000000   # DETACHED | NEW_PROCESS_GROUP | NO_WINDOW
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    out = None
    if logfile:
        try:
            os.makedirs(os.path.dirname(logfile), exist_ok=True)
            out = open(logfile, "a", encoding="utf-8", errors="replace")
        except Exception:
            out = None
    try:
        p = subprocess.Popen(args, cwd=cwd,
                             stdin=subprocess.DEVNULL,
                             stdout=(out if out is not None else subprocess.DEVNULL),
                             stderr=(subprocess.STDOUT if out is not None else subprocess.DEVNULL),
                             creationflags=flags, close_fds=True, env=env)
        if out is not None:
            try:
                out.close()
            except Exception:
                pass
        return int(p.pid)
    except Exception as e:
        log(f"启子进程失败 {args[:2]}: {type(e).__name__}: {e}")
        return 0


def _start_webapp() -> bool:
    """8787 没监听 → 拉起 webapp。

    走 start_backend.py（与用户双击「启动后台.vbs」同一条路：它负责等端口真的起来、
    写日志、并兜底启动独立看门狗）。直接 Popen webapp.py 在这台机器上试过是秒退的
    （2026-12-27 验证：watchdog 直接起 webapp 连续 4 次 1~2 秒内退出，端口始终没监听；
    换成 start_backend.py 就起来了），所以统一走它。
    """
    script = os.path.join(HERE, "start_backend.py")
    if not os.path.exists(script):
        return False
    try:
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        r = subprocess.run([sys.executable, "-u", script], cwd=HERE,
                           stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60, env=env)
        out = (r.stdout or r.stderr or "").strip().replace("\n", " | ")
        log(f"[拉起] webapp 不在（8787 无监听），start_backend.py rc={r.returncode}: {out[-300:]}")
        if r.returncode == 0:
            return True
        # 备用：直接起 webapp（万一 start_backend 在 watchdog 的环境里跑不起来）
        try:
            p2 = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "webapp.py"),
                                   "--root", "data", "--port", str(PORT), "--no-browser"],
                                  cwd=HERE, stdin=subprocess.DEVNULL,
                                  stdout=open(os.path.join(HERE, "data", "_logs", "webapp.out.log"), "ab"),
                                  stderr=subprocess.STDOUT,
                                  creationflags=(0x00000008 | 0x00000200 | 0x08000000), close_fds=True, env=env)
            log(f"[拉起] start_backend 失败，改直接起 webapp pid={p2.pid}")
            return True
        except Exception as e:
            log(f"[拉起] 直接起 webapp 也失败: {type(e).__name__}: {e}")
        return False
    except Exception as e:
        log(f"[拉起] start_backend.py 失败: {type(e).__name__}: {e}")
        return False


def _start_recorder() -> bool:
    """heartbeat 过期 → 通过 webapp 的 /api/recorder/start 把 worker 拉起来。

    用户手动「停止录制」留下的 `.recorder_stopped` 标记优先：存在就跳过。
    """
    if os.path.exists(STOP_MARK):
        return False
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/recorder/start",
                                 data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            body = json.loads(r.read().decode("utf-8", "replace") or "{}")
        ok = bool(body.get("ok"))
        log(f"[拉起] 录制端心跳过期（>{HEARTBEAT_STALE}s），/api/recorder/start → ok={ok} already={body.get('already')}")
        return ok
    except Exception as e:
        log(f"[拉起] 录制端不在，调 /api/recorder/start 失败: {type(e).__name__}: {e}")
        return False


def main() -> int:
    # 单实例保护
    try:
        old = int(open(PID_FILE, encoding="utf-8").read().strip() or 0)
    except Exception:
        old = 0
    if old and old != os.getpid() and _pid_alive(old):
        log(f"已有 watchdog 在运行 pid={old}，本进程退出")
        return 0
    try:
        os.makedirs(REC_DATA, exist_ok=True)
        with open(PID_FILE, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass
    log(f"watchdog 启动 pid={os.getpid()}（每 {TICK}s 检查 8787 端口 + 录制端心跳）")
    last_web_launch = 0.0
    while True:
        try:
            if not _port_open(PORT):
                now = time.time()
                if now - last_web_launch >= 30:
                    last_web_launch = now
                    _start_webapp()
            else:
                age = _heartbeat_age()
                if age is not None and age > HEARTBEAT_STALE:
                    _start_recorder()
                elif age is None and time.time() - last_web_launch > 60:
                    # 刚拉起 webapp 还没写心跳的窗口：不急着判死
                    pass
        except Exception as e:
            try:
                log(f"tick 异常（已忽略）：{type(e).__name__}: {e}")
            except Exception:
                pass
        time.sleep(TICK)


if __name__ == "__main__":
    sys.exit(main())
