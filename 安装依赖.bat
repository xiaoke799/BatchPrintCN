@echo off
chcp 936 >nul
title 小可批量打印助手 - 安装依赖
setlocal
set "DIR=%~dp0"
set "BASE=%~dp0.."

echo 正在准备运行环境……
echo.

rem 找一个基础 Python（3.10 以上）
set "BASEPY="
where py >nul 2>nul && set "BASEPY=py -3"
if not defined BASEPY if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "BASEPY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not defined BASEPY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "BASEPY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined BASEPY where python >nul 2>nul && set "BASEPY=python"

if not defined BASEPY (
  echo   [错误] 没有找到 Python，请先安装 Python 3.10 或更高版本（勾选 Add to PATH）。
  pause
  exit /b 1
)

echo 使用基础解释器：%BASEPY%
if not exist "%DIR%.venv\Scripts\python.exe" (
  echo 正在创建虚拟环境（--system-site-packages，可复用系统的 pywin32 等组件）……
  %BASEPY% -m venv --system-site-packages "%DIR%.venv"
)

echo 正在安装 PyMuPDF、Pillow、拖放组件与 CAD 转换依赖……
"%DIR%.venv\Scripts\python.exe" -m pip install --upgrade pip
"%DIR%.venv\Scripts\python.exe" -m pip install pymupdf pillow tkinterdnd2 ezdxf matplotlib

echo.
echo 依赖安装完成。以后直接双击「启动.bat」即可使用。
pause
