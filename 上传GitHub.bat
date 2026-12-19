@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 上传到 GitHub - BiliLiveDanmakuRec
python upload_github.py %*
if errorlevel 9009 py -3 upload_github.py %*
if errorlevel 9009 (
  echo.
  echo [!] Python not found. Please install Python 3 and try again.
  pause
)
endlocal
