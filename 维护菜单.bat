@echo off
setlocal
cd /d "%~dp0"
title BiliLiveDanmakuRec Maintenance

:menu
cls
echo ============================================================
echo   BiliLiveDanmakuRec maintenance menu
echo ============================================================
echo.
echo   1. Restart web page   (clear 8787-8791, start webapp)
echo   2. Rebuild index      (build_index --with-actors)
echo   3. Health check       (healthcheck.py)
echo   4. Daily maintenance  (archive + index + emoji)
echo   5. Cleanup temp files (cleanup_all.py)
echo   0. Exit
echo.
set "CH="
set /p "CH=Select [0-5]: "
if "%CH%"=="1" goto restart_web
if "%CH%"=="2" goto rebuild_index
if "%CH%"=="3" goto healthcheck
if "%CH%"=="4" goto daily
if "%CH%"=="5" goto cleanup
if "%CH%"=="0" goto end
goto menu

:restart_web
echo.
echo [Restart web page] clear listeners on 8787-8791 ...
for %%A in (8787 8788 8789 8790 8791) do (
  for /f "tokens=5" %%P in ('netstat -ano ^| findstr ":%%A " ^| findstr "LISTENING"') do (
    echo   stop pid %%P on port %%A
    taskkill /F /PID %%P >nul 2>&1
  )
)
timeout /t 2 /nobreak >nul
echo.
echo Starting on http://127.0.0.1:8787/
echo Close this window to stop the site.
echo.
python -u webapp.py --root data --port 8787
goto done

:rebuild_index
echo.
if not exist "data" mkdir "data"
echo [Rebuild index] this may take a few minutes...
echo.
python -u build_index.py --root data --with-actors
goto done

:healthcheck
echo.
python -u healthcheck.py
goto done

:daily
echo.
echo [Daily maintenance 1/3] archive recorder sessions ...
python -u archive_recorder.py --apply
if errorlevel 1 goto fail
set "FREEMB=9999"
for /f "usebackq tokens=*" %%A in (`powershell -NoProfile -Command "[math]::Truncate((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1024)"`) do set "FREEMB=%%A"
if "%FREEMB%"=="" set "FREEMB=0"
echo [Daily maintenance 2/3] index rebuild (free RAM: %FREEMB% MB)
if %FREEMB% LSS 1500 (
  echo [SKIP] Free memory below 1500 MB - skip index rebuild.
  goto daily_emoji
)
python -u build_index.py --incremental
if errorlevel 1 goto fail
:daily_emoji
echo.
echo [Daily maintenance 3/3] refresh emoji catalog ...
python -u emoji_catalog.py --offline --client --global --merge
if errorlevel 1 echo [WARN] emoji catalog refresh failed, web page will keep old catalog.
goto done

:cleanup
echo.
python -u cleanup_all.py --with-test-files
echo.
pause
goto menu

:fail
echo.
echo [!] Something went wrong. Please check the messages above.
echo.
pause
goto menu

:done
echo.
echo [OK] Done. Refresh the web page (Ctrl+F5) if needed.
echo.
pause
goto menu

:end
endlocal
