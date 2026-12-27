# -*- coding: utf-8 -*-
"""启动网页（录制端由网页自己拉起）。

入口脚本（.vbs / .bat）只负责调用这里，不在脚本里写逻辑：
  · 批处理对 LF 换行、括号块、延迟变量的解析很脆，容易"闪一下就没了"；
  · VBS 对编码敏感（UTF-8 会被按 ANSI 读）；
  · 逻辑放在 Python 里，能打印清楚的错误、能先用 --dry-run 验证。

用法：
    python start_backend.py            # 启动
    python start_backend.py --dry-run  # 只检查能不能启动
退出码：
    0 = 已启动（或本来就在跑）
    2 = 端口已被占用（已经在跑）
    1 = 启动失败（看 data/_logs/webapp.out.log）
"""
from __future__ import annotations

import argparse
import os
import re
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(HERE, "data", "_logs")
LOG_FILE = os.path.join(LOG_DIR, "webapp.out.log")


def _port_busy(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.4)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    except OSError:
        return False
    finally:
        s.close()


def _tail(path: str, n: int = 6) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-n:]).strip()
    except Exception:
        return ""


def _ensure_watchdog() -> None:
    """确保独立看门狗（watchdog.py）在跑：它会在网页/录制端被外部杀掉时自动拉起。
    网页自己启动时也会 spawn；这里兜底（比如网页是别人起的、或已有实例）。"""
    try:
        pidf = os.path.join(HERE, "recorder", "data", "watchdog.pid")
        old = 0
        try:
            old = int((open(pidf, encoding="utf-8").read() or "0").strip() or 0)
        except Exception:
            old = 0
        if old > 0 and _pid_alive(old):
            return
        script = os.path.join(HERE, "watchdog.py")
        if not os.path.exists(script):
            return
        flags = 0x00000008 | 0x00000200 | 0x08000000 if os.name == "nt" else 0
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        logf = open(os.path.join(HERE, "data", "_logs", "watchdog.out.log"), "a", encoding="utf-8", errors="replace")
        try:
            subprocess.Popen([sys.executable, "-u", script], cwd=HERE,
                             stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
                             creationflags=flags, close_fds=True, env=env)
        finally:
            try:
                logf.close()
            except Exception:
                pass
        print("独立看门狗：已启动（watchdog.py）")
    except Exception as e:
        print("独立看门狗启动失败：%s" % e)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        code = ctypes.c_ulong(0)
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="启动 BiliLiveDanmakuRec 网页（录制端随之启动）")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    print("=" * 52)
    print("  启动后台：网页 http://127.0.0.1:%d" % a.port)
    print("=" * 52)

    if _port_busy(a.port):
        print("%d 端口已经在监听——站点已经在跑了，不重复启动。" % a.port)
        return 2

    if a.dry_run:
        print("可以启动：%d 空闲。" % a.port)
        return 0

    os.makedirs(LOG_DIR, exist_ok=True)
    logf = open(LOG_FILE, "ab")
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    flags = 0
    if os.name == "nt":
        # 没有窗口、独立控制台组；网页自己再去拉起录制端
        flags = 0x00000008 | 0x00000200
    args = [sys.executable, "-u", os.path.join(HERE, "webapp.py"),
            "--root", "data", "--port", str(a.port), "--no-browser"]
    try:
        p = subprocess.Popen(args, cwd=HERE, stdout=logf, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, creationflags=flags,
                             close_fds=True, env=env)
    except Exception as e:
        print("启动失败：%s" % e)
        return 1

    # 等端口真的起来再报成功：只看 Popen 成功会被「端口冲突/import 失败」骗过去
    for _ in range(50):
        time.sleep(0.4)
        if _port_busy(a.port):
            print("已启动：网页 http://127.0.0.1:%d（pid %d）" % (a.port, p.pid))
            print("录制端会由网页自动拉起；关掉任何窗口都不影响。")
            print("日志：data/_logs/webapp.out.log、recorder/data/monitor.log")
            _ensure_watchdog()
            return 0
        if p.poll() is not None:
            break

    print("启动失败：进程没能把 %d 端口监听起来（退出码 %s）。" % (a.port, p.poll()))
    detail = _tail(LOG_FILE)
    if detail:
        print("---- 日志最后几行 ----")
        print(detail)
    return 1


if __name__ == "__main__":
    sys.exit(main())
