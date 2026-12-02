@echo off
chcp 65001 >nul
rem ============================================================
rem  XiaoKe Batch Print Assistant - rescue and diagnostics
rem  (ASCII only on purpose: cmd reads a .bat using the system
rem   code page, so non-ASCII text can break the whole script.
rem   All Chinese output is printed by rescue.ps1.)
rem ============================================================
title XiaoKe Batch Print - Rescue and Diagnostics
echo.
echo   XiaoKe Batch Print Assistant - rescue and diagnostics
echo   ------------------------------------------------------------
echo    * stops stuck instances  (fixes "cannot delete folder")
echo    * collects environment info, logs and event log entries
echo    * starts the app once and watches it for 25 seconds
echo.
if not exist "%~dp0rescue.ps1" goto noPs1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0rescue.ps1"
echo.
echo   Done. The report was saved next to this file.
echo.
if not defined BP_NO_PAUSE pause
exit /b 0

:noPs1
echo   [ERROR] rescue.ps1 was not found next to this .bat file.
echo   Please keep the bat file and rescue.ps1 in the same folder.
echo.
pause
exit /b 1