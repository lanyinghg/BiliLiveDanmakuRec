# -*- coding: utf-8 -*-
"""停止后台：录制端（worker + controller）+ 网页。

为什么要单独一个 Python 脚本，而不是写在 .bat 里：
  cmd 对 **LF 换行**的批处理解析不可靠（括号块、for /f、延迟变量都可能直接
  闪退），而编辑器和 git 很容易把 .bat 存成 LF。脚本逻辑放 Python 里就没有
  这些问题，.bat 只留两三行纯 ASCII 的入口。

用法：
    python stop_backend.py            # 执行
    python stop_backend.py --dry-run  # 只列出会停哪些，不动手
    python stop_backend.py --pause    # 结束后等回车（双击入口用）
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REC_DATA = os.path.join(HERE, "recorder", "data")


def _run(cmd, timeout=15):
    """跑控制台命令。Windows 上输出是 ANSI 代码页（中文 GBK），不能按 UTF-8 解。"""
    enc = "mbcs" if os.name == "nt" else "utf-8"
    try:
        return subprocess.run(cmd, capture_output=True, text=True,
                              encoding=enc, errors="replace", timeout=timeout)
    except Exception as e:
        return subprocess.CompletedProcess(cmd, 1, "", f"{type(e).__name__}: {e}")


def _read_pid(name: str) -> int:
    p = os.path.join(REC_DATA, name)
    try:
        with open(p, encoding="utf-8") as f:
            return int((f.read() or "0").strip() or 0)
    except Exception:
        return 0


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    out = _run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], 10).stdout or ""
    return str(pid) in out and "没有运行" not in out


def _kill(pid: int, what: str, dry: bool) -> bool:
    if not _alive(pid):
        print(f"  · {what}: pid {pid} 已经不在了，跳过")
        return False
    if dry:
        print(f"  · {what}: 会停 pid {pid}")
        return True
    # /T 连子进程一起：controller 是 worker 的子进程，停 worker 时一并收掉
    r = _run(["taskkill", "/F", "/T", "/PID", str(pid)], 20)
    ok = r.returncode == 0
    print(f"  · {what}: {'已停止' if ok else '停止失败'} pid {pid}"
          + ("" if ok else f"（{(r.stdout or r.stderr or '').strip()[:80]}）"))
    return ok


def _listener_pid(port: int = 8787) -> int:
    """按端口找监听进程（不依赖 netstat 的列顺序，按行里的 IP:PORT 定位）。"""
    out = _run(["netstat", "-ano"], 20).stdout or ""
    pat = re.compile(r"(?:127\.0\.0\.1|\[::1\]|0\.0\.0\.0):%d\s+\S+\s+LISTENING\s+(\d+)" % port)
    for line in out.splitlines():
        m = pat.search(line)
        if m:
            return int(m.group(1))
    return 0


def _port_busy(port: int = 8787) -> bool:
    return _listener_pid(port) > 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="停止 BiliLiveDanmakuRec 后台（录制端 + 网页）")
    ap.add_argument("--dry-run", action="store_true", help="只列出会停哪些进程")
    ap.add_argument("--pause", action="store_true", help="结束后等回车（双击时用）")
    ap.add_argument("--port", type=int, default=8787)
    a = ap.parse_args(argv)

    print("=" * 52)
    print("  停止后台：录制端（worker + controller）+ 网页 + 独立看门狗")
    print("=" * 52)

    # 顺序很重要：先停 worker，否则它的守护线程会立刻把 controller 再拉起来
    worker = _read_pid("monitor.pid")
    controller = _read_pid("controller.pid")

    print("[1/3] 录制 worker")
    _kill(worker, "worker", a.dry_run)

    print("[2/3] 规则层 controller")
    _kill(controller, "controller", a.dry_run)

    print("[3/3] 网页（%d 端口）" % a.port)
    web = _listener_pid(a.port)
    if not web:
        print("  · %d 上没有站点，跳过" % a.port)
    else:
        _kill(web, "网页", a.dry_run)

    # 独立看门狗（watchdog.py）：它会在网页/录制端不在时自动拉起，用户要真的停就得先停它。
    wd = _read_pid("watchdog.pid")
    if wd:
        print("[看门狗] 独立 watchdog")
        _kill(wd, "watchdog", a.dry_run)

    if a.dry_run:
        print("\n（预演结束，未停止任何进程）")
    else:
        # 给系统两秒回收句柄，再确认端口真的空了（不然「已停止」可能是假象）
        time.sleep(1.5)
        if _port_busy(a.port):
            print("\n! %d 端口还在监听，可能又有一个网页进程起来了" % a.port)
        else:
            print("\n停完了。要恢复就双击「启动后台.vbs」。")

    if a.pause:
        try:
            input("\n按回车关闭这个窗口…")
        except (EOFError, KeyboardInterrupt):
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
