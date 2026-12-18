@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set PORT=8787
set ROOT=data

if not exist "%ROOT%" mkdir "%ROOT%"
if not exist "%ROOT%\state.db" (
    echo [i] %ROOT%\state.db not found - starting with an empty database.
    echo     (the site will create it automatically; recorded sessions appear as they archive)
)

echo Starting local site: http://127.0.0.1:%PORT%/
echo Close this window to stop the server.
echo.
python webapp.py --root "%ROOT%" --port %PORT%
echo.
echo Server stopped.
pause
