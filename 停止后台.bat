@echo off
cd /d "%~dp0"
python stop_backend.py --pause
if errorlevel 9009 py -3 stop_backend.py --pause
