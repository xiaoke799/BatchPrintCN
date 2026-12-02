@echo off
chcp 936 >nul
title 修复 Config.Msi 权限
color 0E

rem ============================================================
rem  Config.Msi 是 Windows Installer 在**每个盘根目录**放回滚文件的目录。
rem  它的权限一旦损坏，安装/卸载时每写一个回滚文件就弹一次
rem  「错误 1926：无法设置文件安全」——1422 个文件就是 1422 个弹窗，
rem  点都点不完。删掉它没有副作用：installer 下次安装会自动重建一个干净的。
rem
rem  ★★ 风险提示（动手前请读完）★★
rem  本脚本会**删除**目录树，属于破坏性操作。所以它做了四道约束：
rem    1. 盘符不写死，问系统要真实盘符（fsutil fsinfo drives），不存在的直接跳过；
rem    2. 目标路径先解析成绝对路径打印出来，且**只认 <盘符>:\Config.Msi** 这一种
rem       形态：路径对不上就跳过，绝不会顺着别的地方删；
rem    3. 是 junction / 符号链接就跳过（否则 /r 会顺着链接删到链接目标）；
rem    4. 删除前要你按 Y 确认；不想被问就带 --yes 参数：
rem         "修复Config.Msi权限.bat" --yes
rem
rem  ★ 代价：脚本会停掉 Windows Installer 服务。正在进行的安装事务会被打断，
rem    所以请先确认没有别的安装程序在跑（尤其别一边装东西一边跑本脚本）。
rem ============================================================

set "ASSUME_YES="
if /i "%~1"=="--yes" set "ASSUME_YES=1"

net session >nul 2>&1
if errorlevel 1 goto :NEEDADMIN

echo ============================================================
echo   修复 Config.Msi 权限
echo ============================================================
echo.
echo   背景：Config.Msi 是 Windows Installer 放回滚文件的目录，每个盘根
echo   目录各有一个。它的权限一旦损坏，安装或卸载时每写一个回滚文件就会
echo   弹一次「错误 1926：无法设置文件安全」，1422 个文件就是 1422 个弹窗。
echo.
echo   本脚本会停掉 Windows Installer 服务，重设各盘 Config.Msi 的权限
echo   并删除它，installer 下次会自动重建一个干净的。
echo   删除不可恢复（里面只是回滚用的临时文件，正常无妨）。
echo.

echo [1/4] 停止 Windows Installer 服务 ...
net stop msiserver >nul 2>&1
if errorlevel 1 (
  echo       服务没在跑，或停止失败，继续尝试。
) else (
  echo       已停止。
)

echo.
echo [2/4] 向系统询问本机盘符 ...
set "DRIVES="
for /f "tokens=1,*" %%a in ('fsutil fsinfo drives 2^>nul') do set "DRIVES=%%b"
if not defined DRIVES (
  echo       fsutil 没能列出盘符，退回只处理系统盘 %SystemDrive%
  set "DRIVES=%SystemDrive%\"
)
echo       盘符列表：%DRIVES%

set "LISTFILE=%TEMP%\config_msi_待处理.txt"
if exist "%LISTFILE%" del /q "%LISTFILE%" >nul 2>&1

echo.
echo [3/4] 逐个检查（打印的是解析后的绝对路径）...
for %%d in (%DRIVES%) do call :CHECK "%%~d"

if not exist "%LISTFILE%" (
  echo.
  echo       没有找到需要处理的 Config.Msi，直接跳到重启服务。
  goto :START_SERVICE
)

echo.
echo   ------------------------------------------------------------
echo   下面这些目录将被重设权限并**整目录删除**：
type "%LISTFILE%"
echo   ------------------------------------------------------------
if defined ASSUME_YES (
  echo   已指定 --yes，不再询问。
) else (
  echo.
  choice /c YN /n /m "   确认处理以上目录？[Y=继续 / N=放弃] "
  if errorlevel 2 goto :CANCELLED
)

echo.
echo [4/4] 开始处理 ...
for /f "usebackq delims=" %%t in ("%LISTFILE%") do (
  echo.
  echo       --- %%t ---
  takeown /f "%%t" /r /d y >nul 2>&1
  icacls  "%%t" /reset /t /c >nul 2>&1
  icacls  "%%t" /grant "*S-1-5-32-544:(OI)(CI)F" /t /c >nul 2>&1
  rd /s /q "%%t" >nul 2>&1
  if exist "%%t\" (
    echo       [!] 仍然删不掉，可能正被占用。
    echo           权限已尽量重设。若下次还报错，重启后再跑一遍本脚本。
  ) else (
    echo       [OK] 已清除，installer 会自动重建。
  )
)
del /q "%LISTFILE%" >nul 2>&1
goto :START_SERVICE

:CANCELLED
echo.
echo   已按你的选择放弃，什么都没删。
del /q "%LISTFILE%" >nul 2>&1

:START_SERVICE
echo.
echo       重启 Windows Installer 服务 ...
net start msiserver >nul 2>&1
if errorlevel 1 (
  echo       启动失败。它会在下次安装时按需自动启动，通常无碍。
) else (
  echo       已启动。
)

echo.
echo ============================================================
echo   完成。
echo ============================================================
echo.
echo   Config.Msi 只是 installer 的临时目录，删掉不会丢程序或数据，
echo   下次安装会自动重建。若安装时不再弹「错误 1926」，就修好了。
echo.
echo   顺便说明：你的桌面和文档在 OneDrive（G 盘）上，安装程序
echo   往桌面放快捷方式时必然会碰那个盘，所以那个盘的 Config.Msi
echo   必须健康。
echo.
pause
exit /b 0

rem ------------------------------------------------------------
rem  :CHECK <盘符根，如 C:>
rem    存在才记进列表；是 reparse point 或路径形态不对就跳过。
rem ------------------------------------------------------------
:CHECK
set "TARGET=%~1\Config.Msi"
if not exist "%TARGET%\" (
  echo       [跳过] 不存在：%TARGET%
  exit /b 0
)
for %%p in ("%TARGET%") do set "FULL=%%~fp"
echo       [发现] %FULL%
if /i not "%FULL%"=="%~1\Config.Msi" (
  echo       [跳过] 解析出来的路径不是「盘根 + Config.Msi」，不动它。
  exit /b 0
)
rem 是不是 junction / 符号链接？用两种办法交叉确认（都不额外要权限）：
rem   · fsutil reparsepoint query 成功 = 是重解析点；
rem   · dir /a:l 只列链接项，按名字再匹配一次（fsutil 在某些机器上会被安全软件挡住）。
set "ISLINK="
fsutil reparsepoint query "%TARGET%" >nul 2>&1
if not errorlevel 1 set "ISLINK=1"
if not defined ISLINK (
  dir /a:l "%~1\" 2>nul | findstr /i /c:"JUNCTION" /c:"SYMLINK" | findstr /i /c:"Config.Msi" >nul
  if not errorlevel 1 set "ISLINK=1"
)
if defined ISLINK (
  echo       [跳过] 这是 junction / 符号链接，删它会连带删到链接目标。
  exit /b 0
)
>>"%LISTFILE%" echo %FULL%
echo       [待处理] 已加入列表。
exit /b 0

:NEEDADMIN
echo.
echo   [!] 需要管理员权限。
echo       请关掉这个窗口，右键本文件，选择「以管理员身份运行」。
echo.
pause
exit /b 1
