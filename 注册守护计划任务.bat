@echo off
rem BiliLiveDanmakuRec 自愈看门狗：注册计划任务（自动请求管理员 UAC）
cd /d "%~dp0"
set PY="C://Users//Lanyinghg//AppData//Local//Programs//Python//Python311//python.exe"
if not exist %PY% set PY=python
%PY% -u "%~dp0register_watchdog_task.py" --elevate
echo.
pause
