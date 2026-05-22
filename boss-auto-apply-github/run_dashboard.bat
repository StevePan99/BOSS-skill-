@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

set PY=C:\Users\17293\AppData\Local\Programs\Python\Python312\python.exe
if not exist "%PY%" set PY=python

echo Starting local dashboard...
echo URL: http://127.0.0.1:8765
"%PY%" -u -B dashboard.py
