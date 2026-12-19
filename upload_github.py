# -*- coding: utf-8 -*-
"""把本仓库的改动提交并推送到 GitHub（双击「上传GitHub.bat」或直接 python upload_github.py）。

流程：
  1. git status 检查有没有未提交的改动 → 有就 git add -A + commit（提交信息可自动生成）；
  2. 看看本地比远端多几个提交（ahead N）；
  3. git push origin <当前分支>；网络不好会自动重试并逐次等待（默认 5 次，可 --retries N 改）；
  4. 成功/失败都给明确结果并等回车，不闪退。

这个仓库（D://BiliLiveDanmakuRec）= 干净分发版；开发目录 D://Danmakus 改了东西后先跑
那边的「发布分发版.bat」（= python sync_dist.py），再来双击这个上传。

用法：
    python upload_github.py               # 提交 + 推送（失败自动重试）
    python upload_github.py --dry-run     # 只显示将要做什么，不提交不推送
    python upload_github.py --message "xxx"   # 指定提交信息
    python upload_github.py --no-commit   # 只推送已有提交，不自动提交（让 AI 改完的提交不留"自动"信息）
    python upload_github.py --no-pause    # 不等待回车（脚本/计划任务用）
    python upload_github.py --retries 1 --interval 5
"""
from __future__ import annotations

import argparse
import datetime
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def _run(args: list[str], timeout: int = 180) -> subprocess.CompletedProcess:
    """跑 git / 命令，返回 CompletedProcess（输出统一解码成 str，UTF-8）。"""
    try:
        return subprocess.run(args, cwd=HERE, capture_output=True, timeout=timeout,
                              env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    except FileNotFoundError:
        p = subprocess.CompletedProcess(args, 127, b"", b"git not found")
        return p
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, b"", b"timeout")
    except Exception as e:  # noqa: BLE001
        return subprocess.CompletedProcess(args, 1, b"", str(e).encode("utf-8", "replace"))


def _text(b: bytes | None) -> str:
    if not b:
        return ""
    for enc in ("utf-8", "gbk", "mbcs"):
        try:
            return b.decode(enc, errors="strict").strip()
        except Exception:
            continue
    return b.decode("utf-8", errors="replace").strip()


def git(*args: str, timeout: int = 180) -> tuple[int, str, str]:
    p = _run(["git", *args], timeout=timeout)
    return p.returncode, _text(p.stdout), _text(p.stderr)


def _branch() -> str:
    rc, out, _ = git("rev-parse", "--abbrev-ref", "HEAD")
    if rc == 0 and out and out != "HEAD":
        return out
    return "main"


def _ahead(branch: str) -> int:
    """本地比 origin/<branch> 多几个提交；远端分支不存在/查不到返回 -1。"""
    rc, out, _ = git("rev-list", "--count", f"origin/{branch}..HEAD")
    if rc == 0 and out.isdigit():
        return int(out)
    return -1


