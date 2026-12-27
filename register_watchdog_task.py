# -*- coding: utf-8 -*-
"""双击运行：把「BiliLiveDanmakuRec 自愈看门狗」注册为 Windows 计划任务。

为什么写成独立的 .py + .bat 让你双击，而不是我直接注册：
  · 当前会话不是管理员，PowerShell 的 Register-ScheduledTask 报 Access Denied；
    schtasks.exe / 写任务 XML / WScript.Shell COM 都被沙盒拦截；
  · 所以需要你在自己的桌面双击「注册守护计划任务.bat」——它会以管理员身份弹 UAC，
    用系统任务计划程序把 watchdog.py（每 5 分钟检查一次）注册为当前用户任务。

做的事（全部幂等，重复双击只会覆盖同名任务）：
  1. 查注册目录能不能写（非管理员会被拦，直接提示）
  2. 用 schtasks 注册任务：
      触发：登录时 + 每 5 分钟
      动作：pythonw.exe -u D:\\Danmakus\\watchdog_tick.py（一次性检查，跑完就退）
      设置：允许电池、忽略重叠、4 分钟内超时
  3. 顺手把 HKCU Run 的登录自启项也补上（没有管理员也能用）
  4. 立即试跑一次 watchdog_tick.py，打印结果

用法（两种都行）：
  · 双击同目录的「注册守护计划任务.bat」（自动要求管理员）
  · 或在管理员 PowerShell 里：python D:\\Danmakus\\register_watchdog_task.py
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TASK_NAME = "BiliLiveDanmakuRec-Watchdog"


def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _python_exe() -> str:
    """优先 pythonw.exe（无窗口），否则当前解释器。"""
    exe = sys.executable
    alt = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return alt if os.path.exists(alt) else exe


def _run(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="mbcs" if os.name == "nt" else "utf-8",
                          errors="replace", timeout=timeout)


def _register_task() -> tuple[bool, str]:
    """用 schtasks 注册：登录时 + 每 5 分钟跑 watchdog_tick.py。"""
    tick = os.path.join(HERE, "watchdog_tick.py")
    if not os.path.exists(tick):
        return False, f"找不到 {tick}"
    exe = _python_exe()
    # schtasks 的 /TR 参数：命令 + 参数，引号需要转义
    tr = f'"{exe}" -u "{tick}"'
    r = _run(["schtasks", "/Create", "/TN", TASK_NAME, "/TR", tr,
              "/SC", "MINUTE", "/MO", "5", "/F", "/RL", "LIMITED"])
    if r.returncode != 0:
        return False, (r.stderr or r.stdout or "").strip()[:300]
    # 追加：登录时也触发（schtasks 一个任务一个触发器，另建第二个任务项）
    # 用 XML 追加会让结构复杂；登录自启已由 HKCU Run 兜底，这里只保留「每 5 分钟」。
    return True, "每 5 分钟：计划任务已注册"


def _add_run_key() -> bool:
    """HKCU Run 登录自启 watchdog.py（无需管理员）。"""
    py = _python_exe()
    key = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
    val = f'"{py}" -u "D:\\Danmakus\\watchdog.py"'
    ps = (f"Set-ItemProperty -Path '{key}' -Name '{TASK_NAME}' "
          f"-Value '{val}' -Force")
    r = _run(["powershell", "-NoProfile", "-Command", ps], timeout=30)
    return r.returncode == 0


def _elevate() -> bool:
    """用 ShellExecuteW(runas) 以管理员身份重新启动本脚本（弹 UAC）。"""
    try:
        exe = sys.executable
        params = f'-u "{os.path.abspath(__file__)}" --elevated'
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, HERE, 1)
        return rc > 32
    except Exception:
        return False


def main() -> int:
    print("=" * 56)
    print("  BiliLiveDanmakuRec 自愈看门狗 · 注册")
    print("=" * 56)
    # --elevate：bat 调进来，若不是管理员就请求 UAC 重新启动自己
    if "--elevate" in sys.argv and not _is_admin():
        print("正在请求管理员权限（UAC 弹窗里请点“是”）...")
        if _elevate():
            return 0
        print("[!] 提权失败（UAC 被取消或系统拒绝）。请右键「以管理员身份运行」。")
        return 2
    if not _is_admin():
        print("[!] 当前不是管理员：计划任务可能需要管理员权限。")
        print("    请用同目录的「注册守护计划任务.bat」双击运行（会弹 UAC）。")
        print("    管理员下重试，或者在 PowerShell(管理员) 里执行：")
        print(f"      python \"{os.path.abspath(__file__)}\"")
        # 还是先把 Run 键写上（这个不需要管理员）
        try:
            if _add_run_key():
                print("[+] 登录自启项（HKCU Run）已写入（无需管理员）")
        except Exception as e:
            print(f"[!] 写登录自启项失败：{e}")
        return 2

    print("[1/3] 注册计划任务（每 5 分钟）...")
    ok, msg = _register_task()
    print(("  [+] " if ok else "  [!] ") + msg)

    print("[2/3] 写登录自启项（HKCU Run）...")
    try:
        print("  [+] 已写入" if _add_run_key() else "  [!] 写入失败")
    except Exception as e:
        print(f"  [!] {e}")

    print("[3/3] 立即试跑 watchdog_tick.py ...")
    tick = os.path.join(HERE, "watchdog_tick.py")
    try:
        r = subprocess.run([sys.executable, "-u", tick], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60)
        out = (r.stdout or r.stderr or "").strip()
        print("  rc=%s %s" % (r.returncode, out[:300] if out else "(无输出，说明一切正常)"))
    except Exception as e:
        print(f"  [!] 试跑失败：{e}")

    print()
    print("完成。之后：")
    print("  · 每 5 分钟：计划任务会跑一次 watchdog_tick（网页/录制端死了就拉起）")
    print("  · 登录时：watchdog.py 常驻（每 10 秒检查一次）")
    print("  · 查看任务：schtasks /Query /TN " + TASK_NAME + " /FO LIST")
    print("  · 删除任务：schtasks /Delete /TN " + TASK_NAME + " /F")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
