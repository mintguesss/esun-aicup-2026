@echo off
rem Double-click: make AICUP tasks run even when nobody is logged on (asks for your Windows password)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_without_login.ps1"
pause