def _auto_message() -> str:
    rc, out, _ = git("diff", "--cached", "--name-only")
    names = [x for x in out.splitlines() if x.strip()]
    if not names:
        return ""
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    head = names[:4]
    more = f" 等{len(names)}个文件" if len(names) > 4 else f"（{len(names)}个文件）"
    return "自动上传 %s: %s%s" % (ts, ", ".join(head), more)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="提交并推送 BiliLiveDanmakuRec 到 GitHub")
    ap.add_argument("--message", "-m", default="", help="提交信息（默认自动生成）")
    ap.add_argument("--dry-run", action="store_true", help="只看会做什么，不写盘不推送")
    ap.add_argument("--no-commit", action="store_true", help="只推送，不自动 add/commit")
    ap.add_argument("--no-pause", action="store_true", help="结束不等待回车")
    ap.add_argument("--retries", type=int, default=5, help="网络失败时重试次数（默认 5）")
    ap.add_argument("--interval", type=float, default=8.0, help="重试间隔秒数（默认 8，逐次+8）")
    ap.add_argument("--remote", default="origin")
    a = ap.parse_args(argv)

    def pause():
        if not a.no_pause:
            try:
                input("\n按回车关闭这个窗口…")
            except (EOFError, KeyboardInterrupt):
                pass

    print("=" * 52)
    print("  上传到 GitHub · %s" % HERE)
    print("=" * 52)

    if not os.path.isdir(os.path.join(HERE, ".git")):
        print("[!] 当前目录不是 git 仓库（缺 .git）；请把脚本放在 BiliLiveDanmakuRec 根目录")
        pause()
        return 2
    rc, _, err = git("rev-parse", "--is-inside-work-tree")
    if rc != 0:
        print("[!] git 不可用：%s" % err)
        pause()
        return 2

    branch = _branch()
    rc, remote_url, _ = git("remote", "get-url", a.remote)
    if rc != 0 or not remote_url:
        print("[!] 没有名为 %s 的远端，请先 git remote add origin <url>" % a.remote)
        pause()
        return 2
    print("分支 %s · 远端 %s" % (branch, remote_url))

    # ---- 1. 未提交改动 → 提交 ----
    rc, out, _ = git("status", "--porcelain")
    dirty = [x for x in out.splitlines() if x.strip()]
    if dirty:
        print("\n[改动] 有 %d 项未提交：" % len(dirty))
        for x in dirty[:12]:
            print("   " + x)
        if len(dirty) > 12:
            print("   … 另外 %d 项" % (len(dirty) - 12))
        if a.no_commit:
            print("[!] --no-commit：不自动提交，只推送已有提交")
        elif a.dry_run:
            print("[dry-run] 会执行 git add -A && git commit")
            dirty = []
        else:
            rc, out, err = git("add", "-A")
            if rc != 0:
                print("[!] git add 失败：%s" % (err or out))
                pause()
                return 1
            msg = (a.message or "").strip() or _auto_message() or ("自动上传 " + time.strftime("%Y-%m-%d %H:%M"))
            rc, out, err = git("commit", "-m", msg)
            if rc != 0:
                print("[!] git commit 失败：%s" % (err or out))
                pause()
                return 1
            print("[提交] %s" % msg)
    else:
        print("\n[改动] 工作区干净，没有需要提交的内容")

    # ---- 2. 本地比远端多几个提交 ----
    ahead = _ahead(branch)
    if ahead == 0:
        print("[推送] 本地与远端已一致，无需推送（最新：%s）" % _first_line(git("log", "-1", "--oneline")[1]))
        pause()
        return 0
    if ahead > 0:
        print("[推送] 本地领先远端 %d 个提交，准备推送" % ahead)
    else:
        print("[推送] 查不到远端分支 %s（首次推送或远端被删），直接尝试推送" % branch)

    if a.dry_run:
        print("\n[dry-run] 会执行：git push %s %s" % (a.remote, branch))
        pause()
        return 0

    # ---- 3. 推送（失败重试，逐次拉长间隔）----
    attempt = 0
    last_err = ""
    total = max(1, int(a.retries))
    while attempt < total:
        attempt += 1
        print("\n[推送] 第 %d/%d 次：git push %s %s …" % (attempt, total, a.remote, branch), flush=True)
        rc, out, err = git("push", a.remote, branch, timeout=300)
        if rc == 0:
            print("[成功] 已推送到 %s %s" % (a.remote, branch))
            if out:
                for line in out.splitlines()[:6]:
                    print("   " + line)
            pause()
            return 0
        last_err = (err or out or "未知错误").strip()
        # 只对「看起来是网络问题」的重试；其它错误（权限/冲突）立即停
        low = last_err.lower()
        net_like = any(k in low for k in (
            "connect tunnel failed", "502", "timed out", "timeout", "connection was reset",
            "could not resolve", "failed to connect", "schannel", "unable to access",
            "early eof", "empty reply", "network is unreachable", "proxy"))
        print("   失败：%s" % last_err.splitlines()[0][:160])
        if not net_like:
            print("   ↑ 不是网络问题，不重试")
            break
        if attempt < total:
            wait = float(a.interval) * attempt
            print("   %d 秒后重试…" % int(wait))
            time.sleep(wait)

    print("\n[失败] 推送未成功（已重试 %d 次）。" % attempt)
    print("   最后一次错误：%s" % last_err.splitlines()[0][:200] if last_err else "")
    print("   网络/代理恢复后再双击一次即可；本地提交还在，不会丢。")
    pause()
    return 1


def _first_line(s: str) -> str:
    return (s or "").splitlines()[0] if s else ""


if __name__ == "__main__":
    sys.exit(main())
