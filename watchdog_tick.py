# -*- coding: utf-8 -*-
"""计划任务每次触发调用的自愈 tick（不做常驻循环）。

为什么需要它（2026-12-27）：watchdog.py 本身也是一个 python 进程，
06:53 和 08:45 两次「整组杀」(webapp+worker+controller+watchdog 一起消失) 时
它自己也被杀了，没法自救。把检查逻辑挂到 Windows 计划任务上：
  · 每 5 分钟触发一次，开机也触发；
  · 计划任务由系统任务计划程序拉起，不依赖任何还活着的 python；
  · 触发后执行本脚本：8787 没监听 → 起 webapp（start_backend.py）；
    端口在但 monitor.heartbeat 过期 → POST /api/recorder/start；
    若 worker 在但 controller 死了 → 让 worker 守护线程处理（或不动）。
  · 全部动作写 recorder/data/watchdog.log（与 watchdog.py 同一日志，好查）。

设计成「跑完就退」：每次触发只做一轮检查，不改任何常驻状态。
"""
from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REC_DATA = os.path.join(HERE, "recorder", "data")
LOG_FILE = os.path.join(REC_DATA, "watchdog.log")
HEARTBEAT = os.path.join(REC_DATA, "monitor.heartbeat")
STOP_MARK = os.path.join(REC_DATA, ".recorder_stopped")
PORT = 8787
HEARTBEAT_STALE = 120     # 秒；计划任务 5 分钟一次，阈值给宽一点
_LOCK = __import__("threading").Lock()


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] [sched] {msg}"
    with _LOCK:
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


def _pid_alive(pid: int) -> bool:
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


def _read_pid(name: str) -> int:
    try:
        return int(open(os.path.join(REC_DATA, name), encoding="utf-8").read().strip() or 0)
    except Exception:
        return 0


def _port_open(port: int = PORT) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    except OSError:
        return False
    finally:
        s.close()


def _start_webapp() -> bool:
    """走 start_backend.py（与用户双击同路；直接 Popen webapp 在 watchdog 环境里试过会秒退）。"""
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
        log(f"webapp 不在（8787 无监听），start_backend.py rc={r.returncode}: {out[-200:]}")
        return r.returncode == 0
    except Exception as e:
        log(f"起 webapp 失败: {type(e).__name__}: {e}")
        return False


def _start_recorder() -> None:
    """webapp 在，但录制端心跳过期 → 走 webapp 的 /api/recorder/start。

    用户手动「停止录制」留下的标记优先，不擅自拉起。
    """
    if os.path.exists(STOP_MARK):
        log("录制端心跳过期，但存在 .recorder_stopped（用户手动停止），不拉起")
        return
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/recorder/start",
                                 data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            body = json.loads(r.read().decode("utf-8", "replace") or "{}")
        log(f"录制端心跳过期，/api/recorder/start → ok={body.get('ok')} already={body.get('already')}")
    except Exception as e:
        log(f"录制端心跳过期，/api/recorder/start 失败: {type(e).__name__}: {e}")


def main() -> int:
    if not _port_open(PORT):
        _start_webapp()
        # 等 webapp 起来后它自己会拉起 worker；这里不再做额外动作
        return 0
    # 端口在：检查录制端心跳；过期/缺失 → 让 webapp 拉起
    try:
        age = time.time() - os.path.getmtime(HEARTBEAT)
    except OSError:
        age = None
    if age is None or age > HEARTBEAT_STALE:
        _start_recorder()
    # worker 在但 controller 死了：worker 的守护线程会处理；这里再兜一层——
    # controller.pid 不活且 worker 存活时，尝试直接起 controller（不常驻，只是触发一次）
    wpid = _read_pid("monitor.pid")
    cpid = _read_pid("controller.pid")
    if _pid_alive(wpid) and not _pid_alive(cpid):
        log(f"worker 活着({wpid}) 但 controller 不在({cpid})，尝试拉起 controller")
        try:
            ctrl = os.path.join(HERE, "recorder", "controller.py")
            env = dict(os.environ)
            env.setdefault("PYTHONIOENCODING", "utf-8")
            flags = (0x00000008 | 0x00000200 | 0x08000000) if os.name == "nt" else 0
            subprocess.Popen([sys.executable, "-u", ctrl], cwd=os.path.join(HERE, "recorder"),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=flags,
                             close_fds=True, env=env)
        except Exception as e:
            log(f"拉起 controller 失败: {type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
