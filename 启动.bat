@echo off
chcp 936 >nul
title 小可批量打印助手
setlocal enabledelayedexpansion
set "DIR=%~dp0"
set "PY="

rem 依次查找可用的解释器：项目内 .venv → 上级 .venv → 系统 Python
if exist "%DIR%.venv\Scripts\pythonw.exe" set "PY=%DIR%.venv\Scripts\pythonw.exe"
if not defined PY if exist "%DIR%..\.venv\Scripts\pythonw.exe" set "PY=%DIR%..\.venv\Scripts\pythonw.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"

if not defined PY (
  echo.
  echo   [错误] 没有找到可用的 Python 运行环境。
  echo   请先双击运行「安装依赖.bat」，或在项目目录下创建 .venv 虚拟环境。
  echo.
  pause
  exit /b 1
)

rem 依赖自检（用同目录的 python.exe，便于看到报错）
set "PYC=%PY:pythonw.exe=python.exe%"
if exist "%PYC%" (
  "%PYC%" -c "import pymupdf, PIL" >nul 2>nul
  if errorlevel 1 (
    echo.
    echo   [错误] 运行环境缺少必要组件（PyMuPDF / Pillow）。
    echo   请双击运行「安装依赖.bat」补装。
    echo.
    pause
    exit /b 1
  )
)

start "" "%PY%" "%DIR%main.py" %*
exit /b 0
